import hashlib
import json

import pytest

from xrefkit import skillrun
from xrefkit_skills_project_management import criteria_learning as learning, process, progress_screen
if __package__:
    from .test_process import approve, block_plan, review
else:
    from test_process import approve, block_plan, review


def source(text):
    return {"sources": [{"id": "policy", "revision": "1", "location": "section A", "text": text}]}


def analyzer(request):
    passage, = request["sources"]
    return {"criteria": [{"key": "evidence", "kind": "writing", "basis": "explicit",
                          "rule": passage["text"], "condition": "For this deliverable", "stakeholder": "owner",
                          "evidence": [{"source": "policy", "quote": passage["text"]}]}]}


def test_immutable_versions_and_retries(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from xrefkit.mcp import knowledge_edits
    request = source("Write an observable result.\nInclude the owner.")
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: learning.extract(tmp_path, request, analyzer), range(2)))
    first, = results[0]
    assert results[0] == results[1]
    assert knowledge_edits.local_files(tmp_path) == []
    newer, = learning.extract(tmp_path, source("Include the delivery owner."), analyzer)
    assert newer["xid"] == first["xid"] and newer != first
    assert learning.extract(tmp_path, request, lambda _: pytest.fail("repeated extraction")) == [first]
    assert learning.read_rule(tmp_path, first)["rule"] == request["sources"][0]["text"]
    assert learning.catalog(tmp_path, [])[0]["content_hash"] == newer["content_hash"]
    path = tmp_path / knowledge_edits.load_registry(tmp_path)[first["xid"]]["path"]
    path.write_text("changed")
    with pytest.raises(ValueError, match="version mismatch"):
        learning.read_rule(tmp_path, newer)


def test_restage_after_deactivation(tmp_path):
    from xrefkit.mcp import knowledge_edits as edits
    first, = learning.extract(tmp_path, source("First policy"), analyzer)
    registry = edits.load_registry(tmp_path)
    old = registry[first["xid"]]
    old.update(active=True, accepted_files={old["path"]: first["content_hash"]})
    edits._write_registry(tmp_path, registry)
    next_ref, = learning.extract(tmp_path, source("Second policy"), analyzer)
    assert edits.load_registry(tmp_path)[first["xid"]]["pending_revision"]["content_hash"] == next_ref["content_hash"]
    edits.deactivate_local_knowledge(tmp_path, first["xid"])
    third, = learning.extract(tmp_path, source("Third policy"), analyzer)
    row = edits.load_registry(tmp_path)[third["xid"]]
    assert edits.staged_path(row) == row["path"] and row["content_hash"] == third["content_hash"]


def test_invalid_extraction_publishes_nothing(tmp_path):
    def bad(request):
        response = analyzer(request)
        row = dict(response["criteria"][0], key="second", evidence=[{"source": "policy", "quote": "invented"}])
        response["criteria"].append(row)
        return response
    with pytest.raises(ValueError, match="unmatched"):
        learning.extract(tmp_path, source("Reference"), bad)
    assert learning.catalog(tmp_path, []) == []


def test_pm_learning_cycle(tmp_path):
    ref, = learning.extract(tmp_path, source("Name the verified signal."), analyzer)
    plan = block_plan(tmp_path)
    bind = {**ref, "output": "publish", "reviewer": "owner", "location": "Completion",
            "reason": "Current release requires an observable outcome"}
    plan["work_groups"][0]["tasks"][-1]["knowledge_bindings"] = [bind]
    plan["milestones"][1]["artifacts"] = ["publish"]
    revision = process.record(tmp_path, "propose", plan)["plan_hash"]
    approve(tmp_path, revision)
    review(tmp_path, revision, "design")
    def host(req):
        key = req["task"]
        text = "Completion: green signal" if key == "publish" else key
        (tmp_path / key).write_bytes(text.encode())
        log = (f"# Skill Run Log\n- skill_id: `{req['work']['skill']}`\n"
               f"- work_item_id: `{req['dispatch_id']}`\n- executor_context: `isolated_subagent_required`\n"
               "## Skill Load Gate\n\n- status: `opened_by_xrefkit_skill_run`\n")
        for section in ("Execution Role", "Check Role", "Quality Gate", "Closure Gate", "Handoff"):
            log += f"\n## {section}\n\n- status: `done`\n"
        log += "\n## Runtime Artifacts\n" + skillrun._render_artifact_line(
            artifact_id=key, kind="output", status="done", role="executor", target=key,
            item_id="work", note="observed") + "\n"
        path = key + ".md"
        (tmp_path / path).write_bytes(log.encode())
        result = {"dispatch_id": req["dispatch_id"], "status": "done", "finished_on": req["as_of"],
                  "evidence_refs": [path], "products": {key: {"path": key, "sha256": hashlib.sha256(text.encode()).hexdigest()}},
                  "skill_run": {"path": path, "sha256": hashlib.sha256(log.encode()).hexdigest()}}
        if key == "publish":
            assert req["artifact_criteria"][0]["knowledge"]["rule"] == "Name the verified signal."
            result["criteria_applications"] = [{"binding": bind, "applied": True,
                                                 "excerpt": "green signal", "reason": "observable"}]
        return result
    outcome = process.advance(tmp_path, "2026-12-03", host)
    assert all(run["status"] == "done" for run in outcome["results"]), outcome
    sha = hashlib.sha256((tmp_path/"publish").read_bytes()).hexdigest()
    decision = {"plan_hash": revision, "milestone": "acceptance", "actor": "owner", "result": "approved",
                "date": "2026-12-03", "record_ref": "review/1", "findings": [],
                "artifacts": [{"id": "publish", "version_ref": sha, "verification_ref": "check/1"}]}
    process.record(tmp_path, "review", decision)
    target, = learning.evaluation_targets(process._events(tmp_path))
    general = learning.evaluate(tmp_path, target, lambda _: pytest.fail("general acceptance only"))
    assert all(r["result"] == "unevaluable" for r in general["axes"].values())
    quote = "I can use the green signal."
    scoped = {k: bind[k] for k in ("xid", "content_hash", "output", "location")}
    process.record(tmp_path, "review", dict(decision, record_ref="review/2", feedback=quote,
                   criterion_feedback=[dict(scoped, axes=["application"], quote=quote)]))
    target = learning.evaluation_targets(process._events(tmp_path))[-1]
    def assess(req):
        result = req["response"]
        result["axes"]["application"] = {"result": "supported", "reason": "signal identified", "feedback_quote": quote}
        return result
    value = learning.evaluate(tmp_path, target, assess)
    assert learning.evaluate(tmp_path, target, lambda _: pytest.fail("retry")) == value
    assert value["axes"]["extraction"]["result"] == "unevaluable"
    from copy import deepcopy
    plans, _, reviews, executions = process._replay(process._events(tmp_path))
    wrong = deepcopy(value)
    wrong["axes"]["interpretation"] = dict(wrong["axes"]["application"])
    with pytest.raises(ValueError, match="criterion and axis"):
        learning.check_evaluation(wrong, plan, reviews, executions)
    wrong["axes"] = value["axes"]
    wrong["artifact_hash"] = "0" * 64
    with pytest.raises(ValueError, match="exact produced artifact"):
        learning.check_evaluation(wrong, plan, reviews, executions)
    other = dict(reviews[-1], actor="other-reviewer")
    with pytest.raises(ValueError, match="another stakeholder"):
        learning.check_evaluation(dict(value, review_hash=process._hash(process._bytes(other))), plan, [other], executions)
    findings = [{"id": "f1", "kind": "new_requirement", "status": "open", "action_ref": "change/r1"}]
    changed = dict(reviews[-1], findings=findings, result="changes_requested", record_ref="review/3")
    process.record(tmp_path, "review", changed)
    def causes(req):
        result = assess(req)
        result["causes"] = [{"kind": "requirement_change", "hypothesis": "additional deliverable",
                             "observed_fact": "recorded new requirement", "action_ref": "change/r1"}]
        return result
    added = learning.evaluate(tmp_path, learning.evaluation_targets(process._events(tmp_path))[-1], causes)
    assert learning.followups(added)[0]["route"] == "requirements_and_replanning"
    assert process.current(tmp_path)["plan_hash"] == revision
    snap = progress_screen.project_snapshot(tmp_path)
    assert quote not in json.dumps(snap)
    assert "criteria_evaluations" in json.dumps(snap)
    catalog = learning.catalog(tmp_path, process._events(tmp_path))
    assert value in catalog[0]["evaluations"]
    learning.extract(tmp_path, source("A changed standard"), analyzer)
    newer, = learning.catalog(tmp_path, process._events(tmp_path))
    assert newer["evaluations"] == [] and value in newer["prior_version_evaluations"]
