"""Optional reference contract and read-only intake for a PM decision cycle.

Adapters resolve existing artifact versions/sections; this is not a mandatory
project form or store. Identity checks do not authenticate human authority or
establish semantic sufficiency. No function writes or adopts a plan.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
from typing import Callable

from . import schedule

AREAS = (
    "scope_difference", "schedule", "cost", "roles", "quality",
    "external_commitments", "risks_issues_changes",
)
OPTION_REFS = (
    "retained_functionality", "added_connection_checks", "cost_basis",
    "schedule_effects", "evidence_refs", "decision_refs",
)


class CycleError(ValueError):
    """The optional cycle contract is structurally invalid."""


def _require(condition, message):
    if not condition:
        raise CycleError(message)


def _object(value, required, optional=()):
    _require(isinstance(value, dict), "object required")
    _require(set(required) <= value.keys(), "missing fields: " + str(sorted(set(required) - value.keys())))
    _require(not value.keys() - set(required) - set(optional), "unsupported fields: " + str(sorted(value.keys() - set(required) - set(optional))))


def _text(value, name):
    _require(isinstance(value, str) and bool(value.strip()), f"{name}: nonempty text required")


def _revision(value):
    _require(type(value) is int and value > 0, "cycle revision must be a positive integer")


def _list(value, name):
    _require(isinstance(value, list), f"{name}: list required")


def _refs(value, sources, name, nonempty=False):
    _list(value, name)
    _require(not nonempty or bool(value), f"{name}: at least one source reference required")
    for ref in value:
        _text(ref, name)
        _require(ref in sources, f"{name}: unknown source {ref}")
    _require(len(value) == len(set(value)), f"{name}: duplicate references")


def validate_cycle(cycle):
    """Validate shape and reference closure; return a detached unchanged value."""
    _object(cycle, ("schema", "cycle_id", "revision", "sources", "areas", "options", "choice_ref"))
    _require(cycle["schema"] == "project_management.decision_cycle/v1", "unsupported cycle schema")
    _text(cycle["cycle_id"], "cycle_id")
    _revision(cycle["revision"])
    sources = cycle["sources"]
    _require(isinstance(sources, dict), "sources: object required")
    for key, source in sources.items():
        _text(key, "source key")
        _object(source, ("artifact", "revision", "section", "authority", "selection", "resolver"))
        for field in ("artifact", "revision", "section", "authority", "resolver"):
            _text(source[field], field)
        _object(source["selection"], ("mode", "conditions"))
        _require(source["selection"]["mode"] in ("exact", "current"), "selection mode must be exact or current")
        conditions = source["selection"]["conditions"]
        _list(conditions, "selection conditions")
        for condition in conditions:
            _text(condition, "selection condition")
        _require(len(conditions) == len(set(conditions)), "duplicate selection conditions")
    _object(cycle["areas"], AREAS)
    for area in cycle["areas"].values():
        _object(area, ("applicability", "source_refs", "unknowns"))
        _object(area["applicability"], ("status", "reason"))
        _require(area["applicability"]["status"] in ("applicable", "not_applicable", "unknown"), "invalid area applicability")
        _text(area["applicability"]["reason"], "applicability reason")
        _refs(area["source_refs"], sources, "area source_refs")
        _list(area["unknowns"], "unknowns")
        for unknown in area["unknowns"]:
            _object(unknown, ("question", "resolver", "next_action"))
            for field in unknown:
                _text(unknown[field], field)
        if area["applicability"]["status"] == "unknown":
            _require(bool(area["unknowns"]), "unknown applicability needs a resolver and next action")
        if area["applicability"]["status"] == "applicable":
            _require(bool(area["source_refs"] or area["unknowns"]), "applicable area needs sources or an explicit unknown")
    _list(cycle["options"], "options")
    _require(bool(cycle["options"]), "at least one option required")
    seen = set()
    for option in cycle["options"]:
        _object(option, ("id", "label") + OPTION_REFS, ("schedule_comparison",))
        for field in ("id", "label"):
            _text(option[field], field)
        _require(option["id"] not in seen, "duplicate option id")
        seen.add(option["id"])
        for field in OPTION_REFS:
            _refs(option[field], sources, field, nonempty=field not in ("decision_refs", "added_connection_checks"))
        if "schedule_comparison" in option:
            comparison = option["schedule_comparison"]
            _object(comparison, ("before_ref", "after_ref"))
            _refs(list(comparison.values()), sources, "schedule_comparison")
            _require(all(ref in option["schedule_effects"] for ref in comparison.values()), "schedule comparison must use the option's schedule_effects")
    if cycle["choice_ref"] is not None:
        _refs([cycle["choice_ref"]], sources, "choice_ref")
    return deepcopy(cycle)


def option_digest(cycle, option_id):
    """Bind selected option, seven-area readback context and their selectors.

    The resolver remains responsible for retrieving the declared artifact
    revision. This digest authenticates neither external bytes nor authority.
    """
    cycle = validate_cycle(cycle)
    matches = [o for o in cycle["options"] if o["id"] == option_id]
    _require(bool(matches), "option is absent")
    option = matches[0]
    refs = {ref for field in OPTION_REFS for ref in option[field]}
    refs.update(ref for area in cycle["areas"].values() for ref in area["source_refs"])
    value = {"option": option, "areas": cycle["areas"],
             "sources": {ref: cycle["sources"][ref] for ref in sorted(refs)}}
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def _resolve(source, resolver):
    value = resolver(deepcopy(source))
    _object(value, ("artifact", "revision", "section", "authority", "current_revision", "condition_results", "content"))
    for field in ("artifact", "revision", "section", "authority"):
        _require(value[field] == source[field], f"resolved {field} does not match requested source")
    if source["selection"]["mode"] == "current":
        _text(value["current_revision"], "current_revision")
        _require(value["current_revision"] == source["revision"], "selected source revision is stale")
    elif value["current_revision"] is not None:
        _text(value["current_revision"], "current_revision")
    _require(isinstance(value["condition_results"], dict), "condition_results: object required")
    for condition in source["selection"]["conditions"]:
        _require(value["condition_results"].get(condition) == "met", f"selection condition not established: {condition}")
    return deepcopy(value)


def _choice(value, cycle):
    _object(value, ("cycle_id", "cycle_revision", "status", "option_id", "option_digest", "actor", "authority_ref", "conditions"))
    _require(value["cycle_id"] == cycle["cycle_id"], "choice belongs to another cycle")
    _revision(value["cycle_revision"])
    _require(value["cycle_revision"] == cycle["revision"], "choice belongs to another cycle revision")
    _require(value["status"] in ("adopted", "proposed", "rejected"), "invalid choice status")
    _text(value["option_id"], "option_id")
    _require(value["option_id"] in {o["id"] for o in cycle["options"]}, "choice references an absent option")
    _require(value["option_digest"] == option_digest(cycle, value["option_id"]), "choice does not match the option content and source selectors")
    _text(value["actor"], "choice actor")
    _refs([value["authority_ref"]], cycle["sources"], "choice authority_ref")
    _list(value["conditions"], "choice conditions")
    seen = set()
    for condition in value["conditions"]:
        _object(condition, ("id", "status", "evidence_refs", "resolver", "next_action"))
        for field in ("id", "resolver", "next_action"):
            _text(condition[field], field)
        _require(condition["id"] not in seen, "duplicate choice condition")
        seen.add(condition["id"])
        _require(condition["status"] in ("met", "unmet", "unknown"), "invalid choice condition status")
        _refs(condition["evidence_refs"], cycle["sources"], "condition evidence_refs", nonempty=condition["status"] == "met")
    return value


def load_schedule_record(history_root, source):
    """Read an exact indexed immutable source; caller maps it into its resolver."""
    history = schedule.read_history(history_root)
    _text(source, "schedule source")
    _require(any(entry["source"] == source for entry in history["entries"]), "schedule source is not in verified history")
    root = Path(history_root).resolve()
    path = (root / source).resolve()
    _require(path.is_relative_to(root), "schedule source escapes history root")
    return json.loads(path.read_text(encoding="utf-8"))


def prepare_next_cycle(cycle, resolver: Callable[[dict], dict]):
    """Read exact artifacts/choice and return a conditional *review proposal*.

    The project adapter supplies authoritative source retrieval and selection
    observations. Missing/stale sources become named handoffs; unmet choice
    conditions remain attached to the proposal, never authorization to start.
    An exact historical selector may have current_revision=None; a current
    selector requires the current head to be known and match the selected version.
    """
    cycle = validate_cycle(cycle)
    resolved, gaps = {}, []

    def gap(ref, reason):
        gaps.append({"source_ref": ref, "reason": reason,
                     "resolver": cycle["sources"][ref]["resolver"],
                     "next_action": "Resolve the exact source/version/section and its selection conditions before relying on it."})

    for ref, source in cycle["sources"].items():
        try:
            resolved[ref] = _resolve(source, resolver)
        except (LookupError, OSError, ValueError, TypeError) as exc:
            gap(ref, str(exc) or type(exc).__name__)
    unknowns = [{"area": area, **unknown} for area, value in cycle["areas"].items() for unknown in value["unknowns"]]
    result = {"schema": "project_management.next_cycle_review/v1", "cycle_id": cycle["cycle_id"],
              "cycle_revision": cycle["revision"], "status": "awaiting_choice", "selected_option": None,
              "areas": cycle["areas"], "scope_review": None, "schedule_review": None,
              "conditions": [], "source_gaps": gaps, "unknowns": unknowns,
              "resolved_sources": resolved, "authority_assessment": "not_performed",
              "plan_changed": False, "readiness": "not_evaluated"}
    choice_ref = cycle["choice_ref"]
    if choice_ref is None or choice_ref not in resolved:
        if gaps:
            result["status"] = "needs_resolution"
        return result
    try:
        choice = _choice(resolved[choice_ref]["content"], cycle)
        _require(choice["authority_ref"] in resolved, "choice authority source is unavailable")
    except (CycleError, TypeError) as exc:
        gap(choice_ref, str(exc))
        result["status"] = "needs_resolution"
        return result
    result["conditions"] = deepcopy(choice["conditions"])
    if choice["status"] != "adopted":
        result["status"] = "choice_rejected" if choice["status"] == "rejected" else "awaiting_choice"
        return result
    option = next(o for o in cycle["options"] if o["id"] == choice["option_id"])
    result["selected_option"] = option["id"]
    result["scope_review"] = {"status": "proposal", "source_refs": cycle["areas"]["scope_difference"]["source_refs"],
                              "retained_functionality": option["retained_functionality"],
                              "added_connection_checks": option["added_connection_checks"],
                              "cost_basis": option["cost_basis"], "evidence_refs": option["evidence_refs"],
                              "decision_refs": option["decision_refs"], "choice_ref": choice_ref}
    result["schedule_review"] = {"status": "proposal", "source_refs": option["schedule_effects"], "comparison": None, "plan_comparison": None}
    if "schedule_comparison" in option:
        refs = option["schedule_comparison"]
        plans, calculations = [], []
        for ref in (refs["before_ref"], refs["after_ref"]):
            if ref not in resolved:
                continue  # Source resolution already reported this gap.
            record = resolved[ref]["content"]
            try:
                _require(isinstance(record, dict), "schedule record must be an object")
                _require("plan" in record, "missing plan")
                calculation = schedule.calculate(record["plan"], record.get("snapshot"))
            except (LookupError, TypeError, ValueError, OverflowError) as exc:
                del resolved[ref]
                gap(ref, f"Invalid schedule record: {exc}")
                continue
            plans.append(record["plan"])
            calculations.append(calculation)
        if len(calculations) == 2:
            try:
                comparison = schedule.compare(*calculations)
                plan_comparison = schedule.compare_plans(*plans)
            except (LookupError, TypeError, ValueError, OverflowError) as exc:
                for ref in refs.values():
                    gap(ref, f"Cannot compare schedule pair: {exc}")
            else:
                result["schedule_review"].update(comparison=comparison, plan_comparison=plan_comparison)
    result["status"] = "needs_resolution" if gaps else (
        "review_proposal_with_conditions" if unknowns or any(c["status"] != "met" for c in choice["conditions"]) else "review_proposal")
    return result
