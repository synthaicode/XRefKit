"""Pure impact assessment, resumption checks and investigation limits."""

from collections.abc import Mapping, Sequence
from typing import Any


def assess_impact(
    plan: Mapping[str, Any],
    notification: Mapping[str, Any],
    tasks: Mapping[str, Mapping[str, Any]],
    order: Sequence[str],
) -> dict[str, Any]:
    """Assess validated inputs with tasks in dependency order."""
    refs = set(notification["requirement_xids"])
    for item in notification["decision_activities"] + notification["holds"]:
        refs.update(item["requirement_xids"])
    explicit = set(notification["affected_task_ids"])
    direct = {
        tid for tid, task in tasks.items()
        if tid in explicit or refs.intersection(task["requirement_xids"])
    }
    affected = set(direct)
    for tid in order:
        if any(dep["task"] in affected for dep in tasks[tid]["depends_on"]):
            affected.add(tid)
    matched_refs = {ref for task in tasks.values() for ref in task["requirement_xids"] if ref in refs}
    return {
        "schema": "project_management.impact_assessment/v1",
        "notification_id": notification["notification_id"],
        "plan_id": plan["plan_id"],
        "kind": plan["kind"],
        "direct_tasks": sorted(direct),
        "dependent_tasks": sorted(affected - direct),
        "unmapped_task_ids": sorted(explicit - tasks.keys()),
        "unmapped_requirement_xids": sorted(refs - matched_refs),
        "decision_activities": notification["decision_activities"],
        "holds": notification["holds"],
        "reason": notification["reason"],
        "evidence_refs": notification["evidence_refs"],
        "decision_refs": notification["decision_refs"],
        "approval_refs": notification["approval_refs"],
        "schedule_changed": False,
        "readiness": "not_evaluated",
        "next_action": (
            "Route Decision investigation and affected Execution Holds to their owners; "
            "approve a plan revision before changing the authorized schedule."
        ),
    }


def state_blockers(checks: Mapping[str, object]) -> tuple[str, ...]:
    """Return unmet checks in caller order."""
    return tuple(name for name, result in checks.items() if result is not True)


def _nonblank(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def resumption_blockers(
    expected_version: str,
    current_version: str,
    evidence_refs: list[str],
    approval_verified: bool,
    holds_resolved: bool,
    external_outcome_known: bool,
) -> tuple[str, ...]:
    """Report prerequisites without granting acceptance or authorizing a retry."""
    return state_blockers({
        "version": (
            _nonblank(expected_version)
            and _nonblank(current_version)
            and expected_version == current_version
        ),
        "evidence": (
            isinstance(evidence_refs, list)
            and bool(evidence_refs)
            and all(_nonblank(ref) for ref in evidence_refs)
        ),
        "approval": approval_verified,
        "holds": holds_resolved,
        "external_outcome": external_outcome_known,
    })


def remaining_execution_seconds(execution_seconds: float) -> float:
    """Return the caller's execution budget, excluding time spent waiting for humans."""
    if type(execution_seconds) in (int, float) and 0 <= execution_seconds < 900:
        return 900.0 - execution_seconds
    return 0.0


def can_investigate(
    attempts_used: int,
    execution_seconds: float,
    new_information: bool,
    external_outcome_known: bool,
    waiting_for_human: bool,
) -> bool:
    """Check caller totals for one question, request revision and impact item.

    Count the first attempt. The caller limits each attempt to the remaining
    execution seconds and accounts for actual execution across attempts.
    """
    return (
        type(attempts_used) is int
        and 0 <= attempts_used < 3
        and remaining_execution_seconds(execution_seconds) > 0
        and isinstance(new_information, bool)
        and (attempts_used == 0 or new_information)
        and external_outcome_known is True
        and waiting_for_human is False
    )
