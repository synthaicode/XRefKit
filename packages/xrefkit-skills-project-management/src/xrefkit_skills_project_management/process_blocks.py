"""Approved parallel task blocks and verified product handoffs (process schema 2)."""

from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from datetime import datetime, timezone
from pathlib import Path
import subprocess

from . import process as p
from . import criteria_learning, dependency_gate, public_binding
from .schedule import ScheduleError, _bytes, _date, _fields, _hash, _lock, _require, _text


from xrefkit import skillrun


def progress_log(dispatch_id):
    return f"work/sessions/pm-{dispatch_id}.md"


def observed_progress(root, dispatch_id, task):
    """Read a host's live Core log without treating progress as a task receipt."""
    ref = progress_log(dispatch_id)
    path = (root / ref).resolve()
    if not path.is_relative_to(root):
        return None
    try:
        with path.open(encoding="utf-8") as stream:
            text = stream.read()
        updated = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
    except (OSError, UnicodeError):
        return None
    if (not skillrun._has_opened_run_gate(text)
            or skillrun._log_field(text, "work_item_id") != dispatch_id
            or skillrun._log_skill_id(text) != task["skill"]):
        return None
    return {"log": ref, "updated_at": updated.isoformat(timespec="seconds"),
            "phases": {name: skillrun._section_status(text, name) for name in
                       ("Execution Role", "Check Role", "Quality Gate", "Closure Gate")}}


def _tasks(plan):
    return {(task["detail_plan"], task["id"]): task for group in plan["work_groups"]
            for task in group["tasks"]}


def _requirement_context(plan, task):
    ids = set(task["requirement_ids"])
    requirements = [row for row in plan["requirements"] if row["id"] in ids]
    criteria = [row for row in plan.get("evaluation_criteria", ()) if row["requirement_id"] in ids]
    statements = {}
    for criterion in criteria:
        statements.setdefault(criterion["requirement_id"], []).append(criterion["statement"])
    requirements = [dict(row, acceptance="\n".join(statements[row["id"]]))
                    if row["id"] in statements else row for row in requirements]
    basis = {source for row in requirements for source in row["basis"]}
    return {
        "requirements": requirements,
        **({"evaluation_criteria": criteria} if criteria else {}),
        "analysis_sources": [row for row in plan["analysis_sources"] if row["id"] in basis],
        "policies": [row for row in plan["policies"] if ids.intersection(row["requirements"])],
        "quality_model_ref": plan["quality_model"]["source_ref"],
        "rules_ref": plan["rules_ref"],
    }


def validate(plan, expected):
    sources = p._index(plan.get("analysis_sources"), ("kind", "source_ref", "finding"),
                       optional=("domain_origin",))
    for source in sources.values():
        for field in ("kind", "source_ref", "finding"):
            _text(source[field], field)
        if source["kind"] == "domain_knowledge":
            _require(source.get("domain_origin") in ("knowledge", "existing_system", "system_operations"),
                     "identify the domain knowledge origin")
        else:
            _require("domain_origin" not in source, "domain_origin applies to domain knowledge")
    model = plan.get("quality_model")
    _fields(model, ("source_ref", "characteristics"))
    _text(model["source_ref"], "quality model source")
    p._refs(model["characteristics"], "quality characteristics")
    characteristics = dict.fromkeys(model["characteristics"])
    requirements = {row["id"]: row for row in plan["requirements"]}
    for row in requirements.values():
        p._references(row.get("basis"), "requirement basis", sources)
        p._references(row.get("characteristics"), "quality characteristics", characteristics)
        if not any(c["requirement_id"] == row["id"] for c in plan.get("evaluation_criteria", ())):
            _text(row.get("acceptance"), "requirement acceptance condition")
    stages = plan.get("execution_order")
    _require(isinstance(stages, list) and stages, "define execution stages during planning")
    tasks = _tasks(plan)
    assessments = {}
    visited, available, covered = set(), set(), set()
    for stage in stages:
        _require(isinstance(stage, list) and stage, "each stage needs at least one task")
        produced = set()
        for step in stage:
            _fields(step, ("detail_plan", "task"))
            key = step["detail_plan"], step["task"]
            _require(key in expected and key not in visited, "invalid or repeated planned block")
            visited.add(key)
            task = tasks[key]
            p._references(task.get("requirement_ids"), "task requirements", requirements)
            covered.update(task["requirement_ids"])
            for field in ("purpose", "goal"):
                _text(task.get(field), field)
            _require(isinstance(task.get("inputs"), list) and set(task["inputs"]) <= available,
                     "inputs must identify products from prior stages")
            outputs = task.get("outputs")
            _require(isinstance(outputs, list) and outputs and len(set(outputs)) == len(outputs),
                     "each block must declare unique outputs")
            _require(not set(outputs) & (available | produced), "product must have a single producer")
            if task["skill"] == "current_artifact_assessment":
                _require(len(outputs) == 1, "assessment must declare a single observation report")
                assessments[outputs[0]] = task["requirement_ids"]
            if task["skill"] == "stakeholder_agreement_point_design":
                assessed = {req for product in task["inputs"] for req in assessments.get(product, ())}
                _require(set(task["requirement_ids"]) <= assessed,
                         "agreement design needs prior assessment outputs covering its requirements")
            produced.update(outputs)
        available.update(produced)
    _require(visited == expected, "plan must assign every task to an execution stage")
    _require(covered == requirements.keys(), "each derived requirement needs a planned task")


def next_stage(master, states):
    rows = {(state["detail_plan"], state["task"]): (state, task, source)
            for state, task, source in states}
    for stage in master["plan"]["execution_order"]:
        pending = []
        for step in stage:
            row = rows[step["detail_plan"], step["task"]]
            state = row[0]
            if state["status"] != "done" and not master["groups"][state["group"]]["branch_excluded"]:
                pending.append(row)
        if pending:
            return pending
    return []


def _products(products, expected):
    _require(isinstance(products, dict) and set(products) == set(expected),
             "required task outputs differ from reported products")
    for product in products.values():
        _fields(product, ("path", "sha256"))
        _text(product["path"], "artifact path")
        _require(isinstance(product["sha256"], str) and len(product["sha256"]) == 64
                 and all(c in "0123456789abcdef" for c in product["sha256"]), "invalid artifact hash")


def _verify_files(root, products):
    for key, product in products.items():
        path = (root / product["path"]).resolve()
        _require(path.is_relative_to(root) and path.is_file(), f"missing product: {key}")
        _require(_hash(path.read_bytes()) == product["sha256"], f"product version mismatch: {key}")


def validate_receipt(plan, dispatch, result):
    task = _tasks(plan)[dispatch["detail_plan"], dispatch["task"]]
    criteria_learning.check_applications(task, result)
    _products(result.get("products"), task["outputs"])
    _products({"run": result.get("skill_run")}, ["run"])


def verify_run(root, dispatch_id, task, result):
    run = result["skill_run"]
    _verify_files(root, {"run": run})
    _, errors = skillrun._validate_handoff_sources(root, [run["path"]])
    _require(not errors, "Skill Run handoff validation failed: " + ", ".join(errors))
    log = (root / run["path"]).read_text(encoding="utf-8")
    if "public_skill_lock" in task:
        _require(run["path"] == progress_log(dispatch_id), "receipt references another public Skill Run")
        public_binding.verify_log(log, task["public_skill_lock"])
    _require(skillrun._log_skill_id(log) == task["skill"], "Skill Run uses another Skill")
    _require(skillrun._log_field(log, "work_item_id") == dispatch_id,
             "Skill Run does not belong to this dispatch")
    _require(skillrun._log_field(log, "executor_context") == "isolated_subagent_required",
             "task requires an isolated Skill Run")
    for section in ("Execution Role", "Check Role", "Quality Gate", "Closure Gate"):
        _require(skillrun._section_status(log, section) == "done", f"{section} is incomplete")
    outputs = {item["artifact_id"]: item["target"] for item in skillrun._parse_artifacts(log)
               if item["kind"] == "output" and item["status"] == "done"}
    for key, product in result["products"].items():
        _require(outputs.get(key) == product["path"], f"product {key} is not a completed Skill Run output")
    _verify_files(root, result["products"])
    criteria_learning.check_applications(task, result, root=root)
    if task["skill"] == "current_artifact_assessment":
        report, = result["products"].values()
        document = p._read(root / report["path"])
        _fields(document, ("observations",))
        rows = document["observations"]
        _require(isinstance(rows, list) and rows, "assessment needs at least one observation")
        for row in rows:
            _fields(row, ("artifact_id", "status", "source_ref", "observation"),
                    ("revision", "location", "owner"))
            for field in ("artifact_id", "source_ref", "observation"):
                _text(row[field], field)
            _require(row["status"] in ("inspected", "absent", "unavailable"), "invalid observation status")
            for field in (("revision", "location") if row["status"] == "inspected" else ("owner",)):
                _text(row.get(field), field)


def _run(root, request, task, source, available, runner, context):
    dispatch_id = _hash(_bytes(request))
    try:
        missing = set(task["inputs"]) - available.keys()
        _require(not missing, f"missing predecessor products: {sorted(missing)}")
        inputs = {key: available[key] for key in task["inputs"]}
        _verify_files(root, inputs)
        startup = {}
        if task.get("knowledge_bindings"):
            startup["artifact_criteria"] = [
                {"binding": item, "knowledge": criteria_learning.read_rule(root, item)}
                for item in task["knowledge_bindings"]]
            startup["criteria_instructions"] = (
                "Create the output using current requirements and applicable criteria. "
                "Review it against the cited rule and return criteria_applications in planned order, "
                "each with binding, applied (boolean), excerpt (verbatim from output if applied), and reason.")
        if "public_skill_lock" in task:
            startup["skill_startup"] = public_binding.open_run(root, task, dispatch_id, progress_log(dispatch_id))
        try:
            result = runner({**request, **startup, "stage": "skill_run", "dispatch_id": dispatch_id,
                             "progress_log": progress_log(dispatch_id),
                             "work_item_id": dispatch_id, "execution_mode": "subagent_required",
                             "work": task, "schedule_task": source, "inputs": inputs,
                             "requirement_context": context})
            _fields(result, ("dispatch_id", "status", "evidence_refs"),
                    ("skill_run", "products", "reason", "finished_on", "criteria_applications"))
            _require(result["dispatch_id"] == dispatch_id, "unexpected dispatch ID")
            p._task_result(result)
            if result["status"] == "blocked":
                _text(result.get("reason"), "blocked task reason")
        except (ValueError, OSError, TypeError, KeyError, subprocess.SubprocessError) as exc:
            return {
                "dispatch_id": dispatch_id, "status": "unknown",
                "reason": f"The runner outcome could not be accepted ({type(exc).__name__}).",
            }
        if result["status"] == "blocked":
            return result
        _require(_date(result["finished_on"]) >= _date(request["as_of"]), "invalid block finish date")
        _products(result.get("products"), task["outputs"])
        _products({"run": result.get("skill_run")}, ["run"])
        verify_run(root, dispatch_id, task, result)
        return result
    except (ValueError, OSError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        return {
            "dispatch_id": dispatch_id, "status": "blocked", "reason": str(exc) or type(exc).__name__,
            "evidence_refs": [dispatch_id],
        }


def advance(root, as_of, runner, *, expected_revision=None):
    start = p._take_gate()
    root = Path(root).resolve()
    p._check_dispatch(root, runner, start)
    gate = start.authorize if type(start) is p._StartGate else start
    # Refuse direct starts before creating the persistent runner guard.
    if gate is None:
        _require(not p._managed(root, p._events(root)), "independent role start required")
    completed = []
    with _lock(root / ".process-runner"):
        if expected_revision is None:
            expected_revision = p.current(root)["plan_hash"]
        dependency_gate.refresh(root, expected_revision)
        while True:
            with _lock(root):
                events = p._events(root)
                managed = p._managed(root, events)
                _require(not managed or gate is not None, "independent role start required")
                if gate is not None and not completed:
                    _require(managed, "missing role history")
                    gate(root, events, None)
                schedules, actuals = {}, {}
                master = p._current(root, events, schedules=schedules, actuals=actuals)
                digest = master["plan_hash"]
                if expected_revision != digest or master["plan"]["schema_version"] != 2:
                    return {"stop": "master_changed", "results": completed}
                states = list(p._task_states(master, schedules, actuals, as_of))
                progress = p._progress(master, states, as_of)
                stage = next_stage(master, states)
                active = list(master["executions"].values())
                outstanding = [key for key, item in master["executions"].items()
                               if item["status"] == "running"]
                if outstanding:
                    return {"stop": "reconciliation_required", "dispatch_ids": outstanding,
                            "progress": progress, "results": completed}
                if any(item["status"] == "blocked" for item in active):
                    recovery = p._recovery_state(events)
                    return {"stop": recovery["stage"], "progress": progress, "results": completed,
                            "recovery": recovery}
                if master["unrouted_items"]:
                    stage = [row for row in stage if master["routed_inputs"].get(
                        row[0]["detail_plan"], {}).get(row[0]["task"]) and row[0]["status"] == "ready"]
                    if not stage:
                        return {"stop": p._routing_stop(events, master), "progress": progress, "results": completed}
                if not stage or any(row[0]["status"] != "ready" for row in stage):
                    return {"stop": "no_eligible_task", "progress": progress, "results": completed}
                available = {key: value for item in active for key, value in item.get("products", {}).items()}
                jobs = []
                for state, task, source in stage:
                    request = {"plan_hash": digest, "detail_plan": state["detail_plan"],
                               "task": state["task"], "as_of": as_of,
                               "confirmation_inputs": master["groups"][state["group"]]["confirmation_inputs"]}
                    items = master["routed_inputs"].get(state["detail_plan"], {}).get(state["task"])
                    if items:
                        request["routed_items"] = items
                    jobs.append((request, task, source, _requirement_context(master["plan"], task)))
                requests = [job[0] for job in jobs]
                if gate is not None:
                    if completed:
                        return {"results": completed, "stop": "start_required", "progress": progress}
                    gate(root, events, requests)
                if (any(dependency_gate.blocked(master, dependency_gate.ref(req)) for req in requests)
                        or not dependency_gate.prepare(root, master, events, requests, runner)):
                    p._save_events(root, events)
                    return {"results": completed, "stop": "dependency_check_required",
                            "progress": p.status(root, as_of, events=events)}
                if gate is not None:
                    gate(root, events, requests, reserve=True)
                events.extend({"operation": "dispatch", "value": req} for req in requests)
                p._replay(events)
                p._save_events(root, events)
            with ThreadPoolExecutor() as pool:
                # Each parallel runner needs its own copy of the host's policy context.
                futures = [pool.submit(copy_context().run, _run, root, request, task, source,
                                       available, runner, context)
                           for request, task, source, context in jobs]
                for future in futures:
                    result = future.result()
                    if result["status"] == "unknown":
                        p.record(root, "dispatch_issue", {"dispatch_id": result["dispatch_id"],
                                                          "reason": result["reason"]})
                    else:
                        p.record(root, "task_result", result)
                        completed.append(result)
            p._check_dispatch(root, runner, start)
