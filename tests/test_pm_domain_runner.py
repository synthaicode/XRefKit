"""Offline contract for bind, propose and advance over published Knowledge and native PM."""

import json
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_pm_domain_outputs import (
    REQUEST, assert_no_pm, case, definitions, learn, publication, startup,
)
from test_pm_output_plan import DAY, digest, metadata
from xrefkit.skill_definition import load_skill_definition
from xrefkit_skills_project_management import process

from tools import pm_domain_outputs as outputs
from tools import pm_domain_runner as runner


DOMAINS = {
    "migration": ("legacy_flow_skill_migration", {
        "legacy_inventory": "legacy_asset_analysis",
        "migration_work_items": "migration_work_design",
        "baseline_record": "baseline_evidence_analysis",
        "verification_handoff": "migration_evidence_reporting",
    }),
    "azure": ("azure_work_item_integration", {
        "delivery_inventory": "delivery_record_analysis",
        "historical_correlation": "historical_evidence_mapping",
        "current_difference": "revision_difference_analysis",
        "reconciliation_report": "reconciliation_report_drafting",
    }),
}
QA = "qa_gate_review"
DOSSIER = "Synthetic case 工房-42. Local export R2 omits the R1 inventory row."
BAD = "0" * 64


def source(repo, skill):
    base = repo / "skills"
    return (base if skill == QA else base / "os") / skill / "SKILL.v1.md"


def publish(publication, domain, *, mapping=None, change=None, reuse=False, previous=None):
    root, activate = publication
    rows = []
    for row, (key, capability) in zip(definitions(), (mapping or DOMAINS[domain][1]).items()):
        rows.append(dict(row, id=key, capability=capability, review_ref=f"candidate/{key}",
                         approval_policy="automatic", depends=[rows[-1]["id"]] if rows else [],
                         contents=[f"{key} scope", f"{key} findings"], completion=f"{key} verified"))
    rows[0].update(change or {})
    bundle = learn(domain=domain, rows=rows)
    staged = outputs.stage(root, bundle, bundle["digest"], previous)
    activate(staged)
    rev = staged["revision"]
    request = dict(REQUEST, text=rows[-1]["id"])
    prior = [dict(id=rows[0]["id"], project=request["project"], version=request["version"],
                  domain=domain, revision=rev, approval="decisions/old", evidence="missing/old")]
    return outputs.plan(root, domain, rev, request, prior if reuse else [])


@pytest.fixture
def repo(tmp_path):
    copy = tmp_path / "definitions"
    for skill in (QA, *(entry[0] for entry in DOMAINS.values())):
        path = source(copy, skill)
        path.parent.mkdir(parents=True)
        path.write_bytes(source(Path(__file__).resolve().parents[1], skill).read_bytes())
    return copy


@pytest.fixture
def bound(publication, repo, request):
    domain = getattr(request, "param", "migration")
    root = publication[0]
    plan = publish(publication, domain)
    binding = runner.bind(root, repo, plan, plan["digest"], DOSSIER)
    return SimpleNamespace(root=root, repo=repo, plan=plan, binding=binding,
                           pin=binding["digest"], skill=DOMAINS[domain][0])


@pytest.mark.parametrize("bound", DOMAINS, indirect=True)
def test_fixed_routes(bound):
    b = bound.binding
    assert json.loads(json.dumps(b)) == b
    assert b["digest"] == digest(b)
    assert b["plan"] == bound.plan and b["materials"] == DOSSIER
    expected = DOMAINS[bound.plan["domain"]][1]
    assert b["routes"].keys() == expected.keys()
    for node in bound.plan["outputs"]:
        key = node["id"]
        route = b["routes"][key]
        assert route["skill"] == bound.skill
        assert node["capability"] == expected[key] and node["review_ref"] == f"candidate/{key}"
        identity = {k: v for k, v in route.items() if k != "checks"}
        assert any(QA in text for text in strings(identity))
        assert any("runner" in text.lower() or text.lower() == "native"
                   for text in strings(identity))
        checks = route["checks"]
        remaining = checks.copy()
        for skill in (bound.skill, QA):
            definition = load_skill_definition(source(bound.repo, skill))
            assert definition["content_hash"] in json.dumps(route)
            for criterion in definition["metadata"]["criteria"]:
                match, = [k for k in remaining if skill in k and criterion["id"] in k]
                text = remaining.pop(match)
                assert criterion["statement"] in text and criterion["verification"] in text
        for requirement in [*node["contents"], node["completion"]]:
            match, = [k for k, text in remaining.items() if requirement in text]
            remaining.pop(match)
        assert not remaining


@pytest.mark.parametrize("options", [
    dict(change={"capability": "migration_work_design"}),
    dict(change={"review_ref": "candidate/migration_work_items"}),
    dict(change={"approval_policy": "human"}),
    dict(mapping={"unexpected": "legacy_asset_analysis"}),
    dict(mapping=DOMAINS["azure"][1]),
    dict(reuse=True),
])
def test_reject_even_published_invalid_routes(publication, repo, options):
    plan = publish(publication, "migration", **options)
    with pytest.raises(ValueError):
        runner.bind(publication[0], repo, plan, plan["digest"], DOSSIER)
    assert_no_pm(publication[0])


def test_unknown_domain_with_known_capabilities(publication, repo):
    plan = publish(publication, "other", mapping=DOMAINS["migration"][1])
    with pytest.raises(ValueError):
        runner.bind(publication[0], repo, plan, plan["digest"], DOSSIER)


def test_bind_inputs(bound):
    plan = bound.plan
    forged = deepcopy(plan)
    forged["outputs"][0]["method"] = "replace approved method"
    forged["digest"] = digest(forged)
    for candidate, pin, materials in [
        (plan, BAD, DOSSIER), (forged, forged["digest"], DOSSIER),
        (plan, plan["digest"], " \n"), (plan, plan["digest"], ["case"]),
    ]:
        with pytest.raises(ValueError):
            runner.bind(bound.root, bound.repo, candidate, pin, materials)
    source(bound.repo, QA).unlink()
    with pytest.raises((ValueError, FileNotFoundError)):
        runner.bind(bound.root, bound.repo, plan, plan["digest"], DOSSIER)


def test_proposal_revalidates_before_writes(bound, metadata):
    forged = deepcopy(bound.binding)
    next(iter(forged["routes"].values()))["checks"].clear()
    forged["digest"] = digest(forged)
    for binding, pin, meta in [
        (forged, forged["digest"], metadata), (bound.binding, BAD, metadata),
        (bound.binding, bound.pin, dict(metadata, approval=dict(metadata["approval"], status="draft"))),
        (bound.binding, bound.pin, dict(metadata, approval=dict(metadata["approval"], actor=" "))),
    ]:
        with pytest.raises(ValueError):
            runner.propose(bound.root, bound.repo, binding, pin, meta)
        assert_no_pm(bound.root)
    path = source(bound.repo, bound.skill)
    path.write_bytes(path.read_bytes() + b"\n")
    with pytest.raises(ValueError):
        runner.propose(bound.root, bound.repo, bound.binding, bound.pin, metadata)
    assert_no_pm(bound.root)


@pytest.fixture
def gates(monkeypatch, publication):
    root = publication[0]
    state = SimpleNamespace(events=[], logs=[], fail=None)

    def open_run(*args, **kwargs):
        state.events.append("open")
        if state.fail == len(state.logs):
            raise ValueError("Skill gate denied")
        path = root / "work" / f"run-{len(state.logs)}.md"
        path.write_bytes(f"synthetic run {len(state.logs)}".encode())
        state.logs.append(path)
        return path

    def finish_run(*args, **kwargs):
        state.events.append("finish")
        log, = [p for p in state.logs if p in args or p in kwargs.values()]
        return dict(path=log.relative_to(root).as_posix(), sha256=sha256(log.read_bytes()).hexdigest())

    monkeypatch.setattr(runner, "_open", open_run)
    monkeypatch.setattr(runner, "_finish", finish_run)
    return state


def advance(b, invoke, *, master=None, binding=None):
    frozen = binding or b.binding
    return runner.advance(b.root, b.repo, frozen, frozen["digest"], master or b.master,
                          DAY, invoke=invoke)


def forbidden(*args, **kwargs):
    pytest.fail("unexpected dispatch")


@pytest.fixture
def approved(bound, metadata, gates):
    b = bound
    record = runner.propose(b.root, b.repo, b.binding, b.pin, metadata)
    event, = process._events(b.root)
    assert event["operation"] == "propose" and record["current"] is None
    master = event["value"]
    b.master = record["plan_hash"]
    assert b.master == process._hash(process._bytes(master))
    assert b.pin in master["rules_ref"]
    detail, = master["detail_plans"]
    saved = process._read(b.root / detail["source"])
    assert saved["plan"]["rules_ref"] == master["rules_ref"]
    assert saved["record"]["approval"] == metadata["approval"]
    tasks = master["work_groups"][0]["tasks"]
    assert {t["id"]: t["capability"] for t in tasks} == DOMAINS[b.plan["domain"]][1]
    for task in tasks:
        assert task["skill"] == b.skill
        assert sha256(source(b.repo, b.skill).read_bytes()).hexdigest() in task["skill_version"]
    with pytest.raises(ValueError):
        advance(b, forbidden)
    assert not gates.events
    process.record(b.root, "approve", dict(plan_hash=b.master, previous=None, reason="reviewed",
                                          decisions=[dict(id="owner", record_ref="decisions/process")]))
    return b


def events(root, operation):
    return [e["value"] for e in process._events(root) if e["operation"] == operation]


def product(key):
    return f"# {key}\n\n工房-42 omitted the inventory row in R2. Owner review pending."


def reply(stage, payload):
    key = payload["definition"]["id"]
    if stage == "create":
        return dict(status="done", content=product(key))
    assert stage == "review"
    return dict(status="pass", checks={
        k: dict(verdict="pass", evidence=f"{key} paragraph one identifies the R2 omission "
                f"and reserves the owner decision for {k}.")
        for k in payload["checks"]
    })


def archived(root, value):
    matches = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_bytes())
        except (UnicodeError, ValueError):
            continue
        if data == value:
            matches.append(path)
    match, = matches
    return match


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, (dict, list)):
        for item in value.values() if isinstance(value, dict) else value:
            yield from strings(item)


def candidate(root, content):
    match, = [p for p in root.rglob("*") if p.is_file() and p.read_bytes() == content.encode()]
    return match


@pytest.mark.parametrize("bound", DOMAINS, indirect=True)
def test_native_receipts_and_direct_inputs(approved, gates):
    b = approved
    calls = []

    def invoke(stage, payload):
        gates.events.append(stage)
        calls.append((stage, deepcopy(payload)))
        return reply(stage, payload)

    advance(b, invoke)
    advance(b, forbidden)
    nodes = b.plan["outputs"]
    assert [stage for stage, _ in calls] == ["create", "review"] * len(nodes)
    assert [e for e in gates.events if e != "finish"] == ["open", "create", "open", "review"] * len(nodes)
    assert gates.events.count("finish") == 2 * len(nodes)
    results = events(b.root, "task_result")
    claims = events(b.root, "dispatch")
    assert len(results) == len(claims) == len(nodes)
    folders = set()
    for i, node in enumerate(nodes):
        key = node["id"]
        result = results[i]
        assert claims[i]["task"] == key and result["status"] == "done"
        assert result["dispatch_id"] == process._hash(process._bytes(claims[i]))
        raw = []
        for stage, payload in calls[2*i:2*i+2]:
            assert payload["instructions"] and payload["task"]
            assert payload["definition"]["id"] == key
            assert payload["materials"] == DOSSIER
            assert payload["prior"] == {dep: product(dep) for dep in node["depends"]}
            assert payload["checks"] == b.binding["routes"][key]["checks"]
            skill = b.skill if stage == "create" else QA
            method = load_skill_definition(source(b.repo, skill))["method"]
            assert any(method.strip() in text for text in strings(payload))
            if stage == "review":
                assert payload["creator_procedure"] == load_skill_definition(source(b.repo, b.skill))["method"]
                assert payload["content"] == product(key)
            raw.append(archived(b.root, reply(stage, payload)))
        assert raw[0].parent == raw[1].parent
        folders.add(raw[0].parent)
        refs = json.dumps(result["evidence_refs"])
        manifests = [p for p in b.root.rglob("*.json")
                     if p.relative_to(b.root).as_posix() in refs
                     and sha256(p.read_bytes()).hexdigest() in refs
                     and result["dispatch_id"] in p.read_text(encoding="utf8")]
        manifest, = manifests
        body = manifest.read_text(encoding="utf8")
        for pin in (result["dispatch_id"], b.master, b.plan["revision"]):
            assert pin in body
        for path in [candidate(b.root, product(key)), raw[1], *gates.logs[2*i:2*i+2]]:
            assert sha256(path.read_bytes()).hexdigest() in body
        for dep in node["depends"]:
            assert sha256(product(dep).encode()).hexdigest() in body
    assert len(folders) == len(nodes)
    assert process.status(b.root, DAY)["pending_confirmations"] == ["acceptance"]


def test_master_and_route_pins(approved, gates):
    b = approved
    other = runner.bind(b.root, b.repo, b.plan, b.plan["digest"], DOSSIER + " Supplement.")
    assert other["digest"] != b.pin
    with pytest.raises(ValueError):
        advance(b, forbidden, binding=other)
    try:
        outcome = advance(b, forbidden, master=BAD)
    except ValueError:
        pass
    else:
        assert outcome["stop"] == "master_changed"
    path = source(b.repo, QA)
    path.write_bytes(path.read_bytes() + b"\n")
    with pytest.raises(ValueError):
        advance(b, forbidden)
    assert not events(b.root, "dispatch") and not gates.events


def test_replaced_knowledge(approved, publication, gates):
    b = approved
    publish(publication, "migration", change={"method": "revised inventory method"},
            previous=b.plan["revision"])
    with pytest.raises(ValueError):
        advance(b, forbidden)
    assert not events(b.root, "dispatch") and not gates.events


def assert_no_acceptance(b, *, explicit_block=False):
    claim, = events(b.root, "dispatch")
    assert claim["task"] == b.plan["start"][0]
    dispatch_id = process._hash(process._bytes(claim))
    results = events(b.root, "task_result")
    if explicit_block:
        result, = results
        assert result["dispatch_id"] == dispatch_id
        assert result["status"] == "blocked"
    else:
        assert all(r["status"] == "blocked" for r in results)
    advance(b, forbidden)
    assert events(b.root, "dispatch") == [claim]
    assert events(b.root, "task_result") == results
    for path in (b.root / "work").rglob("*.json"):
        body = path.read_text(encoding="utf8")
        assert not (dispatch_id in body and '"product"' in body and '"review"' in body)


@pytest.mark.parametrize("gate", [0, 1])
def test_failed_skill_gate(approved, gates, gate):
    gates.fail = gate
    calls = []

    def invoke(stage, payload):
        calls.append(stage)
        return reply(stage, payload)

    advance(approved, invoke)
    assert_no_acceptance(approved)
    assert calls == ["create"][:gate]
    assert gates.events.count("open") == gate + 1


@pytest.mark.parametrize("failure", [
    "create_blocked", "create_extra", "create_empty", "review_blocked", "review_extra",
    "create_status", "review_status",
    "missing", "additional", "weak", "nonpass", "extra_field", "mutation",
])
def test_invalid_response_preserved_without_retry(approved, failure):
    b = approved
    replies = []

    def invoke(stage, payload):
        result = reply(stage, payload)
        if failure == f"{stage}_blocked":
            result = dict(status="blocked", reason="Export R2 lacks an owner identifier")
        elif failure == f"{stage}_status":
            result["status"] = "blocked" if stage == "create" else "conditional"
        elif failure == f"{stage}_extra":
            result["approval"] = True
        elif failure == "create_empty" and stage == "create":
            result["content"] = "  \n"
        elif stage == "review":
            checks = result["checks"]
            first = next(iter(checks))
            if failure == "missing":
                del checks[first]
            elif failure == "additional":
                checks["dynamic"] = checks[first].copy()
            elif failure == "weak":
                checks[first]["evidence"] = "ok"
            elif failure == "nonpass":
                checks[first]["verdict"] = "conditional"
            elif failure == "extra_field":
                checks[first]["approved"] = True
            elif failure == "mutation":
                candidate(b.root, payload["content"]).write_bytes(b"substituted during review")
        replies.append((stage, deepcopy(result)))
        return result

    advance(b, invoke)
    assert_no_acceptance(b, explicit_block=failure in {"create_blocked", "review_blocked"})
    expected = ["create"] if failure.startswith("create_") else ["create", "review"]
    assert [stage for stage, _ in replies] == expected
    for _, result in replies:
        archived(b.root, result)


@pytest.mark.parametrize("tamper", ["pm_digest", "product"])
def test_unconfirmed_predecessor_bytes(approved, gates, monkeypatch, tamper):
    b = approved
    key = b.plan["start"][0]
    record = process.record

    class FirstResultRecorded(RuntimeError):
        pass

    def pause_after_result(root, operation, value, **kwargs):
        if operation != "task_result":
            return record(root, operation, value, **kwargs)
        assert value["status"] == "done"
        refs = value["evidence_refs"]
        manifest, = [p for p in root.rglob("*.json")
                     if p.relative_to(root).as_posix() in json.dumps(refs)
                     and value["dispatch_id"] in p.read_text(encoding="utf8")
                     and sha256(p.read_bytes()).hexdigest() in json.dumps(refs)]
        pin = sha256(manifest.read_bytes()).hexdigest()
        assert pin != BAD
        assert sha256(product(key).encode()).hexdigest() in manifest.read_text(encoding="utf8")
        if tamper == "pm_digest":
            value = dict(value, evidence_refs=[ref.replace(pin, BAD) for ref in refs])
        record(root, operation, value, **kwargs)
        raise FirstResultRecorded

    with monkeypatch.context() as patch:
        patch.setattr(process, "record", pause_after_result)
        with pytest.raises(FirstResultRecorded):
            advance(b, reply)

    first, = events(b.root, "task_result")
    assert first["status"] == "done"
    path = candidate(b.root, product(key))
    if tamper == "product":
        path.write_bytes(b"substituted after PM confirmation")
    assert gates.events.count("open") == 2
    before = gates.events.copy()
    advance(b, forbidden)
    advance(b, forbidden)
    assert gates.events == before
    assert len(events(b.root, "dispatch")) == 2
    assert [r["status"] for r in events(b.root, "task_result")].count("done") == 1


def test_uncertain_outcome_needs_reconciliation(approved):
    b = approved
    calls = []

    def interrupted(stage, payload):
        calls.append(stage)
        raise OSError("transport disconnected after submission")

    first = advance(b, interrupted)
    second = advance(b, forbidden)
    assert first["stop"] == second["stop"] == "reconciliation_required"
    assert first["dispatch_id"] == second["dispatch_id"]
    assert calls == ["create"] and not events(b.root, "task_result")
    process.reconcile(b.root, dict(dispatch_id=first["dispatch_id"], status="blocked",
                                   reason="No verified product", evidence_refs=["decisions/hold"]))
    assert_no_acceptance(b)
