"""Read-only Japanese portfolio of decisions and delivery for one project."""

from collections import Counter
from pathlib import Path

from .public_binding import label as public_skill_label

from . import project_brief
from . import process as p


def _cell(value):
    return str(value).replace("|", "／").replace("\n", " ").replace("\r", " ")


def _scope_changes(first, current):
    lines = []
    for field, label, name in (("requirements", "要求", "text"), ("milestones", "確認点", "purpose"),
                               ("work_groups", "作業群", "purpose")):
        before, after = ({row["id"]: row for row in plan[field]} for plan in (first, current))
        for key in sorted(before.keys() | after.keys()):
            old, new = before.get(key), after.get(key)
            if old == new:
                continue
            change = "追加" if old is None else "削除" if new is None else "変更"
            line = f"- {label}を{change}　{(new or old)[name]}"
            if field == "milestones" and old and new and old["planned_date"] != new["planned_date"]:
                line += f'（予定日 {old["planned_date"] or "未設定"} → {new["planned_date"] or "未設定"}）'
            lines.append(line)
    if first["goal"] != current["goal"]:
        lines.insert(0, f'- ゴールを変更　{first["goal"]} → {current["goal"]}')
    return lines


def render(root, as_of):
    p._date(as_of)
    root = Path(root).resolve()
    events = p._events(root)
    plans, digest, reviews, _ = p._replay(events)
    approvals = [event["value"] for event in events if event["operation"] == "approve"]
    proposals = [plan for key, plan in plans.items()
                 if key not in {approval["plan_hash"] for approval in approvals}]
    proposal_lines = []
    for proposal in proposals:
        proposal_lines.append(f'- 計画案　{proposal["goal"]}')
        for group in proposal["work_groups"]:
            proposal_lines.extend(f'  - {task["id"]}　{public_skill_label(task["public_skill_lock"])}'
                                  for task in group["tasks"] if "public_skill_lock" in task)
    if digest is None:
        summary = [project_brief.summary(root, proposals[-1], events, plans), ""] if proposals else []
        return "\n".join(["# プロジェクト全体報告", "", *summary, "承認済み計画はありません。", *proposal_lines])
    schedules, actuals = {}, {}
    master = p._current(root, events, schedules=schedules, actuals=actuals)
    plan = master["plan"]
    states = p._progress(master, p._task_states(master, schedules, actuals, as_of), as_of)
    milestones = {row["id"]: row for row in plan["milestones"]}
    latest = {(row["milestone"], row["actor"]): row for row in reviews}
    lines = [f'# {plan["project"]}　全体報告', "", project_brief.summary(root, plan, events, plans), "", f'**ゴール**　{plan["goal"]}',
             f'**現在地**　現行計画の確認点 {len(milestones)} 件のうち {len(master["confirmed"])} 件が成立。'
             f'承認計画は第 {len(approvals)} 版。稼働日の判定基準は {as_of}。', "",
             "## 何を実現するか", ""]
    for req in plan["requirements"]:
        gates = [key for key, row in milestones.items() if req["id"] in row["requirements"]]
        count = sum(key in master["confirmed"] for key in gates)
        lines.append(f'- {req["text"]}（関連確認点 {count}/{len(gates)} 成立）')
    if states["dependency_checks"]:
        lines += ["", "## 依存ライセンス確認", ""]
        for check in states["dependency_checks"]:
            artifacts = check["artifacts"] or check.get("baseline_artifacts", {})
            evidence = [item["path"] for item in artifacts.values()]
            details = [check["producer"]["task"], check["state"], check["reason"],
                       check["decision_ref"], *check.get("affected_paths", []), *evidence]
            lines.append("- " + "　".join(map(_cell, details)))
    lines += ["", "## ゴールまでの確認点", "",
              "| 確認する内容 | 判断者 | 予定日 | 状況 |", "|---|---|---|---|"]
    for key, row in milestones.items():
        decisions = [decision for (mid, _), decision in latest.items() if mid == key]
        if key in master["confirmed"]:
            state = "確認済 " + max(item["date"] for item in decisions)
        elif key in master["held"]:
            state = "保留"
        elif any(item["result"] == "changes_requested" for item in decisions):
            state = "指摘対応"
        elif decisions:
            state = "確認未成立"
        else:
            state = "未確認"
        lines.append("| " + " | ".join(map(_cell, (row["purpose"], "、".join(row["reviewers"]),
                                                   row["planned_date"] or "未設定", state))) + " |")
    lines += ["", "## 確認点をつなぐ作業", ""]
    labels = {"done": "完了", "running": "結果待ち", "blocked": "停止", "waiting": "条件待ち",
              "ready": "着手可能", "planned": "後続予定"}
    for group in plan["work_groups"]:
        source = milestones[group["from"]]["purpose"] if group["from"] else "開始"
        target = milestones[group["to"]]["purpose"]
        rows = [row for row in states["tasks"] if row["group"] == group["id"]]
        counts = Counter(row["status"] for row in rows)
        summary = "、".join(f"{name} {counts[key]}件" for key, name in labels.items() if counts[key])
        if master["groups"][group["id"]]["branch_excluded"]:
            summary += "（現行の確認結果では対象外の経路）"
        lines.append(f'- **{source} → {target}**　{group["purpose"]}：{summary}')
        for task in group["tasks"]:
            if "public_skill_lock" in task:
                lines.append(f'  - {task["id"]}　{public_skill_label(task["public_skill_lock"])}')
        for row in rows:
            if row["status"] in ("blocked", "running") and row.get("reason"):
                lines.append(f'  - {row["task"]}　{row["reason"]}')
    lines += ["", "## AI の作業状況", ""]
    active = [item for item in master["executions"].values() if item["status"] == "running"]
    if not active:
        lines.append("結果未受領の AI タスクはありません。")
    tasks = {(task["detail_plan"], task["id"]): task for group in plan["work_groups"] for task in group["tasks"]}
    phase_names = {"Execution Role": "実行", "Check Role": "チェック", "Quality Gate": "品質レビュー",
                   "Closure Gate": "終了確認"}
    phase_states = {"pending": "未着手", "in_progress": "進行中", "done": "完了",
                    "blocked": "停止", "escalated": "判断待ち"}
    for execution in active:
        task = tasks[execution["detail_plan"], execution["task"]]
        lines.append(f'- **{task["id"]}**　{task.get("purpose", task["completion"])}（担当 {task["skill"]}）')
        if execution.get("reason"):
            lines.append(f'  - 結果の照合が必要です。{execution["reason"]}')
        observed = execution.get("observed_progress")
        if observed:
            phases = "、".join(f'{phase_names[name]}は{phase_states.get(value, value or "未確認")}'
                              for name, value in observed["phases"].items())
            lines.append(f'  - 最後に確認できた状態　{phases}。ログ更新 {observed["updated_at"]}')
        else:
            lines.append("  - 配信記録あり。作業段階を確認できるログは未取得です。")
    lines += ["", "## 当初計画からの変化", ""]
    first = plans[approvals[0]["plan_hash"]]
    changes = _scope_changes(first, plan)
    lines.extend(changes or ["ゴール・要求・確認点・作業群に当初承認版との差分はありません。"])
    for idx, approval in enumerate(approvals[1:], start=2):
        lines.append(f'- 第 {idx} 版の承認理由　{approval["reason"]}')
    if proposals:
        lines.append(f'- 未承認の候補 {len(proposals)} 件。現行計画の集計から除外。')
        lines.extend(proposal_lines)
    lines += ["", "確認点の件数は合意の進み具合を示します。全工程の完了率、完了予測日、費用予測は算出していません。"]
    return "\n".join(lines)
