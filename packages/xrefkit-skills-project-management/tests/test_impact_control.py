"""Offline contracts for impact assessment, resumption and investigation."""

import ast
from copy import deepcopy
import inspect
import time
from unittest.mock import Mock, call, sentinel

import pytest

from xrefkit_skills_project_management import design_review, impact_control, schedule


@pytest.fixture(autouse=True)
def no_schedule_writes_or_sleep(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Impact checks must not persist a schedule or sleep")

    for name, value in list(vars(impact_control).items()):
        if value is time.sleep or value is schedule.save:
            monkeypatch.setattr(impact_control, name, forbidden)
    monkeypatch.setattr(schedule, "save", forbidden)
    monkeypatch.setattr(time, "sleep", forbidden)


def repeat(function, *args, **kwargs):
    original = deepcopy((args, kwargs))
    first = function(*args, **kwargs)
    assert (args, kwargs) == original
    expected = deepcopy(first)
    second = function(*args, **kwargs)
    assert (args, kwargs) == original
    assert first == second == expected
    assert type(first) is type(second)
    return first


def spy_on_helper(monkeypatch, caller, name, result):
    original = getattr(impact_control, name)
    spy = Mock(return_value=result)
    # Cover both module-qualified calls and directly imported aliases.
    for alias, value in list(vars(caller).items()):
        if value is original:
            monkeypatch.setattr(caller, alias, spy)
    monkeypatch.setattr(impact_control, name, spy)
    return spy


def test_independent_imports():
    for node in ast.walk(ast.parse(inspect.getsource(impact_control))):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [alias.name for alias in node.names]
            if isinstance(node, ast.ImportFrom) and node.module:
                names.append(node.module)
            for name in names:
                assert "brownfield" not in name.lower()
                assert {"schedule", "design_review"}.isdisjoint(name.split("."))


XID = {task: f"{number:012X}" for number, task in enumerate("ABCDEFGH", 1)}
LOW, HIGH = "AAAAAAAAAAAA", "FFFFFFFFFFFF"


@pytest.fixture
def plan():
    parents = {"B": "A", "D": "A", "C": "BD"}
    return {
        "schema_version": 1, "plan_id": "release", "kind": "execution",
        "start": "2026-01-05", "rules_ref": "rules",
        "calendar": {"working_weekdays": [0, 1, 2, 3, 4], "holidays": []},
        "tasks": [
            {
                "id": task, "label": task, "duration": 1, "work_ref": f"work/{task}",
                "requirement_xids": [XID[task]], "evidence_refs": [],
                "decision_refs": [], "hold_refs": [],
                "depends_on": [
                    {"task": parent, "type": "FS", "lag": 0}
                    for parent in parents.get(task, "")
                ],
            }
            for task in reversed(XID)
        ],
    }


@pytest.fixture
def notice():
    return {
        "schema": "brownfield.change_impact/v1", "notification_id": "change-2",
        "source_revision": 2, "previous_revision": 1, "reason": "scope changed",
        "affected_task_ids": ["Z", "A", "Y", "Z", "A"],
        "requirement_xids": [HIGH, XID["E"], HIGH],
        "evidence_refs": ["e2", "e1"], "decision_refs": ["d1"],
        "approval_refs": ["prior"], "changes": [],
        "decision_activities": [{
            "id": "investigate", "owner": "analyst", "status": "proposed",
            "requirement_xids": [XID["F"], LOW, HIGH], "knowledge_requirement_id": "k1",
            "question": "Which interface?", "method": "inspect",
            "expected_evidence": "report", "decision_ref": "pending",
            "evidence_refs": ["report-2", "report-1"], "decision_refs": ["d2"],
        }],
        "holds": [{
            "id": "pause", "owner": "lead", "status": "open",
            "requirement_xids": [LOW, XID["G"]], "reason": "pending investigation",
            "next_action": "review", "resolution_point": "signoff",
            "evidence_refs": ["review-1"], "decision_refs": ["d3"],
        }],
    }


def test_schedule_validates_then_delegates(monkeypatch, plan, notice):
    events = Mock()
    tasks, order, _ = schedule.validate_plan(plan)
    for name in ("validate_plan", "validate_impact_notification"):
        spy = Mock(wraps=getattr(schedule, name))
        events.attach_mock(spy, name)
        monkeypatch.setattr(schedule, name, spy)
    helper = spy_on_helper(monkeypatch, schedule, "assess_impact", sentinel.result)
    events.attach_mock(helper, "assess")
    assert schedule.assess_impact(plan, notice) is sentinel.result
    assert events.mock_calls == [
        call.validate_plan(plan),
        call.validate_impact_notification(notice),
        call.assess(plan, notice, tasks=tasks, order=order),
    ]


@pytest.mark.parametrize("invalid", [
    "cycle", "extra", "schema", "xid", "reversed", "approved", "resolved",
])
def test_rejected_before_delegation(monkeypatch, plan, notice, invalid):
    helper = spy_on_helper(monkeypatch, schedule, "assess_impact", sentinel.result)
    if invalid == "cycle":
        plan["tasks"][-1]["depends_on"].append({"task": "C", "type": "FS", "lag": 0})
    elif invalid == "approved":
        notice["decision_activities"][0]["status"] = "approved"
    elif invalid == "resolved":
        notice["holds"][0]["status"] = "resolved"
    else:
        notice.update({
            "extra": {"unexpected": True},
            "schema": {"schema": "brownfield.change_impact/v2"},
            "xid": {"requirement_xids": ["GGGGGGGGGGGG"]},
            "reversed": {"previous_revision": 3},
        }[invalid])
    with pytest.raises(schedule.ScheduleError):
        schedule.assess_impact(plan, notice)
    helper.assert_not_called()


@pytest.mark.parametrize("case,direct,dependent", [
    ("diamond", "AEFG", "BCD"),
    ("also-B", "ABEFG", "CD"),
    ("unmapped", "", ""),
    ("empty", "", ""),
])
def test_assessment(plan, notice, case, direct, dependent):
    if case == "also-B":
        notice["affected_task_ids"].append("B")
    elif case in ("unmapped", "empty"):
        notice.update(
            affected_task_ids=["Z", "Y", "Z"] if case == "unmapped" else [],
            requirement_xids=[HIGH, LOW, HIGH] if case == "unmapped" else [],
            decision_activities=[], holds=[],
        )
    tasks, order, _ = schedule.validate_plan(plan)
    schedule.validate_impact_notification(notice)
    expected = {
        "schema": "project_management.impact_assessment/v1",
        "notification_id": "change-2", "plan_id": "release", "kind": "execution",
        "direct_tasks": list(direct), "dependent_tasks": list(dependent),
        "unmapped_task_ids": [] if case == "empty" else ["Y", "Z"],
        "unmapped_requirement_xids": [] if case == "empty" else [LOW, HIGH],
        "decision_activities": deepcopy(notice["decision_activities"]),
        "holds": deepcopy(notice["holds"]), "reason": "scope changed",
        "evidence_refs": ["e2", "e1"], "decision_refs": ["d1"], "approval_refs": ["prior"],
        "schedule_changed": False, "readiness": "not_evaluated",
        "next_action": (
            "Route Decision investigation and affected Execution Holds to their owners; "
            "approve a plan revision before changing the authorized schedule."
        ),
    }
    for function, kwargs in [
        (impact_control.assess_impact, {"tasks": tasks, "order": order}),
        (schedule.assess_impact, {}),
    ]:
        result = repeat(function, plan, notice, **kwargs)
        assert result == expected
        assert result["schedule_changed"] is False


LEGACY = {
    "verified_current_design": "current_design",
    "verified_required_approval": "required_approval",
    "impact_reviewed": "impact_review",
    "acceptance_current": "current_acceptance",
    "hold_resolved": "hold_resolution",
    "work_start_authorized": "work_start_authority",
}


def test_review_delegates_required_keywords(monkeypatch):
    parameters = inspect.signature(design_review.resume_blockers).parameters
    assert parameters.keys() == LEGACY.keys()
    for param in parameters.values():
        assert param.kind is inspect.Parameter.KEYWORD_ONLY
        assert param.default is inspect.Parameter.empty
    helper = spy_on_helper(monkeypatch, design_review, "state_blockers", sentinel.result)
    values = dict(zip(LEGACY, [True, False, None, 1, "yes", "pending"]))
    assert design_review.resume_blockers(**values) is sentinel.result
    helper.assert_called_once_with(dict(zip(LEGACY.values(), values.values())))


@pytest.mark.parametrize("updates,expected", [
    ({}, ()),
    *(({key: False}, (label,)) for key, label in LEGACY.items()),
    (dict(zip(LEGACY, [False, None, 1, "yes", False, None])), tuple(LEGACY.values())),
])
def test_review_blockers(updates, expected):
    values = dict.fromkeys(LEGACY, True) | updates
    checks = {label: values[key] for key, label in LEGACY.items()}
    assert repeat(impact_control.state_blockers, checks) == expected
    assert repeat(design_review.resume_blockers, **values) == expected


def test_state_blockers_follow_arbitrary_insertion_order():
    checks = {"z": 1, "ok": True, "b": None, "a": "yes"}
    assert repeat(impact_control.state_blockers, checks) == ("z", "b", "a")


READY = {
    "expected_version": "v2", "current_version": "v2", "evidence_refs": ["report"],
    "approval_verified": True, "holds_resolved": True, "external_outcome_known": True,
}
FLAGS = {
    "approval_verified": "approval",
    "holds_resolved": "holds",
    "external_outcome_known": "external_outcome",
}
ALL_BLOCKERS = ("version", "evidence", "approval", "holds", "external_outcome")


@pytest.mark.parametrize("updates,expected", [
    ({}, ()),
    ({"current_version": "v1"}, ("version",)),
    *[({"expected_version": value, "current_version": value}, ("version",))
      for value in (None, "", "  ", 1)],
    *[({key: value}, ("version",)) for key in ("expected_version", "current_version")
      for value in (None, " ")],
    *[({"evidence_refs": value}, ("evidence",))
      for value in (None, [], "ref", ("ref",), {"ref": 1}, [""], ["ok", " "], [1], [None])],
    *[({key: value}, (label,)) for key, label in FLAGS.items()
      for value in (None, False, 1, "yes")],
    (dict.fromkeys(READY), ALL_BLOCKERS),
    (dict(current_version="v1", evidence_refs=[" "], approval_verified=1,
          holds_resolved=False, external_outcome_known="unknown"), ALL_BLOCKERS),
])
def test_resumption(updates, expected):
    assert repeat(impact_control.resumption_blockers, **(READY | updates)) == expected


INITIAL = {
    "attempts_used": 0, "execution_seconds": 0, "new_information": False,
    "external_outcome_known": True, "waiting_for_human": False,
}


@pytest.mark.parametrize("attempts,fresh,allowed", [
    (0, False, True), (0, True, True),
    (1, False, False), (1, True, True),
    (2, False, False), (2, True, True),
    (3, True, False), (4, True, False),
])
def test_attempt_limit(attempts, fresh, allowed):
    args = dict(INITIAL, attempts_used=attempts, new_information=fresh)
    assert repeat(impact_control.can_investigate, **args) is allowed


@pytest.mark.parametrize("attempts", [0, 2])
@pytest.mark.parametrize("seconds,allowed", [(899.9, True), (900, False), (901, False)])
def test_execution_limit(attempts, seconds, allowed):
    args = dict(INITIAL, attempts_used=attempts, execution_seconds=seconds, new_information=True)
    assert repeat(impact_control.can_investigate, **args) is allowed


@pytest.mark.parametrize("attempts", [0, 1])
@pytest.mark.parametrize("blocked", [{"external_outcome_known": False}, {"waiting_for_human": True}])
def test_unknown_outcome_or_active_wait(attempts, blocked):
    args = dict(INITIAL, attempts_used=attempts, new_information=True, **blocked)
    assert repeat(impact_control.can_investigate, **args) is False


@pytest.mark.parametrize("field,value", [
    *[(key, value) for key in ("attempts_used", "execution_seconds")
      for value in (-1, True, False, "1", None, float("nan"), float("inf"), float("-inf"))],
    ("attempts_used", 1.0), ("attempts_used", 1.5),
    *[(key, value) for key in ("new_information", "external_outcome_known", "waiting_for_human")
      for value in (None, 0, 1, "yes")],
])
def test_invalid_investigation_inputs(field, value):
    args = dict(INITIAL, new_information=True)
    args[field] = value
    assert repeat(impact_control.can_investigate, **args) is False


def test_interleaved_caller_totals():
    first = dict(INITIAL, attempts_used=2, execution_seconds=899.9, new_information=True)
    other = dict(INITIAL, attempts_used=1, execution_seconds=20, new_information=True)
    for totals, allowed in [
        (first, True), (other, True),
        (dict(first, attempts_used=3), False), (other, True),
        (dict(other, execution_seconds=900), False), (INITIAL, True),
    ]:
        assert repeat(impact_control.can_investigate, **totals) is allowed
