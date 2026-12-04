"""Read evidence already recorded by Core or explicitly linked by the PM host."""

from hashlib import sha256
import json
from pathlib import Path
import re

from xrefkit import skillrun

from . import process_blocks


def _event_row(event):
    kind = event["operation"]
    facts = event["facts"]
    subject = facts.get("subject_ref")
    status = facts.get("status") or facts.get("declared_status")
    source = "Run記録"
    if kind == "run.opened":
        text = "Runを開封"
    elif kind == "workitem.state_recorded":
        text = f"作業項目 {subject}　{status}"
        source = "作業項目の申告"
    elif kind == "check.result_recorded":
        text = f"チェック {subject}　{status}（結果の申告）"
        source = "チェック結果の申告"
    elif kind == "concern.state_recorded":
        text = f"確認事項 {subject}　{status}"
        source = "担当側の申告"
    else:
        text = f"Knowledge {facts['action']}　{'、'.join(str(x) for x in facts['xids'])}"
        source = "担当側の申告"
    return dict(at=event["recorded_at"], event_id=event["event_id"], kind=kind,
                subject_ref=subject, status=status, text=text, source=source)


def observe_run(evidence):
    text = evidence[0] if evidence else ""
    items = skillrun._parse_work_items(text)
    issue = None
    try:
        operations = skillrun._operation_observations(text)
    except (TypeError, ValueError):
        operations = []
        issue = "時刻付き操作記録を照合できません"
    opened = next((event["recorded_at"] for event in operations if event["operation"] == "run.opened"), None)
    latest_report = next((e for e in reversed(operations) if e["operation"] == "workitem.state_recorded"), None)
    phase_text, _, _ = skillrun._section_body(text, "Phase Events")
    notes = []
    for line in (phase_text or "").splitlines():
        match = re.fullmatch(r"- (\d{4}-\d\d-\d\d) (.+)", line)
        if match:
            notes.append(dict(date=match[1], text=match[2], source="Runの日付付き記録"))
    return dict(work_items=items, current_items=[row for row in items if row["status"] == "in_progress"],
                run_opened_at=opened, last_report_at=latest_report["recorded_at"] if latest_report else None,
                last_report_id=latest_report["event_id"] if latest_report else None, observation_issue=issue,
                operation_history=[_event_row(event) for event in operations[-5:]], phase_history=notes[-5:])


def _receipt_bytes(root, receipt):
    if not isinstance(receipt, dict) or not isinstance(receipt.get("path"), str):
        return None
    path = (root / receipt["path"]).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        return None
    data = path.read_bytes()
    return data if sha256(data).hexdigest() == receipt.get("sha256") else None


def _related_report(root, run, run_id):
    """Use an unchanged, PM-received report which names this auxiliary Run."""
    for receipt in run.get("products", {}).values():
        if Path(receipt["path"]).suffix.lower() != ".md":
            continue
        data = _receipt_bytes(root, receipt)
        if data is None:
            continue
        report = data.decode("utf-8")
        paragraph = next((p.strip() for p in report.splitlines() if run_id in p), None)
        if paragraph:
            status = re.search(r"^## Status\s*\n([^#\n].*)", report, re.MULTILINE)
            return receipt["path"], paragraph, status[1].strip() if status else None
    return None, None, None


def related_observations(root, digest, runs, tasks, read_log, only_dispatch=None):
    """Recognize correction envelopes with a matching parent, version evidence and Core Run.

    Other project-specific request formats do not establish this relationship.
    """
    folder = (root / "requests").resolve()
    if not folder.is_relative_to(root) or not folder.is_dir():
        return []
    result = {}
    conflicts = set()
    for candidate in sorted(folder.glob("*.json")):
        try:
            path = candidate.resolve()
            if not path.is_relative_to(folder) or not path.is_file():
                continue
            req = json.loads(path.read_bytes())
            if not isinstance(req, dict) or req.get("plan_hash") != digest:
                continue
            parent_id = req.get("parent_dispatch")
            parent = runs.get(parent_id)
            if not parent or parent["plan_hash"] != digest or req["detail_plan"] != parent["detail_plan"]:
                continue
            task = tasks[parent["detail_plan"], parent["task"]]
            dispatch = req["dispatch_id"]
            if only_dispatch is not None and dispatch != only_dispatch:
                continue
            if (not re.fullmatch(r"[a-f0-9]{64}", dispatch) or dispatch in runs
                    or req["work"]["id"] != parent["task"] or req["work"]["skill"] != task["skill"]
                    or req["work_item_id"] != dispatch or req["progress_log"] != process_blocks.progress_log(dispatch)):
                continue
            basis = req["correction_basis"]
            if not isinstance(basis, dict) or not basis:
                continue
            identity = {"stage": req["task"], "parent": parent_id, "basis": basis}
            expected = sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
            if dispatch != expected or any(_receipt_bytes(root, v) is None for v in basis.values()):
                continue
            startup = req["skill_startup"]
            if not isinstance(startup, dict) or startup.get("ok") is not True or startup["skill_id"] != task["skill"]:
                continue
            log = read_log(root, dispatch, {}, task)
            if not log or log[1] != startup["run_id"]:
                continue
            version = basis.get("candidate-v2", {}).get("sha256")
            report_path, excerpt, report_status = _related_report(root, parent, log[1])
            source = candidate.relative_to(root).as_posix()
            row = dict(parent_dispatch=parent_id, run_id=log[1], dispatch_id=dispatch,
                       reason=None, result=None, report_excerpt=excerpt, report_status=report_status,
                       version=version, source=source,
                       report_ref=report_path, log_ref=req["progress_log"])
            if dispatch in result:
                conflicts.add(dispatch)
            result[dispatch] = row
        except (KeyError, TypeError, ValueError, OSError, RuntimeError):
            continue
    return [value for key, value in result.items() if key not in conflicts]
