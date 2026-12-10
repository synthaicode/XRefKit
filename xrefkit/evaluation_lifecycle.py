"""Persist versioned evaluation artifacts and the order in which they were used."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys

from . import skillrun


def _digest(value):
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode()).hexdigest()


def _text(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field}: nonempty text required")
    return value


def _local_file(root, value):
    path = (root / _text(value, "file path")).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError(f"missing file within workspace: {value}")
    return path


def _file_hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class EvaluationHistory:
    """One append-only sequence per target. Each event owns its artifact."""

    def __init__(self, workspace, target):
        self.workspace = Path(workspace).resolve(strict=True)
        self.target = _text(target, "target")
        self.directory = self.workspace / "work/evaluation" / _digest(target)

    def _events(self):
        previous = None
        records = []
        for path in sorted(self.directory.glob("*.json")):
            row = json.loads(path.read_text(encoding="utf-8"))
            body = {key: value for key, value in row.items() if key != "event_sha256"}
            if (path.name != f"{len(records)+1:08}.json" or row["target_id"] != self.target
                    or row["sequence"] != len(records) + 1 or row["previous"] != previous
                    or row["event_sha256"] != _digest(body)):
                raise ValueError(f"invalid evaluation history: {path.name}")
            records.append(row)
            previous = row["event_sha256"]
        return records

    def events(self):
        with skillrun._LogFileLock(self.directory / ".lock"):
            return self._events()

    def current_evaluation(self):
        with skillrun._LogFileLock(self.directory / ".lock"):
            return self._verified_evaluation(self._events())

    def _verified_evaluation(self, events):
        if not events or events[-1]["operation"] != "evaluate":
            raise ValueError("a current evaluation for the frozen version is required")
        evaluation = events[-1]["artifact"]
        frozen = next(row["artifact"] for row in reversed(events) if row["operation"] == "freeze")
        target_path = _local_file(self.workspace, frozen["path"])
        if _file_hash(target_path) != evaluation["target"]["sha256"]:
            raise ValueError("evaluated target has changed")
        for row in evaluation["results"]:
            for proof in row["evidence"]:
                if _file_hash(_local_file(self.workspace, proof["path"])) != proof["sha256"]:
                    raise ValueError("evaluation evidence has changed")
        return evaluation, target_path

    def record(self, action, request):
        request_id = _text(request["operation_id"], "operation_id")
        expected = request["expected_sequence"]
        if type(expected) is not int or expected < 0:
            raise ValueError("expected_sequence must be a nonnegative integer")
        with skillrun._LogFileLock(self.directory / ".lock"):
            events = self._events()
            request_hash = _digest([action, request])
            for event in events:
                if event["operation_id"] == request_id:
                    if event["request_sha256"] != request_hash:
                        raise ValueError("operation_id already used for different inputs")
                    return event
            if expected != len(events):
                raise ValueError("history changed; reload current sequence")
            now = datetime.now(timezone.utc).isoformat()
            basis = {}
            artifact = self._artifact(action, request, events, now, basis)
            record = {"sequence": len(events) + 1, "target_id": self.target, "operation": action,
                      "operation_id": request_id, "recorded_at": now, "request_sha256": request_hash,
                      "previous": events[-1]["event_sha256"] if events else None, "artifact": artifact, "basis": basis}
            record["event_sha256"] = _digest(record)
            path = self.directory / f"{record['sequence']:08}.json"
            skillrun._atomic_write_text(path, json.dumps(record, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
            return record

    def _successor_basis(self, reference, current):
        """Link a new PM-authorized target to its predecessor's immutable checklist."""
        from xrefkit_skills_project_management.plan_criteria import CriterionRef, resolve_approved

        old_id = _text(reference["target_id"], "predecessor target")
        if old_id == self.target:
            raise ValueError("successor requires a distinct approved target")
        events = EvaluationHistory(self.workspace, old_id).events()
        old = next((e for e in reversed(events) if e["operation"] == "checklist"), None)
        if not old or old["artifact"]["content_sha256"] != reference["checklist_sha256"]:
            raise ValueError("predecessor checklist has changed")
        prior = old["artifact"]
        if (prior["plan"]["plan_id"] != current["plan"]["plan_id"]
                or prior["plan"]["revision"] == current["plan"]["revision"]
                or prior["stage"] != current["stage"]):
            raise ValueError("successor requires a new revision of the same plan and stage")
        for checklist, key, historical in ((prior, "previous_criterion_id", True),
                                           (current, "current_criterion_id", False)):
            cid = _text(reference[key], key)
            item, = resolve_approved(self.workspace, [CriterionRef(**checklist["plan"], criterion_id=cid)],
                                     historical=historical)
            if not any(t["stage"] == checklist["stage"] and t["target_id"] == checklist["target_id"]
                       for t in item.required_targets):
                raise ValueError("approved criterion does not designate the target")
            if not any(cid in v["criterion_ids"] and v["required"] for v in checklist["viewpoints"]):
                raise ValueError("successor requires checks for the designated criterion")
        return {**reference, "previous_event_sha256": old["event_sha256"], "previous_plan": prior["plan"],
                "approved_plan": current["plan"], "reason": _text(reference["reason"], "change reason")}

    def _artifact(self, action, request, events, now, basis):
        from .evaluation_criteria import build_checklist, derive, evaluate

        previous_lists = [row["artifact"] for row in events if row["operation"] == "checklist"]
        checklist = previous_lists[-1] if previous_lists else None
        start = next((row for row in events if row["operation"] == "start"), None)
        if action == "start":
            if start:
                raise ValueError("draft or work already started")
            late = None if checklist else _text(request.get("late_reason"), "missing prior checklist; late_reason")
            return {"initial_checklist": checklist["content_sha256"] if checklist else None,
                    "late_reason": late, "owner": _text(request["owner"], "owner")}
        if action == "checklist":
            specification = dict(request["specification"])
            if specification["target_id"] != self.target:
                raise ValueError("checklist target does not match history")
            if any(row["revision"] == specification["revision"] for row in previous_lists):
                raise ValueError("checklist revision already exists")
            if checklist and specification["id"] != checklist["id"]:
                raise ValueError("checklist identity changed")
            specification["generated_at"] = now
            specification.pop("draft_started_at", None)
            if start:
                specification["draft_started_at"] = start["recorded_at"]
                if not checklist:
                    specification["late_reason"] = start["artifact"]["late_reason"]
            inputs = dict(request["input"])
            if "run_log" in request or "run_skill_id" in request:
                log = _local_file(self.workspace, request["run_log"])
                text = log.read_text(encoding="utf8")
                skill_id = _text(request.get("run_skill_id"), "run_skill_id")
                if not skillrun._has_opened_run_gate(text) or skillrun._log_skill_id(text) != skill_id:
                    raise ValueError("checklist requires the designated open Skill Run")
                run_id = _text(skillrun._log_field(text, "run_id"), "run_id")
                if inputs["work_item"] not in {item["item_id"] for item in skillrun._parse_work_items(text)}:
                    raise ValueError("checklist work item missing from designated Skill Run")
                binding = {"run_id": run_id, "skill_id": skill_id, "work_item": inputs["work_item"],
                           "stage": inputs["stage"], "target_id": self.target,
                           "log": log.relative_to(self.workspace).as_posix()}
                if previous_lists and binding != next(r for r in events if r["operation"] == "checklist")["basis"].get("skill_run"):
                    raise ValueError("cannot introduce or change the Skill Run binding on revision")
                basis["skill_run"] = binding
            elif previous_lists:
                original = next(r for r in events if r["operation"] == "checklist")["basis"].get("skill_run")
                if original:
                    basis["skill_run"] = original
            if checklist:
                if "discovery_file" in request:
                    path = _local_file(self.workspace, request["discovery_file"])
                    data = path.read_bytes()
                    finding = json.loads(data.decode("utf-8-sig"))
                    for key in ("id", "revision"):
                        _text(finding["source"][key], f"source.{key}")
                    sha = finding["source"]["sha256"]
                    if not isinstance(sha, str) or len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha):
                        raise ValueError("discovery source requires a SHA-256 digest")
                    for key in ("affected_work_items", "unresolved"):
                        if not isinstance(finding[key], list) or not all(isinstance(x, str) and x.strip() for x in finding[key]):
                            raise ValueError(f"discovery {key} must contain text entries")
                    if finding["affected_work_items"] and inputs["work_item"] not in finding["affected_work_items"]:
                        raise ValueError("discovery does not identify this work item")
                    specification.setdefault("addition_reason", finding["reason"])
                    inputs["unresolved"] = [*inputs.get("unresolved", []), *finding["unresolved"]]
                    basis["discovery_source"] = {"path": path.relative_to(self.workspace).as_posix(),
                                                  "sha256": hashlib.sha256(data).hexdigest(),
                                                  "finding": finding}
                else:
                    basis["discovery_source"] = _text(request.get("discovery_source"), "discovery source")
                _text(specification.get("addition_reason"), "revision reason")
            derivation = derive(inputs)
            basis["derivation"] = derivation
            if "skill_path" in request or "package_skill" in request:
                from .evaluation_inputs import resolve_skill
                from .evaluation_methods import stage_methods
                generated = stage_methods(resolve_skill(self.workspace, request),
                                          derivation, _text(request["evaluator"], "evaluator"))
                specification["methods"] = generated + specification.get("methods", [])
            artifact = build_checklist(derivation, specification, checklist)
            if "supersedes_target" in request:
                if checklist:
                    raise ValueError("record predecessor on the successor's initial checklist")
                basis["supersedes_target"] = self._successor_basis(request["supersedes_target"], artifact)
            return artifact
        if not checklist or not start:
            raise ValueError("checklist and recorded work start required")
        if action == "freeze":
            path = _local_file(self.workspace, request["path"])
            target = {"id": self.target, "revision": _text(request["revision"], "target revision"),
                      "sha256": _file_hash(path)}
            owner = _text(request["author"], "target author")
            for event in events:
                if event["operation"] == "freeze":
                    prior = event["artifact"]
                    if prior["target"]["revision"] == target["revision"] and (
                        prior["target"] != target or prior["target_author"] != owner
                    ):
                        raise ValueError("target revision already bound to different content or author")
            return {"target": target, "path": path.relative_to(self.workspace).as_posix(),
                    "target_author": owner, "checklist_sha256": checklist["content_sha256"]}
        if action == "evaluate":
            frozen = next((row["artifact"] for row in reversed(events) if row["operation"] == "freeze"), None)
            if not frozen or frozen["checklist_sha256"] != checklist["content_sha256"]:
                raise ValueError("freeze the target and current checklist before evaluation")
            submission = request["submission"]
            if (submission["target"] != frozen["target"] or submission["target_author"] != frozen["target_author"]
                    or submission["checklist_sha256"] != frozen["checklist_sha256"]):
                raise ValueError("submission does not match frozen target, author and checklist")
            def verify(path, sha256):
                if _file_hash(_local_file(self.workspace, path)) != sha256:
                    raise ValueError(f"file changed since capture: {path}")
            verify(frozen["path"], frozen["target"]["sha256"])
            if events[-1]["operation"] == "evaluate":
                prior, _ = self._verified_evaluation(events)
                return evaluate(checklist, submission, verify_file=verify, prior=prior)
            return evaluate(checklist, submission, verify_file=verify)
        raise ValueError(f"unsupported action: {action}")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="xrefkit evaluation-lifecycle")
    parser.add_argument("action", choices=["checklist", "start", "freeze", "evaluate", "history"])
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--target", required=True)
    parser.add_argument("--input", help="UTF-8 JSON request for a write operation")
    args = parser.parse_args(argv)
    try:
        history = EvaluationHistory(args.workspace, args.target)
        if args.action == "history":
            result = history.events()
        else:
            if not args.input:
                parser.error("a write operation requires --input")
            payload = json.loads(Path(args.input).read_text(encoding="utf-8-sig"))
            result = history.record(args.action, payload)
        print(json.dumps(result, ensure_ascii=True, indent=2))
    except (OSError, ValueError, KeyError, TypeError, TimeoutError) as exc:
        print(f"evaluation-lifecycle: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
