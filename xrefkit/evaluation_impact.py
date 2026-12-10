"""Compare evaluation baselines and report the scope for the existing change process."""


def _index(snapshot):
    nodes = {}
    for row in snapshot:
        key = row["id"]
        if not isinstance(key, str) or not key.strip() or key in nodes:
            raise ValueError("each artifact needs a distinct ID")
        if not isinstance(row["references"], list) or not all(isinstance(ref, str) for ref in row["references"]):
            raise ValueError("references must contain artifact IDs")
        if not row["revision"] or not row["kind"]:
            raise ValueError("missing artifact kind or revision")
        nodes[key] = row
    return nodes


def assess(before, after, reason, unresolved):
    """Both snapshots contain the artifacts in scope and their upstream references.

    Plan nodes represent proposed changes to plan contents. Re-evaluating an unchanged
    plan after a dependency change does not by itself constitute a proposed revision.
    """
    if not isinstance(reason, str) or not reason.strip() or not isinstance(unresolved, list):
        raise ValueError("reason and unresolved findings required")
    old, new = _index(before), _index(after)
    changed = {key for key in old.keys() | new.keys() if old.get(key) != new.get(key)}
    gaps = set(unresolved)
    affected = set(changed)
    downstream = {}
    for graph in (old, new):
        for key, node in graph.items():
            for ref in node["references"]:
                downstream.setdefault(ref, set()).add(key)
                if ref not in graph:
                    gaps.add(f"{key}: unresolved reference {ref}")
    pending = list(changed)
    while pending:
        for child in downstream.get(pending.pop(), ()):
            if child not in affected:
                affected.add(child)
                pending.append(child)
    known_kinds = {"overall_plan", "individual_plan", "checklist", "result", "requirement",
                   "assumption", "knowledge", "rule", "artifact", "evidence", "impact"}
    kinds = {graph[key]["kind"] for graph in (old, new) for key in changed if key in graph}
    gaps.update(f"unknown artifact kind: {kind}" for kind in sorted(kinds - known_kinds))
    if "overall_plan" in kinds or "requirement" in kinds:
        scope = "overall_plan"
    elif "individual_plan" in kinds:
        scope = "individual_plan"
    elif not changed:
        scope = "unchanged"
    elif kinds <= {"checklist"}:
        scope = "checklist_only"
    else:
        scope = "investigate"
    if gaps and scope in {"unchanged", "checklist_only"}:
        scope = "investigate"
    return {"scope": scope, "reason": reason, "changed": sorted(changed),
            "reevaluate": sorted(affected), "unresolved": sorted(gaps),
            "revisions": [{"id": key, "before": old.get(key, {}).get("revision"),
                           "after": new.get(key, {}).get("revision")} for key in sorted(changed)]}
