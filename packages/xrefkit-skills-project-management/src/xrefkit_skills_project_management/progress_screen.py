"""Read-only projection of process plans, receipts and their correlated Core logs."""

from collections import defaultdict
from datetime import date, datetime, timezone
from hashlib import sha256
from os import fstat
from pathlib import Path

from xrefkit import skillrun
from . import process, process_blocks, project_brief
from .schedule import calculate
from .progress_observations import observe_run, related_observations


def _log(root, dispatch_id, execution, task):
    receipt = execution.get("skill_run")
    ref = receipt["path"] if receipt else process_blocks.progress_log(dispatch_id)
    path = (root / ref).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        return None
    try:
        with path.open("rb") as stream:
            data = stream.read()
            updated = fstat(stream.fileno()).st_mtime
        text = data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    except (OSError, UnicodeError):
        return None
    if receipt and sha256(data).hexdigest() != receipt["sha256"]:
        return None
    run_id = skillrun._log_field(text, "run_id")
    if (not run_id or not skillrun._has_opened_run_gate(text)
            or skillrun._log_field(text, "work_item_id") != dispatch_id
            or skillrun._log_skill_id(text) != task["skill"]):
        return None
    return text, run_id, datetime.fromtimestamp(updated, timezone.utc).isoformat()


def read_run_log(project_root, plan_hash, dispatch_id, run_id=None):
    root = Path(project_root).resolve()
    if not (root / "process-history.json").resolve().is_relative_to(root):
        raise ValueError("履歴ファイルがプロジェクトの範囲外です")
    plans, current, _, runs = process._replay(process._events(root))
    run = runs.get(dispatch_id)
    if not current or current != plan_hash:
        raise ValueError("対象の計画版と実行を照合できません")
    tasks = process_blocks._tasks(plans[current])
    if not run and run_id:
        related = related_observations(root, current, runs, tasks, _log, only_dispatch=dispatch_id)
        if len(related) == 1 and related[0]["run_id"] == run_id:
            parent = runs[related[0]["parent_dispatch"]]
            task = tasks[parent["detail_plan"], parent["task"]]
            evidence = _log(root, dispatch_id, {}, task)
            if evidence and evidence[1] == run_id:
                return evidence[0]
    if not run or run["plan_hash"] != current:
        raise ValueError("対象の計画版と実行を照合できません")
    task = tasks[run["detail_plan"], run["task"]]
    evidence = _log(root, dispatch_id, run, task)
    if evidence is None or (run_id is not None and evidence[1] != run_id):
        raise ValueError("対象の実行ログを照合できません")
    return evidence[0]


def _run_phase(text):
    if skillrun._section_status(text, "Closure Gate") == "done":
        return "AI作業終了"
    for previous, label in (("Quality Gate", "終了確認中"), ("Check Role", "品質確認中"),
                            ("Execution Role", "チェック中")):
        if skillrun._section_status(text, previous) == "done":
            return label
    return "実行中"


def _running_phase(text):
    phase = _run_phase(text)
    if phase == "AI作業終了":
        return "waiting", "AI作業終了・PM受領待ち"
    return "running", phase


def _snapshot(root, events):
    plans, current, reviews, _ = process._replay(events)
    if not plans:
        raise ValueError("プロジェクトに計画がありません")
    digest = current or next(reversed(plans))
    plan = plans[digest]
    schedules, actuals = {}, {}
    master = process._current(root, events, schedules=schedules, actuals=actuals) if current else {}
    rows = {}
    if current:
        today = date.today().isoformat()
        states = list(process._task_states(master, schedules, actuals, today))
        for state in process._progress(master, states, today)["tasks"]:
            rows[state["detail_plan"], state["task"]] = state
    latest = {(run["detail_plan"], run["task"]): (key, run)
              for key, run in master.get("executions", {}).items()}
    products = {product for _, run in latest.values() if run["status"] == "done"
                for product in run.get("products", {})}
    nodes = _task_nodes(root, plan, master, rows, latest, products, reviews, schedules)
    _add_run_history(root, plan, master, nodes)
    by_dispatch = {node["dispatch_id"]: node for node in nodes.values() if node["dispatch_id"]}
    for event in events:
        value = event["value"]
        if event["operation"] == "criteria_evaluation" and value["dispatch_id"] in by_dispatch:
            from .criteria_learning import followups
            by_dispatch[value["dispatch_id"]].setdefault("criteria_evaluations", []).append({
                "followups": [{"route": row["route"], "action_ref": row["action_ref"]} for row in followups(value)],
                "xid": value["binding"]["xid"], "reviewer": value["binding"]["reviewer"],
                "axes": {k: v["result"] for k, v in value["axes"].items()}})
    excluded_products = {p for node in nodes.values() if node["state"] == "excluded" for p in node["outputs"]}
    stages = _stage_rows(plan, master, nodes, products, excluded_products)
    milestones = _milestone_rows(plan, master, nodes, stages, products, excluded_products, reviews)
    return dict(plan_hash=digest, approved=bool(current), project=plan["project"], stages=stages,
                project_goal=plan["goal"], project_summary=project_brief.summary(root, plan, events, plans),
                dependency_checks=master.get("dependency_checks", []), milestones=milestones)


def _add_run_history(root, plan, master, nodes):
    runs = master.get("executions", {})
    tasks = process_blocks._tasks(plan)
    by_task = defaultdict(list)
    for dispatch, run in runs.items():
        by_task[run["detail_plan"], run["task"]].append((dispatch, run))
    for key, node in nodes.items():
        node["dispatch_count"] = len(by_task[key])
        node["related_runs"] = []
        node["runs"] = []
        for dispatch, run in by_task[key]:
            if dispatch == node["dispatch_id"]:
                run_id = node["run_id"]
            else:
                evidence = _log(root, dispatch, run, tasks[key])
                run_id = evidence[1] if evidence else None
            if run_id:
                node["runs"].append(dict(run_id=run_id, dispatch_id=dispatch,
                                         status=run["status"], reason=run.get("reason")))
    if runs:
        for row in related_observations(root, master["plan_hash"], runs, tasks, _log):
            parent = runs[row["parent_dispatch"]]
            nodes[parent["detail_plan"], parent["task"]]["related_runs"].append(row)


def _task_nodes(root, plan, master, rows, latest, products, reviews, schedules):
    decisions = {(r["milestone"], r["actor"]): r["result"] for r in reviews}
    changes = {key for (key, _), decision in decisions.items() if decision == "changes_requested"}
    planned_dates = {(detail, item["id"]): item["finish"]
                     for detail, schedule in schedules.items()
                     for item in calculate(schedule)["tasks"]}
    nodes = {}
    for group in plan["work_groups"]:
        excluded = master.get("groups", {}).get(group["id"], {}).get("branch_excluded", False)
        dormant = "on_review" in group and group["to"] not in changes
        for task in group["tasks"]:
            key = task["detail_plan"], task["id"]
            row = rows.get(key, {})
            status = row.get("status", "planned")
            dispatch, run = latest.get(key, (None, {}))
            evidence = _log(root, dispatch, run, task) if dispatch else None
            state, label = {"planned": ("planned", "予定"), "ready": ("planned", "着手可能"),
                            "waiting": ("planned", "条件待ち"), "blocked": ("blocked", "停止"),
                            "done": ("done", "完了・PM受領済み" if run.get("products") else "完了")}.get(status, ("unknown", "段階未確認"))
            reasons = list(row.get("reasons", []))
            if "post_implementation_verification" in reasons:
                state = "waiting"
                label = "依存ライセンスの判断待ち" if "human_decision" in reasons else "依存ライセンス確認待ち"
            if excluded or (dormant and not dispatch):
                state, label = "excluded", "対象外"
            elif run.get("reason"):
                reasons.append(run["reason"])
                if status == "running":
                    state, label = "blocked", "照合が必要"
            elif status == "running":
                state, label = _running_phase(evidence[0]) if evidence else ("unknown", "配信済み・段階未確認")
            inputs = task.get("inputs", [])
            source = next((s for s in schedules.get(key[0], {}).get("tasks", []) if s["id"] == key[1]), {})
            nodes[key] = dict(detail_plan=key[0], task=key[1], title=task.get("purpose", key[1]),
                              group=group["id"], skill=task["skill"], state=state, label=label,
                              owner=task.get("owner"), due=task.get("due"), planned_date=planned_dates.get(key),
                              knowledge_bindings=[{k: b[k] for k in ("xid", "content_hash", "output", "reviewer")}
                                                  for b in task.get("knowledge_bindings", [])],
                              pm_status=status, goal=task.get("goal"), criteria=[], reviewers=[],
                              prior_confirmations=_confirmation_rows(plan, [group.get("from")], master),
                              run_phase=_run_phase(evidence[0]) if evidence else None,
                              evidence_refs=(row if status == "done" and not dispatch else run).get("evidence_refs", []),
                              reasons=reasons, inputs=inputs, outputs=task.get("outputs", []),
                              received_inputs=[i for i in inputs if i in products], dispatch_id=dispatch,
                              run_id=evidence[1] if evidence else None, log_available=bool(evidence),
                              updated_at=evidence[2] if evidence else None,
                              **observe_run(evidence),
                              dependencies=[edge["task"] for edge in source.get("depends_on", [])])
    return nodes


def _stage_rows(plan, master, nodes, products, excluded_products):
    stages = []
    prior_pending = []
    order = plan.get("execution_order")
    if order is None:
        order = [[{"detail_plan": detail, "task": task} for detail, task in nodes]]
    for stage in order:
        steps = stage if isinstance(stage, list) else [stage]
        batch = [nodes[s["detail_plan"], s["task"]] for s in steps]
        delayed = [n["title"] for n in batch if n["label"] == "条件待ち"]
        previous = [n for n in stages[-1] if n["state"] != "excluded"] if stages else []
        for node in batch:
            node["prior_stage"] = _branch_rows(previous)
            node["previous_tasks"] = [n["title"] for n in previous]
            node["inputs"] = [p for p in node["inputs"] if p not in excluded_products]
            if node["state"] == "planned":
                if node["label"] == "着手可能":
                    if master.get("unrouted_items"):
                        if not master["routed_inputs"].get(node["detail_plan"], {}).get(node["task"]):
                            node["reasons"].append("確認事項の振り分け待ち")
                    elif delayed:
                        node["reasons"].append("同時配信する工程の条件待ち：" + "、".join(delayed))
                if prior_pending:
                    node["reasons"].append("先行ステージの完了待ち：" + "、".join(prior_pending))
                missing = [p for p in node["inputs"] if p not in products]
                if missing:
                    node["reasons"].append("未受領の入力：" + "、".join(missing))
                if node["reasons"]:
                    node["label"] = "条件待ち"
        prior_pending.extend(n["title"] for n in batch if n["state"] not in ("done", "excluded"))
        stages.append(batch)
    return stages


def _branch_rows(branches):
    return [dict(detail_plan=n["detail_plan"], task=n["task"], title=n["title"], done=n["pm_status"] == "done")
            for n in branches]


def _confirmation_rows(plan, ids, master):
    confirmed = master.get("confirmed", [])
    return [dict(id=m["id"], title=m["purpose"], confirmed=m["id"] in confirmed)
            for m in plan["milestones"] if m["id"] in ids]


def _milestone_rows(plan, master, nodes, stages, products, excluded_products, reviews):
    milestones = []
    _, predecessors = process.validate(plan)
    confirmed = set(master.get("confirmed", []))
    for m in plan["milestones"]:
        groups = {g["id"] for g in plan["work_groups"] if g["to"] == m["id"]}
        incoming = [n for n in nodes.values() if n["group"] in groups and n["state"] != "excluded"]
        inputs = [p for p in m["artifacts"] if p not in excluded_products]
        received = [p for p in inputs if p in products]
        reasons = [r["result"] for r in reviews if r["milestone"] == m["id"]]
        unmet = predecessors[m["id"]] - confirmed
        if unmet:
            reasons.append("先行確認待ち：" + "、".join(sorted(unmet)))
        if m["id"] in confirmed:
            state, label = "done", "確認済み"
        elif m["id"] in master.get("held", []):
            state, label = "waiting", "判断保留"
        elif master and not unmet and len(inputs) == len(received) and all(n["state"] == "done" for n in incoming):
            state, label = "waiting", "依頼者の判断待ち"
        else:
            state, label = "planned", "条件待ち" if master else "予定"
        after = max((i for i, batch in enumerate(stages) if any(n in incoming for n in batch)), default=-1)
        previous = [n for n in stages[after] if n in incoming] if after >= 0 else []
        milestones.append(dict(goal=m["purpose"], previous_tasks=[n["title"] for n in previous],
                               prior_stage=_branch_rows(previous), criteria=m["criteria"], reviewers=m["reviewers"],
                               prior_confirmations=_confirmation_rows(plan, predecessors[m["id"]], master),
                               planned_date=m["planned_date"], id=m["id"], title=m["purpose"],
                               state=state, label=label, inputs=inputs,
                               received_inputs=received, after_stage=after, reasons=reasons))
    return milestones


def project_snapshot(project_root):
    root = Path(project_root).resolve()
    for name in ("process-history.json", "gantt-history.json"):
        if not (root / name).resolve().is_relative_to(root):
            raise ValueError("履歴ファイルがプロジェクトの範囲外です")
    for _ in range(3):
        events = process._events(root)
        result = _snapshot(root, events)
        if events == process._events(root):
            result["pm_observed_at"] = datetime.now(timezone.utc).isoformat()
            result["fetched_at"] = datetime.now(timezone.utc).isoformat()
            return result
    raise ValueError("読取中に履歴が更新されました。再取得してください")
