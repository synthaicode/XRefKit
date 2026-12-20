"""Deterministic admission and scope projection over JSON snapshots."""

from __future__ import annotations


def quantity(value) -> bool:
    return type(value) is int and value >= 0


def held(*reasons: str) -> dict:
    return dict(status="held", reasons=sorted(set(reasons)))


def budget_errors(snapshot: dict, work: dict, quote: dict) -> set[str]:
    """Require proven bounds and headroom in both scopes, including open holds."""
    if not isinstance(quote, dict) or not quote or not all(map(quantity, quote.values())):
        return {"quote"}
    errors = set()
    for level in (snapshot, work):
        for unit, amount in quote.items():
            remaining = level.get("totals", {}).get(unit, {}).get("remaining")
            if remaining is None or amount > remaining:
                errors.add("budget_exceeded")
    return errors


def configured(policy: dict) -> bool:
    limits = ("attempts", "retries", "lease", "warning", "stall", "freshness",
              "delegate_at", "decide_at")
    return (all(quantity(policy.get(k)) for k in limits)
            and min(policy["lease"], policy["freshness"], policy["stall"]) > 0
            and all(isinstance(policy.get(k), str) and policy[k].strip()
                    for k in ("owner", "delegate", "rules_rev"))
            and all(isinstance(policy.get(k), dict) and policy[k]
                    and all(map(quantity, policy[k].values())) for k in ("case", "work"))
            and isinstance(policy.get("retry_at"), list)
            and all(map(quantity, policy["retry_at"])))


def evaluate(snapshot: dict, request: dict, policy: dict, now: int,
             capabilities: dict, call: dict | None = None) -> dict:
    """Project offline authority, deadline, progress and budget signals without I/O.

    Validity reasons describe the proposed scope. Only blockers prevent admission.
    The optional call is the physical request after any authorized scope reduction.
    """
    work = snapshot.get("works", {}).get(request.get("work_id"), {})
    validity = work.get("validity") or {}
    knowledge = request.get("knowledge") or {}
    errors = set(work.get("holds", []))
    deadlines = []
    if not configured(policy):
        errors.add("configuration")
    else:
        last = snapshot.get("health", {}).get("last_good")
        if last is None or last > now:
            errors.add("health")
        else:
            deadlines.extend([last + policy["freshness"], now + policy["lease"]])
        if request.get("rules_rev") != policy["rules_rev"]:
            errors.add("rules_rev")
        if work.get("progress_at") is not None:
            deadlines.append(work["progress_at"] + policy["stall"])
        if call:
            attempts = {c["attempt_id"] for c in work.get("calls", [])
                        if c["status"] != "unsent"}
            if call["attempt_id"] not in attempts and len(attempts) >= policy["attempts"]:
                errors.add("attempt_limit")
            for old in work.get("calls", []):
                if (old["status"] != "unsent" and old["attempt_id"] == call["attempt_id"]
                        and old["stage"] == call["stage"]):
                    errors.add("duplicate_stage")
            errors.update(budget_errors(snapshot, work, call.get("quote")))
    if request.get("deadline") is not None:
        deadlines.append(request["deadline"])
    if deadlines and min(deadlines) <= now:
        errors.add("deadline")
    if request.get("route") != "managed" or not work:
        errors.add("authority")
    if not work.get("complete") or work.get("unresolved"):
        errors.add("reconciliation")
    for name in request.get("required", []):
        actual = capabilities.get(name)
        if (actual is not True and actual != "strict") or (
                name == "tokens" and actual != "strict"):
            errors.add("capability")
    if any(capabilities.get(k) != v for k, v in request.get("declared", {}).items()):
        errors.add("capability")
    reuse = list(validity.get("reuse", []))
    investigate = sorted(set(knowledge.get("scope", [])) - set(reuse))
    if validity.get("verdict") in ("indeterminate", "prohibited") and knowledge.get("fallback") is not True:
        investigate = []
        errors.add("knowledge")
    return dict(status="held" if errors else "allowed", blockers=sorted(errors),
                reasons=sorted(errors.union(validity.get("reasons", []))),
                next_at=min(deadlines, default=None), reuse=reuse, investigate=investigate)
