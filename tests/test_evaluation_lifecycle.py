import hashlib
import json
from pathlib import Path
import shutil

import pytest

from xrefkit.cli import main
from xrefkit.evaluation_lifecycle import EvaluationHistory
from xrefkit.evaluation_run import check_closure
from xrefkit.skillrun import _parse_artifacts


REPO = Path(__file__).resolve().parents[1]


def request(tmp_path, stage="design", skill="design_flow"):
    skill_dir = tmp_path / "skills" / skill
    if not skill_dir.exists():
        shutil.copytree(REPO / "skills" / skill, skill_dir)
    return {
        "expected_sequence": 0, "operation_id": "first",
        "specification": {"id": "CL", "revision": "1", "target_id": "T", "author": "planner"},
        "input": {"work_item": "WI-1", "stage": stage, "artifact_type": "document",
                  "plan": {"plan_id": "P", "revision": "1"},
                  "existing_system": {"findings": []},
                  "requirements": [{"id": "R", "statement": "Keep the source's identifier.",
                                    "source": {"id": "REQ", "revision": "1", "sha256": "0" * 64},
                                    "criterion_ids": ["G1"]}]},
        "skill_path": f"skills/{skill}/SKILL.v1.md", "evaluator": "reviewer"}


@pytest.mark.parametrize("stage,skill", [("overall_plan", "qa_gate_review"), ("individual_plan", "qa_gate_review"),
                         ("design", "design_flow"), ("implementation", "implementation_flow"),
                         ("test_design", "test_flow"), ("test_implementation", "test_flow"), ("test_results", "test_flow")])
def test_preparation_and_stage_methods(tmp_path, stage, skill):
    ledger = EvaluationHistory(tmp_path, "T")
    initial = request(tmp_path, stage, skill)
    event = ledger.record("checklist", initial)
    assert ledger.record("checklist", initial) == event
    checklist = event["artifact"]
    assert checklist["items"][0]["method_source"]["sha256"]
    assert checklist["items"][0]["criterion_ids"] == ["G1"]
    start = ledger.record("start", {"expected_sequence": 1, "operation_id": "begin", "owner": "author"})
    assert start["artifact"]["initial_checklist"] == checklist["content_sha256"]
    revised = dict(initial, operation_id="revise", expected_sequence=2, discovery_source="job config r2")
    revised["specification"] = dict(initial["specification"], revision="2", addition_reason="New dependency")
    new = ledger.record("checklist", revised)
    assert new["artifact"]["previous_sha256"] == checklist["content_sha256"]
    assert new["basis"]["discovery_source"] == "job config r2"
    assert len(ledger.events()) == 3


def test_exception_and_concurrent_inputs(tmp_path):
    ledger = EvaluationHistory(tmp_path, "T")
    start = {"expected_sequence": 0, "operation_id": "begin", "owner": "author"}
    with pytest.raises(ValueError, match="late_reason"):
        ledger.record("start", start)
    ledger.record("start", dict(start, late_reason="existing plan imported before enrollment"))
    initial = request(tmp_path)
    with pytest.raises(ValueError, match="history changed"):
        ledger.record("checklist", initial)
    row = ledger.record("checklist", dict(initial, expected_sequence=1))
    assert row["artifact"]["late_reason"].startswith("existing plan")
    with pytest.raises(ValueError, match="different inputs"):
        ledger.record("start", dict(start, late_reason="changed"))


def test_native_planning_quality_and_stale_evidence(tmp_path):
    from test_skill_runtime_audit import SkillRuntimeAuditTests

    SkillRuntimeAuditTests()._write_valid_skill(tmp_path, model_tier="standard")
    log = tmp_path / "work/sessions/run.md"
    def native(*args):
        return main(["skill", *args])
    assert native("run", "--root", str(tmp_path), "--meta", "skills/sample/meta.md",
                  "--task", "Test evaluation planning", "--out", str(log)) == 0
    assert native("workitem", "--log", str(log), "--item", "WI-1", "--text", "Review",
                  "--completion-criterion", "Evidence checked", "--role", "sample_skill:executor",
                  "--status", "in_progress") == 0
    ledger = EvaluationHistory(tmp_path, "T")
    checklist = ledger.record("checklist", dict(request(tmp_path), run_log="work/sessions/run.md",
                                                run_skill_id="sample_skill"))["artifact"]
    phase = ["phase", "--log", str(log)]
    bind = ["--phase", "planning", "--status", "done", "--evaluation-workspace", str(tmp_path),
            "--evaluation-target", "T"]
    assert native(*phase, *bind, "--evaluation-stage", "test_results") == 1
    other = tmp_path / "work/sessions/different-run.md"
    assert native("run", "--root", str(tmp_path), "--meta", "skills/sample/meta.md",
                  "--task", "Unrelated Run", "--out", str(other)) == 0
    assert native("workitem", "--log", str(other), "--item", "WI-1", "--text", "Other work",
                  "--completion-criterion", "Evidence checked", "--role", "sample_skill:executor",
                  "--status", "in_progress") == 0
    assert native("phase", "--log", str(other), *bind, "--evaluation-stage", "design") == 1
    assert native(*phase, *bind, "--evaluation-stage", "design") == 0
    checks = [r for r in _parse_artifacts(log.read_text(encoding="utf8")) if r["kind"] == "check"]
    assert [r["status"] for r in checks] == ["pending"]
    quality = [*phase, "--phase", "quality", "--status", "done", "--role", "sample_skill:quality_reviewer"]
    assert native(*quality) == 1
    ledger.record("start", {"expected_sequence": 1, "operation_id": "begin", "owner": "author"})
    artifact = tmp_path / "design.txt"
    artifact.write_bytes(b"design")
    freeze = ledger.record("freeze", {"expected_sequence": 2, "operation_id": "freeze", "author": "author",
                                     "revision": "1", "path": "design.txt"})["artifact"]
    proof = tmp_path / "proof.txt"
    proof.write_bytes(b"review")
    digest = hashlib.sha256(b"review").hexdigest()
    submission = {"target": freeze["target"], "target_author": "author", "evaluator": "reviewer",
                  "checklist_sha256": checklist["content_sha256"], "results": [
                      {"check_id": checklist["items"][0]["id"], "status": "PASS", "reason": "inspected",
                       "evidence": [{"path": "proof.txt", "sha256": digest}]}]}
    evaluation = ledger.record("evaluate", {"expected_sequence": 3, "operation_id": "check", "submission": submission})
    assert evaluation["artifact"]["results"][0]["status"] == "PASS"
    assert native(*quality) == 0
    text = log.read_text(encoding="utf8")
    check_closure(text)
    proof.write_bytes(b"another review")
    with pytest.raises(ValueError, match="changed"):
        check_closure(text)
    artifact.write_bytes(b"other content")
    with pytest.raises(ValueError, match="different content"):
        ledger.record("freeze", {"expected_sequence": 4, "operation_id": "freeze2", "author": "author",
                                 "revision": "1", "path": "design.txt"})


@pytest.mark.parametrize("package,skill,stages", [
    ("brownfield", "test_flow", ["implementation", "test_design", "test_implementation", "test_results"]),
    ("brownfield", "design_flow", ["design"]),
    ("project_management", "work_progress_coordination", ["overall_plan", "individual_plan"]),
])
def test_package_skill_methods_in_external_project(tmp_path, monkeypatch, package, skill, stages):
    from xrefkit import discovery
    from types import SimpleNamespace

    folder = f"xrefkit-skills-{package.replace('_', '-')}"
    root = REPO / "packages" / folder / "src" / f"xrefkit_skills_{package}"
    entry = SimpleNamespace(name=package, load=lambda: lambda: root)
    monkeypatch.setattr(discovery, "_select_entry_points", lambda group: [entry])
    for stage in stages:
        case = tmp_path / stage
        case.mkdir()
        payload = request(case, stage)
        del payload["skill_path"]
        payload["package_skill"] = f"xrefkit.skills.{package}::{skill}"
        checklist = EvaluationHistory(case, "T").record("checklist", payload)["artifact"]
        assert checklist["items"][0]["method_source"]["id"].endswith("/evaluation-methods")


def test_existing_brownfield_notice_drives_addition(tmp_path, monkeypatch):
    brownfield = REPO / "packages/xrefkit-skills-brownfield/src"
    monkeypatch.syspath_prepend(str(brownfield))
    from xrefkit_skills_brownfield.understanding import analyze_understanding, evaluation_discovery
    source = brownfield / "xrefkit_skills_brownfield/examples/understanding-r001.json"
    analysis = analyze_understanding(json.loads(source.read_text(encoding="utf8")))
    discovery = evaluation_discovery(analysis)
    assert discovery["source"]["id"] == analysis["notification"]["notification_id"]
    path = tmp_path / "discovery.json"
    path.write_text(json.dumps(discovery), encoding="utf8")
    initial = request(tmp_path)
    initial["input"]["work_item"] = "migrate"
    history = EvaluationHistory(tmp_path, "T")
    history.record("checklist", initial)
    revision = dict(initial, operation_id="revision", expected_sequence=1, discovery_file=path.name)
    revision["specification"] = dict(initial["specification"], revision="2")
    change = history.record("checklist", revision)
    assert change["basis"]["discovery_source"]["finding"]["source"] == discovery["source"]
    assert set(discovery["unresolved"]) <= set(change["artifact"]["unresolved"])
    assert change["artifact"]["addition_reason"] == discovery["reason"]
