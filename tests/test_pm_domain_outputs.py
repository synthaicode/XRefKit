"""Offline domain learning, Core publication and native PM dispatch."""

import json
from copy import deepcopy
from hashlib import sha256

import pytest
from test_governance_entry import _overlay_credentials, case, startup
from test_pm_output_plan import DAY, digest, indexed, metadata
from test_skill_edits import _repo
from xrefkit.mcp.catalog import XRefCatalog
from xrefkit_skills_project_management import process, schedule

from tools import pm_domain_outputs as adapter


DOMAIN = "lunar pottery"
OTHER = "cloud weaving"
SOURCE = "notes/工房.md"
QUOTE = "Record clay\nCheck glaze"
FILES = {SOURCE: f"# 工房\nBatch\n{QUOTE}\nBatch\n", "空.md": "# 空\nCount threads\n"}
REQUEST = dict(project="studio", version="v3", text="release")
GRAPH = {"kiln": [], "clay": [], "join": ["kiln", "clay"], "release": ["join"]}
NAMES = {"kiln": "Firing log", "clay": "Material sheet", "join": "Batch summary",
         "release": "Dispatch certificate", "spare": "Inventory list"}
SOURCES = {"kiln": SOURCE, "clay": "notes/material.md", "join": "notes/batch.md",
           "release": "notes/dispatch.md", "spare": "notes/inventory.md"}
QUOTES = {key: f"Record {name}\nCheck details" for key, name in NAMES.items()}
QUOTES["kiln"] = QUOTE
FILES.update({path: f"# Workshop\nBatch\n{QUOTES[key]}\n"
              for key, path in SOURCES.items() if path != SOURCE})


def definitions():
    return [
        dict(id=key, name=NAMES[key], purpose=f"Document {key}",
             consumer="maker", granularity="one batch", method="inspect samples",
             completion=f"{key} checked", review_ref=f"reviews/{key}",
             capability=f"inspect_{key}", approval_policy="human" if key == "kiln" else "automatic",
             contents=[f"{key} measurements"], depends=deps.copy(),
             evidence=[dict(source=SOURCES[key], quote=QUOTES[key])], extensions={"phase": "trial"})
        for key, deps in (GRAPH | {"spare": []}).items()
    ]


def learn(domain=DOMAIN, files=None, rows=None):
    calls = []

    def analyze(payload):
        calls.append(json.loads(json.dumps(payload)))
        return {"definitions": deepcopy(rows if rows is not None else definitions())}

    sources = FILES if files is None else files
    bundle = adapter.learn(domain, sources.copy(), analyze)
    prompt, = calls
    assert prompt["domain"] == domain and prompt["files"]
    guidance = prompt["instruction"].lower()
    for term in ("deliverable", "phase", "meaning", "evidence", "unknown", "decision"):
        assert term in guidance
    serialized = json.dumps(prompt, ensure_ascii=False)
    for term in ("definitions", "granularity", "review_ref", "sections", SOURCE):
        assert term in serialized
    assert sha256(sources[SOURCE].encode()).hexdigest() in serialized
    return bundle


@pytest.mark.parametrize("domain", [DOMAIN, OTHER])
def test_learning(domain):
    sources = FILES if domain == DOMAIN else FILES | {"空.md": "# 雲\nCount knots\n"}
    rows = definitions()
    if domain == OTHER:
        rows = [dict(rows[0], id="loom", name="Cloud chart", capability="count_knots",
                     evidence=[dict(source="空.md", quote="Count knots")])]
    bundle = learn(domain, sources, rows)
    assert bundle == learn(domain, dict(reversed(list(sources.items()))), rows)
    if domain == DOMAIN:
        assert bundle["definitions"] == learn(domain, sources, [rows[1], rows[0], *rows[2:]])["definitions"]
    assert bundle["schema"] == "domain-outputs/v1" and bundle["domain"] == domain
    assert bundle["files"] == sources and bundle["digest"] == digest(bundle)
    expected = indexed(rows)
    seen = set()
    for row in bundle["definitions"]:
        original = expected.pop(row["id"])
        assert set(original["depends"]) <= seen
        seen.add(row["id"])
        ref, = original["evidence"]
        enriched = dict(ref, lines=[2, 2] if domain == OTHER else [3, 4],
                        sha256=sha256(sources[ref["source"]].encode()).hexdigest())
        assert row == dict(original, evidence=[enriched])
    assert not expected


@pytest.mark.parametrize("changes", [
    dict(name=" "), dict(contents=[]), dict(contents=[" "]), dict(extra=True), dict(method=None),
    dict(approval_policy=" "), dict(depends="clay"), dict(extensions=[]),
    dict(id="bad/id"), dict(id="clay"), dict(depends=["missing"]), dict(depends=["join"]),
    dict(evidence=[]), dict(evidence=[dict(source=SOURCE, quote="Batch")]),
    dict(evidence=[dict(source=SOURCE, quote="invented")]),
    dict(evidence=[dict(source=SOURCE, quote=QUOTE, lines=[1, 2])]),
    dict(approval="approved"), dict(extensions={"approval_policy": "automatic"}),
    dict(extensions={"hold_refs": []}), dict(extensions={"capability": "override"}),
])
def test_invalid_definition(changes):
    rows = definitions()
    rows[0].update(changes)
    with pytest.raises(ValueError):
        adapter.learn(DOMAIN, FILES.copy(), lambda _: {"definitions": rows})


def test_invalid_learning_inputs():
    response = {"definitions": definitions()}
    for domain, files, reply in [
        (" ", FILES, response), (DOMAIN, FILES | {"../outside.md": "# Outside"}, response),
        (DOMAIN, FILES, response | {"approval": True}), (DOMAIN, FILES, {"definitions": []}),
    ]:
        with pytest.raises(ValueError):
            adapter.learn(domain, files.copy(), lambda _: reply)


@pytest.fixture
def publication(case):
    root, _, binding = case
    _repo(root)
    catalog = XRefCatalog.build(root)

    def activate(row):
        xid = row["xid"]
        packet = catalog.prepare_update_gate(
            "knowledge", xid, log="work/run.md", binding_request=binding,
            specialist_evidence=["work/specialist.md"])["packet"]
        catalog.activate_local_knowledge(xid, packet=packet, **_overlay_credentials(root, xid, packet))

    return root, activate


def publish(publication, previous=None):
    root, activate = publication
    bundle = learn(files=FILES | {"空.md": "# 新版\n"} if previous else FILES)
    row = adapter.stage(root, bundle, bundle["digest"], previous)
    activate(row)
    return row


def test_publication(publication):
    root, activate = publication
    bundle = learn()
    with pytest.raises(ValueError):
        adapter.stage(root, bundle, "0" * 64)
    forged = deepcopy(bundle)
    forged["definitions"][0]["evidence"][0]["lines"] = [1, 2]
    forged["digest"] = digest(forged)
    with pytest.raises(ValueError):
        adapter.stage(root, forged, forged["digest"])
    first = adapter.stage(root, bundle, bundle["digest"])
    rev = first["revision"]
    with pytest.raises(ValueError):
        adapter.load(root, DOMAIN, rev)
    activate(first)
    assert adapter.load(root, DOMAIN, rev) == bundle
    with pytest.raises(ValueError):
        adapter.load(root, OTHER, rev)
    revised = learn(files=FILES | {"空.md": "# 新版\n"})
    with pytest.raises(ValueError):
        adapter.stage(root, revised, revised["digest"], "stale")
    second = adapter.stage(root, revised, revised["digest"], rev)
    assert second["xid"] == first["xid"] and second["revision"] != rev
    assert adapter.load(root, DOMAIN, rev) == bundle
    activate(second)
    with pytest.raises(ValueError):
        adapter.load(root, DOMAIN, rev)
    assert adapter.load(root, DOMAIN, second["revision"]) == revised
    path = root / second["path"]
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(ValueError):
        adapter.load(root, DOMAIN, second["revision"])


@pytest.fixture
def active(publication):
    row = publish(publication)
    return publication[0], row["revision"], row["xid"]


def receipts(rev):
    return [dict(id=k, project="studio", domain=DOMAIN, version="v3", revision=rev,
                 approval=f"decisions/{k}", evidence=f"checks/{k}") for k in GRAPH]


def test_target_and_dependencies(active):
    root, rev, _ = active
    learned = indexed(adapter.load(root, DOMAIN, rev)["definitions"])
    for text, target in (("join", "join"), ("Please deliver the Batch summary today", "join"),
                         ("release", "release"), ("Please send the Dispatch certificate", "release")):
        req = dict(REQUEST, text=text)
        plan = adapter.plan(root, DOMAIN, rev, req, [])
        assert plan["request"] == req and plan["receipts"] == []
        assert plan["domain"] == DOMAIN and plan["revision"] == rev
        assert plan["digest"] == digest(plan) and plan["start"] == ["clay", "kiln"]
        nodes = indexed(plan["outputs"])
        assert nodes.keys() == (GRAPH.keys() if target == "release" else {"kiln", "clay", "join"})
        for key, node in nodes.items():
            assert node["action"] == "create" and node["reason"]
            assert sorted(node["depends"]) == sorted(GRAPH[key])
            assert node["name"] == NAMES[key]
            definition = node.get("definition", node)
            for field in ("purpose", "contents", "review_ref", "extensions"):
                assert definition[field] == learned[key][field]


def test_transitive_reuse(active):
    root, rev, _ = active
    prior = receipts(rev)[:2]
    first = adapter.plan(root, DOMAIN, rev, REQUEST, prior)
    second = adapter.plan(root, DOMAIN, rev, REQUEST, prior[::-1])
    assert first == second
    assert adapter._proposal(first, DAY) == adapter._proposal(second, DAY)
    for change in (dict(version="v2"), dict(revision="old"), dict(approval=None), dict(evidence=None)):
        prior = receipts(rev)
        indexed(prior)["kiln"].update(change)
        plan = adapter.plan(root, DOMAIN, rev, REQUEST, prior)
        assert indexed(plan["receipts"]) == indexed(prior)
        assert plan["start"] == ["kiln"]
        assert {n["id"]: n["action"] for n in plan["outputs"]} == {
            "kiln": "revise", "clay": "reuse", "join": "revise", "release": "revise"}


def test_invalid_plan_inputs(active):
    root, rev, _ = active
    for change in (dict(text="lost"), dict(text="Material sheet and Batch summary"),
                   dict(text="Please deliver join today"), dict(text="Please send release today"),
                   dict(project=" "), dict(version=""), dict(extra=True)):
        with pytest.raises(ValueError):
            adapter.plan(root, DOMAIN, rev, REQUEST | change, [])
    item = receipts(rev)[0]
    for prior in ([item, item], [{"id": "kiln"}], [dict(item, extra=True)],
                  [dict(item, domain=OTHER)], [dict(item, project="foreign")],
                  [dict(item, id="unknown")], [dict(item, approval=True)]):
        with pytest.raises(ValueError):
            adapter.plan(root, DOMAIN, rev, REQUEST, prior)


def assert_no_pm(root):
    assert not (root / "process-history.json").exists()
    assert not (root / "gantt-history.json").exists()


def test_import_checks_before_writing(publication, active, metadata):
    root, rev, _ = active
    reused = adapter.plan(root, DOMAIN, rev, REQUEST, receipts(rev))
    assert reused["start"] == [] and all(n["action"] == "reuse" for n in reused["outputs"])
    assert adapter.import_plan(root, reused, reused["digest"], metadata) is None
    assert_no_pm(root)
    plan = adapter.plan(root, DOMAIN, rev, REQUEST, [])
    forged = deepcopy(plan)
    indexed(forged["outputs"])["join"]["action"] = "reuse"
    forged["digest"] = digest(forged)
    for candidate, pin in ((plan, "0" * 64), (forged, forged["digest"])):
        with pytest.raises(ValueError):
            adapter.import_plan(root, candidate, pin, metadata)
        assert_no_pm(root)
    publish(publication, rev)
    with pytest.raises(ValueError):
        adapter.import_plan(root, plan, plan["digest"], metadata)
    assert_no_pm(root)


def test_native_proposal_and_human_hold(active, metadata):
    root, rev, xid = active
    plan = adapter.plan(root, DOMAIN, rev, REQUEST, [])
    result = adapter.import_plan(root, plan, plan["digest"], metadata)
    event, = process._events(root)
    assert event["operation"] == "propose" and result["current"] is None
    master = event["value"]
    assert result["plan_hash"] == process._hash(process._bytes(master))
    assert plan["digest"] in json.dumps(master)
    detail, = master["detail_plans"]
    saved = process._read(root / detail["source"])
    assert saved["record"]["approval"] == metadata["approval"]
    assert detail["plan_hash"] == process._hash(process._bytes(saved["plan"]))
    scheduled = indexed(saved["plan"]["tasks"])
    tasks = indexed([t for group in master["work_groups"] for t in group["tasks"]])
    assert tasks.keys() == scheduled.keys() == GRAPH.keys()
    for key, deps in GRAPH.items():
        task, slot = tasks[key], scheduled[key]
        assert task["capability"] == f"inspect_{key}"
        assert key in json.dumps(task["outputs"]).lower()
        assert all(dep in json.dumps(task["inputs"]) for dep in deps)
        assert {edge["task"] for edge in slot["depends_on"]} == set(deps)
        assert f"{key} checked" in task["completion"]
        assert slot["evidence_refs"] and task["verification"]
        refs = slot["evidence_refs"]
        for ref in (SOURCES[key], xid, rev, f"reviews/{key}"):
            assert any(ref in entry for entry in refs), (key, ref, refs)
        for other in GRAPH.keys() - {key}:
            assert not any(SOURCES[other] in entry or f"reviews/{other}" in entry for entry in refs)
    assert scheduled["kiln"]["hold_refs"] and not scheduled["clay"]["hold_refs"]
    calls = []

    def runner(job):
        calls.append(job["task"])
        return dict(dispatch_id=job["dispatch_id"], status="done",
                    evidence_refs=[f"checks/{job['task']}"], finished_on=DAY)

    with pytest.raises(schedule.ScheduleError, match="no approved"):
        process.advance(root, DAY, runner)
    assert not calls
    process.record(root, "approve", dict(
        plan_hash=result["plan_hash"], previous=None, reason="reviewed",
        decisions=[dict(id="owner", record_ref="decisions/process")]))
    process.advance(root, DAY, runner)
    process.advance(root, DAY, runner)
    assert calls == ["clay"]
