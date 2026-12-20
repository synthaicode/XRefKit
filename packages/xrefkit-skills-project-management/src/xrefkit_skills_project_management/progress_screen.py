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
    if not run or run.get("effective_revision", run["plan_hash"]) != current:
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
    excluded_products = {p for node in nodes.values() if node["state"] == "excluded" for p in node["outputs"]}
    stages = _stage_rows(plan, master, nodes, products, excluded_products)
    milestones = _milestone_rows(plan, master, nodes, stages, products, excluded_products, reviews)
    return dict(plan_hash=digest, approved=bool(current), project=plan["project"], stages=stages,
                project_goal=plan["goal"], project_summary=project_brief.summary(root, plan, events, plans),
                milestones=milestones)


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
            if excluded or (dormant and not dispatch):
                state, label = "excluded", "対象外"
            elif run.get("incomplete_save"):
                state, label = "blocked", "未完了・Executorへ差し戻し"
                reasons.append(run["reason"])
            elif status == "blocked" and run.get("reason", "").startswith("未完了・差し戻し上限"):
                state, label = "blocked", "未完了・差し戻し上限"
                reasons.append(run["reason"])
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


def _desktop_snapshot(root, events, state):
    plans, current, _, runs = process._replay(events)
    pending = state.get("proposal")
    if current or pending:
        result = _snapshot(root, events)
        plan = plans[result["plan_hash"]]
        result["completion"] = list(dict.fromkeys(c for m in plan["milestones"] for c in m["criteria"]))
        for stage in result["stages"]:
            for node in stage:
                if not current:
                    node["label"] = "計画案"
                elif node["pm_status"] == "ready" and (state["pending"] or state.get("inflight") or state["stop"]=="receiving_change"):
                    reason = "改訂案の承認待ち" if pending else "変更内容の確認待ち"
                    if pending and state.get("basis") != process._hash(process._bytes(events)):
                        reason = "実績更新・再提案が必要"
                    node.update(state="waiting", label="着手保留", reasons=[reason, *node["reasons"]])
                elif node["pm_status"] == "running" and node["state"] == "unknown":
                    node.update(state="running", label="委任中・担当の報告待ち")
        if not current:
            for milestone in result["milestones"]:
                milestone.update(label="計画案", state="planned")
    else:
        result = dict(project=state["title"], approved=False, plan_hash=None, stages=[], milestones=[],
                      project_goal=state.get("request_summary", ""),
                      project_summary="\n".join(r["text"] for r in state.get("requests", []))
                      if state.get("request_summary") else "", completion=[])
    labels = {"technical_hold":"技術対応待ち", "receiving_change":"変更受付中", "awaiting_plan_approval": "改訂案の承認待ち" if current else "初回承認待ち",
              "needs_clarification": "確認待ち", "requirements_analysis": "要件整理中",
              "approved": "承認済み", "rejected": "変更却下" if current else "再提案待ち"}
    status = labels.get(state["stop"], state["stop"])
    active = [r for r in runs.values() if r["status"] == "running"]
    if any(r["status"] == "blocked" and r["plan_hash"] == current for r in runs.values()):
        status = "停止・" + status
    if any(r.get("reason") for r in active):
        status = "要照合・" + status
    if any(not r.get("reason") for r in active):
        status = "委任中・" + status
    if state.get("inflight") and state["stop"] != "requirements_analysis":
        status = "受付照合中"
    changes = []
    if pending and current and pending != current:
        before = process_blocks._tasks(plans[current])
        after = process_blocks._tasks(plans[pending])
        for key in dict.fromkeys([*before, *after]):
            kind = ("追加" if key not in before else "廃止" if key not in after else
                    "変更" if before[key] != after[key] else "維持")
            if kind == "維持":
                from .desktop_documents import same_conditions
                if not same_conditions(plans[current],plans[pending],before[key],after[key]):
                    kind = "条件変更"
                elif any(r["status"] == "done" and (r["detail_plan"], r["task"]) == key
                         and r.get("effective_revision", r["plan_hash"]) == current
                         and dispatch not in state.get("reuse", []) for dispatch, r in runs.items()):
                    kind = "再検証"
            changes.append(dict(kind=kind, task=key[1], title=(after.get(key) or before[key])["purpose"],
                                goal=after.get(key, {}).get("goal")))
    if current and not pending and not active and result["stages"] and all(
        node["state"] in ("done", "excluded") for stage in result["stages"] for node in stage
    ) and any(m["state"] != "done" for m in result["milestones"]):
        status = "成果物受領済み・確認待ち"
    if pending and state.get("basis") != process._hash(process._bytes(events)):
        status = "実績更新・再提案が必要"
    if current:
        runs.update(process._current(root, events)["executions"])
        if any(r["status"]=="blocked" and r.get("reason", "").startswith("未完了・差し戻し上限") and r["plan_hash"] == current
               for r in runs.values()):
            status = "未完了・差し戻し上限"
        damaged = [r for r in runs.values() if r.get("incomplete_save")]
        if damaged:
            status = "未完了・保存ファイル要復旧"
            pending = None
            state = dict(state, questions=[r["task"] + "：" + r["reason"] for r in damaged])
    if state.get("phase") and state.get("inflight"):
        status=state["phase"]
    if state.get("pending") and not state.get("proposal") and not active and not state.get("inflight") and state["stop"]=="needs_clarification":
        status=labels.get(state["stop"],state["stop"])
    method=state.get("approach")
    result.update(approach=method,notes=state.get("notes",[]),
                  pending_requests=[r["text"] for r in state.get("requests",[]) if r["receipt"] in state["pending"]],
                  desktop_status=status, questions=state.get("questions", []), proposal=pending,
                  proposal_reason=plans[pending].get("change_reason") if pending else None,
                  changes=changes, revisions=list(plans), project_id=state["project"],
                  sources=[{k: v for k, v in row.items() if k != "sections"} for row in state["sources"]],
                  attempts=[dict(dispatch_id=k, task=r["task"], plan_hash=r["plan_hash"],
                                 status=r["status"], reason=r.get("reason")) for k, r in runs.items()])
    from .desktop_status import present
    result["event_count"]=len(events)
    result["proposal_tasks"] = [t["purpose"] for g in plans[pending]["work_groups"] for t in g["tasks"]] if pending else []
    present(root, result, state, runs, process_blocks._tasks(plans[current]) if current else {})
    return result


def project_snapshot(project_root):
    root = Path(project_root).resolve()
    for name in ("process-history.json", "gantt-history.json"):
        if not (root / name).resolve().is_relative_to(root):
            raise ValueError("履歴ファイルがプロジェクトの範囲外です")
    from .desktop_documents import read, saved_problem
    problem = saved_problem(root)
    if problem:
        stamp = datetime.now(timezone.utc).isoformat()
        return dict(project=root.name, project_id=root.name.removeprefix("desktop-pm-"),
                    approved=False, plan_hash=None, proposal=None, project_goal="", project_summary="",
                    stages=[], milestones=[], completion=[], attempts=[], changes=[], sources=[], revisions=[],
                    desktop_status="未完了・保存ファイル要復旧", questions=[problem],
                    pm_observed_at=stamp, fetched_at=stamp)
    for _ in range(3):
        events = process._events(root)
        state = read(root)
        result = _desktop_snapshot(root, events, state) if state else _snapshot(root, events)
        if state == read(root) and events == process._events(root):
            if state and result["snapshot_id"] != _desktop_snapshot(root,events,state)["snapshot_id"]:
                continue
            result["pm_observed_at"] = datetime.now(timezone.utc).isoformat()
            result["fetched_at"] = datetime.now(timezone.utc).isoformat()
            return result
    raise ValueError("読取中に履歴が更新されました。再取得してください")
