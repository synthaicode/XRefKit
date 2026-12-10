"""Plan-owned acceptance across process, schedule, Issue and Human View."""
from copy import deepcopy
from dataclasses import asdict, replace
from hashlib import sha256

import json

import pytest

from xrefkit.evaluation_criteria import derive
from xrefkit.evaluation_lifecycle import EvaluationHistory

from xrefkit_skills_project_management import process, process_blocks, schedule
from xrefkit_skills_project_management.issue_projection import (
    IssueSnapshot, PMState, ProjectState, ProjectionError, Readback, RecordPointer,
)
from xrefkit_skills_project_management.issue_work_record import (
    IssueWorkRecord, prepare_current_create, read_work_record, resolve_work_handoff,
)
from xrefkit_skills_project_management.plan_criteria import CriterionRef, resolve_approved

from .test_process import approve, block_plan, plan_fixture


def criterion(key="G1", statement="Only authorized rows are visible."):
    return {"criterion_id": key, "statement": statement, "requirement_id": "r1",
            "target": "export", "reason": "Confidentiality", "authority": "owner",
            "verification": "Compare authorized records.", "required_stages": ["design", "implementation"],
            "required_targets": [{"stage": "design", "target_id": "spec"}, {"stage": "implementation", "target_id": "code"}]}


def record_evaluation(root, target, record, stage, plan_ref, revision, *, status="PASS", criterion_id="G1"):
    h = EvaluationHistory(root, target)
    ids = [criterion_id] if isinstance(criterion_id, str) else criterion_id
    request = {"work_item": "WI", "stage": stage, "artifact_type": stage, "plan": plan_ref,
               "existing_system": {"findings": []}, "approved_criteria": [{
                   "id": key, "statement": "Trace the scoped condition.",
                   "source": {"id": "requirement", "revision": "1", "sha256": "a" * 64}} for key in ids]}
    checks = [{"id": f"C{i}", "evaluator": "reviewer", "method": "Review the required trace.",
               "condition": "all cases", "evidence_required": "cited review", "viewpoint_ids": [view["id"]]}
              for i, view in enumerate(derive(request)["viewpoints"])]
    spec = {"id": "CL", "target_id": target, "revision": "1", "author": "author", "methods": checks}
    def event(action, **payload):
        return h.record(action, {"operation_id": action, "expected_sequence": len(h.events()), **payload})["artifact"]
    cl = event("checklist", input=request, specification=spec)
    event("start", owner="author")
    filename = f"{target}.json"
    (root / filename).write_text(json.dumps(record), encoding="utf-8")
    frozen = event("freeze", path=filename, revision=revision, author="author")
    evidence = root / f"{target}.proof"
    evidence.write_bytes(b"independent inspection")
    observation = { "status": status, "reason": "Observed result",
                   "evidence": [{"path": evidence.name, "sha256": sha256(evidence.read_bytes()).hexdigest()}]}
    event("evaluate", submission={"checklist_sha256": cl["content_sha256"], "target": frozen["target"],
                                "evaluator": "reviewer", "target_author": "author", "results": [{**observation, "check_id": c["id"]} for c in checks]})


def evaluate_plan(root, plan, revision, *, status="PASS"):
    plan_id = plan["project"] if "project" in plan else f"{plan['kind']}/{plan['plan_id']}"
    ref = {"plan_id": plan_id, "revision": revision}
    stage = "overall_plan" if "project" in plan else "individual_plan"
    record_evaluation(root, plan["evaluation_target"], plan, stage, ref, revision, status=status,
                      criterion_id=[row["criterion_id"] for row in plan["evaluation_criteria"]])


def test_history_and_inherited_criteria(tmp_path):
    plan = plan_fixture(tmp_path)
    plan["evaluation_criteria"] = [criterion()]
    plan["evaluation_target"] = "master1"
    digest = process._hash(process._bytes(plan))
    evaluate_plan(tmp_path, plan, digest)
    assert process.record(tmp_path, "propose", plan)["plan_hash"] == digest
    parent = CriterionRef(plan["project"], digest, "G1")
    with pytest.raises(schedule.ScheduleError, match="missing approved|requires an approved"):
        resolve_approved(tmp_path, [parent])
    approve(tmp_path, digest)
    detail = process._read(tmp_path / plan["detail_plans"][0]["source"])
    local = criterion("L1", "Export filters can only narrow results.")
    local["parent"] = asdict(parent)
    detail["plan"]["evaluation_criteria"] = [local]
    detail["plan"]["evaluation_target"] = "detail2"
    evaluate_plan(tmp_path, detail["plan"], "2")
    meta = {key: detail["record"][key] for key in
            ("created_at", "reason", "requirement_xids", "evidence_refs", "decision_refs", "judgment", "approval")}
    revision = schedule.save(tmp_path, detail["plan"], meta)
    ref = CriterionRef(revision["plan"], str(revision["revision"]), "L1")
    acceptance, = resolve_approved(tmp_path, [ref])
    assert acceptance.statement == criterion()["statement"] + "\n" + local["statement"]
    changed = deepcopy(plan)
    changed["evaluation_criteria"][0]["statement"] = "No export permitted."
    changed["evaluation_target"] = "master2"
    proposal = process._hash(process._bytes(changed))
    evaluate_plan(tmp_path, changed, proposal)
    process.record(tmp_path, "propose", changed)
    assert resolve_approved(tmp_path, [ref]) == (acceptance,)
    approve(tmp_path, proposal, digest)
    with pytest.raises(schedule.ScheduleError, match="parent criterion changed"):
        resolve_approved(tmp_path, [ref])
    assert resolve_approved(tmp_path, [ref], historical=True) == (acceptance,)
    with pytest.raises(schedule.ScheduleError):
        schedule.save(tmp_path, detail["plan"], meta)


def test_requirement_context_projects_the_plan_statement(tmp_path):
    plan = block_plan(tmp_path)
    del plan["requirements"][0]["acceptance"]
    plan["evaluation_criteria"] = [criterion()]
    plan["evaluation_target"] = "master1"
    process.validate(plan)
    task = plan["work_groups"][0]["tasks"][0]
    context = process_blocks._requirement_context(plan, task)
    assert context["requirements"][0]["acceptance"] == criterion()["statement"]
    assert context["evaluation_criteria"] == [criterion()]
    plan["requirements"][0]["acceptance"] = "Independent second text"
    with pytest.raises(schedule.ScheduleError, match="derives from plan"):
        process.validate(plan)


def test_issue_uses_approved_readback(tmp_path):
    plan = plan_fixture(tmp_path)
    plan["evaluation_criteria"] = [criterion()]
    plan["evaluation_target"] = "master1"
    digest = process._hash(process._bytes(plan))
    evaluate_plan(tmp_path, plan, digest)
    assert process.record(tmp_path, "propose", plan)["plan_hash"] == digest
    approve(tmp_path, digest)
    ref = CriterionRef(plan["project"], digest, "G1")
    body = b"test trusted source"
    project, pm = [RecordPointer(key, key, "v1", sha256(body).hexdigest()) for key in ("project", "pm")]
    values = {project: ProjectState("issue", "item", "Todo"),
              pm: PMState("issue", "item", "v1", "Todo", "progress", "Review", "Goal", (), "Owner",
                          "Collect evidence", criterion_refs=(ref,))}

    def resolve(pointer):
        return Readback(pointer.locator, pointer.revision, body, "https://example.test/" + pointer.locator,
                        values[pointer])

    work = IssueWorkRecord("issue", "Goal", ("r1",), (), (), "project", "pm", (), criterion_refs=(ref,))
    proposal = prepare_current_create(work, project, pm, resolve_current=resolve, resolve_history=resolve, criteria_root=tmp_path)
    issue = IssueSnapshot("issue", "v1", proposal.replacement)
    assert read_work_record(issue).acceptance == (criterion()["statement"],)
    assert "未確認" in issue.body.decode()
    handoff = resolve_work_handoff(issue, resolve_management=lambda role, _: {"project": project, "pm": pm}[role],
                                   resolve_current=resolve, criteria_root=tmp_path)
    assert handoff.execution.acceptance == (criterion()["statement"],)
    for changed in (replace(work, acceptance=("Relaxed condition",)), replace(work, criterion_refs=(), acceptance=("x",)),
                    replace(work, criterion_refs=(replace(ref, revision="older"),))):
        with pytest.raises(ProjectionError):
            prepare_current_create(changed, project, pm, resolve_current=resolve, resolve_history=resolve, criteria_root=tmp_path)


@pytest.mark.parametrize("failure", ["missing_target", "no_start", "failed", "wrong_stage", "wrong_criterion"])
def test_plan_approval_requires_matching_independent_evaluation(tmp_path, failure):
    plan = plan_fixture(tmp_path)
    plan["evaluation_criteria"] = [criterion()]
    if failure != "missing_target":
        plan["evaluation_target"] = "master"
    revision = process._hash(process._bytes(plan))
    if failure not in ("no_start", "missing_target"):
        record_evaluation(tmp_path, "master", plan, "design" if failure == "wrong_stage" else "overall_plan",
                          {"plan_id": "example", "revision": "before-draft"}, revision,
                          status="FAIL" if failure == "failed" else "PASS",
                          criterion_id="unrelated" if failure == "wrong_criterion" else "G1")
    with pytest.raises(ValueError):
        process.record(tmp_path, "propose", plan)
        approve(tmp_path, revision)


def test_roll_up_every_parent_and_sibling_obligation(tmp_path, capsys):
    from xrefkit_skills_project_management.plan_criteria import criteria_report

    master = plan_fixture(tmp_path)
    global_row = {**criterion(), "required_stages": ["design"],
                  "required_targets": [{"stage": "design", "target_id": "D1"}]}
    master.update(evaluation_criteria=[global_row], evaluation_target="master")
    first = process._hash(process._bytes(master))
    evaluate_plan(tmp_path, master, first)
    process.record(tmp_path, "propose", master)
    approve(tmp_path, first)
    parent = CriterionRef("example", first, "G1")

    detail = process._read(tmp_path / master["detail_plans"][0]["source"])
    local = {**criterion("L1"), "required_stages": ["testing"], "parent": asdict(parent),
             "required_targets": [{"stage": "testing", "target_id": "T1"}]}
    detail["plan"].update(evaluation_criteria=[local, {**local, "criterion_id": "L2"}], evaluation_target="detail")
    meta = {key: detail["record"][key] for key in
            ("created_at", "reason", "requirement_xids", "evidence_refs", "decision_refs", "judgment", "approval")}
    evaluate_plan(tmp_path, detail["plan"], "2")
    saved = schedule.save(tmp_path, detail["plan"], meta)
    assert "delivery" in process.current(tmp_path)["criteria_holds"]
    assert any("differs from master" in text for text in criteria_report(tmp_path, [parent])["rows"][0]["unresolved"])
    master["detail_plans"][0].update(source=saved["source"], plan_hash=saved["plan_hash"])
    master["evaluation_target"] = "master-updated"
    second = process._hash(process._bytes(master))
    evaluate_plan(tmp_path, master, second)
    process.record(tmp_path, "propose", master)
    approve(tmp_path, second, first)
    parent = replace(parent, revision=second)
    record_evaluation(tmp_path, "D1", {}, "design", {"plan_id": "example", "revision": second}, "d1")
    record_evaluation(tmp_path, "T1", {}, "testing", {"plan_id": saved["plan"], "revision": "2"}, "t1", criterion_id="L1")
    view = criteria_report(tmp_path, [parent])["rows"][0]
    assert view["status"] == "UNKNOWN" and any("L2:" in item for item in view["unresolved"])
    child = CriterionRef(saved["plan"], "2", "L1")
    assert criteria_report(tmp_path, [child])["rows"][0]["status"] == "PASS"
    process.main(["criteria", str(tmp_path), child.plan_id, child.revision, child.criterion_id])
    result = json.loads(capsys.readouterr().out)
    assert result["approved_criteria"][0]["source"]["sha256"] == saved["plan_hash"]
    assert {c["basis"]["criterion_id"] for c in result["rows"][0]["checks"]} == {"L1", "G1"}


def test_successor_target_retains_predecessor_and_resolves_both_approved_revisions(tmp_path):
    plan = plan_fixture(tmp_path)
    plan.update(evaluation_criteria=[criterion()], evaluation_target="master-old")
    old_digest = process._hash(process._bytes(plan))
    evaluate_plan(tmp_path, plan, old_digest)
    process.record(tmp_path, "propose", plan)
    approve(tmp_path, old_digest)
    old_ref = {"plan_id": plan["project"], "revision": old_digest}
    record_evaluation(tmp_path, "spec", {}, "design", old_ref, "1")
    old_history = EvaluationHistory(tmp_path, "spec").events()
    newplan = deepcopy(plan)
    newplan["evaluation_target"] = "master-new"
    newplan["evaluation_criteria"][0]["required_targets"][0]["target_id"] = "new-spec"
    new_digest = process._hash(process._bytes(newplan))
    evaluate_plan(tmp_path, newplan, new_digest)
    process.record(tmp_path, "propose", newplan)
    approve(tmp_path, new_digest, old_digest)
    prefix = old_history[0]
    payload = {"expected_sequence": 0, "operation_id": "create", "supersedes_target": {
        "target_id": "spec", "checklist_sha256": prefix["artifact"]["content_sha256"], "reason": "new scope",
        "previous_criterion_id": "G1", "current_criterion_id": "G1"},
        "input": {"plan": {**old_ref, "revision": new_digest}, "stage": "design", "artifact_type": "design",
                  "work_item": "WI", "requirements": [{"id": "R", "statement": "Revised scope", "criterion_ids": ["G1"],
                  "source": {"id": "R", "revision": "2", "sha256": "d" * 64}}]},
        "specification": {"id": "new-list", "revision": "1", "target_id": "new-spec", "author": "owner",
                          "methods": []}}
    next_history = EvaluationHistory(tmp_path, "new-spec")
    bad = deepcopy(payload)
    bad["supersedes_target"]["previous_criterion_id"] = "missing"
    with pytest.raises(schedule.ScheduleError):
        next_history.record("checklist", bad)
    event = next_history.record("checklist", payload)
    assert event["basis"]["supersedes_target"]["previous_event_sha256"] == prefix["event_sha256"]
    assert event["artifact"]["unresolved"] and EvaluationHistory(tmp_path, "spec").events() == old_history
