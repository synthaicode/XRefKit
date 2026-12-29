"""Offline Quality contracts against published Knowledge and native PM receipts."""

import importlib.util
import json
import re
import sys
from copy import deepcopy
from hashlib import sha256
from types import SimpleNamespace

import pytest
from test_pm_domain_runner import (
    BAD, DAY, DOMAINS, DOSSIER, QA, REQUEST, advance, archived, assert_no_pm,
    case, digest, events, forbidden, gates, metadata, product, publication,
    publish, reply, repo, source, startup, strings,
)
from test_pm_domain_sections import pin, publish as publish_sections, receipt, sections
from xrefkit_skills_brownfield.understanding import validate_understanding
from xrefkit_skills_project_management import process, task_runner

from tools import pm_domain_outputs as outputs
from tools import pm_domain_runner as runner


NEED = dict(REQUEST, text="Explain why 工房 lost a row and who can resolve it.")
XIDS = ["A12345678901", "B12345678902"]


def understanding(plan):
    def item(key, text, status, xids):
        return dict(id=key, text=text, status=status, owner="steward", reason="R2 loss",
                    requirement_xids=xids.copy(), evidence_refs=["exports/R2"],
                    decision_refs=["decisions/scope"], approval_refs=["approval/scope"],
                    artifact_refs=[], affected_task_ids=[])

    return dict(
        schema="brownfield.understanding/v1", project_id=NEED["project"], revision=2,
        recorded_at="2026-02-01T00:00:00Z", reason="background", evidence_refs=["exports/R1"],
        decision_refs=[], approval_refs=["approval/scope"],
        requirements=[item("loss", "Identify the missing row.", "confirmed", XIDS[:1]),
                      item("authority", "Identify the responsible owner.", "confirmed", XIDS[1:])],
        confirmations=[item("scope", "Only compare R1 and R2.", "answered", XIDS)],
        approach=[item("compare", "Trace export differences.", "approved", XIDS)],
        knowledge_requirements=[dict(
            id="exports", question="Which exports?", query="R1 R2", needed_for="comparison",
            requirement_xids=XIDS.copy(), status="satisfied", knowledge_refs=["catalog/exports"],
            evidence_refs=["exports/R2"], decision_refs=[], owner="steward", reason="scope",
            method=None, expected_evidence=None, decision_ref=None, resolution_point="intake")],
        artifacts=[dict(id="final", ref=plan["target"], revision=plan["revision"],
                        requirement_xids=XIDS.copy(), evidence_refs=["decisions/target"])])


@pytest.fixture
def inputs(publication, repo):
    domain = "migration"
    plan = publish(publication, domain)
    return SimpleNamespace(root=publication[0], repo=repo, plan=plan, domain=domain,
                           snapshot=understanding(plan), need=NEED.copy(), materials=DOSSIER)


def quality(b):
    return runner.quality_plan(b.root, b.domain, b.plan["revision"], b.need,
                               b.snapshot, b.materials)


def approve(b, metadata, module=runner):
    b.master = module.propose(b.root, b.repo, b.binding, b.binding["digest"], metadata)["plan_hash"]
    process.record(b.root, "approve", dict(plan_hash=b.master, previous=None, reason="reviewed",
                                          decisions=[dict(id="owner", record_ref="decisions/process")]))


def test_legacy_without_brownfield(inputs, metadata, gates, monkeypatch):
    b = inputs
    for name in ("xrefkit_skills_brownfield", "xrefkit_skills_brownfield.understanding"):
        monkeypatch.setitem(sys.modules, name, None)
    spec = importlib.util.spec_from_file_location("tools._legacy_runner", runner.__file__)
    legacy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(legacy)
    legacy._open, legacy._finish = runner._open, runner._finish
    b.binding = legacy.bind(b.root, b.repo, b.plan, b.plan["digest"], DOSSIER)
    assert set(b.binding) == {"plan", "materials", "routes", "digest"}
    approve(b, metadata, legacy)
    legacy.advance(b.root, b.repo, b.binding, b.binding["digest"], b.master, DAY, invoke=reply)
    assert gates.events.count("open") == gates.events.count("finish") == 2 * len(b.plan["outputs"])
    assert [r["status"] for r in events(b.root, "task_result")] == ["done"] * len(b.plan["outputs"])


def tree(root):
    return {p: pin(p) if p.is_file() else None for p in root.rglob("*")}


def test_quality_plan_preserves_project_background(inputs):
    reason = "移行後の出力で一部の行が欠落したため、移行前後のデータを比較する。"
    inputs.snapshot["reason"] = reason
    assert quality(inputs)["context"]["snapshot"]["reason"] == reason


@pytest.mark.parametrize("field,value,issue", [
    ("schema", "unknown", "schema|understanding"),
    ("recorded_at", "yesterday", "recorded|timestamp|understanding"),
    ("project_id", "other", "project"), ("reason", "  \n", "reason|background"),
    ("requirements", [], "requirement|orphan"), ("confirmations", [], "confirm"),
    ("approach", [], "approach"), ("materials", "  \n", "material|blank|text"),
    ("requirements.status", "candidate", "require|confirm"),
    ("requirements.status", "withdrawn", "require|confirm"),
    ("requirements.requirement_xids", [], "require|xid"),
    *[("knowledge_requirements.status", status, "knowledge|exports")
      for status in ("open", "stale", "conflict")],
    *[("confirmations.status", status, "confirm|answer|" + status) for status in ("open", "conflict")],
    ("confirmations.evidence_refs", [], "evidence|answer|confirm"),
    *[("approach.status", status, "approach|approv") for status in ("proposed", "hold", "completed")],
    ("approach.requirement_xids", XIDS[:1], "approach|cover|xid"),
    ("artifacts.requirement_xids", XIDS[:1], "artifact|target|cover|xid"),
    ("artifacts", [], "artifact|target|mapping"),
    ("multiple", None, "artifact|target|mapping|ambiguous"),
    ("artifacts.ref", "missing", "artifact|target|output|deliverable|mapping"),
    ("artifacts.revision", BAD, "artifact|revision|stale|mapping"),
    ("artifacts.evidence_refs", [], "artifact|evidence|mapping"),
])
def test_intake_stops_before_writes(inputs, field, value, issue):
    b = inputs
    section, _, key = field.partition(".")
    if key:
        b.snapshot[section][0][key] = value
    elif field == "multiple":
        rows = b.snapshot["artifacts"]
        rows.append(dict(rows[0], id="another", ref=b.plan["start"][0]))
    elif field == "materials":
        b.materials = value
    else:
        b.snapshot[field] = value
    before = tree(b.root)
    with pytest.raises(ValueError) as error:
        quality(b)
    assert re.search(issue, str(error.value), re.I)
    assert re.search(r"owner\s*[:= ]\s*\S+|steward", str(error.value), re.I)
    assert tree(b.root) == before


@pytest.fixture
def bound(publication, repo, monkeypatch, request):
    domain = getattr(request, "param", "migration")
    skill, keys = DOMAINS[domain]
    plan = publish_sections(publication, monkeypatch, domain, map(sections, keys))
    b = SimpleNamespace(root=publication[0], repo=repo, plan=plan, domain=domain, skill=skill,
                        snapshot=understanding(plan), need=NEED.copy(), materials=DOSSIER)
    b.q = quality(b)
    b.legacy = runner.bind(b.root, repo, plan, plan["digest"], DOSSIER)
    b.binding = runner.select_methods(b.root, repo, deepcopy(b.q), b.q["digest"])
    return b


@pytest.mark.parametrize("bound", DOMAINS, indirect=True)
def test_mapping_goals_and_method_selection(bound):
    b = bound
    q, binding = b.q, b.binding
    target, rev = b.plan["target"], b.plan["revision"]
    assert set(q) == {"plan", "context", "materials", "goals", "digest"}
    assert q["digest"] == digest(q) and q["materials"] == DOSSIER
    assert q["context"] == dict(request=NEED, snapshot=validate_understanding(understanding(b.plan)),
                                domain=b.domain, revision=rev, target=target)
    assert q["plan"] == b.plan == outputs.plan(b.root, b.domain, rev, dict(NEED, text=target), [])
    assert binding["quality"] == q and binding["digest"] == digest(binding)
    assert binding["plan"] == b.plan and binding["materials"] == DOSSIER
    assert q["goals"].keys() == binding["methods"].keys() == b.legacy["routes"].keys()
    for key, route in b.legacy["routes"].items():
        selected = binding["routes"][key]
        for name in ("skill", "reviewer", "runner", "hashes"):
            assert selected[name] == route[name]
        goals = q["goals"][key]
        checks = route["checks"]
        skills = {k for k in checks if k.startswith((b.skill + ".", QA + "."))}
        assert all(any(k.startswith(s + ".") for k in skills) for s in (b.skill, QA))
        assert all(isinstance(v, str) and v.strip() for v in goals.values())
        required = {"requirement." + xid for xid in XIDS}
        assert set(goals) == (checks.keys() - skills) | {"identity", "dependency"} | required
        identity = goals["identity"].casefold()
        dependency = goals["dependency"].casefold()
        for goal in (identity, dependency):
            assert "exact_header" not in goal and "pm_receipts" not in goal
        for field in ("header", "domain", "revision", "output|key", "request",
                      "digest|hash|sha-?256", "xid", "target"):
            assert re.search(field, identity), field
        for concept in (r"\b(direct|immediate)", "predecessor|upstream", r"\bpm\b|project management",
                        "evidence|receipt", r"\b(match|agree|correspond|consistent)"):
            assert re.search(concept, dependency), concept
        for name in checks.keys() - skills:
            assert goals[name] == checks[name]
        for row in b.snapshot["requirements"]:
            assert row["text"] in goals["requirement." + row["requirement_xids"][0]]
        methods = dict.fromkeys(goals.keys() | skills, "independent_review")
        methods.update(identity="exact_header", dependency="pm_receipts")
        methods.update({k: "exact_section" for k in goals if k.startswith("fixed.")})
        assert binding["methods"][key] == methods


def test_selection_rederives_quality(inputs):
    b = inputs
    q = quality(b)
    selected = runner.select_methods(b.root, b.repo, deepcopy(q), q["digest"])
    assert selected["quality"] == q
    assert all("exact_section" not in methods.values() for methods in selected["methods"].values())
    with pytest.raises(ValueError):
        runner.select_methods(b.root, b.repo, q, BAD)
    q["goals"][b.plan["target"]]["operator"] = "Trust the author"
    for supplied in (q["digest"], digest(q)):
        q["digest"] = supplied
        with pytest.raises(ValueError):
            runner.select_methods(b.root, b.repo, q, supplied)
    assert_no_pm(b.root)


@pytest.fixture
def approved(bound, metadata, gates):
    approve(bound, metadata)
    return bound


def test_master_and_detail_pin_quality(approved, gates):
    b = approved
    master, = events(b.root, "propose")
    assert b.q["digest"] in master["rules_ref"]
    detail, = master["detail_plans"]
    assert process._read(b.root / detail["source"])["plan"]["rules_ref"] == master["rules_ref"]
    tasks = master["work_groups"][0]["tasks"]
    assert {task["id"] for task in tasks} == b.q["goals"].keys()
    for task in tasks:
        for goal in b.q["goals"][task["id"]]:
            assert goal in task["purpose"] and goal in task["verification"]
    with pytest.raises(ValueError):
        advance(b, forbidden, master=BAD)
    assert not gates.events and not events(b.root, "dispatch")


def test_binding_and_approval_pins(bound, metadata, gates):
    b = bound
    with pytest.raises(ValueError):
        runner.propose(b.root, b.repo, b.binding, BAD, metadata)
    draft = dict(metadata, approval=dict(metadata["approval"], status="draft"))
    with pytest.raises(ValueError):
        runner.propose(b.root, b.repo, b.binding, b.binding["digest"], draft)
    assert_no_pm(b.root)
    approve(b, metadata)
    with pytest.raises(ValueError):
        runner.advance(b.root, b.repo, b.binding, BAD, b.master, DAY, invoke=forbidden)
    assert not gates.events and not events(b.root, "dispatch")


def tamper(b, binding, change):
    key = b.plan["start"][0]
    if change == "method":
        binding["methods"][key]["identity"] = "independent_review"
    elif change == "goal":
        q = binding["quality"]
        q["goals"][key]["completion"] = "Anything passes"
        q["digest"] = digest(q)
    else:
        path = source(b.repo, QA)
        path.write_bytes(path.read_bytes() + b"\n")
    binding["digest"] = digest(binding)


@pytest.mark.parametrize("change", ["method", "goal", "source"])
@pytest.mark.parametrize("stage", ["propose", "advance"])
def test_resealed_changes_before_dispatch(bound, metadata, gates, change, stage):
    b = bound
    if stage == "advance":
        approve(b, metadata)
    tamper(b, b.binding, change)
    with pytest.raises(ValueError):
        if stage == "propose":
            runner.propose(b.root, b.repo, b.binding, b.binding["digest"], metadata)
        else:
            advance(b, forbidden)
    assert not gates.events and not events(b.root, "dispatch")
    if stage == "propose":
        assert_no_pm(b.root)


def assert_stopped(b, calls, completed=0, missing_file=False):
    results = events(b.root, "task_result")
    statuses = [r["status"] for r in results]
    if missing_file and statuses == ["done"] * completed:
        assert events(b.root, "dispatch_issue")
    else:
        assert statuses == ["done"] * completed + ["blocked"]
    assert len(events(b.root, "dispatch")) == completed + 1
    assert len(list(b.root.rglob("accepted.json"))) == completed
    for stage, answer in calls:
        path = archived(b.root, answer)
        assert path.name == stage + ".json"
        assert path.read_bytes() == task_runner._encode(answer).encode()
    advance(b, forbidden)
    assert results == events(b.root, "task_result")
    assert len(events(b.root, "dispatch")) == completed + 1


@pytest.mark.parametrize("gate", [0, 1])
def test_denied_skill(approved, gates, gate):
    gates.fail = gate
    calls = []

    def invoke(stage, payload):
        calls.append((stage, reply(stage, payload)))
        return calls[-1][1]

    advance(approved, invoke)
    assert [stage for stage, _ in calls] == ["create"][:gate]
    assert gates.events.count("open") == gate + 1
    assert_stopped(approved, calls)


def assert_report(b, result, key, header, prior, review):
    path, record = receipt(b.root, result)
    report = path.with_name("quality.json")
    assert record["quality"] == dict(path=report.relative_to(b.root).as_posix(), sha256=pin(report))
    data = json.loads(report.read_bytes())
    rows = data.pop("results")
    assert data == dict(output=key, quality_digest=b.q["digest"])
    methods = b.binding["methods"][key]
    assert rows.keys() == methods.keys()
    for name, method in methods.items():
        row = rows[name]
        evidence = row["evidence"]
        assert row == dict(method=method, verdict="pass", evidence=evidence)
        text = "\n".join(strings(evidence))
        assert text.strip()
        if method == "independent_review":
            assert review["checks"][name]["evidence"] in text
        elif method == "pm_receipts":
            for content in prior.values():
                assert sha256(content.encode()).hexdigest() in text
        else:
            measured = header if name == "identity" else b.q["goals"][key][name]
            assert measured in text or sha256(measured.encode()).hexdigest() in text


def test_dispatch_and_measured_receipts(approved, gates):
    b = approved
    calls = []

    def invoke(stage, payload):
        calls.append((stage, deepcopy(payload)))
        return reply(stage, payload)

    advance(b, invoke)
    nodes = b.plan["outputs"]
    assert [s for s, _ in calls] == ["create", "review"] * len(nodes)
    assert gates.events.count("finish") == 2 * len(nodes)
    documents = {}
    results = events(b.root, "task_result")
    for i, (node, result) in enumerate(zip(nodes, results, strict=True)):
        key = node["id"]
        goals, methods = b.q["goals"][key], b.binding["methods"][key]
        prior = {dep: documents[dep] for dep in node["depends"]}
        criteria = b.legacy["routes"][key]["checks"] | goals
        checks = {k: criteria[k] for k, method in methods.items() if method == "independent_review"}
        for stage, payload in calls[2*i:2*i+2]:
            assert payload["definition"] == node and payload["materials"] == DOSSIER
            assert payload["context"] == b.q["context"] and payload["prior"] == prior
            assert payload["goals"] == goals and payload["methods"] == methods
            assert payload["checks"] == checks
            instructions = payload["instructions"].lower()
            assert "host" in instructions and "header" in instructions
            assert "semantic" in instructions or "independent_review" in instructions
            archived(b.root, reply(stage, payload))
        _, record = receipt(b.root, result)
        document = b.root / record["product"]["path"]
        assert record["task"] == key and pin(document) == record["product"]["sha256"]
        content = documents[key] = document.read_bytes().decode()
        review = calls[2*i+1][1]
        assert review["content"] == content
        header, body = content.split("\n", 1)
        for token in (b.domain, b.plan["revision"], key, digest(NEED), *XIDS, b.plan["target"]):
            assert token in header
        rendered = runner._render(product(key), sections(key))
        assert body in (rendered, "\n" + rendered)
        assert_report(b, result, key, header, prior, reply("review", review))
    advance(b, forbidden)


@pytest.mark.parametrize("failure", [
    "method", "goal", "source", "header", "section", "unknown", "fail",
    "missing", "blank", "weak", "override", "blocked",
])
def test_no_review_can_bypass_gates(approved, monkeypatch, failure):
    b = approved
    calls = []
    run, save = runner._run, task_runner._save

    def capture(root, repo, folder, request, binding, node, invoke):
        # Mutate the live validated copy, not the detached caller's object.
        b.live = binding
        return run(root, repo, folder, request, binding, node, invoke)

    def capture_product(root, path, text):
        ref = save(root, path, text)
        if path.name == "document.md":
            b.document, b.ref = path, ref
        return ref

    def invoke(stage, payload):
        answer = reply(stage, payload)
        if stage == "review":
            checks = answer["checks"]
            row = checks["requirement." + XIDS[0]]
            if failure in ("method", "goal", "source"):
                tamper(b, b.live, failure)
            elif failure in ("header", "section"):
                # Keep the storage hash valid so byte integrity alone cannot reject this.
                token = digest(NEED) if failure == "header" else sections(b.plan["start"][0])[1]["body"]
                assert token in payload["content"]
                b.document.write_bytes(payload["content"].replace(token, "substituted", 1).encode())
                b.ref["sha256"] = pin(b.document)
            elif failure in ("unknown", "fail"):
                row["verdict"] = failure
            elif failure == "missing":
                del row["evidence"]
            elif failure == "blank":
                row["evidence"] = "  "
            elif failure == "weak":
                row["evidence"] = "ok"
            elif failure == "override":
                checks["identity"] = row.copy()
            elif failure == "blocked":
                answer = dict(status="blocked", reason="Missing export owner")
        calls.append((stage, deepcopy(answer)))
        return answer

    qa = source(b.repo, QA)
    original = qa.read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(runner, "_run", capture)
        patch.setattr(task_runner, "_save", capture_product)
        advance(b, invoke)
    if failure == "source":
        qa.write_bytes(original)
    assert [s for s, _ in calls] == ["create", "review"]
    assert_stopped(b, calls)


@pytest.mark.parametrize("failure", ["forged", "missing", "altered"])
def test_direct_predecessor_rechecked(approved, monkeypatch, failure):
    b = approved
    calls = []
    current = process.current

    def forged_current(root):
        state = current(root)
        for run in state["executions"].values():
            if run["status"] == "done":
                ref, = run["evidence_refs"]
                run["evidence_refs"] = [ref[:-64] + BAD]
        return state

    def invoke(stage, payload):
        answer = reply(stage, payload)
        calls.append((stage, deepcopy(answer)))
        if len(calls) == 4 and failure == "forged":
            monkeypatch.setattr(process, "current", forged_current)
        return answer

    record = process.record

    def after_result(root, operation, value, **kwargs):
        result = record(root, operation, value, **kwargs)
        if operation == "task_result" and value["status"] == "done":
            path, _ = receipt(root, value)
            report = path.with_name("quality.json")
            if failure == "missing":
                report.unlink()
            elif failure == "altered":
                report.write_bytes(report.read_bytes() + b" ")
        return result

    monkeypatch.setattr(process, "record", after_result)
    advance(b, invoke)
    monkeypatch.setattr(process, "current", current)
    assert [s for s, _ in calls] == ["create", "review"] * (2 if failure == "forged" else 1)
    assert_stopped(b, calls, completed=1, missing_file=failure == "missing")
