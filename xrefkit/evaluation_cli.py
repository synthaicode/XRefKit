"""Command-line interface to evaluation criteria derivation and verification."""

import argparse
import hashlib
import json
import os
import tempfile
import sys
from pathlib import Path

from . import evaluation_inputs


def _write_new(path, body):
    # Publish only complete bytes, without replacing an artifact another caller created.
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        tmp = Path(handle.name)
    try:
        tmp.write_bytes(body.encode("utf-8"))
        os.link(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def execute(command, payload, root):
    if command == "prepare-agent":
        return evaluation_inputs.prepare(root, payload)
    if command == "apply-agent":
        return evaluation_inputs.incorporate(payload["packet"], payload["response"])
    if command == "quality-feedback":
        from .quality_issues import prepare_quality_issue
        # Human correction and authorized scope are checked by the existing intake.
        return prepare_quality_issue(**payload)
    if command == "impact":
        from .evaluation_impact import assess
        return assess(**payload)

    from . import evaluation_criteria as core
    if command == "derive":
        return core.derive(payload)
    if command == "checklist":
        return core.build_checklist(**payload)
    if command == "report":
        from .evaluation_lifecycle import EvaluationHistory
        if set(payload) != {"criteria"}:
            raise ValueError("current reports resolve evaluations from their target histories")
        criteria = payload["criteria"]
        if any(not c.get("required_targets") for c in criteria):
            raise ValueError("current reports require the plan's verification targets")
        ids = {t["target_id"] for c in criteria for t in c["required_targets"]}
        evaluations = []
        missing = {}
        for target_id in sorted(ids):
            try:
                current, _ = EvaluationHistory(root, target_id).current_evaluation()
                evaluations.append(current)
            except (ValueError, FileNotFoundError) as exc:
                missing[target_id] = str(exc)
        report = core.summarize(criteria, evaluations)
        report["unavailable_targets"] = missing
        return report

    def verify_file(path, sha256):
        with evaluation_inputs.local_file(root, path).open("rb") as handle:
            return hashlib.file_digest(handle, "sha256").hexdigest() == sha256

    submission = payload["submission"]
    if not verify_file(payload["target_path"], submission["target"]["sha256"]):
        raise ValueError("evaluated artifact content has changed")
    return core.evaluate(payload["checklist"], submission, verify_file=verify_file)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="xrefkit evaluation")
    parser.add_argument("operation", choices=("prepare-agent", "apply-agent", "derive", "checklist",
                                               "evaluate", "report", "impact", "quality-feedback"))
    parser.add_argument("--input", type=Path, required=True, help="UTF-8 JSON request")
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="root of sources and evidence")
    parser.add_argument("--out", type=Path, help="write a new JSON file")
    args = parser.parse_args(argv)
    try:
        payload = json.loads(args.input.read_text(encoding="utf-8-sig"))
        result = execute(args.operation, payload, args.root)
        body = json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
        if args.out:
            _write_new(args.out, body)
        else:
            print(json.dumps(result, ensure_ascii=True, allow_nan=False, indent=2))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"evaluation: {exc}", file=sys.stderr)
        return 2
    return 0
