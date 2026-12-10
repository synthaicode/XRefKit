"""Project immutable evaluation history into the native Skill Run under its lock."""

from __future__ import annotations

import json
from pathlib import Path

from . import skillrun
from .evaluation_lifecycle import EvaluationHistory, _digest


SECTION = "Evaluation Checklist Binding"


def _binding(text):
    section, _, _ = skillrun._section_body(text, SECTION)
    if section is None:
        return None
    return json.loads(section.split("\n", 1)[1].strip())


def _project(history, text, phase, binding, escalated=False):
    events = history.events()
    latest = next((e for e in reversed(events) if e["operation"] == "checklist"), None)
    if not latest:
        raise ValueError("generate the evaluation checklist before Planning")
    checklist = latest["artifact"]
    expected = latest["basis"].get("skill_run")
    if not expected or expected != {"run_id": skillrun._log_field(text, "run_id"),
                                    "skill_id": skillrun._log_skill_id(text), "stage": binding["stage"],
                                    "work_item": checklist["work_item"], "target_id": history.target,
                                    "log": binding["log"]}:
        raise ValueError("checklist does not belong to this Skill Run, stage and target")
    item_id = checklist["work_item"]
    if not any(row["item_id"] == item_id for row in skillrun._parse_work_items(text)):
        raise ValueError("checklist work item must exist in this Skill Run")
    requires_gate = skillrun._log_model_tier(text) in skillrun.QUALITY_REQUIRED_TIERS
    quality = phase in {"quality", "close"} and requires_gate
    result = None
    if quality:
        result, _ = history._verified_evaluation(events)
        if result["checklist_sha256"] != checklist["content_sha256"]:
            raise ValueError("evaluation uses an obsolete checklist")
    role = skillrun._assigned_role(text, "quality_reviewer" if quality else "executor")
    by_id = {r["check_id"]: r for r in result["results"]} if result else {}
    sequence = events[-1]["sequence"] if result else latest["sequence"]
    path = (history.directory / f"{sequence:08}.json").relative_to(history.workspace).as_posix()
    prefix = "EVAL-" + _digest(history.target) + "-"
    rows = []
    def row(key, kind, status, note, target_path=path):
        if escalated and status in ("blocked", "unknown"):
            status = "escalated"
        rows.append({"artifact_id": prefix + key, "kind": kind, "status": status,
                     "role": role, "target": target_path, "item_id": item_id, "note": note})
    source = (history.directory / f"{latest['sequence']:08}.json").relative_to(history.workspace).as_posix()
    row("source", "source", "done", "checklist " + checklist["content_sha256"], source)
    if result:
        row("evaluation", "evidence", "done", "evaluation " + result["content_sha256"])
    if requires_gate:
        for check in checklist["items"]:
            key = check["id"]
            outcome = by_id.get(key, {}).get("status")
            status = {None: "pending", "PASS": "done", "FAIL": "blocked", "UNKNOWN": "unknown"}[outcome]
            row(_digest(key), "check", status, json.dumps(key, ensure_ascii=True))
        if checklist["unresolved"] or not checklist["items"]:
            row("coverage", "check", "unknown", "Unresolved verification coverage; see checklist")
    return prefix, rows


def apply_phase(text, args):
    binding = _binding(text)
    workspace = getattr(args, "evaluation_workspace", None)
    target = getattr(args, "evaluation_target", None)
    stage = getattr(args, "evaluation_stage", None)
    if workspace or target or stage:
        if args.phase != "planning" or not (workspace and target and stage):
            raise ValueError("bind evaluation workspace, target and stage during Planning")
        workspace = Path(workspace).resolve(strict=True)
        proposed = {"workspace": str(workspace), "target": target, "stage": stage,
                    "log": Path(args.log).resolve().relative_to(workspace).as_posix()}
        if binding is not None and binding != proposed:
            raise ValueError("Skill Run already bound to a different evaluation target")
        if binding is None:
            if skillrun._section_status(text, "Execution Role") != "pending":
                raise ValueError("initial evaluation binding must precede execution")
            position = text.index("## Runtime Artifacts")
            heading = f"## {SECTION}\n\n" + json.dumps(proposed, ensure_ascii=True) + "\n\n"
            text = text[:position] + heading + text[position:]
            binding = proposed
    if binding is None or args.phase not in {"planning", "quality"}:
        return text
    # Open quality work without asserting an evaluation outcome.
    if args.phase == "quality" and args.status not in {"done", "escalated"}:
        return text
    history = EvaluationHistory(binding["workspace"], binding["target"])
    prefix, rows = _project(history, text, args.phase, binding, args.status == "escalated")
    if args.phase == "quality" and args.status == "done" and any(row["status"] != "done" for row in rows):
        raise ValueError("Quality has unresolved or failed evaluation checks")
    artifacts = [row for row in skillrun._parse_artifacts(text) if not row["artifact_id"].startswith(prefix)]
    return skillrun._refresh_quality_report(skillrun._replace_runtime_artifacts_section(text, artifacts + rows))


def check_closure(text):
    binding = _binding(text)
    if binding is None:
        return
    history = EvaluationHistory(binding["workspace"], binding["target"])
    prefix, expected = _project(history, text, "close", binding, skillrun._section_status(text, "Quality Gate") == "escalated")
    actual = [r for r in skillrun._parse_artifacts(text) if r["artifact_id"].startswith(prefix)]
    if actual != expected:
        raise ValueError("evaluation records out of date; refresh the applicable Planning or Quality phase")
