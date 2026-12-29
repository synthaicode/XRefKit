"""Deterministic Brownfield output planning and offline PM proposal import."""

import json
from datetime import datetime
from graphlib import TopologicalSorter
from hashlib import sha256
from pathlib import Path

from xrefkit_skills_brownfield.understanding import analyze_understanding
from xrefkit_skills_project_management import process, schedule


_REQUIRED = {
    "current": (),
    "design": ("current",),
    "fixtures": ("design",),
    "test_design": ("design",),
    "tests": ("fixtures", "test_design"),
    "implementation": ("tests",),
    "verification": ("implementation",),
}

# Theme, skill, completion condition and verification method.
_WORK = {
    "current": ("Current practice", "brownfield", "Document observed behavior",
                "Compare observations with source evidence"),
    "design": ("Change design", "design", "Specify changes and preserved behavior",
               "Trace design decisions to the request and current practice"),
    "fixtures": ("Test data", "fixtures", "Prepare reproducible examples",
                 "Check sample inputs and expected values against the design"),
    "test_design": ("Test coverage", "test_design", "Define cases and expected results",
                    "Review coverage of requirements and boundary cases"),
    "tests": ("Executable tests", "test_implementation", "Implement cases with fixtures",
              "Check assertions and run the focused suite"),
    "implementation": ("Product change", "implementation_flow", "Implement the design",
                       "Run the approved tests against the change"),
    "verification": ("Acceptance evidence", "verification", "Record verification results",
                     "Review results against the request and regression criteria"),
}


def _digest(value):
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
                     allow_nan=False)
    return sha256(raw.encode()).hexdigest()


def _text(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Expected nonblank {field}")
    return value


def _fields(row, strings, other=()):
    if not isinstance(row, dict) or row.keys() != set(strings).union(other):
        raise ValueError(f"Expected fields {(*strings, *other)}")
    for field in strings:
        _text(row[field], field)


def _section(markdown, heading):
    lines = markdown.splitlines()
    matches = [i for i, line in enumerate(lines) if line == f"## {heading}"]
    if len(matches) != 1:
        raise ValueError(f"Expected one section for {heading}")
    start, = matches
    end = next((i for i in range(start + 1, len(lines))
                if lines[i].startswith(("# ", "## "))), len(lines))
    if not any(line.strip() for line in lines[start + 1:end]):
        raise ValueError(f"Empty section for {heading}")
    return start + 1, lines[start:end]


def _documents(documents):
    if not isinstance(documents, list):
        raise ValueError("Expected a document list")
    docs, evidence, sources = {}, {}, {}
    for doc in documents:
        _fields(doc, ("id", "version", "source", "markdown", "heading"), ("depends", "approval"))
        key, source, body = doc["id"], doc["source"], doc["markdown"]
        if key not in _REQUIRED or key in docs:
            raise ValueError(f"Unknown or duplicate output {key}")
        if sources.setdefault(source, body) != body:
            raise ValueError(f"Inconsistent document bodies for {source}")
        if doc["approval"] is not None:
            _text(doc["approval"], "approval")
        deps = doc["depends"]
        if not isinstance(deps, list) or any(_text(d, "dependency") not in _REQUIRED for d in deps):
            raise ValueError(f"Invalid dependencies for {key}")
        if len(deps) != len(set(deps)):
            raise ValueError(f"Duplicate dependency for {key}")
        docs[key] = dict(doc, depends=sorted(deps))
        start, section = _section(body, doc["heading"])
        evidence[key] = dict(source=source, heading=doc["heading"],
                             lines=[start, start + len(section) - 1],
                             sha256=sha256("\n".join(section).encode()).hexdigest())
    return docs, evidence


def _decision(doc, version, blocked):
    if doc is None:
        return "create", "No section supplied"
    reasons = []
    if not doc["approval"]:
        reasons.append("No approval supplied")
    if doc["version"] != version:
        reasons.append(f"Section baseline {doc['version']} differs from {version}")
    if blocked:
        reasons.append("Predecessors require work: " + ", ".join(blocked))
    if reasons:
        return "revise", ". ".join(reasons)
    return "reuse", f"Approved for {version} by reference {doc['approval']}"


def build_plan(request, documents):
    """Validate the whole graph, then project the requested goal and its ancestors."""
    _fields(request, ("project", "text", "ref", "goal", "version"))
    goal = request["goal"]
    if goal not in _REQUIRED:
        raise ValueError("Unknown goal")
    docs, evidence = _documents(documents)
    graph = {key: sorted(set(required).union(docs.get(key, {}).get("depends", [])))
             for key, required in _REQUIRED.items()}
    order = list(TopologicalSorter(graph).static_order())
    needed = {goal}
    for key in reversed(order):
        if key in needed:
            needed.update(graph[key])

    outputs, reused = [], set()
    for key in order:
        if key not in needed:
            continue
        deps = graph[key]
        action, reason = _decision(docs.get(key), request["version"],
                                   [d for d in deps if d not in reused])
        if action == "reuse":
            reused.add(key)
        theme, skill, completion, verification = _WORK[key]
        outputs.append(dict(id=key, depends=deps, action=action, reason=reason,
                            theme=theme, skill=skill, completion=completion,
                            verification=verification, evidence=evidence.get(key)))
    plan = dict(request=request.copy(), documents=[docs[k] for k in sorted(docs)], outputs=outputs)
    plan["start"] = ready(plan, ())
    plan["digest"] = _digest(plan)
    return plan


def ready(plan, completed):
    """Return runnable work after a predecessor-closed set of completed tasks."""
    tasks = {r["id"]: set(r["depends"]) for r in plan["outputs"] if r["action"] != "reuse"}
    try:
        done = set(completed)
    except TypeError as exc:
        raise ValueError("Expected completed task IDs") from exc
    if not done <= tasks.keys():
        raise ValueError("Unknown completed task")
    eligible = {k for k, deps in tasks.items() if deps.intersection(tasks) <= done}
    if not done <= eligible:
        raise ValueError("Missing completed predecessor")
    return sorted(eligible - done)


def from_understanding(snapshot, xid, goal, version, files):
    """Resolve only explicitly linked artifacts from the caller's in-memory files."""
    analysis = analyze_understanding(snapshot)
    if not isinstance(files, dict):
        raise ValueError("Expected a file mapping")

    def matching(section):
        return [row for row in analysis["sections"][section] if xid in row["requirement_xids"]]

    requirements = matching("requirements")
    if len(requirements) != 1 or requirements[0]["status"] != "confirmed":
        raise ValueError("Expected one confirmed requirement")
    if any(row["status"] in ("open", "conflict") for row in matching("confirmations")):
        raise ValueError("Unresolved confirmation")
    approvals = {}
    for method in matching("approach"):
        if method["status"] == "hold":
            raise ValueError("Approach on hold")
        if method["status"] == "approved" and method["approval_refs"]:
            for key in method["artifact_refs"]:
                approvals.setdefault(key, set()).update(method["approval_refs"])

    documents = []
    for artifact in snapshot["artifacts"]:
        if xid not in artifact["requirement_xids"]:
            continue
        key, source = artifact["id"], artifact["ref"]
        body = _text(files.get(source), source)
        if artifact["revision"] != "sha256:" + sha256(body.encode()).hexdigest():
            raise ValueError(f"Revision mismatch for {source}")
        _, section = _section(body, key)
        if not section[1].startswith("Depends: "):
            raise ValueError(f"Expected Depends declaration for {key}")
        value = section[1].removeprefix("Depends: ").strip()
        deps = [] if value == "-" else [item.strip() for item in value.split(",")]
        approval = min(approvals.get(key, ()), default=None)
        documents.append(dict(id=key, version=version, source=source, heading=key,
                              markdown=body, depends=deps, approval=approval))
    request = dict(project=analysis["project_id"], text=requirements[0]["text"],
                   ref=f"{xid}@sha256:{_digest(snapshot)}", goal=goal, version=version)
    return build_plan(request, documents)


def _pm_records(plan, start):
    request = plan["request"]
    pin = "sha256:" + plan["digest"]
    version = request["version"]
    reused, tasks, scheduled = {}, [], []
    for row in plan["outputs"]:
        key = row["id"]
        evidence = row["evidence"]
        refs = []
        if evidence:
            refs.append(f"{evidence['source']}#{evidence['heading']}@sha256:{evidence['sha256']}")
        if row["action"] == "reuse":
            reused[key] = dict(id=key, version_ref=f"{key}@{version}", evidence_ref=refs[0],
                               assessment="usable", action="reuse", requirements=["request"])
            continue

        inputs = [reused[d]["version_ref"] if d in reused else d for d in row["depends"]]
        edges = [dict(task=d, type="FS", lag=0) for d in row["depends"] if d not in reused]
        scheduled.append(dict(
            id=key, label=row["theme"], duration=1, depends_on=edges,
            requirement_xids=[], evidence_refs=refs, decision_refs=[], hold_refs=[],
            work_ref=f"work/{plan['digest']}/{key}",
        ))
        tasks.append(dict(
            id=key, detail_plan="delivery", skill=row["skill"], skill_version="1",
            capability=key, purpose=row["theme"], inputs=inputs, outputs=[key],
            completion=row["completion"], verification=row["verification"],
        ))

    detail = dict(
        schema_version=1, plan_id="delivery", kind="execution", start=start, rules_ref=pin,
        calendar=dict(working_weekdays=[0, 1, 2, 3, 4], holidays=[]), tasks=scheduled,
    )
    master = dict(
        schema_version=1, project=request["project"], goal=request["text"], rules_ref=pin,
        stakeholders=[dict(id="owner", authority_ref=f"{pin}#owner", approve_plan=True)],
        requirements=[dict(id="request", kind="deliverable", text=request["text"],
                           source_ref=request["ref"])],
        policies=[], reuse=list(reused.values()),
        milestones=[dict(
            id="acceptance", purpose=f"Accept {request['goal']}", reviewers=["owner"],
            requirements=["request"], policies=[], planned_date=None,
            criteria=[task["verification"] for task in tasks],
            artifacts=[task["id"] for task in tasks],
        )],
        work_groups=[{"id": "delivery", "from": None, "to": "acceptance",
                      "purpose": request["text"], "tasks": tasks}],
        execution_order=[dict(detail_plan="delivery", task=task["id"]) for task in tasks],
    )
    return detail, master


def import_plan(root: Path, plan, expected_digest, metadata):
    """Save externally approved detail work and propose the master for separate approval."""
    if not isinstance(plan, dict):
        raise ValueError("Expected a plan")
    canonical = build_plan(plan.get("request"), plan.get("documents"))
    payload = {k: v for k, v in plan.items() if k != "digest"}
    if canonical != plan or canonical["digest"] != expected_digest or _digest(payload) != expected_digest:
        raise ValueError("Plan does not match the pinned canonical contents")
    if not canonical["start"]:
        return None

    approval = metadata.get("approval") if isinstance(metadata, dict) else None
    if not isinstance(approval, dict) or approval.get("status") != "approved":
        raise ValueError("Approved detail metadata required")
    _text(approval.get("actor"), "approval actor")
    _text(approval.get("record_ref"), "approval record")
    created = datetime.fromisoformat(_text(metadata.get("created_at"), "created_at"))
    detail, master = _pm_records(canonical, created.date().isoformat())
    revision = schedule.save(root, detail, metadata)
    master["detail_plans"] = [dict(id=detail["plan_id"], source=revision["source"],
                                   plan_hash=revision["plan_hash"])]
    return process.record(root, "propose", master)
