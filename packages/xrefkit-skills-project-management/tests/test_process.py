from copy import deepcopy
import hashlib
import json
import os
import subprocess
import sys
from importlib.metadata import version
from threading import Barrier

import pytest
from packaging.version import Version

from xrefkit_skills_project_management import process, schedule
from xrefkit_skills_project_management.project_overview import render as render_overview


def test_project_overview_spans_baseline_current_and_unapproved(tmp_path):
    plan = plan_fixture(tmp_path)
    first = process.record(tmp_path, "propose", plan)["plan_hash"]
    assert "承認済み計画はありません" in render_overview(tmp_path, "2026-12-03")
    approve(tmp_path, first)
    changed = deepcopy(plan)
    changed["milestones"][1]["planned_date"] = "2026-12-18"
    second = process.record(tmp_path, "propose", changed)["plan_hash"]
    assert "未承認の候補 1 件" in render_overview(tmp_path, "2026-12-03")
    approve(tmp_path, second, first)
    review(tmp_path, second, "design")
    report = render_overview(tmp_path, "2026-12-03")
    assert "2 件のうち 1 件が成立" in report
    assert "design → acceptance" in report
    assert "未設定 → 2026-12-18" in report


def confirmation(digest, source="decision/design"):
    return {"trigger": "stakeholder_confirmation", "text": "Design confirmed", "source_ref": source,
            "decision": {"operation": "review", "record": {
                "plan_hash": digest, "milestone": "design", "actor": "owner", "result": "approved",
                "date": "2026-12-03", "record_ref": source, "findings": [],
                "artifacts": [{"id": "report", "version_ref": "report/1", "verification_ref": "check/1"}]}}}


def block_plan(root):
    plan = plan_fixture(root, chain=True, independent=True)
    prior = plan["detail_plans"][0]
    doc = process._read(root / prior["source"])
    detail = doc["plan"]
    detail["tasks"].append({**detail["tasks"][0], "id": "publish"})
    metadata = {key: doc["record"][key] for key in
                ("created_at", "reason", "requirement_xids", "evidence_refs", "decision_refs", "judgment", "approval")}
    rev = schedule.save(root, detail, metadata)
    prior.update(source=rev["source"], plan_hash=rev["plan_hash"])
    tasks = plan["work_groups"][0]["tasks"]
    tasks.append({**tasks[0], "id": "publish"})
    for task in tasks:
        task.update(purpose=task["id"], goal="Produce verified output",
                    inputs=["build", "assemble"] if task["id"] == "publish" else [],
                    outputs=[task["id"]])
    plan["schema_version"] = 2
    plan["quality_model"] = {"source_ref": "project/quality-model-v1",
                             "characteristics": ["functional suitability", "reliability"]}
    plan["analysis_sources"] = [
        {"id": "business", "kind": "domain_knowledge", "domain_origin": "knowledge",
         "source_ref": "business/rules", "finding": "The service accepts approved orders."},
        {"id": "system", "kind": "domain_knowledge", "domain_origin": "existing_system",
         "source_ref": "system/observation", "finding": "The current service stores pending orders."},
        {"id": "operations", "kind": "domain_knowledge", "domain_origin": "system_operations",
         "source_ref": "operations/run-log", "finding": "Operators replay pending orders after recovery."},
        {"id": "owner", "kind": "interview", "source_ref": "interviews/owner",
         "finding": "Previously accepted orders must remain available."},
    ]
    plan["requirements"][0].update(basis=["business", "system"], characteristics=["functional suitability"],
                                   acceptance="Previously accepted orders can be retrieved.")
    plan["requirements"][1].update(basis=["operations", "owner"], characteristics=["reliability"],
                                   acceptance="Pending orders survive a service restart.")
    for task in tasks:
        task["requirement_ids"] = ["r1", "r2"]
    plan["execution_order"] = [[{"detail_plan": "delivery", "task": key} for key in stage]
                               for stage in (("assemble", "build"), ("publish",))]
    return plan


def test_quality_decomposition_traces_to_domain_origins(tmp_path):
    plan = block_plan(tmp_path)
    process.validate(plan)
    invalid = deepcopy(plan)
    del invalid["analysis_sources"][1]["domain_origin"]
    with pytest.raises(schedule.ScheduleError, match="domain knowledge origin"):
        process.validate(invalid)
    invalid = deepcopy(plan)
    invalid["requirements"][1]["basis"] = ["unknown-operating-rule"]
    with pytest.raises(schedule.ScheduleError, match="unknown references"):
        process.validate(invalid)
    invalid = deepcopy(plan)
    invalid["requirements"][1]["characteristics"] = ["absent from project model"]
    with pytest.raises(schedule.ScheduleError, match="unknown references"):
        process.validate(invalid)


@pytest.mark.parametrize("assessment", [None, "valid", "missing_revision"])
def test_parallel_blocks_handoff_verified_products(tmp_path, assessment):
    plan = block_plan(tmp_path)
    plan["work_groups"][0]["tasks"][0]["requirement_ids"] = ["r1"]
    if assessment:
        tasks = {t["id"]: t for t in plan["work_groups"][0]["tasks"]}
        tasks["build"]["skill"] = "current_artifact_assessment"
        tasks["build"]["requirement_ids"] = ["r1", "r2"]
        tasks["publish"]["skill"] = "stakeholder_agreement_point_design"
    digest = process.record(tmp_path, "propose", plan)["plan_hash"]
    approve(tmp_path, digest)
    review(tmp_path, digest, "design")
    barrier = Barrier(2)
    calls = {}

    def host(request):
        key = request["task"]
        assert request["stage"] == "skill_run"
        context = request["requirement_context"]
        assert [row["id"] for row in context["requirements"]] == request["work"]["requirement_ids"]
        if key == "assemble":
            assert context["requirements"][0]["acceptance"] == plan["requirements"][0]["acceptance"]
            assert {row["id"] for row in context["analysis_sources"]} == {"system", "business"}
            assert not context["policies"]
        decision, = request["confirmation_inputs"]
        assert (decision["milestone"], decision["actor"], decision["result"]) == ("design", "owner", "approved")
        assert decision["artifacts"][0]["version_ref"] == "report/1"
        calls[key] = request["dispatch_id"]
        if key != "publish":
            barrier.wait(timeout=5)
        else:
            assert set(request["inputs"]) == {"build", "assemble"}
            if assessment:
                report = process._read(tmp_path / request["inputs"]["build"]["path"])
                assert report["observations"][0]["revision"] == "v3"
        data = key.encode()
        if assessment and key == "build":
            row = {"artifact_id": "runbook", "status": "inspected", "source_ref": "repo/runbook",
                   "observation": "Names the on-call owner", "location": "section 2", "revision": "v3"}
            if assessment == "missing_revision":
                del row["revision"]
            data = json.dumps({"observations": [row]}).encode()
        (tmp_path / key).write_bytes(data)
        marker = chr(96)
        def field(name, value):
            return f"- {name}: {marker}{value}{marker}"
        sections = ["# Skill Run Log", field("skill_id", request["work"]["skill"]),
                    field("work_item_id", request["dispatch_id"]),
                    field("executor_context", "isolated_subagent_required"),
                    "## Skill Load Gate", "", field("status", "opened_by_xrefkit_skill_run")]
        for section in ("Execution Role", "Check Role", "Quality Gate", "Closure Gate", "Handoff"):
            sections.extend(["", f"## {section}", "", field("status", "done")])
        from xrefkit.skillrun import _render_artifact_line
        sections.extend(["", "## Runtime Artifacts", _render_artifact_line(
            artifact_id=key, kind="output", status="done", role="executor",
            target=key, item_id="work", note="fixture output")])
        log = ("\n".join(sections) + "\n").encode()
        if key == "publish":
            live = tmp_path / request["progress_log"]
            live.parent.mkdir(exist_ok=True, parents=True)
            live.write_bytes(log.replace(b"## Quality Gate\n\n- status: `done`",
                                         b"## Quality Gate\n\n- status: `in_progress`"))
            overview = render_overview(tmp_path, request["as_of"])
            assert "品質レビューは進行中" in overview and "**publish**" in overview
        ref = key + ".md"
        (tmp_path / ref).write_bytes(log)
        return {"dispatch_id": request["dispatch_id"], "status": "done", "finished_on": request["as_of"],
                "evidence_refs": [ref], "skill_run": {"path": ref, "sha256": hashlib.sha256(log).hexdigest()},
                "products": {key: {"path": key, "sha256": hashlib.sha256(data).hexdigest()}}}

    result = process.advance(tmp_path, "2026-12-03", host)
    if assessment == "missing_revision":
        assert result["stop"] == "requirements_analysis"
        assert "publish" not in calls
        assert any("revision" in r.get("reason", "") for r in result["results"])
        return
    assert [row["status"] for row in result["results"]] == ["done"] * 3, result
    assert len(set(calls.values())) == 3


def test_agreement_design_requires_planned_assessment_edge(tmp_path):
    plan = block_plan(tmp_path)
    tasks = {t["id"]: t for t in plan["work_groups"][0]["tasks"]}
    tasks["publish"]["skill"] = "stakeholder_agreement_point_design"
    with pytest.raises(schedule.ScheduleError, match="prior assessment"):
        process.validate(plan)
    tasks["build"]["skill"] = "current_artifact_assessment"
    tasks["build"]["requirement_ids"] = ["r1"]
    with pytest.raises(schedule.ScheduleError, match="covering"):
        process.validate(plan)
    tasks["build"]["requirement_ids"] = ["r1", "r2"]
    process.validate(plan)
    tasks["publish"]["inputs"] = ["assemble"]
    with pytest.raises(schedule.ScheduleError, match="prior assessment"):
        process.validate(plan)
    tasks["publish"]["inputs"] = ["build"]
    plan["execution_order"] = [sum(plan["execution_order"], [])]
    with pytest.raises(schedule.ScheduleError, match="prior stages"):
        process.validate(plan)


def test_missing_output_returns_to_requirements_analysis(tmp_path):
    plan = block_plan(tmp_path)
    digest = process.record(tmp_path, "propose", plan)["plan_hash"]
    approve(tmp_path, digest)
    calls = []

    def analyzer(request):
        calls.append(request["stage"])
        if len(calls) == 2:
            assert any(row["status"] == "blocked" for row in request["current"]["progress"]["tasks"])
            return {"status": "needs_clarification", "questions": ["Which source should be used?"]}
        return {"status": "analyzed", "items": [{"kind": "decision", "subject": "review", "quote": "Design confirmed"}]}

    def host(request):
        assert request["task"] != "publish"
        return {"dispatch_id": request["dispatch_id"], "status": "done", "finished_on": request["as_of"],
                "evidence_refs": ["run/1"], "products": {}}

    outcome = process.intake(tmp_path, confirmation(digest),
                             "2026-12-03", analyzer, host)
    assert calls == ["requirements_analysis"] * 2
    assert outcome["requirements_analysis"]["stop"] == "needs_clarification"


def test_controller_assigns_recovery_tasks_and_waits_for_human(tmp_path):
    plan = block_plan(tmp_path)
    day = "2026-12-03"
    first = process.record(tmp_path, "propose", plan)["plan_hash"]
    approve(tmp_path, first)
    review(tmp_path, first, "design")
    def rejected(request):
        return {"dispatch_id": request["dispatch_id"], "status": "blocked",
                "evidence_refs": ["verification/K2"], "reason": "Expected K3, received K2"}
    assert process.advance(tmp_path, day, rejected)["stop"] == "requirements_analysis"
    revised = deepcopy(plan)
    revised["change_reason"] = "Repeat the test against K3"
    revised["work_groups"][0]["tasks"][0]["verification"] = "Check exactly the approved K3 cases"
    with pytest.raises(schedule.ScheduleError, match="completed analysis"):
        process.record(tmp_path, "propose", revised)
    stages = []
    def ai(request):
        stages.append(request["stage"])
        if request["stage"] == "requirements_analysis":
            return {"status": "analyzed", "findings": "The requirement stays K3; repeat affected verification."}
        assert request["recovery"]["analysis"]["findings"]
        return {"status": "ready", "operation": "propose", "record": revised}
    def unexpected(_):
        pytest.fail("waiting for a human must not execute AI work")
    message = {"source_ref": "owner/feedback", "text": "K3 is correct"}
    candidate = process.intake(tmp_path, message, day, ai, unexpected)
    assert stages == ["requirements_analysis", "replanning"]
    assert process.intake(tmp_path, message, day, unexpected, unexpected)["stop"] == "awaiting_plan_approval"
    assert process.advance(tmp_path, day, unexpected)["stop"] == "awaiting_plan_approval"
    assert process.current(tmp_path)["plan_hash"] == first
    approve(tmp_path, candidate["plan_hash"], first)
    assert process.current(tmp_path)["plan_hash"] == candidate["plan_hash"]


def plan_fixture(root, *, chain=False, independent=False):
    detail = {
        "schema_version": 1, "plan_id": "delivery", "kind": "execution",
        "start": "2026-12-03", "rules_ref": "rules/1",
        "calendar": {"working_weekdays": [0, 1, 2, 3, 4], "holidays": []},
        "tasks": [{"id": "build", "label": "Build", "duration": 2, "depends_on": [],
                   "requirement_xids": [], "evidence_refs": [], "decision_refs": [],
                   "hold_refs": [], "work_ref": "work/build"}],
    }
    metadata = {
        "created_at": "2026-12-03T10:00:00+09:00", "reason": "initial",
        "requirement_xids": [], "evidence_refs": [], "decision_refs": [], "judgment": "reviewed",
        "approval": {"status": "approved", "actor": "owner", "record_ref": "decisions/detail"},
    }
    if chain:
        detail["tasks"].append({**detail["tasks"][0], "id": "assemble",
                                "depends_on": [] if independent else [{"task": "build", "type": "FS", "lag": 0}]})
    revision = schedule.save(root, detail, metadata)
    plan = {
        "schema_version": 1, "project": "example", "goal": "Deliver an upgrade", "rules_ref": "rules/1",
        "stakeholders": [{"id": "owner", "authority_ref": "rules/1#owner", "approve_plan": True}],
        "requirements": [
            {"id": "r1", "kind": "deliverable", "text": "Upgrade", "source_ref": "brief/1"},
            {"id": "r2", "kind": "process", "text": "Maintain availability", "source_ref": "brief/1"},
        ],
        "policies": [{"id": "p1", "text": "Review rollback", "requirements": ["r2"],
                      "decision_ref": "decisions/policy"}],
        "milestones": [
            {"id": key, "purpose": key, "reviewers": ["owner"], "requirements": ["r1", "r2"],
             "policies": ["p1"], "criteria": ["Meets brief"], "artifacts": ["report"],
             "planned_date": None}
            for key in ("design", "acceptance")
        ],
        "work_groups": [{"id": "implementation", "from": "design", "to": "acceptance",
                         "purpose": "Implement change", "tasks": [
            {"id": "build", "detail_plan": "delivery", "skill": "implementation_flow",
             "skill_version": "1", "capability": "implement", "completion": "code complete",
             "verification": "suite passes"},
        ]}],
        "detail_plans": [{"id": "delivery", "source": revision["source"],
                          "plan_hash": revision["plan_hash"]}],
        "reuse": [],
    }
    if chain:
        tasks = plan["work_groups"][0]["tasks"]
        tasks.insert(0, {**tasks[0], "id": "assemble"})
    plan["execution_order"] = [{"detail_plan": "delivery", "task": row["id"]} for row in detail["tasks"]]
    return plan


def test_approved_order_prevents_independent_task_overtaking(tmp_path):
    plan = plan_fixture(tmp_path, chain=True, independent=True)
    digest = process.record(tmp_path, "propose", plan)["plan_hash"]
    approve(tmp_path, digest)
    review(tmp_path, digest, "design")
    calls = []

    def runner(request):
        calls.append(request["task"])
        return {"dispatch_id": request["dispatch_id"], "status": "blocked",
                "reason": "Input unavailable", "evidence_refs": ["input/check"]}

    result = process.advance(tmp_path, "2026-12-03", runner)
    assert calls == ["build"]
    assert result["planned_step"]["task"] == "build"
    process.advance(tmp_path, "2026-12-03", runner)
    assert calls == ["build"]


def approve(root, proposal, previous=None):
    return process.record(root, "approve", {
        "plan_hash": proposal, "previous": previous, "reason": "reviewed",
        "decisions": [{"id": "owner", "record_ref": "decisions/process"}],
    })


def review(root, digest, milestone, *, result="approved", version="1", findings=(), date="2026-12-03"):
    return process.record(root, "review", {
        "plan_hash": digest, "milestone": milestone, "actor": "owner", "result": result,
        "date": date, "record_ref": f"decisions/{milestone}/{version}",
        "artifacts": [{"id": "report", "version_ref": f"report/{version}",
                       "verification_ref": f"verification/{version}"}],
        "findings": list(findings),
    })


def test_review_and_revision_lifecycle(tmp_path):
    plan = plan_fixture(tmp_path)
    first = process.record(tmp_path, "propose", plan)["plan_hash"]
    with pytest.raises(schedule.ScheduleError, match="no approved"):
        process.current(tmp_path)
    approve(tmp_path, first)
    with pytest.raises(schedule.ScheduleError, match="predecessor"):
        review(tmp_path, first, "acceptance")
    review(tmp_path, first, "design")
    assert not process.current(tmp_path)["groups"]["implementation"]["blocked_by_confirmation"]
    finding = {"id": "f1", "kind": "defect", "status": "open", "action_ref": "work/fix"}
    review(tmp_path, first, "acceptance", result="changes_requested", findings=[finding])
    with pytest.raises(schedule.ScheduleError, match="outstanding findings"):
        review(tmp_path, first, "acceptance")
    review(tmp_path, first, "acceptance", version="2", findings=[{**finding, "status": "resolved"}])
    assert process.current(tmp_path)["confirmed"] == ["acceptance", "design"]
    review(tmp_path, first, "design", version="2")
    assert process.current(tmp_path)["confirmed"] == ["design"]
    assert "implementation_flow" in process.view(process.current(tmp_path))

    changed = deepcopy(plan)
    changed["goal"] = "Deliver an upgrade with a revised scope"
    changed["reuse"] = [{"id": "old-report", "version_ref": "report/2", "evidence_ref": "verification/2",
                         "assessment": "conditional", "action": "Reverify against revised scope",
                         "requirements": ["r1"]}]
    second = process.record(tmp_path, "propose", changed)["plan_hash"]
    assert process.current(tmp_path)["plan_hash"] == first
    with pytest.raises(schedule.ScheduleError, match="stale"):
        approve(tmp_path, second)
    approve(tmp_path, second, first)
    assert process.current(tmp_path)["confirmed"] == []
    with pytest.raises(schedule.ScheduleError, match="current approved revision"):
        review(tmp_path, first, "acceptance", version="3")
    with pytest.raises(schedule.ScheduleError, match="historical"):
        approve(tmp_path, first, second)


def test_invalid_graph_and_unbound_detail(tmp_path):
    plan = plan_fixture(tmp_path)
    plan["work_groups"][0]["from"] = "acceptance"
    with pytest.raises(schedule.ScheduleError, match="cycle"):
        process.validate(plan)
    plan["work_groups"][0]["from"] = "design"
    plan["detail_plans"][0]["plan_hash"] = "wrong"
    candidate = process.record(tmp_path, "propose", plan)["plan_hash"]
    with pytest.raises(schedule.ScheduleError, match="unbound approved"):
        approve(tmp_path, candidate)
    with pytest.raises(schedule.ScheduleError, match="no approved"):
        process.current(tmp_path)


PM_0_1_15_OR_LATER = Version(version("xrefkit-skills-project-management")) >= Version("0.1.15")


def test_monitor_preserves_task_owner_deadline_and_planned_dates(tmp_path):
    from xrefkit_skills_project_management.progress_screen import project_snapshot

    plan = plan_fixture(tmp_path, chain=True)
    task = plan["work_groups"][0]["tasks"][1]
    metadata = {"owner": "Integration", "due": "2026-12-11"}
    if PM_0_1_15_OR_LATER:
        for field, invalid in (("owner", " "), ("due", "2026-02-30")):
            task[field] = invalid
            with pytest.raises(schedule.ScheduleError):
                process.validate(plan)
            del task[field]
        task.update(metadata)
        plan["milestones"][0]["planned_date"] = "2026-12-03"
    else:
        process.validate(plan)
        for field, value in metadata.items():
            task[field] = value
            with pytest.raises(schedule.ScheduleError, match=rf"unsupported fields.*\b{field}\b"):
                process.validate(plan)
            del task[field]

    digest = process.record(tmp_path, "propose", plan)["plan_hash"]
    approve(tmp_path, digest)
    snapshot = project_snapshot(tmp_path)
    nodes = {n["task"]: n for stage in snapshot["stages"] for n in stage}
    if not PM_0_1_15_OR_LATER:
        assert set(nodes) == {"build", "assemble"}
        for node in nodes.values():
            assert {"owner", "due", "planned_date"}.isdisjoint(node)
        return

    assert snapshot["milestones"][0]["planned_date"] == "2026-12-03"
    assert nodes["build"]["owner"] == "Integration"
    assert nodes["build"]["due"] == "2026-12-11"
    assert nodes["build"]["planned_date"] == "2026-12-07"
    assert nodes["assemble"]["owner"] is None
    assert nodes["assemble"]["due"] is None


def test_advance_runs_dependencies_before_lexically_earlier_tasks(tmp_path):
    plan = plan_fixture(tmp_path, chain=True)
    digest = process.record(tmp_path, "propose", plan)["plan_hash"]
    approve(tmp_path, digest)
    calls = []

    def runner(request):
        calls.append(request["task"])
        return {"dispatch_id": request["dispatch_id"], "status": "done",
                "evidence_refs": ["verification/task"], "finished_on": request["as_of"]}

    assert process.advance(tmp_path, "2026-12-03", runner)["results"] == []
    review(tmp_path, digest, "design")
    assert process.advance(tmp_path, "2026-12-02", runner)["results"] == []
    outcome = process.advance(tmp_path, "2026-12-03", runner)
    assert len(outcome["results"]) == 2
    assert calls == ["build", "assemble"]
    assert process.advance(tmp_path, "2026-12-03", runner)["results"] == []
    assert process.current(tmp_path)["confirmed"] == ["design"]


def test_uncertain_runner_outcome_is_not_automatically_retried(tmp_path):
    plan = plan_fixture(tmp_path, chain=True)
    digest = process.record(tmp_path, "propose", plan)["plan_hash"]
    approve(tmp_path, digest)
    review(tmp_path, digest, "design")

    def runner(_):
        raise ValueError("connection lost")

    first = process.advance(tmp_path, "2026-12-03", runner)
    assert first["stop"] == "reconciliation_required"
    assert first["progress"]["human_decision_required"]
    pending = process.advance(tmp_path, "2026-12-03", runner)
    assert pending["stop"] == "reconciliation_required"
    process.reconcile(tmp_path, {"dispatch_id": pending["dispatch_id"], "status": "blocked",
                                 "evidence_refs": ["reconciliation/1"]})
    assert process.advance(tmp_path, "2026-12-03", runner)["stop"] == "no_eligible_task"


@pytest.fixture(autouse=True)
def disable_browser_during_process_tests(monkeypatch):
    monkeypatch.setenv("XREFKIT_PM_OPEN_PROGRESS", "0")


def test_cli_opens_progress_once_at_first_dispatch(tmp_path, monkeypatch):
    from xrefkit import plan_monitor

    plan = plan_fixture(tmp_path, chain=True)
    digest = process.record(tmp_path, "propose", plan)["plan_hash"]
    approve(tmp_path, digest)
    calls = []
    monkeypatch.setattr(plan_monitor, "launch", lambda root: calls.append(root))
    monkeypatch.delenv("XREFKIT_PM_OPEN_PROGRESS", raising=False)

    def runner(command, request):
        calls.append(request["task"])
        return {"dispatch_id": request["dispatch_id"], "status": "done",
                "evidence_refs": ["verification/task"], "finished_on": request["as_of"]}

    monkeypatch.setattr(process, "_command_runner", runner)
    args = ["advance", str(tmp_path), "2026-12-03", "--", "fixture"]
    assert process.main(args) == 0
    assert calls == []
    review(tmp_path, digest, "design")
    assert process.main(args) == 0
    if not PM_0_1_15_OR_LATER:
        assert calls == ["build", "assemble"]
        return

    expected = [tmp_path.resolve(), "build", "assemble"]
    assert calls == expected
    monkeypatch.setenv("XREFKIT_PM_OPEN_PROGRESS", "0")
    process._progress_launcher(tmp_path)()
    assert calls == expected


def test_cli_advance_calls_configured_runner_until_blocked(tmp_path):
    plan = plan_fixture(tmp_path, chain=True)
    digest = process.record(tmp_path, "propose", plan)["plan_hash"]
    approve(tmp_path, digest)
    review(tmp_path, digest, "design")
    script = tmp_path / "fixture_runner.py"
    script.write_text(
        "import json, sys\n"
        "task = json.load(sys.stdin)\n"
        "assert task['work']['skill'] == 'implementation_flow'\n"
        "assert task['rules_ref'] == 'rules/1'\n"
        "print(json.dumps({'dispatch_id': task['dispatch_id'], 'status': 'blocked',"
        " 'evidence_refs': ['fixture/precondition'], 'reason': 'Input version mismatch'}))\n",
        encoding="utf-8",
    )
    outcome = subprocess.run(
        [sys.executable, "-m", "xrefkit_skills_project_management.process", "advance",
         str(tmp_path), "2026-12-03", "--", sys.executable, str(script)],
        check=True, capture_output=True, text=True,
    )
    result = json.loads(outcome.stdout)
    assert result["stop"] == "no_eligible_task"
    assert [item["status"] for item in result["results"]] == ["blocked"]
    assert result["progress"]["human_decision_required"]
    assert any(row.get("reason") == "Input version mismatch" for row in result["progress"]["tasks"])
    assert process.current(tmp_path)["groups"]["implementation"]["observations"] == {
        "assemble": "unobserved", "build": "blocked",
    }


@pytest.mark.parametrize("outcome", ["done", "blocked", "unknown"])
def test_cli_root_only_routes_pm_on_demand(tmp_path, monkeypatch, outcome):
    root = tmp_path / "案件 A"
    root.mkdir()
    outside = tmp_path / "caller"
    outside.mkdir()
    plan = block_plan(root)
    digest = process.record(root, "propose", plan)["plan_hash"]
    approve(root, digest)
    review(root, digest, "design")
    script = outside / "runner.py"
    script.write_text(r"""
import hashlib
import json
from pathlib import Path
import sys

from xrefkit.skillrun import _render_artifact_line
from xrefkit_skills_project_management.project_overview import render

request = json.load(sys.stdin.buffer)
assert Path.cwd() == Path(sys.argv[1])
assert request["stage"] == "skill_run"
dispatch = request["dispatch_id"]
task = request["task"]
Path(f"{task}.started").write_text(dispatch, encoding="utf-8")
mode = sys.argv[2]
receipt = {"dispatch_id": dispatch, "evidence_refs": [f"{task}.started"]}
if mode == "unknown":
    sys.exit(1)
if mode == "blocked":
    print(json.dumps({**receipt, "status": "blocked", "reason": "Approved source is unavailable"}))
    sys.exit()

product, = request["work"]["outputs"]
Path(product).write_bytes(b"verified content")
marker = chr(96)
sections = [
    "# Skill Run Log",
    f"- skill_id: {marker}{request['work']['skill']}{marker}",
    f"- work_item_id: {marker}{dispatch}{marker}",
    f"- executor_context: {marker}isolated_subagent_required{marker}",
    "", "## Skill Load Gate", "", f"- status: {marker}opened_by_xrefkit_skill_run{marker}",
]
for phase in ("Execution Role", "Check Role", "Quality Gate", "Closure Gate", "Handoff"):
    sections.extend(["", f"## {phase}", "", f"- status: {marker}done{marker}"])
sections.extend(["", "## Runtime Artifacts", _render_artifact_line(
    artifact_id=product, kind="output", status="done", role="executor",
    target=product, item_id="work", note="fixture",
)])
log = Path(request["progress_log"])
log.parent.mkdir(parents=True, exist_ok=True)
completed = ("\n".join(sections) + "\n").encode()
log.write_bytes(completed.replace(
    (f"## Quality Gate\n\n- status: {marker}done{marker}").encode(),
    (f"## Quality Gate\n\n- status: {marker}in_progress{marker}").encode()))
assert "品質レビューは進行中" in render(Path.cwd(), request["as_of"])
log.write_bytes(completed)

def reference(path):
    return {"path": path.as_posix(), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}

print(json.dumps({**receipt, "status": "done", "finished_on": request["as_of"],
                  "skill_run": reference(log), "products": {product: reference(Path(product))}}))
""", encoding="utf-8")
    analyzer = outside / "analyzer.py"
    calls = outside / "pm-calls.log"
    analyzer.write_text("""
import json
from pathlib import Path
import sys

assert Path.cwd() != Path(sys.argv[1])
request = json.load(sys.stdin.buffer)
stage = request["stage"]
with Path(sys.argv[2]).open("a", encoding="utf-8") as log:
    print(stage, file=log)
recovery = request["recovery"]
assert recovery["plan_hash"] == request["current"]["plan_hash"]
assert len(recovery["blocked_dispatches"]) == 2
assert all(row["evidence_refs"] for row in request["current"]["progress"]["tasks"]
           if row["status"] == "blocked")
if stage == "requirements_analysis":
    print(json.dumps({"status": "analyzed", "findings": "Use the approved source revision."}))
else:
    assert stage == "replanning" and recovery["analysis"]["findings"]
    plan = request["current"]["plan"]
    plan["change_reason"] = "Identify the approved source before trying again"
    plan["requirements"][0]["acceptance"] = "Verify the source revision before checking outputs."
    print(json.dumps({"status": "ready", "operation": "propose", "record": plan}))
""", encoding="utf-8")
    monkeypatch.setenv("XREFKIT_PM_RUNNER", json.dumps([sys.executable, str(script), str(root), outcome]))
    monkeypatch.setenv("XREFKIT_PM_ANALYZER", json.dumps([sys.executable, str(analyzer), str(root), str(calls)]))
    cli = [sys.executable, "-m", "xrefkit_skills_project_management.process", "advance",
           os.path.relpath(root, outside), "2026-12-03"]

    def advance_cli():
        run = subprocess.run(cli, cwd=outside, check=True, capture_output=True)
        return json.loads(run.stdout)

    result = advance_cli()
    if outcome == "done":
        assert result["stop"] == "no_eligible_task"
        assert [receipt["status"] for receipt in result["results"]] == ["done"] * 3
        assert not calls.exists()
    elif outcome == "blocked":
        assert result["stop"] == "awaiting_plan_approval"
        assert result["plan_hash"] != digest
        assert calls.read_text().splitlines() == ["requirements_analysis", "replanning"]
        assert advance_cli()["stop"] == "awaiting_plan_approval"
        assert calls.read_text().splitlines() == ["requirements_analysis", "replanning"]
    else:
        assert result["stop"] == "reconciliation_required"
        assert [row["status"] for row in result["progress"]["tasks"]].count("running") == 2
        assert len(result["dispatch_ids"]) == 2
        assert advance_cli()["dispatch_ids"] == result["dispatch_ids"]
        assert not calls.exists()
    assert process.current(root)["plan_hash"] == digest
    assert not list(outside.glob("*.started"))
    assert len([event for event in process._events(root) if event["operation"] == "dispatch"]) == (
        3 if outcome == "done" else 2
    )


test_cli_root_only_routes_pm_on_demand.__test__ = (
    Version(version("xrefkit-skills-project-management")) >= Version("0.1.12")
)


def test_default_intake_uses_fresh_read_only_codex_worker(tmp_path, monkeypatch, capsys):
    from pathlib import Path
    from xrefkit_skills_project_management import confirmation_interpreter as adapter

    monkeypatch.delenv("XREFKIT_PM_ANALYZER", raising=False)
    monkeypatch.delenv("XREFKIT_PM_RUNNER", raising=False)
    monkeypatch.setattr(adapter.shutil, "which", lambda _: "codex")

    def invoke(command, **options):
        assert command[:4] == ["codex", "exec", "--sandbox", "read-only"]
        assert "--ephemeral" in command
        prompt = options["input"].decode()
        assert "requirements_method" in prompt and "事業側の目的" in prompt
        result = Path(command[command.index("--output-last-message") + 1])
        assert result.parent == Path(options["cwd"])
        result.write_text('{"status":"needs_clarification","questions":["Which source applies?"]}')

    monkeypatch.setattr(adapter.subprocess, "run", invoke)
    root = tmp_path / "案件 A"
    root.mkdir()
    submission = tmp_path / "input.json"
    submission.write_text(json.dumps({"source_ref": "brief/1", "text": "事業側の目的"},
                                     ensure_ascii=False), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert process.main(["intake", root.name, "2026-12-03", submission.name]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "stop": "needs_clarification", "questions": ["Which source applies?"],
    }


test_default_intake_uses_fresh_read_only_codex_worker.__test__ = (
    Version(version("xrefkit-skills-project-management")) >= Version("0.1.12")
)


def test_receive_advances_from_stakeholder_input_without_separate_call(tmp_path):
    plan = plan_fixture(tmp_path, chain=True)
    day = "2026-12-03"
    calls = []

    def runner(request):
        calls.append(request["task"])
        return {"dispatch_id": request["dispatch_id"], "status": "done",
                "evidence_refs": ["verification/task"], "finished_on": day}

    proposal = process.receive(tmp_path, "propose", plan, day, runner)
    digest = proposal["plan_hash"]
    assert proposal["stop"] == "awaiting_plan_approval"
    approval = {"plan_hash": digest, "previous": None, "reason": "reviewed",
                "decisions": [{"id": "owner", "record_ref": "decisions/process"}]}
    assert process.receive(tmp_path, "approve", approval, day, runner)["results"] == []
    decision = {"plan_hash": digest, "milestone": "design", "actor": "owner",
                "result": "approved", "date": day, "record_ref": "decisions/design",
                "artifacts": [{"id": "report", "version_ref": "report/1",
                               "verification_ref": "verification/report"}],
                "findings": []}
    assert len(process.receive(tmp_path, "review", decision, day, runner)["results"]) == 2
    assert process.receive(tmp_path, "review", decision, day, runner)["results"] == []
    assert calls == ["build", "assemble"]


def test_receive_follows_planned_correction_branch(tmp_path):
    plan = plan_fixture(tmp_path)
    plan["work_groups"][0]["on_review"] = "changes_requested"
    digest = process.record(tmp_path, "propose", plan)["plan_hash"]
    approve(tmp_path, digest)
    review(tmp_path, digest, "design")
    day = "2026-12-03"

    def runner(request):
        decisions = {row["milestone"]: row for row in request["confirmation_inputs"]}
        assert decisions["design"]["result"] == "approved"
        assert decisions["acceptance"] == feedback
        return {"dispatch_id": request["dispatch_id"], "status": "done",
                "evidence_refs": ["verification/correction"], "finished_on": day}

    assert process.advance(tmp_path, day, runner)["results"] == []
    feedback = {"plan_hash": digest, "milestone": "acceptance", "actor": "owner",
                "result": "changes_requested", "date": day, "record_ref": "decisions/fix",
                "artifacts": [], "findings": [{"id": "defect", "kind": "defect",
                                              "status": "open", "action_ref": "work/build"}]}
    assert len(process.receive(tmp_path, "review", feedback, day, runner)["results"]) == 1
    assert process.current(tmp_path)["confirmed"] == ["design"]


def test_intake_uses_same_requirements_analysis_for_initial_and_later_input(tmp_path):
    plan = plan_fixture(tmp_path)
    day = "2026-12-03"
    calls = []

    def analyze(request):
        calls.append(request["stage"])
        if request["stage"] == "planning":
            return {"status": "ready", "operation": "propose", "record": plan}
        if request["trigger"] == "stakeholder_confirmation":
            submission = request["submission"]
            return {"status": "analyzed", "items": [{"kind": "decision", "subject": submission["decision"]["operation"],
                                                     "quote": submission["text"]}]}
        result = {"status": "analyzed", "findings": "Deliver the service upgrade."}
        if "overview_contract" in request:
            result["overview"] = {"background": "The service is outdated.", "purpose": "Deliver the service upgrade."}
        return result

    def runner(request):
        calls.append(request["task"])
        return {"dispatch_id": request["dispatch_id"], "status": "done",
                "evidence_refs": ["verification/task"], "finished_on": day}

    proposal = process.intake(tmp_path, {"trigger": "request", "text": "The service is outdated. Upgrade the service",
                                         "source_ref": "message/1"}, day, analyze, runner)
    digest = proposal["plan_hash"]
    decision = {"operation": "approve", "record": {"plan_hash": digest, "previous": None,
                "reason": "reviewed", "decisions": [{"id": "owner", "record_ref": "message/2"}]}}
    process.intake(tmp_path, {"trigger": "stakeholder_confirmation", "decision": decision,
                              "source_ref": "message/2", "text": "I approve the plan"}, day, analyze, runner)
    process.intake(tmp_path, confirmation(digest, "message/3"), day, analyze, runner)
    assert calls == ["requirements_analysis", "planning", "requirements_analysis", "requirements_analysis", "build"]
    assert [event["source_ref"] for event in process._events(tmp_path)
            if "source_ref" in event] == ["message/1", "message/2", "message/3"]


@pytest.mark.parametrize("stage", ["requirements_analysis", "planning"])
@pytest.mark.parametrize("questions", [["Which plan?"], []])
def test_intake_clarification_stops_without_recording_events(tmp_path, stage, questions):
    calls = []

    def analyze(request):
        calls.append(request["stage"])
        if request["stage"] == stage:
            return {"status": "needs_clarification", "questions": questions}
        result = {"status": "analyzed", "findings": "Deliver the service upgrade."}
        if "overview_contract" in request:
            result["overview"] = {"background": "The service is outdated.", "purpose": "Deliver the service upgrade."}
        return result

    def runner(_):
        pytest.fail("clarification cannot start a task")

    submission = {"trigger": "request", "text": "The service is outdated. Upgrade the service",
                  "source_ref": "message/1"}
    args = (tmp_path, submission, "2026-12-03", analyze, runner)
    if questions:
        assert process.intake(*args) == {"stop": "needs_clarification", "questions": questions}
    else:
        with pytest.raises(schedule.ScheduleError, match="^clarification requires at least one question$"):
            process.intake(*args)
    assert calls == (["requirements_analysis", "planning"] if stage == "planning" else ["requirements_analysis"])
    assert process._events(tmp_path) == []


def test_intake_ambiguity_and_changed_analysis_basis_do_not_apply_result(tmp_path):
    plan = plan_fixture(tmp_path)
    submission = {"source_ref": "message/1", "text": "Proceed"}
    day = "2026-12-03"

    def runner(_):
        pytest.fail("ambiguous or stale analysis cannot start a task")

    result = process.intake(tmp_path, submission, day,
                            lambda _: {"status": "needs_clarification", "questions": ["Which plan?"]},
                            runner)
    assert result["stop"] == "needs_clarification"
    assert process._events(tmp_path) == []

    def stale_analysis(_):
        process.record(tmp_path, "propose", plan)
        return {"status": "ready", "operation": "propose",
                "record": {**plan, "goal": "A different goal"}}

    with pytest.raises(schedule.ScheduleError, match="changed during requirements analysis"):
        process.intake(tmp_path, submission, day, stale_analysis, runner)
    assert len(process._events(tmp_path)) == 1


def test_request_analysis_cannot_promote_itself_to_human_approval(tmp_path):
    def ai(_):
        return {"status": "ready", "operation": "approve", "record": {}}

    with pytest.raises(schedule.ScheduleError, match="analysis findings"):
        process.intake(tmp_path, {"trigger": "request", "source_ref": "new/1", "text": "Add search"},
                       "2026-12-03", ai, lambda _: pytest.fail("unapproved dispatch"))
    assert process._events(tmp_path) == []


def test_intake_reports_block_and_uses_normal_intake_for_the_next_request(tmp_path):
    plan = plan_fixture(tmp_path, chain=True)
    day = "2026-12-03"
    digest = process.record(tmp_path, "propose", plan)["plan_hash"]
    approve(tmp_path, digest)
    change = deepcopy(plan)
    change["change_reason"] = "Build requires a supported source format before assembly."
    build = next(task for task in change["work_groups"][0]["tasks"] if task["id"] == "build")
    build["inputs"] = ["Verified conversion report"]
    submissions = []

    def analyzer(request):
        assert request["stage"] == "requirements_analysis"
        source = request["submission"]["source_ref"]
        submissions.append(source)
        if source == "decision/correction":
            report = request["current"]["progress"]
            assert report["human_decision_required"]
            tasks = {row["task"]: row for row in report["tasks"]}
            assert tasks["build"]["reason"] == "Source format is unsupported"
            assert tasks["build"]["evidence_refs"] == ["verification/input"]
            assert "Predecessor build" in tasks["assemble"]["reasons"][0]
            return {"status": "ready", "operation": "propose", "record": change}
        return {"status": "analyzed", "items": [{"kind": "decision", "subject": "review", "quote": "Design confirmed"}]}

    def runner(request):
        assert request["task"] == "build"
        return {"dispatch_id": request["dispatch_id"], "status": "blocked",
                "reason": "Source format is unsupported", "evidence_refs": ["verification/input"]}

    outcome = process.intake(tmp_path, confirmation(digest),
                             day, analyzer, runner)
    assert outcome["progress"]["human_decision_required"]
    assert submissions == ["decision/design"]
    assert all(event["value"] != change for event in process._events(tmp_path))
    proposal = process.intake(
        tmp_path,
        {"source_ref": "decision/correction", "text": "Require a verified conversion report before build."},
        day, analyzer, runner,
    )
    assert submissions == ["decision/design", "decision/correction"]
    assert proposal["stop"] == "awaiting_plan_approval"
    assert proposal["plan_hash"] != digest
    assert process.current(tmp_path)["plan_hash"] == digest
    assert process._events(tmp_path)[-1]["value"]["change_reason"] == change["change_reason"]


def test_confirmation_routes_mixed_input_and_resumes_after_human_approval(tmp_path):
    from xrefkit.skillrun import _render_artifact_line
    plan = block_plan(tmp_path)
    day = "2026-12-03"
    known = {"kind": "stakeholder_change", "subject": "operations"}
    novel = {"kind": "artifact_change", "subject": "runbook/v2"}
    tasks = {t["id"]: t for t in plan["work_groups"][0]["tasks"]}
    tasks["assemble"]["confirmation_routes"] = [known]
    tasks["assemble"]["skill"] = "stakeholder_change_handoff"
    first = process.record(tmp_path, "propose", plan)["plan_hash"]
    approve(tmp_path, first)
    message = confirmation(first)
    message["text"] = "Design confirmed. Sato takes over. Revise runbook v2."
    items = [{"kind": "decision", "subject": "review", "quote": "Design confirmed."},
             {**known, "quote": "Sato takes over."}, {**novel, "quote": "Revise runbook v2."}]
    calls = []
    def analyze(req):
        calls.append(req["stage"])
        if req["stage"] == "requirements_analysis":
            return {"status": "analyzed", "items": items}
        assert [i["quote"] for i in req["unrouted_items"]] == ["Revise runbook v2."]
        revised = deepcopy(plan)
        for task in revised["work_groups"][0]["tasks"]:
            if task["id"] == "build":
                task["confirmation_routes"] = [novel]
        return {"status": "ready", "operation": "propose", "record": revised}
    deliveries = []
    def host(req):
        deliveries.append((req["work"]["skill"], [i["quote"] for i in req["routed_items"]]))
        dispatch = req["dispatch_id"]
        product = req["work"]["outputs"][0]
        (tmp_path / product).write_text("ok")
        log = ["# Skill Run Log", f"- skill_id: `{req['work']['skill']}`",
               f"- work_item_id: `{dispatch}`", "- executor_context: `isolated_subagent_required`",
               "## Skill Load Gate", "", "- status: `opened_by_xrefkit_skill_run`"]
        for section in ("Execution Role", "Check Role", "Quality Gate", "Closure Gate", "Handoff"):
            log.extend(["", f"## {section}", "", "- status: `done`"])
        log.extend(["", "## Runtime Artifacts", _render_artifact_line(artifact_id=product, kind="output",
                    status="done", role="executor", target=product, item_id="work", note="fixture")])
        path = tmp_path / (dispatch + ".md")
        path.write_bytes(("\n".join(log) + "\n").encode())
        return {"dispatch_id": dispatch, "status": "done", "finished_on": day,
                "evidence_refs": [path.name], "skill_run": {"path": path.name,
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest()},
                "products": {product: {"path": product, "sha256": hashlib.sha256(b"ok").hexdigest()}}}
    result = process.intake(tmp_path, message, day, analyze, host)
    assert result["stop"] == "awaiting_plan_approval"
    assert process.current(tmp_path)["plan_hash"] == first
    assert deliveries == [("stakeholder_change_handoff", ["Sato takes over."])]
    assert process.intake(tmp_path, message, day, analyze, host)["plan_hash"] == result["plan_hash"]
    assert calls == ["requirements_analysis", "replanning"]
    assert len(deliveries) == 1
    with pytest.raises(schedule.ScheduleError, match="different content"):
        process.intake(tmp_path, {**message, "text": "Changed"}, day, analyze, host)
    approve(tmp_path, result["plan_hash"], first)
    master = process.current(tmp_path)
    assert not master["unrouted_items"]
    assert [i["quote"] for rows in master["routed_inputs"]["delivery"].values() for i in rows] == ["Revise runbook v2."]
    review(tmp_path, result["plan_hash"], "design")
    # A routed task still waits for its prescribed stage and any other required input.
    assert process.advance(tmp_path, day, host)["stop"] == "no_eligible_task"
    later = {"trigger": "stakeholder_confirmation", "source_ref": "later", "text": "Ito takes over."}
    def another(req):
        return {"status": "analyzed", "items": [{**known, "quote": later["text"]}]}
    def next_host(req):
        if req["task"] == "publish":
            return {"status": "blocked", "dispatch_id": req["dispatch_id"],
                    "reason": "fixture stop", "evidence_refs": ["test"]}
        return host(req)
    def interpret_later(req):
        if req["trigger"] == "stakeholder_confirmation":
            return another(req)
        return {"status": "needs_clarification", "questions": ["Check fixture?"]}
    process.intake(tmp_path, later, day, interpret_later, next_host)
    assert sorted(deliveries[1:]) == sorted([("implementation_flow", ["Revise runbook v2."]),
                                              ("stakeholder_change_handoff", ["Ito takes over."])])


def test_confirmation_routes_reject_ambiguous_and_incomplete_input(tmp_path):
    plan = block_plan(tmp_path)
    route = {"kind": "finding", "subject": "design/v1"}
    for task in plan["work_groups"][0]["tasks"][:2]:
        task["confirmation_routes"] = [route]
    with pytest.raises(schedule.ScheduleError, match="ambiguous"):
        process.validate(plan)
    del plan["work_groups"][0]["tasks"][1]["confirmation_routes"]
    first = process.record(tmp_path, "propose", plan)["plan_hash"]
    approve(tmp_path, first)
    message = confirmation(first)
    message["text"] += " plus a change"
    with pytest.raises(schedule.ScheduleError, match="complete confirmation"):
        process.intake(tmp_path, message, "2026-12-03", lambda _: {"status": "analyzed",
            "items": [{"kind": "decision", "subject": "review", "quote": "Design confirmed"}]}, None)
    assert not process.current(tmp_path)["confirmed"]
    assert all(e["operation"] != "confirmation_items" for e in process._events(tmp_path))

def test_new_confirmation_invalidates_old_proposal_and_survives_failed_replanning(tmp_path):
    plan = block_plan(tmp_path)
    first = process.record(tmp_path, "propose", plan)["plan_hash"]
    approve(tmp_path, first)
    day = "2026-12-03"
    def no_work(_):
        pytest.fail("No milestone or revised plan has been approved for this work")
    def message(subject):
        return {"source_ref": subject, "text": subject, "trigger": "stakeholder_confirmation",
                "plan_hash": first}
    def analyze(req):
        if req["stage"] == "requirements_analysis":
            word = req["submission"]["text"]
            return {"status": "analyzed", "items": [{"kind": "new", "subject": word, "quote": word}]}
        revised = deepcopy(plan)
        revised["work_groups"][0]["tasks"][0]["confirmation_routes"] = [
            {"kind": i["kind"], "subject": i["subject"]} for i in req["unrouted_items"]]
        return {"status": "ready", "operation": "propose", "record": revised}
    prior = process.intake(tmp_path, message("goal"), day, analyze, no_work)["plan_hash"]
    def bad_planner(req):
        if req["stage"] == "requirements_analysis":
            return analyze(req)
        return {"status": "ready", "operation": "approve", "record": {}}
    with pytest.raises(schedule.ScheduleError, match="only propose"):
        process.intake(tmp_path, message("monitoring"), day, bad_planner, no_work)
    assert process.advance(tmp_path, day, no_work)["stop"] == "replanning"
    with pytest.raises(schedule.ScheduleError, match="current routing basis"):
        approve(tmp_path, prior, first)
    def resume(req):
        assert req["stage"] == "replanning"
        return analyze(req)
    next_plan = process.intake(tmp_path, message("monitoring"), day, resume, no_work)["plan_hash"]
    submission = {"source_ref": "approve/revision", "text": "Approved.", "trigger": "stakeholder_confirmation",
                  "decision": {"operation": "approve", "record": {"previous": first, "plan_hash": next_plan,
                  "reason": "Human reviewed the revision", "decisions": [{"id": "owner", "record_ref": "signed"}]}}}
    process.intake(tmp_path, submission, day, lambda _: {"status": "analyzed", "items": [
        {"kind": "decision", "subject": "approve", "quote": "Approved."}]}, no_work)
    master = process.current(tmp_path)
    assert master["plan_hash"] == next_plan and not master["unrouted_items"]
    assert [i["quote"] for rows in master["routed_inputs"]["delivery"].values() for i in rows] == ["goal", "monitoring"]
    assert process.intake(tmp_path, message("goal"), day, no_work, no_work)["stop"] == "confirmation_recorded"
    with pytest.raises(schedule.ScheduleError, match="stale approved plan"):
        process.intake(tmp_path, message("new_again"), day, no_work, no_work)
    with pytest.raises(schedule.ScheduleError, match="matching host decision"):
        process.intake(tmp_path, {"trigger": "stakeholder_confirmation", "source_ref": "fake", "text": "Approved."},
                       day, lambda _: {"status": "analyzed", "items": [{"kind": "decision", "subject": "approve",
                       "quote": "Approved."}]}, no_work)

def test_confirm_cli_routes_utf8_text_and_resumes_without_reinterpretation(tmp_path):
    plan = block_plan(tmp_path)
    route = {"kind": "owner_change", "subject": "ops"}
    plan["work_groups"][0]["tasks"][0]["confirmation_routes"] = [route]
    digest = process.record(tmp_path, "propose", plan)["plan_hash"]
    approve(tmp_path, digest)
    host = tmp_path / "interpret.py"
    host.write_text(
        "import json, sys\n"
        "r = json.loads(sys.stdin.buffer.read())\n"
        "assert r['stage'] == 'requirements_analysis'\n"
        "print(json.dumps({'status':'analyzed','items':[{'kind':'owner_change','subject':'ops',"
        "'quote':r['submission']['text']}]}))\n", encoding="utf-8")
    command = [sys.executable, "-m", "xrefkit_skills_project_management.process", "confirm",
               str(tmp_path), "2026-12-03", "--source-ref", "meeting/42", "--plan-hash", digest,
               "--host", sys.executable, str(host)]
    body = "運用責任者を交代します。".encode("utf-8")
    for _ in range(2):
        reply = subprocess.run(command, input=body, capture_output=True, check=True)
        assert json.loads(reply.stdout)["stop"] == "no_eligible_task"
        host.write_text("raise RuntimeError('duplicate analysis')", encoding="utf-8")
    items = process.current(tmp_path)["routed_inputs"]["delivery"]
    assert [i["quote"] for rows in items.values() for i in rows] == [body.decode()]


def test_codex_confirmation_adapter_scopes_context_and_preserves_source(monkeypatch):
    from pathlib import Path
    from xrefkit_skills_project_management import confirmation_interpreter as adapter
    monkeypatch.setattr(adapter.shutil, "which", lambda _: "codex")
    def invoke(command, **options):
        assert command[command.index("--sandbox") + 1] == "read-only"
        assert command[-1] == "-"
        prompt = options["input"].decode()
        assert "unrelated project secret" not in prompt
        assert "手順書を更新" in prompt
        Path(command[command.index("--output-last-message") + 1]).write_text(
            json.dumps({"status":"analyzed","items":[{"kind":"change","subject":"ops","quote":"手順書を更新"}]}),
            encoding="utf-8")
    monkeypatch.setattr(adapter.subprocess, "run", invoke)
    result = adapter.interpret({"current":{"plan":{"work_groups":[], "goal":"unrelated project secret"}},
                                "submission":{"text":"手順書を更新"}, "confirmation_contract":{"method":"Split."}})
    assert result["items"][0]["quote"] == "手順書を更新"


class TestProjectBrief:
    # Compatibility jobs also exercise released packages with their own supported APIs.
    __test__ = Version(version("xrefkit-skills-project-management")) >= Version("0.1.9")

    def test_project_summary_survives_clarification_and_progress(self, tmp_path):
        from xrefkit_skills_project_management.progress_screen import project_snapshot

        day = "2026-12-03"
        plan = plan_fixture(tmp_path)
        background = "Operators cannot tell which approvals are outstanding."
        purpose = "Show the responsible reviewer for each pending approval."
        first = {"trigger": "request", "source_ref": "request/1",
                 "text": background + " The prior version passed 229 tests."}
        followup = {"trigger": "request", "source_ref": "interview/2", "text": "Include each reviewer."}

        def clarify(_):
            return {"status": "needs_clarification", "questions": ["Which reviewer?"]}

        def analyze(task):
            if task["stage"] == "planning":
                return {"status": "ready", "operation": "propose", "record": plan}
            return {"status": "analyzed", "findings": purpose + " The prototype passed 119 tests.",
                    "overview": {"background": background, "purpose": purpose}}

        def unexpected(_):
            pytest.fail("Proposal intake should not dispatch tasks.")

        assert process.intake(tmp_path, first, day, clarify, unexpected)["stop"] == "needs_clarification"
        result = process.intake(tmp_path, followup, day, analyze, unexpected)
        approve(tmp_path, result["plan_hash"])
        review(tmp_path, result["plan_hash"], "design")
        (tmp_path / "project-overview.txt").write_text("T1 complete. 233 tests passed.", encoding="utf-8")
        snapshot = project_snapshot(tmp_path)
        assert snapshot["project_summary"] == background + "\n\n" + purpose
        assert snapshot["project_goal"] == plan["goal"]


    def test_historical_project_summary_uses_only_attributed_brief(self, tmp_path):
        from xrefkit_skills_project_management.progress_screen import project_snapshot

        plan = plan_fixture(tmp_path)
        digest = process.record(tmp_path, "propose", plan)["plan_hash"]
        approve(tmp_path, digest)
        (tmp_path / "project-overview.txt").write_text("Tests passed. Acceptance pending.", encoding="utf-8")
        fallback = project_snapshot(tmp_path)["project_summary"]
        assert "未登録" in fallback and plan["goal"] not in fallback and "Tests passed" not in fallback
        brief = {"background": {"text": "Approvals are hard to track.", "source_ref": "request/1"},
                 "purpose": {"text": "Show each pending decision.", "source_ref": "discovery/2"}}
        path = tmp_path / "project-brief.json"
        path.write_text(json.dumps(brief), encoding="utf-8")
        assert project_snapshot(tmp_path)["project_summary"] == "Approvals are hard to track.\n\nShow each pending decision."
        path.write_text('{"status": "119 tests passed"}', encoding="utf-8")
        assert project_snapshot(tmp_path)["project_summary"] == fallback


    def test_approved_project_summary_does_not_inherit_a_pending_proposal(self, tmp_path):
        from xrefkit_skills_project_management.progress_screen import project_snapshot

        plan = plan_fixture(tmp_path)
        plan["project_brief"] = {"background": {"text": "Manual checks delay review.", "source_ref": "request/1"},
                                 "purpose": {"text": "Make the checks repeatable.", "source_ref": "analysis/1"}}
        first = process.record(tmp_path, "propose", plan)["plan_hash"]
        approve(tmp_path, first)
        pending = deepcopy(plan)
        pending["project_brief"]["purpose"]["text"] = "A different proposed purpose."
        process.record(tmp_path, "propose", pending)
        revised = deepcopy(plan)
        revised.pop("project_brief")
        revised["change_reason"] = "Changed the schedule only."
        revision = process.record(tmp_path, "propose", revised)["plan_hash"]
        approve(tmp_path, revision, first)
        assert project_snapshot(tmp_path)["project_summary"] == "Manual checks delay review.\n\nMake the checks repeatable."


    def test_intake_rejects_an_overview_without_source_evidence(self, tmp_path):
        day = "2026-12-03"
        source = {"trigger": "request", "text": "Reviews take too long.", "source_ref": "request/1"}

        def analyze(_):
            return {"status": "analyzed", "findings": "Shorten review time.", "overview_version": 1,
                    "overview": {"background": "All tests passed.", "purpose": "Shorten review time."}}

        with pytest.raises(schedule.ScheduleError, match="initial request"):
            process.intake(tmp_path, source, day, analyze, lambda _: pytest.fail("unexpected dispatch"))
        assert process._events(tmp_path) == []


    def test_first_intake_requests_missing_overview_before_planning(self, tmp_path):
        submission = {"trigger": "request", "text": "A new project.", "source_ref": "request/1"}

        def analyze(task):
            assert task["stage"] == "requirements_analysis"
            return {"status": "analyzed", "findings": "229 tests passed."}

        result = process.intake(tmp_path, submission, "2026-12-03", analyze, lambda _: pytest.fail("unexpected dispatch"))
        assert result["stop"] == "needs_clarification"
        assert process._events(tmp_path) == []
