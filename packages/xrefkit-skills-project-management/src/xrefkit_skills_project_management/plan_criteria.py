"""Resolve stakeholder criteria from existing process and schedule histories."""

from dataclasses import asdict, dataclass
from pathlib import Path
import re

from .schedule import _fields, _refs, _require, _text, read_history


@dataclass(frozen=True)
class CriterionRef:
    plan_id: str
    revision: str
    criterion_id: str

    def __post_init__(self):
        for key, value in asdict(self).items():
            _text(value, key)


@dataclass(frozen=True)
class ApprovedCriterion:
    reference: CriterionRef
    statement: str
    required_stages: tuple[str, ...]
    required_targets: tuple[dict, ...]
    own_targets: tuple[dict, ...]
    authority: str
    plan_sha256: str
    parent: CriterionRef | None = None


def validate_criteria(plan, *, detail=False):
    """Validate draft criteria; approval derives only from the plan's history."""
    if "evaluation_target" in plan:
        _text(plan["evaluation_target"], "evaluation target")
    if "evaluation_criteria" not in plan:
        return
    _text(plan.get("evaluation_target"), "evaluation target for structured plan")
    rows = plan["evaluation_criteria"]
    _require(isinstance(rows, list) and rows, "evaluation_criteria must be a nonempty list")
    seen = set()
    requirements = {} if detail else {row["id"]: row for row in plan["requirements"]}
    for row in rows:
        fields = ("criterion_id", "requirement_id", "target", "statement", "reason",
                  "verification", "authority")
        _fields(row, (*fields, "required_stages", "required_targets", *(("parent",) if detail else ())), ("viewpoint_ids",))
        for field in fields:
            _text(row[field], field)
        _refs(row["required_stages"], "required stages")
        _require(row["required_stages"] and len(set(row["required_stages"])) == len(row["required_stages"]),
                 "required stages must be nonempty and distinct")
        targets = row["required_targets"]
        _require(isinstance(targets, list) and targets, "record all required verification targets")
        keys = set()
        for target in targets:
            _fields(target, ("stage", "target_id"), ("revision", "sha256", "checklist_sha256"))
            for field, value in target.items():
                _text(value, field)
                if "sha256" in field:
                    _require(re.fullmatch("[a-f0-9]{64}", value), "invalid target digest")
            key = (target["stage"], target["target_id"])
            _require(key not in keys, "duplicate verification target")
            keys.add(key)
        _require({stage for stage, _ in keys} == set(row["required_stages"]),
                 "expected targets must cover exactly the required stages")
        if "viewpoint_ids" in row:
            _refs(row["viewpoint_ids"], "viewpoint IDs")
        cid = row["criterion_id"]
        _require(cid not in seen, "duplicate criterion_id")
        seen.add(cid)
        if detail:
            _fields(row["parent"], ("plan_id", "revision", "criterion_id"))
            CriterionRef(**row["parent"])
        else:
            requirement = requirements.get(row["requirement_id"])
            _require(requirement is not None, "unknown criterion requirement")
            _require("acceptance" not in requirement, "linked requirement acceptance derives from plan criteria")
            _require(row["authority"] in {item["id"] for item in plan["stakeholders"]},
                     "unknown criterion decision authority")


def _criterion(plan, ref):
    row = next((row for row in plan.get("evaluation_criteria", [])
                if row["criterion_id"] == ref.criterion_id), None)
    _require(row is not None, "criterion missing from referenced plan")
    return row


def _process_row(plans, approved, current, ref, *, historical):
    _require(ref.revision in approved, "criterion requires an approved process revision")
    plan = plans[ref.revision]
    _require(plan["project"] == ref.plan_id, "criterion belongs to a different project")
    row = _criterion(plan, ref)
    if not historical:
        _require(ref.revision == current, "stale process criterion reference")
    return row


def check_parents(root, detail):
    """Called under the schedule writer lock before approving a detail revision."""
    from . import process

    events = process._events(root)
    plans, current, _, _ = process._replay(events)
    for row in detail["evaluation_criteria"]:
        ref = CriterionRef(**row["parent"])
        _require(current is not None, "detail criteria require an approved parent plan")
        _require(row["authority"] in {s["id"] for s in plans[current]["stakeholders"]},
                 "detail criterion needs a declared stakeholder authority")
        parent = _process_row(plans, {current}, current, ref, historical=False)
        _require(parent["requirement_id"] == row["requirement_id"], "detail requirement differs from parent")


def resolve_approved(root, references, *, historical=False):
    """Read canonical statements. Historical mode is for evidence replay only."""
    from . import process

    root = Path(root)
    references = tuple(references)
    events = process._events(root)
    plans, current, _, _ = process._replay(events)
    approved = {event["value"]["plan_hash"] for event in events if event["operation"] == "approve"}
    history = read_history(root)
    entries = {(entry["plan"], str(entry["revision"])): entry for entry in history["entries"]
               if entry["type"] == "revision" and entry["approval"]["status"] == "approved"}
    results = []
    for ref in references:
        _require(isinstance(ref, CriterionRef), "criterion reference required")
        if current is not None and ref.plan_id == plans[current]["project"]:
            row = _process_row(plans, approved, current, ref, historical=historical)
            digest = current if not historical else ref.revision
            parent = None
            statement = row["statement"]
            targets = row["required_targets"]
            stages = row["required_stages"]
        else:
            entry = entries.get((ref.plan_id, ref.revision))
            _require(entry is not None, "missing approved detail revision")
            if not historical:
                _require(history["approved"].get(ref.plan_id) == entry["source"], "stale detail criterion reference")
            digest = entry["plan_hash"]
            row = _criterion(process._read(root / entry["source"])["plan"], ref)
            parent = CriterionRef(**row["parent"])
            basis = _process_row(plans, approved, current, parent, historical=True)
            if not historical:
                _require(_criterion(plans[current], parent) == basis, "approved parent criterion changed")
            statement = basis["statement"] + "\n" + row["statement"]
            targets = [*basis["required_targets"], *row["required_targets"]]
            stages = [*basis["required_stages"], *row["required_stages"]]
        results.append(ApprovedCriterion(ref, statement, tuple(dict.fromkeys(stages)), tuple(targets),
                                         tuple(row["required_targets"]), row["authority"], digest, parent))
    _require(len(set(references)) == len(results), "duplicate criterion reference")
    return tuple(results)


def _evaluation_runtime():
    """Keep legacy plans usable with an older Core and flag a missing optional feature."""
    try:
        from xrefkit.evaluation_criteria import summarize
        from xrefkit.evaluation_lifecycle import EvaluationHistory
    except ImportError as exc:
        raise ValueError("structured evaluation criteria require a matching XRefKit Core "
                         "with evaluation derivation and lifecycle support") from exc
    if not hasattr(EvaluationHistory, "current_evaluation"):
        raise ValueError("structured evaluation criteria require XRefKit Core with current evaluation readback")
    return EvaluationHistory, summarize


def check_plan_start(root, plan):
    """At the first PM save, check that the run recorded starting this plan."""
    EvaluationHistory, _ = _evaluation_runtime()

    events = EvaluationHistory(root, plan["evaluation_target"]).events()
    start = next((e["artifact"] for e in events if e["operation"] == "start"), None)
    _require(start and (start["initial_checklist"] or start["late_reason"]),
             "record the plan checklist and drafting start or its late-generation reason before saving")
    if start["initial_checklist"]:
        checklist = next(e["artifact"] for e in events if e["operation"] == "checklist")
        stage = "overall_plan" if "project" in plan else "individual_plan"
        plan_id = plan["project"] if "project" in plan else f"{plan['kind']}/{plan['plan_id']}"
        _require(checklist["plan"]["plan_id"] == plan_id and checklist["stage"] == stage,
                 "initial checklist belongs to another plan or stage")


def check_plan_evaluation(root, plan, revision):
    from . import process
    EvaluationHistory, _ = _evaluation_runtime()

    history = EvaluationHistory(root, _text(plan.get("evaluation_target"), "plan evaluation target"))
    evaluation, frozen = history.current_evaluation()
    stage = "overall_plan" if "project" in plan else "individual_plan"
    plan_id = plan["project"] if "project" in plan else f"{plan['kind']}/{plan['plan_id']}"
    _require(evaluation["plan"]["plan_id"] == plan_id and evaluation["stage"] == stage
             and evaluation["target"]["revision"] == revision
             and process._read(frozen) == plan, "plan evaluation must match proposal, stage and revision")
    expected = {row["criterion_id"] for row in plan.get("evaluation_criteria", ())}
    covered = {key for row in evaluation["results"] if row["required"] for key in row["criterion_ids"]}
    _require(expected <= covered, "plan evaluation lacks mandatory coverage of plan criteria")
    _require(evaluation["results"] and any(r["required"] for r in evaluation["results"])
             and not evaluation["unresolved"] and all(r["status"] == "PASS" for r in evaluation["results"]),
             "resolve plan evaluation findings before approval")


def _linked_children(root, parent):
    from . import process

    master = process.current(root)["plan"]
    refs, gaps = [], []
    history = read_history(root)
    for link in master["detail_plans"]:
        pinned = process._read(Path(root) / link["source"])
        key = pinned["record"]["plan"]
        current = history["approved"][key]
        document = process._read(Path(root) / current)
        for row in document["plan"].get("evaluation_criteria", ()):
            inherited = CriterionRef(**row["parent"])
            if (inherited.plan_id, inherited.criterion_id) == (parent.reference.plan_id, parent.reference.criterion_id):
                refs.append(CriterionRef(key, str(document["record"]["revision"]), row["criterion_id"]))
        if current != link["source"] and any(
                c["parent"]["criterion_id"] == parent.reference.criterion_id
                for doc in (pinned, document) for c in doc["plan"].get("evaluation_criteria", ())):
            gaps.append(f"{key}: approved detail revision differs from master reference")
    return resolve_approved(root, refs), gaps


def criteria_report(root, references):
    """Derive the complete target inventory from approved plans and their linked details."""
    EvaluationHistory, summarize = _evaluation_runtime()

    criteria, sources, rows = [], [], []
    resolved = resolve_approved(root, references)
    evaluations = {}

    def current(target_id):
        if target_id not in evaluations:
            history = EvaluationHistory(root, target_id)
            events = history.events()
            result = None
            if events and events[-1]["operation"] == "evaluate":
                result, _ = history.current_evaluation()
            evaluations[target_id] = result
        return evaluations[target_id]

    for owner in resolved:
        if owner.parent is None:
            linked, initial_gaps = _linked_children(root, owner)
            obligations = [owner, *linked]
        else:
            from . import process
            current_revision = process.current(root)["plan_hash"]
            current_parent = CriterionRef(owner.parent.plan_id, current_revision, owner.parent.criterion_id)
            obligations = [resolve_approved(root, [current_parent])[0], owner]
            initial_gaps = []
        ref = asdict(owner.reference)
        sources.append({"id": owner.reference.criterion_id, "statement": owner.statement,
                        "source": {"id": ref["plan_id"], "revision": ref["revision"], "sha256": owner.plan_sha256}})
        targets, checks, evidence = [], [], []
        risks, gaps, statuses = set(), set(initial_gaps), set()
        for obligation in obligations:
            for target in obligation.own_targets:
                if target not in targets:
                    targets.append(target)
            expected = {**asdict(obligation.reference),
                        "required_stages": sorted({t["stage"] for t in obligation.own_targets}),
                        "required_targets": list(obligation.own_targets)}
            inputs = []
            for target in obligation.own_targets:
                result = current(target["target_id"])
                if result is not None and result not in inputs:
                    inputs.append(result)
            match, = summarize([expected], inputs)["rows"]
            statuses.add(match["status"])
            checks.extend({**item, "basis": asdict(obligation.reference)} for item in match["checks"])
            evidence.extend(item for item in match["evidence"] if item not in evidence)
            gaps.update(f"{obligation.reference.criterion_id}: {gap}" for gap in match["unresolved"])
            risks.update(match["risks"])
        stages = sorted({t["stage"] for t in targets})
        criteria.append({**ref, "required_stages": stages, "required_targets": targets})
        status = "FAIL" if "FAIL" in statuses else "UNKNOWN" if gaps or "UNKNOWN" in statuses else "PASS"
        rows.append({**ref, "statement": owner.statement, "authority": owner.authority, "status": status, "required_stages": stages,
                     "required_targets": targets, "checks": checks, "evidence": evidence,
                     "unresolved": sorted(gaps), "risks": sorted(risks)})
    return {"criteria": criteria, "approved_criteria": sources, "rows": rows}
