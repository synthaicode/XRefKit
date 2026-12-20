"""Read-only trace joins over authorized JSON projections.

Callers supply native-validated receipts, ordered process events, expected
steps and public generation metadata. No files are resolved or opened here.
"""
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from hashlib import sha256
import json
from types import MappingProxyType


_SCOPE = ("repository", "workspace", "copy", "project")
_REQUEST = ("request_id", "request_revision")
_STEP = _REQUEST + ("plan_hash", "plan", "revision", "revision_source",
                    "detail_plan", "task", "step_id")


@dataclass(frozen=True, slots=True)
class Snapshot:
    records: Mapping
    links: Mapping
    coverage: Mapping
    provenance: Mapping
    generation: Mapping
    reasons: frozenset[str]

    @property
    def complete(self):
        return bool(self.coverage) and not self.reasons and all(
            state == "confirmed" for state in self.coverage.values()
        )


@dataclass(frozen=True, slots=True)
class Changes:
    added: Mapping
    removed: Mapping
    changed: Mapping


def _freeze(value):
    if isinstance(value, Mapping):
        return MappingProxyType({k: _freeze(value[k]) for k in sorted(value)})
    if isinstance(value, (list, tuple)):
        return tuple(map(_freeze, value))
    if isinstance(value, (set, frozenset)):
        return frozenset(map(_freeze, value))
    return value


def _digest(value):
    wire = json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
    return sha256((wire + "\n").encode("utf-8")).hexdigest()


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _key(row, fields):
    values = []
    for field in fields:
        value = row.get(field)
        if field in ("revision", "request_revision"):
            if type(value) is not int or value < 1:
                return None
        elif not _text(value):
            return None
        values.append(value)
    return tuple(values)


def _unique(rows, fields, reason, reasons):
    groups = defaultdict(list)
    for scope, row in rows:
        key = _key(row, fields)
        if key is None:
            reasons.add("invalid_" + fields[-1])
        else:
            groups[scope + key].append(row)
    result = {}
    for key, group in groups.items():
        if len(group) == 1:
            result[key] = group[0]
        else:
            conflict = fields == ("run_id",) and any(row != group[0] for row in group)
            reasons.add("conflicting_run_logs" if conflict else reason)
            result[key] = None  # distinguish ambiguous keys from absent ones
    return result


def _history(events, reasons):
    proposals, approvals, sends, results = {}, {}, {}, {}
    current = {}
    for scope, event in events:
        op, value = event["operation"], event["value"]
        if op == "propose":
            table, key = proposals, scope + (_digest(value),)
            if value.get("project", scope[-1]) != scope[-1]:
                reasons.add("scope_mismatch")
                event = None
        elif op == "approve":
            digest = value.get("plan_hash")
            table, key = approvals, scope + (digest,)
            if (not proposals.get(key) or "previous" not in value
                    or value["previous"] != current.get(scope) or not value.get("decisions")):
                reasons.add("plan_hash_mismatch")
                event = None
            elif key not in approvals:
                current[scope] = digest
        elif op == "dispatch":
            table, key = sends, scope + (_digest(value),)
            if not current.get(scope) or value.get("plan_hash") != current[scope]:
                reasons.add("plan_hash_mismatch")
                event = None
        elif op == "task_result":
            table, key = results, scope + (value.get("dispatch_id"),)
            if key not in sends:
                reasons.add("dispatch_id_mismatch")
                event = None
            elif sends[key] and sends[key]["value"]["plan_hash"] != current[scope]:
                reasons.add("plan_hash_mismatch")
                event = None
        else:
            continue
        if key in table:
            reasons.add("duplicate_" + op)
            event = None
        table[key] = event
    return proposals, approvals, sends, results


def _execution(scope, row, log, steps, revisions, history):
    """Return the confirmed key and sources, or a safe diagnostic."""
    proposals, approvals, sends, results = history
    master = scope + (row["plan_hash"],)
    dispatch = scope + (row["dispatch_id"],)
    send, result = sends.get(dispatch), results.get(dispatch)
    if dispatch not in sends or dispatch not in results:
        return "dispatch_id_mismatch"
    proposal, approval = proposals.get(master), approvals.get(master)
    if master not in proposals or master not in approvals:
        return "plan_hash_mismatch"
    if not all((send, result, proposal, approval)):
        return None  # already diagnosed during replay
    request = send["value"]
    for field in ("plan_hash", "detail_plan", "task"):
        if row[field] != request.get(field):
            return field + "_mismatch"

    entry_key = scope + (row["plan"], row["revision"])
    if entry_key not in revisions:
        return "revision_source_mismatch"
    entry = revisions[entry_key]
    if entry is None:
        return None
    if entry.get("approval", {}).get("status") != "approved":
        return "unapproved_revision"
    plan = proposal["value"]
    details = [d for d in plan["detail_plans"] if d["id"] == row["detail_plan"]]
    if len(details) != 1:
        return "detail_plan_mismatch"
    detail = details[0]
    if entry.get("source") != row["revision_source"] or detail.get("source") != entry["source"]:
        return "revision_source_mismatch"
    if not entry.get("plan_hash") or entry["plan_hash"] != detail.get("plan_hash"):
        return "plan_hash_mismatch"
    tasks = [task for group in plan["work_groups"] for task in group["tasks"]
             if task["id"] == row["task"]
             and task.get("detail_plan", group.get("detail_plan")) == row["detail_plan"]]
    if len(tasks) != 1:
        return "task_mismatch"
    key = scope + _key(row, _STEP)
    if key not in steps:
        return "missing_expected_step"
    if steps[key] is None:
        return None

    outcome = result["value"]
    receipt = outcome.get("skill_run") or {}
    if receipt.get("run_id", row["run_id"]) != row["run_id"]:
        return "run_id_mismatch"
    if log.get("work_item_id") != row["dispatch_id"]:
        return "dispatch_id_mismatch"
    if (outcome.get("status") != "done" or log.get("closure") != "done"
            or any(receipt.get(k) != log[k] for k in ("path", "sha256"))
            or tasks[0].get("skill", log["skill_id"]) != log["skill_id"]):
        return "contradictory_run_log"
    refs = outcome.get("evidence_refs")
    if not isinstance(refs, (list, tuple)) or not refs or not all(map(_text, refs)):
        return "missing_evidence"
    sources = [event.get("source_ref") for event in (proposal, approval, send, result)]
    if not all(map(_text, sources)):
        return "missing_source"
    return key, (entry["source"], *sources, *refs)


def rebuild(events, entries, steps, logs, mappings, *, authorized_workspaces, generation):
    """Reconstruct from scratch. Only process history has significant order."""
    reasons = set()
    allowed = frozenset(authorized_workspaces)

    def visible(rows):
        for row in rows:
            if row.get("workspace") not in allowed:
                reasons.add("inaccessible_workspace")
                continue
            scope = _key(row, _SCOPE)
            if scope is None:
                reasons.add("scope_mismatch")
                continue
            yield scope, row

    history = _history(visible(events), reasons)
    revisions = _unique(((s, r) for s, r in visible(entries) if r.get("type") == "revision"),
                        ("plan", "revision"), "duplicate_revision", reasons)
    expected = _unique(visible(steps), _STEP, "duplicate_step", reasons)
    runs = _unique(visible(logs), ("run_id",), "duplicate_run_log", reasons)
    rows = _unique(visible(mappings), ("mapping_id",), "duplicate_mapping", reasons)
    coverage = dict.fromkeys(expected, "uncovered")
    records, links, provenance = {}, {}, {}
    for key, log in runs.items():
        if log is not None:
            if _key(log, ("path", "sha256", "skill_id", "closure")):
                records[key] = log
            else:
                reasons.add("contradictory_run_log")

    work_items = {key[:-1] + (log["work_item_id"],) for key, log in records.items()
                  if _text(log.get("work_item_id"))}
    run_ids = {key[-1] for key in runs}
    owners = defaultdict(list)
    for key, row in rows.items():
        if row is None:
            continue
        scope = key[:-1]
        relation = row.get("relationship")
        if not _text(row.get("source_ref")):
            reasons.add("missing_source")
            continue
        if not _text(row.get("run_id")):
            reasons.add("run_id_mismatch")
            continue
        if relation == "execution":
            valid = _key(row, _STEP + ("dispatch_id",))
        elif relation in ("inquiry", "repository_common"):
            fields = _REQUEST if relation == "inquiry" else ()
            forbidden = _STEP[len(fields):] + ("dispatch_id",)
            valid = _key(row, fields) is not None and not any(k in row for k in forbidden)
        else:
            valid = False
        if not valid:
            reasons.add("invalid_mapping")
            continue

        run = scope + (row["run_id"],)
        if run not in runs:
            if row["run_id"] in run_ids:
                reasons.add("scope_mismatch")
            elif relation == "execution" and scope + (row["dispatch_id"],) in work_items:
                reasons.add("run_id_mismatch")
            else:
                reasons.add("missing_run_log")
            continue
        if run not in records:
            continue
        log = records[run]
        sources = (row["source_ref"], log["path"])
        step = None
        if relation == "execution":
            match = _execution(scope, row, log, expected, revisions, history)
            if match is None:
                continue
            if isinstance(match, str):
                reasons.add(match)
                continue
            step, refs = match
            sources += refs
        identity = (run, relation, _key(row, _REQUEST), step)
        owners[identity].append((key, sources))

    for (_, _, _, step), group in owners.items():
        if len(group) != 1:
            reasons.add("duplicate_mapping")
            continue
        key, sources = group[0]
        links[key] = rows[key]
        provenance[key] = frozenset(sources)
        if step is not None:
            coverage[step] = "confirmed"

    planned = {key[:len(_SCOPE)] + (step["plan_hash"],)
               for key, step in expected.items() if step is not None}
    _, approvals, _, _ = history
    for master, approval in approvals.items():
        if approval and master not in planned:
            reasons.add("missing_expected_step")

    return Snapshot(_freeze(records), _freeze(links), _freeze(coverage),
                    _freeze(provenance), _freeze(generation), frozenset(reasons))


def diff(before, after):
    """Compare indexed rows. A link owns its provenance across insertion/deletion."""
    added, removed, changed = {}, {}, {}
    for kind, old, new in (("record", before.records, after.records),
                           ("link", before.links, after.links),
                           ("coverage", before.coverage, after.coverage),
                           ("provenance", before.provenance, after.provenance)):
        if kind != "provenance":
            added.update({(kind, k): new[k] for k in new.keys() - old.keys()})
            removed.update({(kind, k): old[k] for k in old.keys() - new.keys()})
        for k in old.keys() & new.keys():
            if old[k] != new[k] and (kind != "provenance" or before.links[k] == after.links[k]):
                changed[kind, k] = old[k], new[k]
    return Changes(_freeze(added), _freeze(removed), _freeze(changed))
