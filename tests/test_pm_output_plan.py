"""Offline adapter contracts. Decision references are coordinator fixture inputs."""

import json
from hashlib import sha256

import pytest
from xrefkit_skills_brownfield.understanding import analyze_understanding
from xrefkit_skills_project_management import process, schedule

from tools.pm_output_plan import build_plan, from_understanding, import_plan, ready


DAY = "2026-12-03"
XID = "ABCDEF123456"
REQUEST = dict(project="migration", text="Preserve images", ref=XID,
               goal="verification", version="baseline-7")
DAG = {
    "current": [], "design": ["current"], "fixtures": ["design"],
    "test_design": ["design"], "tests": ["fixtures", "test_design"],
    "implementation": ["tests"], "verification": ["implementation"],
}
BRANCHES = ["fixtures", "test_design"]


@pytest.fixture
def metadata():
    return dict(created_at=f"{DAY}T10:00:00+09:00", reason="initial", judgment="reviewed",
                requirement_xids=[], evidence_refs=[], decision_refs=[],
                approval=dict(status="approved", actor="owner", record_ref="decisions/detail"))


def doc(key, **changes):
    return dict(id=key, version=REQUEST["version"], source=f"{key}.md", heading=key,
                markdown=f"## {key}\nRecorded practice", depends=[],
                approval="decisions/baseline") | changes


def indexed(rows):
    result = {row["id"]: row for row in rows}
    assert len(result) == len(rows)
    return result


def digest(plan):
    payload = {k: v for k, v in plan.items() if k != "digest"}
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return sha256(raw.encode()).hexdigest()


def test_required_graph_and_goal():
    plan = build_plan(REQUEST, [])
    assert plan["start"] == ["current"]
    outputs = indexed(plan["outputs"])
    assert {k: sorted(v["depends"]) for k, v in outputs.items()} == DAG
    for row in outputs.values():
        assert row["action"] == "create" and row["evidence"] is None
        for field in ("reason", "theme", "skill", "completion", "verification"):
            assert row[field]
    short = build_plan(dict(REQUEST, goal="design"), [])
    assert indexed(short["outputs"]).keys() == {"current", "design"}
    extra = build_plan(dict(REQUEST, goal="fixtures"), [doc("fixtures", depends=["test_design"])])
    rows = indexed(extra["outputs"])
    assert rows.keys() == {"current", "design", "fixtures", "test_design"}
    assert sorted(rows["fixtures"]["depends"]) == ["design", "test_design"]


def test_section_evidence_and_canonical_order():
    sections = ["## Inventory\n画像", "## Proposal\nResize\nKeep originals"]
    body = "# Migration\n" + "\n".join(sections)

    def documents(text, deps):
        return [doc("current", source="notes.md", heading="Inventory", markdown=text),
                doc("design", source="notes.md", heading="Proposal", markdown=text),
                doc("tests", depends=deps)]

    plan = build_plan(REQUEST, documents(body, BRANCHES.copy()))
    assert plan == build_plan(REQUEST, documents(body, BRANCHES[::-1])[::-1])
    assert plan["request"] == REQUEST and plan["digest"] == digest(plan)
    assert indexed(plan["documents"]) == indexed(documents(body, BRANCHES))
    edited = build_plan(REQUEST, documents(body.replace("Resize", "Crop"), BRANCHES.copy()))
    for key, section, lines in zip(("current", "design"), sections, ([2, 3], [4, 6])):
        evidence = indexed(plan["outputs"])[key]["evidence"]
        assert evidence["source"] == "notes.md"
        assert evidence["heading"] == section.splitlines()[0][3:]
        assert evidence["lines"] == lines
        assert evidence["sha256"] == sha256(section.encode()).hexdigest()
        other = indexed(edited["outputs"])[key]["evidence"]
        assert (other["sha256"] == evidence["sha256"]) == (key == "current")


@pytest.mark.parametrize("request_field", [*REQUEST])
@pytest.mark.parametrize("bad", [None, 1, "  "])
def test_required_request_fields(request_field, bad):
    data = REQUEST.copy()
    if bad is None:
        del data[request_field]
    else:
        data[request_field] = bad
    with pytest.raises(ValueError):
        build_plan(data, [])


@pytest.mark.parametrize("changes,docs", [
    ({"extra": True}, []), ({"goal": "unknown"}, []), ({}, {}), ({}, ["design"]),
    ({}, [{k: v for k, v in doc("design").items() if k != "approval"}]),
    ({}, [doc("design", extra=True)]), ({}, [doc("design", source=" ")]),
    ({}, [doc("design", version=7)]), ({}, [doc("design", approval=True)]),
    ({}, [doc("design", approval=" ")]), ({}, [doc("design", depends="current")]),
    ({}, [doc("design"), doc("design")]), ({}, [doc("unknown")]),
    ({}, [doc("design", depends=["unknown"])]), ({}, [doc("design", depends=["tests"])]),
    ({}, [doc("design", markdown="### design\ntext")]),
    ({}, [doc("design", markdown="## design\na\n## design\nb")]),
    ({}, [doc("design", markdown="## design\n  \n## next\ntext")]),
])
def test_invalid_inputs(changes, docs):
    with pytest.raises(ValueError):
        build_plan(REQUEST | changes, docs)


def test_all_reused(tmp_path, metadata):
    plan = build_plan(REQUEST, [doc(k) for k in DAG])
    assert plan["start"] == []
    assert all(row["action"] == "reuse" for row in plan["outputs"])
    assert import_plan(tmp_path, plan, plan["digest"], metadata) is None
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("change", [{"version": "old"}, {"approval": None}])
def test_invalidation(change):
    plan = build_plan(REQUEST, [doc(k, **change) if k == "design" else doc(k) for k in DAG])
    assert plan["start"] == ["design"]
    assert {r["id"]: r["action"] for r in plan["outputs"]} == {
        k: "reuse" if k == "current" else "revise" for k in DAG}


def test_ready_join():
    plan = build_plan(REQUEST, [doc(k) for k in DAG if k not in BRANCHES])
    assert plan["start"] == ready(plan, []) == BRANCHES
    assert ready(plan, iter(["fixtures"])) == ["test_design"]
    assert ready(plan, iter(["test_design"])) == ["fixtures"]
    assert ready(plan, iter(BRANCHES)) == ["tests"]
    for invalid in (["unknown"], ["fixtures", "tests"], ["tests", "implementation"]):
        with pytest.raises(ValueError):
            ready(plan, iter(invalid))


@pytest.mark.parametrize("fault", ["pin", "forged", "approval", "actor", "record_ref", "status"])
def test_import_rejects_before_writing(tmp_path, metadata, fault):
    plan = build_plan(REQUEST, [])
    if fault == "forged":
        indexed(plan["outputs"])["current"]["action"] = "reuse"
        plan["digest"] = digest(plan)
    elif fault == "approval":
        del metadata["approval"]
    elif fault == "status":
        metadata["approval"]["status"] = "pending"
    elif fault != "pin":
        del metadata["approval"][fault]
    pin = "0" * 64 if fault == "pin" else plan["digest"]
    with pytest.raises((ValueError, schedule.ScheduleError)):
        import_plan(tmp_path, plan, pin, metadata)
    assert not list(tmp_path.iterdir())


def test_observed_dependency_in_ready_and_import(tmp_path, metadata):
    plan = build_plan(REQUEST, [doc("current"), doc("design"),
                                doc("fixtures", depends=["test_design"], approval=None)])
    assert plan["start"] == ready(plan, []) == ["test_design"]
    assert ready(plan, iter(["test_design"])) == ["fixtures"]
    with pytest.raises(ValueError):
        ready(plan, iter(["fixtures"]))

    import_plan(tmp_path, plan, plan["digest"], metadata)
    event, = process._events(tmp_path)
    master = event["value"]
    detail, = master["detail_plans"]
    saved = process._read(tmp_path / detail["source"])
    fixtures = indexed(saved["plan"]["tasks"])["fixtures"]
    assert fixtures["depends_on"] == [dict(task="test_design", type="FS", lag=0)]
    order = [step["task"] for step in master["execution_order"]]
    assert order.index("test_design") < order.index("fixtures")


def propose(root, metadata, project="migration", **design):
    plan = build_plan(dict(REQUEST, project=project), [doc("current"), doc("design", **design)])
    result = import_plan(root, plan, plan["digest"], metadata)
    assert result["current"] is None
    event, = process._events(root)
    assert event["operation"] == "propose"
    master = event["value"]
    assert plan["digest"] in json.dumps(master)
    return plan["digest"], result["plan_hash"], master


def test_native_proposal(tmp_path, metadata):
    original = propose(tmp_path / "base", metadata)
    for other in (propose(tmp_path / "project", metadata, project="archive"),
                  propose(tmp_path / "evidence", metadata, markdown="## design\nChanged")):
        assert other[0] != original[0] and other[1] != original[1]
        assert other[2]["execution_order"] == original[2]["execution_order"]
    master = original[2]
    assert master["schema_version"] == 1 and master["project"] == REQUEST["project"]
    milestone, = master["milestones"]
    assert milestone["id"] == "acceptance" and milestone["reviewers"] == ["owner"]
    group, = master["work_groups"]
    assert group["from"] is None and group["to"] == "acceptance"
    tasks = indexed(group["tasks"])
    expected = DAG.keys() - {"current", "design"}
    assert tasks.keys() == expected
    for key in BRANCHES:
        assert any("design" in ref and REQUEST["version"] in ref for ref in tasks[key]["inputs"])
    detail, = master["detail_plans"]
    saved = process._read(tmp_path / "base" / detail["source"])
    assert saved["record"]["approval"] == metadata["approval"]
    schedule_plan = saved["plan"]
    assert schedule_plan["schema_version"] == 1 and schedule_plan["start"] == DAY
    assert schedule_plan["plan_id"] == detail["id"] == "delivery"
    scheduled = indexed(schedule_plan["tasks"])
    assert scheduled.keys() == expected
    order = [step["task"] for step in master["execution_order"]]
    assert sorted(order) == sorted(expected)
    assert all(step["detail_plan"] == "delivery" for step in master["execution_order"])
    for key, task in scheduled.items():
        deps = sorted(expected.intersection(DAG[key]))
        assert sorted(task["depends_on"], key=lambda edge: edge["task"]) == [
            dict(task=dep, type="FS", lag=0) for dep in deps]
        assert all(order.index(dep) < order.index(key) for dep in deps)


@pytest.mark.parametrize("mismatch", [False, True])
def test_external_decisions_and_dispatch(tmp_path, metadata, mismatch):
    _, pin, master = propose(tmp_path, metadata)
    order = [step["task"] for step in master["execution_order"]]
    calls = []

    def runner(job):
        calls.append(job["task"])
        return dict(dispatch_id="wrong" if mismatch else job["dispatch_id"], status="done",
                    evidence_refs=[f"checks/{job['task']}"], finished_on=DAY)

    with pytest.raises(schedule.ScheduleError, match="no approved"):
        process.advance(tmp_path, DAY, runner)
    assert not calls
    process.record(tmp_path, "approve", dict(
        plan_hash=pin, previous=None, reason="reviewed",
        decisions=[dict(id="owner", record_ref="decisions/process")]))
    result = process.advance(tmp_path, DAY, runner)
    process.advance(tmp_path, DAY, runner)
    if mismatch:
        assert result["stop"] == "reconciliation_required"
        assert not result["results"] and calls == order[:1]
        return
    assert calls == order and len(result["results"]) == len(order)
    assert process.status(tmp_path, DAY)["pending_confirmations"] == ["acceptance"]
    process.record(tmp_path, "review", dict(
        plan_hash=pin, milestone="acceptance", actor="owner", result="approved", date=DAY,
        record_ref="decisions/acceptance", findings=[],
        artifacts=[dict(id=k, version_ref=f"{k}/1", verification_ref=f"checks/{k}")
                   for k in master["milestones"][0]["artifacts"]]))
    assert process.current(tmp_path)["confirmed"] == ["acceptance"]


def test_understanding_snapshot():
    source = "observations.md"
    body = "## fixtures\nDepends: test_design\n画像"
    row = dict(owner="owner", reason="inventory", requirement_xids=[XID],
               evidence_refs=["brief/1"], decision_refs=[], approval_refs=["decisions/baseline"],
               artifact_refs=["fixtures"], affected_task_ids=[])
    snapshot = dict(
        schema="brownfield.understanding/v1", project_id="migration", revision=1,
        recorded_at=f"{DAY}T10:00:00+09:00", reason="inventory", evidence_refs=["brief/1"],
        decision_refs=[], approval_refs=[], confirmations=[], knowledge_requirements=[],
        requirements=[dict(row, id="req", text=REQUEST["text"], status="confirmed",
                           approval_refs=["decisions/requirement"])],
        approach=[dict(row, id="method", text="Use samples", status="approved")],
        artifacts=[dict(id="fixtures", ref=source, revision="sha256:" + sha256(body.encode()).hexdigest(),
                        requirement_xids=[XID], evidence_refs=["scan/1"])])
    assert analyze_understanding(snapshot)["traceability"]

    def convert(text):
        return from_understanding(snapshot, XID, "fixtures", REQUEST["version"], {source: text})

    plan = convert(body)
    ref = plan["request"]["ref"]
    assert XID in ref
    assert plan == build_plan(dict(REQUEST, goal="fixtures", ref=ref), [
        doc("fixtures", source=source, markdown=body, depends=["test_design"])])
    with pytest.raises(ValueError):
        convert(body + " drift")
    for status in ("open", "conflict"):
        snapshot["confirmations"] = [
            dict(row, id="scope", text="Which images?", status=status, approval_refs=[])]
        with pytest.raises(ValueError):
            convert(body)
    snapshot["confirmations"] = []
    method = snapshot["approach"][0]
    snapshot["approach"] = [dict(method, status="proposed", approval_refs=[])]
    assert indexed(convert(body)["documents"])["fixtures"]["approval"] is None
    snapshot["approach"] = [dict(method, status="hold", approval_refs=[])]
    with pytest.raises(ValueError):
        convert(body)
    snapshot["approach"] = [method]
    snapshot["requirements"][0].update(status="candidate", approval_refs=[])
    with pytest.raises(ValueError):
        convert(body)
