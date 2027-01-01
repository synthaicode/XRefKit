"""IF01–03 and IF06–11: approved inputs, commands, notices and receipt."""
import json

import pytest
from pydantic import ValidationError

from xrefkit.four_role_unit import (
    Control,
    Notice,
    Order,
    Plan,
    Receipt,
    Start,
    Stop,
    Target,
)

from ..support import intervene, issue


def test_if08_role_receipt_schema_refuses_self_awarded_permission(lab):
    issue(lab)
    r = lab.run()
    assert r.state == "held"
    judge = lab.calls[5]
    raw = lab.observed[judge.id].model_dump(mode="json")
    raw["result"]["decisions"][0]["grant"] = True
    with pytest.raises(ValidationError):
        Receipt.model_validate_json(json.dumps(raw))


def test_u02_u26_start_cannot_override_plan(lab):
    for name in ("axes", "independent", "repair_scope", "predecessor", "prior_completion"):
        with pytest.raises(ValidationError):
            Start.model_validate(dict(lab.start.model_dump(), **{name: "injected"}))
    for fields in ({"inputs": {}}, {"plan_digest": "0" * 64}, {"start_proof": "other"}):
        assert lab.unit.start(lab.start.model_copy(update=fields)).state == "held"
    lab.registry.allowed = False
    assert lab.run().state == "held"
    assert lab.calls == []


def test_t01_authority_unavailable_returns_human_detail_without_host(lab):
    def unapproved(target):
        raise LookupError("missing evaluator binding for B")
    lab.registry.resolve = unapproved
    r = lab.run()
    assert r.state == "held" and not lab.calls
    assert "evaluator binding" not in r.reason
    detail = lab.unit.hold_detail(r.target, r.human_detail_ref)
    assert detail["step"] == "T01" and "evaluator binding" in detail["reason"]


def test_if06_human_can_recover_pending_issues_without_pm_reclassifying(lab):
    issue(lab)
    lab.need["f1"] = "necessary"
    r = lab.run()
    detail = lab.unit.hold_detail(r.target, r.human_detail_ref)
    assert detail["findings"]["f1"]["detail"] == "missing field"
    assert detail["classification"]["decisions"][0]["policy_need"] == "necessary"
    assert detail["hold"]["unresolved"] == ["f1"]
    with pytest.raises(Stop):
        lab.unit.control(lab.command("resume", r))


def test_v1_reject_upstream_dependencies_and_self_certification(lab):
    from xrefkit.four_role_unit import Notice
    normal = lab.run()
    for model, obj, additions in (
        (Start, lab.start, ("prior_unit_id", "prior_completion", "workflow", "reviewer", "policy")),
        (Plan, lab.registry.plan, ("predecessors", "successors", "branch", "wait_for")),
        (Notice, normal, ("issued_proof", "own_completion", "prior_completion", "repair_remaining")),
    ):
        payload = obj.model_dump(mode="json")
        assert model.model_validate_json(obj.model_dump_json()) == obj
        for key in additions:
            with pytest.raises(ValidationError):
                model.model_validate_json(json.dumps({**payload, key: "forbidden"}))


def test_approval_revoked_before_receipt(lab):
    candidate = lab.run()
    lab.registry.allowed = False
    assert lab.run().state == "held"
    with pytest.raises(Stop):
        lab.unit.control(lab.command("receive", candidate))
    assert lab.history()["state"] == "candidate"


def test_resume_requires_prior_history(lab):
    reply = lab.unit.start(lab.start.model_copy(update={"continuation": "lost-history"}))
    assert reply.state == "held"
    assert not lab.calls


def test_pm_notice_reveals_no_internal_judgements(lab):
    issue(lab)
    lab.need["f1"] = "necessary"
    r = lab.run()
    data = r.model_dump_json()
    for private in ("transcription only", "matches policy", "row 1", "review-B", "axis-B", "repair_scope"):
        assert private not in data
    assert r.human_detail_ref and r.unresolved


def test_mandatory_role_cannot_disappear_by_changing_method(lab):
    p = lab.registry.plan
    for declaration in ("checker", "reviewer"):
        data = p.model_dump(mode="json")
        del data["axes"]["B"][declaration]
        with pytest.raises(ValidationError):
            Plan.model_validate_json(json.dumps(data))
    assert lab.calls == []


def test_u17_u23_replays_receipt_and_conflict(lab):
    initial = lab.run()
    req = lab.start.model_copy(update={"launch": "second", "operation": "different"})
    assert lab.unit.start(req) == initial
    with pytest.raises(Stop):
        lab.unit.start(req.model_copy(update={"operation": "first"}))
    ctl = lab.command("receive", initial)
    with pytest.raises(Stop):
        lab.unit.control(ctl.model_copy(update={"authority": "self"}))
    got = lab.unit.control(ctl)
    assert got.state == "received"
    assert lab.unit.control(ctl) == got
    assert lab.count("Executor") == 1


def test_u18_revision_preserves_consumption_and_invalidates(lab):
    issue(lab)
    lab.values["list", "2"] = "fixed"
    old = lab.run()
    invalid = lab.unit.control(lab.command("invalidate", old))
    previous = lab.registry.plan
    new_target = previous.target.model_copy(update={"revision": "2", "approval": "new"})
    lab.registry.plan = previous.model_copy(update={"target": new_target})
    req = lab.start.model_copy(update={"launch": "new", "operation": "new-op",
                                      "continuation": invalid.reference})
    issue(lab, "3")
    result = lab.unit.start(req)
    assert result.state == "held" and "exhausted" in result.reason
    assert lab.history()["used"]["repair"] == 1
    assert lab.unit.evidence(old.evidence_ref)["candidate"] == old.reference
    with pytest.raises(Stop):
        lab.unit.control(lab.command("receive", old))


def test_u18_u19_u28k_approved_resume_collects_original_result(lab):
    def lost_response(t, r):
        lab.saved = r
        raise OSError("response lost")
    intervene(lab, "Reviewer", "B", lost_response)
    r = lab.run()
    assert r.state == "held" and r.human_detail_ref
    wrong = lab.command("resume", r).model_copy(update={"subject": "old", "authority": "authorized:resume:old"})
    with pytest.raises(Stop):
        lab.unit.control(wrong)
    lab.observed[lab.saved.task_id] = lab.saved
    resume = lab.command("resume", r)
    assert lab.unit.control(resume).state == "candidate"
    assert lab.unit.control(resume).state == "candidate"
    assert lab.count("Reviewer") == 2


def test_if03_synchronous_and_json_have_identical_schema(lab):
    from xrefkit.four_role_unit import interface_schema
    from pathlib import Path
    public = Path(__file__).resolve().parents[3] / "docs/designs/unit_runtime_v1.schema.json"
    assert interface_schema() == json.loads(public.read_text(encoding="utf8"))
    units = [Start, Control, Notice, Plan, Order, Receipt]
    for record in units:
        assert record.model_json_schema()["additionalProperties"] is False
    assert lab.start.target.interface == "1.0"
    with pytest.raises(ValidationError):
        Target.model_validate(dict(lab.start.target.model_dump(), interface="2.0"))


def test_receive_cannot_substitute_start_or_prior_operation_as_completion(lab):
    reply = lab.run()
    other = lab.command("receive", reply).model_copy(update={
        "subject": "old", "authority": "authorized:receive:old"})
    with pytest.raises(Stop):
        lab.unit.control(other)
    assert lab.history()["state"] == "candidate"


def test_same_logical_work_cannot_bypass_if10_with_a_fresh_launch(lab):
    issue(lab)
    lab.values["list", "2"] = "fixed"
    issue(lab, "2")
    r = lab.run()
    assert "exhausted" in r.reason and "UNIT" in r.resume_condition
    again = lab.unit.start(lab.start.model_copy(update={"launch": "third", "operation": "third"}))
    assert again == r
    assert lab.count("Executor") == 2


def test_approval_and_environment_conflict_fails_before_dispatch(lab):
    r = lab.run()
    retry = lab.start.model_copy(update={"resource": "unapproved", "operation": "reassign"})
    with pytest.raises(Stop):
        lab.unit.start(retry)
    assert lab.run() == r and lab.count("Executor") == 1


def test_only_confirmed_grant_is_accepted(lab):
    lab.registry.permits = lambda req: "yes"
    assert lab.run().state == "held" and not lab.calls


def test_if10_invalidate_after_receipt_does_not_delete_snapshot(lab):
    candidate = lab.run()
    ack = lab.unit.control(lab.command("receive", candidate))
    revoked = lab.unit.control(lab.command("invalidate", ack, "change"))
    assert revoked.state == "invalidated" and not revoked.outputs
    assert lab.unit.evidence(candidate.evidence_ref)["candidate"] == candidate.reference
    assert lab.restart().state == "invalidated"


def test_revision_requires_start_bound_to_original_history(lab):
    issue(lab)
    lab.need["f1"] = "necessary"
    r = lab.run()
    invalid = lab.unit.control(lab.command("invalidate", r))
    old = lab.registry.plan
    lab.registry.plan = old.model_copy(update={
        "target": old.target.model_copy(update={"revision": "new", "approval": "changed"})})
    with pytest.raises(Stop):
        lab.unit.start(lab.start.model_copy(update={"operation": "new", "continuation": invalid.reference}))
    assert lab.history()["state"] == "invalidated"
