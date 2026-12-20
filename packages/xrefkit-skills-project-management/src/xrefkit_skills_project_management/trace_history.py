"""Build trace_index snapshots from caller-scoped, immutable native files.

Only manifest identities are filesystem inputs. Evidence refs, decisions and
mapping provenance are opaque strings, never file discovery instructions.
"""
from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from xrefkit import skillrun

from . import process, process_blocks, schedule, trace_index


_PROCESS = "process-history.json"
_SCHEDULE = "gantt-history.json"
_KINDS = {"process", "schedule", "detail", "chart", "skill_run", "product"}
_DEVICE = re.compile(r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³])", re.I)
_INVALID = (ValueError, TypeError, LookupError, AttributeError, OverflowError,
            RecursionError, OSError)


class _Rejected(Exception):
    """A public diagnostic, never an exception message from source data."""


def _check(condition, reason):
    if not condition:
        raise _Rejected(reason)


def _scope_error(row, scope, allowed):
    if not isinstance(row, Mapping):
        return "scope_mismatch"
    workspace = row.get("workspace")
    if not trace_index._text(workspace) or workspace not in allowed:
        return "inaccessible_workspace"
    if trace_index._key(row, trace_index._SCOPE) != scope:
        return "scope_mismatch"
    return None


def _safe(path):
    # Require one spelling on both Windows and POSIX, including drive-relative
    # paths, device names, alternate data streams and trailing dots/spaces.
    return (trace_index._text(path)
            and not re.search(r'[\\:*?"<>|\x00-\x1f]', path)
            and all(part and not part.endswith((" ", "."))
                    and not _DEVICE.fullmatch(part.partition(".")[0].rstrip())
                    for part in path.split("/")))


def _manifest(rows, reasons):
    groups = defaultdict(list)
    for row in rows:
        path, kind = row.get("path"), row.get("kind")
        if not _safe(path):
            reasons.add("unsafe_path")
        elif not isinstance(kind, str) or kind not in _KINDS:
            reasons.add("invalid_source")
        else:
            groups[path.casefold()].append(row)

    files = {}
    for group in groups.values():
        row = group[0]
        if len(group) > 1:
            if all(item["kind"] == "skill_run" for item in group):
                same = all(item.get("content") == row.get("content") for item in group)
                reasons.add("duplicate_run_log" if same else "conflicting_run_logs")
            else:
                reasons.add("duplicate_source")
            continue
        content = row.get("content")
        if not isinstance(content, bytes):
            reasons.add("invalid_source")
            continue
        files[row["path"]] = (row["kind"], content)
    return files


def _log(scope, path, body):
    text = body.decode("utf-8").replace("\r\n", "\n")
    run_id = skillrun._log_field(text, "run_id")
    _check(run_id, "missing_run_id")
    _check(skillrun._is_compact_log(text)
           and skillrun._log_field(text, "operating_contract_xid") == "B7A2C94F0E61",
           "unsupported_run_format")
    for field in ("run_id", "skill_id", "work_item_id", "executor_context", "log_format",
                  "operating_contract_xid"):
        _check(len(re.findall(rf"^- {field}: ", text, re.M)) <= 1, "invalid_receipt")
    skill = skillrun._log_skill_id(text)
    closure = skillrun._section_status(text, "Closure Gate")
    _check(skill and skill == skillrun._log_field(text, "skill_id")
           and skillrun._has_opened_run_gate(text)
           and closure in skillrun.ACCEPTED_CLOSE_STATUSES
           and skillrun._section_status(text, "Handoff") in skillrun.ACCEPTED_CLOSE_STATUSES,
           "invalid_receipt")
    return dict(scope, path=path, run_id=run_id, skill_id=skill,
                work_item_id=skillrun._log_field(text, "work_item_id"),
                closure=closure, sha256=schedule._hash(body))


def _unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON field")
    return obj


def _document(files, path):
    return json.loads(files[path][1].decode("utf-8"), object_pairs_hook=_unique_object)


def _require_file(files, path, kind, reason):
    _check(_safe(path), "unsafe_path")
    _check(path in files and files[path][0] == kind, reason)


def _metadata(entry):
    # read_history verifies the record binding but does not rerun save's
    # metadata checks. Never call save to validate historical inputs.
    refs = ("requirement_xids", "evidence_refs", "decision_refs")
    schedule._fields(entry, ("plan", "type", "revision", "sequence", "source", "chart",
                             "previous", "plan_hash", "baseline", "files", "created_at",
                             "reason", "judgment", "approval", *refs))
    for field in ("created_at", "reason", "judgment"):
        schedule._text(entry[field], field)
    _check(datetime.fromisoformat(entry["created_at"]).tzinfo is not None,
           "invalid_schedule_history")
    for field in refs:
        schedule._refs(entry[field], field)
    approval = entry["approval"]
    schedule._fields(approval, ("status", "actor", "record_ref"))
    _check(approval["status"] in ("proposed", "approved", "rejected"),
           "invalid_schedule_history")
    for field in ("actor", "record_ref"):
        if approval["status"] != "proposed" or approval[field] is not None:
            schedule._text(approval[field], field)


def _schedule(root, files):
    reason = "invalid_schedule_history"
    _require_file(files, _SCHEDULE, "schedule", "missing_schedule_history")
    history = _document(files, _SCHEDULE)
    _check(type(history["schema_version"]) is int and isinstance(history["entries"], list),
           reason)
    # read_history resolves each files key. Bind every one before the first read.
    bound = set()
    for entry in history["entries"]:
        _metadata(entry)
        source, chart = entry["source"], entry["chart"]
        _require_file(files, source, "detail", reason)
        _require_file(files, chart, "chart", reason)
        _check(isinstance(entry["files"], dict) and set(entry["files"]) == {source, chart}
               and not bound.intersection(entry["files"]), reason)
        bound.update(entry["files"])
    _check(bound == {p for p, (k, _) in files.items() if k in ("detail", "chart")},
           "unmatched_schedule_file")
    entries = schedule.read_history(root)["entries"]

    # Pointers and hashes alone don't distinguish revisions from observations.
    sequences, revisions, latest = Counter(), Counter(), {}
    for entry in entries:
        doc = _document(files, entry["source"])
        schedule._fields(doc, ("plan", "snapshot", "calculation", "record"))
        plan, observation = doc["plan"], doc["snapshot"]
        key = entry["plan"]
        sequences[key] += 1
        if observation is None:
            _check(entry["type"] == "revision", reason)
            revisions[key] += 1
            latest[key] = entry["plan_hash"]
        else:
            _check(entry["type"] == "snapshot" and latest.get(key) == entry["plan_hash"],
                   reason)
        _check(key == f"{plan['kind']}/{plan['plan_id']}"
               and type(entry["sequence"]) is int and entry["sequence"] == sequences[key]
               and type(entry["revision"]) is int and entry["revision"] == revisions[key]
               and type(entry["baseline"]) is bool, reason)
        _check(schedule._bytes(schedule.calculate(plan, observation))
               == schedule._bytes(doc["calculation"]), reason)
    return entries


def _dispatches(events, scope):
    """Diagnose broken joins before replay rejects the whole event stream."""
    plans, sends, results = {}, {}, {}
    for event in events:
        op, value = event["operation"], event["value"]
        if op == "propose":
            _check(value["schema_version"] == 2, "unsupported_master_version")
            _check(value["project"] == scope["project"], "scope_mismatch")
            plans[schedule._hash(schedule._bytes(value))] = value
        elif op == "dispatch":
            did = schedule._hash(schedule._bytes(value))
            _check(did not in sends, "duplicate_dispatch")
            sends[did] = value
        elif op == "task_result":
            did = value["dispatch_id"]
            _check(did in sends, "dispatch_id_mismatch")
            _check(did not in results, "duplicate_task_result")
            _check(value.get("evidence_refs"), "missing_evidence")
            results[did] = value
            if value["status"] == "done":
                dispatch = sends[did]
                try:
                    process_blocks.validate_receipt(plans[dispatch["plan_hash"]], dispatch, value)
                except _INVALID as exc:
                    raise _Rejected("invalid_receipt") from exc
    _check(sends.keys() == results.keys(), "missing_task_result")
    return sends, results


def _native(root, files, scope, logs, mappings, reasons):
    # The native readers take directories. Populate a private, disposable
    # directory exclusively from immutable bytes, without copying any tree.
    for path, (_, body) in files.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(body)

    for kind, name in (("process", _PROCESS), ("schedule", _SCHEDULE)):
        _check(all(path == name for path, (k, _) in files.items() if k == kind),
               "invalid_" + kind + "_history")
    try:
        entries = _schedule(root, files)
    except _INVALID as exc:
        raise _Rejected("invalid_schedule_history") from exc

    _require_file(files, _PROCESS, "process", "missing_process_history")
    _document(files, _PROCESS)  # reject ambiguous JSON before native decoding
    events = process._events(root)
    _check(events, "missing_process_history")
    sends, results = _dispatches(events, scope)
    plans, current, _, _ = process._replay(events)
    _check(current is not None, "missing_approval")
    for plan in plans.values():
        process._check_details(root, plan)

    runs = {log["path"]: log["run_id"] for log in logs}
    products = set()
    for did, outcome in results.items():
        _check(outcome["status"] == "done", "incomplete_task_result")
        dispatch = sends[did]
        plan = plans[dispatch["plan_hash"]]
        task = process_blocks._tasks(plan)[dispatch["detail_plan"], dispatch["task"]]
        path = outcome["skill_run"]["path"]
        _require_file(files, path, "skill_run", "missing_run_log")
        for product in outcome["products"].values():
            _require_file(files, product["path"], "product", "invalid_receipt")
            products.add(product["path"])
        try:
            process_blocks.verify_run(root, did, task, outcome)
        except _INVALID as exc:
            raise _Rejected("invalid_receipt") from exc
        owners = [row for row in mappings if row.get("relationship") == "execution"
                  and row.get("dispatch_id") == did]
        _check(owners, "dispatch_id_mismatch")
        _check(all(row.get("run_id") == runs[path] for row in owners), "run_id_mismatch")
    _check(products == {p for p, (k, _) in files.items() if k == "product"},
           "unmatched_product")
    mapped = {row.get("run_id") for row in mappings}
    # Unmapped logs leave coverage incomplete without invalidating verified receipts.
    if set(runs.values()) - mapped:
        reasons.add("unmatched_run_log")
    projected = [dict(event, **scope, source_ref=event.get("source_ref", f"{_PROCESS}#events/{i}"))
                 for i, event in enumerate(events)]
    return projected, [dict(entry, **scope) for entry in entries]


def _active(mappings, withdrawals, reasons):
    removed = set()
    known = Counter(row.get("mapping_id") for row in mappings)
    for decision in withdrawals:
        key, status = decision.get("mapping_id"), decision.get("status")
        if (not trace_index._text(key) or known[key] != 1 or key in removed
                or status not in ("revoked", "withdrawn")
                or not trace_index._text(decision.get("source_ref"))):
            reasons.add("invalid_withdrawal")
        else:
            reasons.add(status + "_evidence")
        removed.add(key)
    return [row for row in mappings if row.get("mapping_id") not in removed]


def _empty(reason):
    empty = trace_index._freeze({})
    return trace_index.Snapshot(empty, empty, empty, empty, empty, frozenset({reason}))


def rebuild(*, scope, authorized_workspaces, sources, steps, mappings, withdrawals,
            generation, version=None):
    """Adapt a v1 manifest. Scope and visibility come only from the caller."""
    if version is None:
        return _empty("missing_version")
    if type(version) is not int or version != 1:
        return _empty("unsupported_version")
    if not isinstance(scope, Mapping) or isinstance(authorized_workspaces, (str, bytes)):
        return _empty("scope_mismatch")
    prefix = trace_index._key(scope, trace_index._SCOPE)
    if prefix is None:
        return _empty("scope_mismatch")
    scope = dict(zip(trace_index._SCOPE, prefix))
    try:
        allowed = frozenset(authorized_workspaces)
    except TypeError:
        return _empty("inaccessible_workspace")
    if scope["workspace"] not in allowed:
        return _empty("inaccessible_workspace")

    reasons = set()

    def visible(rows):
        accepted = []
        for row in rows:
            error = _scope_error(row, prefix, allowed)
            if error:
                reasons.add(error)
            else:
                accepted.append(row)
        return accepted

    # Finish authorization across all collections before touching content.
    try:
        sources, steps, mappings, withdrawals = map(
            visible, (sources, steps, mappings, withdrawals))
    except _INVALID:
        return _empty("invalid_trace_input")
    if reasons and not any((sources, steps, mappings, withdrawals)):
        return _empty("inaccessible_workspace" if "inaccessible_workspace" in reasons
                      else "scope_mismatch")

    files = _manifest(sources, reasons)
    logs = []
    for path, (kind, body) in files.items():
        if kind == "skill_run":
            try:
                logs.append(_log(scope, path, body))
            except _Rejected as exc:
                reasons.add(str(exc))
            except _INVALID:
                reasons.add("invalid_receipt")

    events, entries = [], []
    if not reasons:
        try:
            with TemporaryDirectory() as directory:
                events, entries = _native(Path(directory).resolve(), files, scope, logs, mappings, reasons)
        except _Rejected as exc:
            reasons.add(str(exc))
        except _INVALID:
            reasons.add("invalid_process_history")

    try:
        active = _active(mappings, withdrawals, reasons)
        if not events or "invalid_withdrawal" in reasons:
            active = [row for row in active if row.get("relationship") != "execution"]
        snapshot = trace_index.rebuild(events, entries, steps, logs, active,
                                       authorized_workspaces=allowed, generation=generation)
    except _INVALID:
        return _empty("invalid_trace_input")
    return replace(snapshot, reasons=snapshot.reasons.union(reasons))
