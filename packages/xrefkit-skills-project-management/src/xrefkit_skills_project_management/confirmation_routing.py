"""Project confirmation intake and exact approved task routes."""
from .schedule import _bytes, _fields, _hash, _require, _text


def routes(plan):
    result = {}
    for group in plan["work_groups"]:
        for task in group["tasks"]:
            if "confirmation_routes" not in task:
                continue
            entries = task["confirmation_routes"]
            _require(plan["schema_version"] == 2 and isinstance(entries, list) and entries,
                     "confirmation routes require a schema 2 task and a nonempty route list")
            for entry in entries:
                _fields(entry, ("kind", "subject"))
                key = (_text(entry["kind"], "kind"), _text(entry["subject"], "subject"))
                _require(key not in result and key[0] != "decision", "ambiguous or reserved confirmation route")
                result[key] = (task["detail_plan"], task["id"])
    return result


def split(submission, result):
    _fields(result, ("status", "items"))
    _require(result["status"] == "analyzed" and isinstance(result["items"], list) and result["items"],
             "confirmation needs analyzed items")
    remaining = submission["text"].strip()
    rows = []
    decisions = 0
    for index, item in enumerate(result["items"]):
        _fields(item, ("kind", "subject", "quote"))
        for name in item:
            _text(item[name], name)
        quote = item["quote"].strip()
        _require(remaining.startswith(quote), "confirmation excerpts must partition the source in order")
        remaining = remaining[len(quote):].lstrip()
        if item["kind"] == "decision":
            decision = submission.get("decision")
            _require(decision and item["subject"] == decision["operation"],
                     "decision item requires a matching host decision")
            decisions += 1
        rows.append({**item, "id": _hash(_bytes([submission["source_ref"], index])),
                     "source_ref": submission["source_ref"]})
    _require(not remaining and decisions == int("decision" in submission),
             "cover the complete confirmation and identify each host decision once")
    return {"submission": submission, "items": rows}


def pending(events, plan, executions, groups):
    bindings = routes(plan)
    consumed = {item["id"] for run in executions.values() if run["status"] in ("done", "running")
                for item in run.get("routed_items", [])}
    digest = _hash(_bytes(plan))
    used = {(r["detail_plan"], r["task"]) for r in executions.values()
            if r["plan_hash"] == digest}
    excluded = {(t["detail_plan"], t["id"]) for g in plan["work_groups"]
                if groups[g["id"]]["branch_excluded"] for t in g["tasks"]}
    assigned, missing = {}, []
    for event in events:
        if event["operation"] != "confirmation_items":
            continue
        for item in event["value"]["items"]:
            if item["kind"] == "decision" or item["id"] in consumed:
                continue
            key = bindings.get((item["kind"], item["subject"]))
            if key is None or key in used or key in excluded:
                missing.append(item)
            else:
                detail, task = key
                assigned.setdefault(detail, {}).setdefault(task, []).append(item)
    return assigned, missing


def basis(master):
    return _hash(_bytes([master["plan_hash"], sorted(item["id"] for item in master["unrouted_items"])]))


def check_revision(plan, master):
    bindings = routes(plan)
    missing = master["unrouted_items"]
    if missing or "routing_basis" in plan:
        _require(plan.get("routing_basis") == basis(master), "revised plan needs the current routing basis")
    outstanding = missing + [row for tasks in master["routed_inputs"].values()
                             for rows in tasks.values() for row in rows]
    _require(all((row["kind"], row["subject"]) in bindings for row in outstanding),
             "revised plan must cover each pending confirmation item")
