"""T02–T09. Business evaluations belong to roles; control only compares records."""
from __future__ import annotations

import json

from .contract import (
    Artifact, Classification, Evaluation, Order, Plan, Receipt,
    Submission, SubmissionItem, Task, fingerprint,
)


class Stop(Exception):
    """An anticipated contract violation or a required human decision."""


def require(condition, reason):
    if not condition:
        raise Stop(reason)


def workload(p: Plan):
    # Derive obligations from the approval, never from the replies received.
    yield "Executor", None, p.executor
    for role in ("Checker", "Reviewer"):
        for key, axis in p.axes.items():
            yield role, key, axis.checker if role == "Checker" else axis.reviewer


def new_round(p: Plan, state: dict, order: dict | None = None):
    version = str(len(state["rounds"]) + 1)
    state["rounds"].append({
        "version": version, "order": order, "records": {},
        "required": [[role, key] for role, key, _ in workload(p)],
    })


def visible(records, allowed):
    return {key: value for key, value in records.items() if key in allowed}


def make_task(p: Plan, state, role, axis, assignment) -> Task:
    current = state["rounds"][-1]
    version = current["version"]
    if role == "Independent":
        # No artifact handles, executor context or earlier submissions.
        payload = {"policy": p.policy, "findings": current["findings"]}
    else:
        payload = {"inputs": visible(state["start"]["inputs"], assignment.read)}
        if role == "Executor":
            payload.update(outputs=p.model_dump(mode="json")["outputs"], order=current["order"],
                           purpose=p.purpose, allowed_results=list(p.public_results))
            if current["order"]:
                payload["previous"] = state["rounds"][-2]["outputs"]
        else:
            spec = p.axes[axis]
            payload.update(criterion=spec.criterion, revision=spec.revision,
                           timing=spec.timing, scope=list(spec.scope),
                           outputs=visible(current["outputs"], assignment.read))
            if role == "Reviewer":
                payload["checks"] = current["checks"][axis]
    identity = [p.target.model_dump(), state["start"]["launch"], version, role, axis, payload]
    return Task(id=fingerprint(identity), role=role, axis=axis, submission=version,
                assignment=assignment, payload=payload)


def validate_receipt(task: Task, receipt: Receipt, contexts):
    require(receipt.task_id == task.id and receipt.delivered_digest == fingerprint(task),
            "wrong task, version or delivered criteria")
    require(receipt.actual == task.assignment, "role or environment changed")
    require(receipt.started <= receipt.ended, "reversed execution interval")
    require(set(task.assignment.required_evidence) <= receipt.evidence.keys(),
            "missing required evidence")
    if task.role == "Independent":
        require(receipt.context not in contexts, "shared independent context")
    result = receipt.result
    if task.role == "Executor":
        require(isinstance(result, Submission), "submission not established")
    elif task.role == "Independent":
        require(isinstance(result, Classification), "classification not established")
    else:
        require(isinstance(result, Evaluation) and not result.uncovered, "unevaluated scope")
        require(all(f.artifact in task.payload["scope"] for f in result.findings),
                "finding outside axis")


def accept_submission(p, state, result: Submission):
    current = state["rounds"][-1]
    outputs = result.outputs
    require(outputs.keys() <= p.outputs.keys(), "undeclared output")
    for name, item in outputs.items():
        expected = p.outputs[name]
        require(item.id == name and item.format == expected.format, "output binding mismatch")
        require(item.origin in expected.origins, "unauthorized reuse or generation")
    order = current["order"]
    if order:
        before = state["rounds"][-2]["outputs"]
        changed = {k for k in outputs if k not in before or outputs[k].digest != before[k]["digest"]}
        require(changed, "no effective change")
        require(all(name not in before or outputs[name].version != before[name]["version"]
                    for name in changed), "modified artifact retained its old version")
        if order["kind"] == "repair":
            require(changed <= set(order["targets"]), "write outside repair scope")
            require(set(result.changes) == {item["id"] for item in order["findings"]},
                    "missing or extra correction response")
        else:
            require(changed <= set(order["targets"]), "supplement changed existing output")
    current["outputs"] = result.model_dump(mode="json")["outputs"]
    current["business_result"] = result.business_result
    current["checks"] = {}


def return_to_executor(p, state, kind, targets, findings):
    current = state["rounds"][-1]
    require(state["used"][kind] == 0, kind + " exhausted")
    limit = p.repair_limit if kind == "repair" else p.supplement_limit
    require(limit == 1, kind + " prohibited")
    order = {
        "kind": kind, "submission": current["version"], "targets": sorted(targets),
        "target_versions": {k: v["version"] for k, v in current["outputs"].items() if k in targets},
        "findings": findings, "prohibited": list(p.prohibited),
        "scope": visible(p.repair_scope, targets) if kind == "repair" else {},
    }
    order["id"] = fingerprint([state["start"]["target"], order])
    order = Order.model_validate_json(json.dumps(order)).model_dump(mode="json")
    # Saved in the same transaction, before any external notification.
    state["used"][kind] += 1
    new_round(p, state, order)


def apply_decisions(p, state, result: Classification):
    current = state["rounds"][-1]
    findings = current["findings"]
    decisions = {d.finding_id: d for d in result.decisions}
    require(len(decisions) == len(result.decisions) and decisions.keys() == findings.keys(),
            "incomplete or duplicate classification")
    for key, d in decisions.items():
        require(set(d.references) <= p.policy.keys() | {key}, "unavailable policy evidence")
    current["classification"] = result.model_dump(mode="json")
    permitted = []
    blocked = []
    for key, finding in findings.items():
        decision = decisions[key]
        if (decision.policy_need != "unnecessary"
                or finding["action"] != p.repair_scope.get(finding["artifact"])
                or finding["action"] in p.prohibited):
            blocked.append(key)
        else:
            permitted.append(finding)
    if blocked:
        state["unresolved"] = sorted(set(state["unresolved"]) | set(blocked))
        # A partial return must be explicitly separable under the approved plan.
        held_outputs = {findings[key]["artifact"] for key in blocked}
        require(p.allow_partial and permitted and
                all(f["artifact"] not in held_outputs for f in permitted), "policy or authority hold")
    targets = {f["artifact"] for f in permitted}
    return_to_executor(p, state, "repair", targets, permitted)


def advance(p: Plan, state: dict) -> Task | None:
    """Return exactly the next authorized dispatch, or persist a terminal outcome."""
    current = state["rounds"][-1]
    records = current["records"]
    observations = []
    expected = [[r, axis] for r, axis, _ in workload(p)]
    require(expected == current["required"], "mandatory distribution differs from approval")
    for role, axis, assignment in workload(p):
        task = make_task(p, state, role, axis, assignment)
        if task.id not in records:
            return task
        receipt = Receipt.model_validate_json(records[task.id])
        validate_receipt(task, receipt, [])
        result = receipt.result
        if role == "Executor":
            if "outputs" not in current:
                accept_submission(p, state, result)
            present = current["outputs"].keys()
            missing = sorted(p.outputs.keys() - present)
            current["inventory"] = {
                "owner": "Checker", "submission": current["version"], "source": task.id,
                "expected": sorted(p.outputs), "present": sorted(present), "missing": missing,
                "observed": {key: item["digest"] for key, item in current["outputs"].items()},
            }
            if missing:
                # Mandatory inventory is the Checker's first deterministic operation.
                return_to_executor(p, state, "supplement", missing, [])
                return None
        else:
            if role == "Checker":
                current["checks"][axis] = result.model_dump(mode="json")
            observations.append((task, result))
    # Keep an independent gate even if a faulty work list omitted a reviewer before dispatch.
    required = {(role, key) for role in ("Checker", "Reviewer") for key in p.axes}
    require({(t.role, t.axis) for t, _ in observations} == required
            and len(observations) == len(required)
            and len(records.keys() & {t.id for t, _ in observations}) == len(required),
            "mandatory evaluation missing")
    findings = {}
    for task, result in observations:
        for issue in result.findings:
            require(issue.id not in findings, "ambiguous finding ID")
            findings[issue.id] = {**issue.model_dump(), "axis": task.axis, "role": task.role,
                                  "task_id": task.id, "submission": task.submission,
                                  "criterion": p.axes[task.axis].criterion,
                                  "version": current["outputs"][issue.artifact]["version"]}
    current["findings"] = findings
    current["aggregate"] = {"records": [task.id for task, _ in observations],
                            "count": len(findings), "submission": current["version"],
                            "evidence": {task.id: fingerprint(Receipt.model_validate_json(records[task.id]))
                                         for task, _ in observations}}
    if findings:
        task = make_task(p, state, "Independent", None, p.independent)
        if task.id not in records:
            return task
        receipt = Receipt.model_validate_json(records[task.id])
        contexts = {Receipt.model_validate_json(r).context for prior in state["rounds"]
                    for k, r in prior["records"].items() if k != task.id}
        validate_receipt(task, receipt, contexts)
        apply_decisions(p, state, receipt.result)
        return None
    current["independent_skip"] = "complete same-version results; zero findings"
    require(all(r.passed for _, r in observations), "mandatory rejection without findings")
    require(not state["unresolved"], "unresolved human decision")
    require(current["business_result"] in p.public_results, "undeclared business result")
    state["state"] = "candidate"
    state["candidate"] = fingerprint([state["start"], current, state["used"]])


def public_outputs(current):
    return {key: Artifact.model_validate({f: value[f] for f in Artifact.model_fields})
            for key, value in current["outputs"].items()}
