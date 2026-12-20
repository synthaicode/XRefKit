"""Project background and intended outcome, bound to intake and discovery sources."""
import json
import os
from pathlib import Path
import tempfile

from .schedule import _bytes, _fields, _hash, _lock, _require, _text


def validate(brief):
    _fields(brief, ("background", "purpose"))
    for field in ("background", "purpose"):
        part = brief[field]
        _fields(part, ("text", "source_ref"))
        _text(part["text"], field)
        _text(part["source_ref"], field + " source")


def _local_path(root, name):
    path = root / name
    _require(path.resolve() == path, "project brief source must be a regular local file")
    return path


def replace_record(tmp, path):
    """Retry only Windows file-sharing conflicts. Never mutate the old record in place."""
    import time
    for attempt in range(7):
        try:
            os.replace(tmp, path)
            return
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in (5, 32, 33) or attempt == 6:
                raise
            time.sleep(0.005 * (2 ** attempt))


def _save(path, data):
    # Readers can inspect a previous complete snapshot while the next one is written.
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            tmp = Path(stream.name)
            stream.write(_bytes(data))
            stream.flush()
            os.fsync(stream.fileno())
        replace_record(tmp, path)
    finally:
        if tmp:
            tmp.unlink(missing_ok=True)


def initial_request(root, submission, *, existing_plans):
    with _lock(root):
        path = _local_path(root, "initial-request.json")
        if path.exists():
            initial = json.loads(path.read_text(encoding="utf-8-sig"))
            _fields(initial, ("source_ref", "text"))
            for key in initial:
                _text(initial[key], key)
            return initial
        if existing_plans:
            return None
        initial = {key: submission[key] for key in ("source_ref", "text")}
        _save(path, initial)
        return initial


def from_analysis(root, initial, submission, result):
    excerpts = result["overview"]
    _fields(excerpts, ("background", "purpose"))
    background = _text(excerpts["background"], "background").strip()
    purpose = _text(excerpts["purpose"], "purpose").strip()
    findings = _text(result["findings"], "requirements findings")
    background_source = initial if background in initial["text"] else submission
    _require(background in background_source["text"], "background must quote the initial request or its clarification")
    _require(purpose in findings, "purpose must quote requirements analysis findings")
    analysis = {"initial_request_ref": initial["source_ref"], "source_ref": submission["source_ref"],
                "findings": findings}
    if background_source is submission:
        analysis["clarification"] = submission["text"]
    ref = "requirements-analysis-" + _hash(_bytes(analysis)) + ".json"
    with _lock(root):
        path = _local_path(root, ref)
        if path.exists():
            _require(path.read_bytes() == _bytes(analysis), "requirements analysis source differs from its hash")
        else:
            _save(path, analysis)
    return {"background": {"source_ref": background_source["source_ref"], "text": background},
            "purpose": {"source_ref": ref, "text": purpose}}


def summary(root, plan, events, plans):
    brief = plan.get("project_brief")
    if not brief:
        # Only approvals belong to the project's inherited scope. A pending sibling
        # proposal may contain a different purpose that nobody has accepted.
        for event in reversed(events):
            if event["operation"] == "approve":
                brief = plans[event["value"]["plan_hash"]].get("project_brief")
                if brief:
                    break
    if not brief:
        try:
            path = _local_path(root, "project-brief.json")
            if path.is_file():
                imported = json.loads(path.read_text(encoding="utf-8-sig"))
                validate(imported)
                brief = imported
        except (OSError, ValueError, RecursionError):
            pass
    if not brief:
        return "初回依頼・要件整理の概要は未登録です。"
    return brief["background"]["text"].strip() + "\n\n" + brief["purpose"]["text"].strip()
