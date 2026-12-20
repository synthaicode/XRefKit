"""Desktop presentation derived from one PM revision and its attempt records."""
import json
import re
from hashlib import sha256
from .schedule import _bytes


def attempts(root, dispatch):
    folder = root / "work" / "pm-tasks" / dispatch
    if not re.fullmatch("[a-f0-9]{64}", dispatch) or not folder.resolve().is_relative_to(root):
        return []
    rows = []
    for path in [folder / "attempt.json", *sorted(folder.glob("attempt-*/attempt.json"))]:
        if not path.resolve().is_relative_to(folder) or not path.is_file():
            continue
        try:
            row = json.loads(path.read_bytes())
            if isinstance(row, dict) and row.get("dispatch_id") == dispatch:
                rows.append({k: row.get(k) for k in ("attempt","action","stage","cause","reason","limit","at","holds","facts","calls","body","restored","review_error","recheck")})
        except (ValueError, OSError):
            rows.append({"cause":"storage"})
    return rows


ACTIONS = {
    "input": ("資料不足", "PM・資料提供担当", "根拠の版と利用可否を確認"),
    "authority": ("権限不足", "権限管理者", "必要な操作の許可を確認"),
    "role": ("作成と納品の役割が混在", "PM・実行担当", "成果本文と保存記録を照合し、再審査の可否を判断"),
    "storage": ("保存記録の不一致", "Runner", "原本と履歴を照合して復旧し、再検査"),
    "content": ("成果本文の不備", "作成担当", "不足条件と修正内容を確認"),
    "ability": ("担当能力不足", "PM", "必要能力を満たす担当を割当"),
    "plan": ("前提または依存関係の不備", "計画担当", "影響範囲と改訂要否を確認"),
    "conflict": ("要求の矛盾", "要件分析担当", "判断者と解釈を確定"),
    "unknown": ("要照合", "PM", "審査記録と前提を照合して原因を確定"),
}


def present(root, result, state, runs, tasks):
    from .response_checks import recovery
    handoff = result["handoff"] = dict(current=result["plan_hash"] if result.get("approved") else None,
                                        proposal=result["proposal"], proposed=result["proposal_tasks"], issues=[])
    revision = result["plan_hash"]
    record = state.get("assessments", {}).get(revision, {})
    if record:
        if result.get("project","").startswith("（仮）") and record.get("deliverables"):
            result["project"]="（仮）"+"・".join(record["deliverables"])[:72]
        result["project_summary"] = record["purpose"]
        result["overview"] = record
        result["approach"] = record.get("approach",result.get("approach"))
    elif any(r["text"].startswith(result["project"]) for r in state.get("requests",[]) if result.get("project")):
        result["project"] = "（仮）" + "・".join(n["title"] for b in result["stages"] for n in b)[:60]
        result["project_summary"] = result["project_goal"]
    by_id = {row["dispatch_id"]: row for row in result["attempts"]}
    for key,row in by_id.items():
        row["records"] = attempts(root,key)
    running = blocked = 0
    actions = []
    for batch in result["stages"]:
        for node in batch:
            key = node["task"]
            info=record.get("tasks",{}).get(key,{})
            node["method"] = info.get("method")
            node["readiness"] = info.get("readiness")
            node["ability"] = info.get("capability")
            history = [(k,r) for k,r in runs.items() if r["task"]==key and
                       r["detail_plan"]==node["detail_plan"] and r["plan_hash"]==revision]
            if not history:
                continue
            count = sum(len(by_id[k]["records"]) for k,r in history)
            if any(not by_id[k]["records"] for k,r in history if r["status"] in ("retried","blocked")):
                count = "要照合"
            records = [row for k, _ in history for row in by_id[k]["records"]]
            stats = node["metrics"] = dict(
                calls=sum(sum(c["name"] == "execution" for c in row["calls"]) if row.get("calls") is not None
                          else int(row.get("stage") != "preflight") for row in records),
                bodies=sum((bool(row.get("body")) and not row.get("recheck")) or (row.get("calls") is None and row.get("stage")=="reviewer") for row in records),
                returns=sum(row.get("action") == "return_to_executor" for row in records),
                restores=sum(bool(row.get("restored")) for row in records),
                reviews=sum(c["name"].startswith("quality") for row in records for c in row.get("calls") or []),
                rereviews=sum(bool(r.get("recheck")) for r in records)+sum(c["name"]=="quality-recheck" for row in records for c in row.get("calls") or []),
                receipts=int(node["pm_status"]=="done"))
            node["creations"] = stats["bodies"] if records and all(r.get("calls") is not None or
                str(r.get("reason")).startswith("authority:") for r in records) else count
            if any((root / ("result-conflict-" + k + ".json")).exists() for k, _ in history):
                node.update(label="受領競合・履歴照合待ち", reasons=["Runnerが受領結果を照合"])
                result["desktop_status"] = node["label"]
                actions.append(node["label"])
                handoff["issues"].append(recovery(history[-1][0], dict(history[-1][1],status="running"), [], {}))
                continue
            if history[-1][1]["status"] == "retry_authorized":
                node.update(label="追加許可済み・未起動",state="waiting")
                result["desktop_status"] = node["label"]
            active = [(k,r) for k,r in history if r["status"] not in ("retried","retry_authorized")]
            if len(active)>1 and any(r["status"]=="running" for k,r in active):
                node.update(state="blocked",label="要照合",reasons=["有効な委任を確認してください"])
            if node["state"]=="running":
                running += 1
            if active and active[-1][1]["status"] == "running" and active[-1][1].get("reason"):
                node.update(state="blocked", label="実行履歴・要照合")
                running = max(0, running-1)
            if node["state"]!="blocked" or not active:
                continue
            blocked += 1
            dispatch,run = active[-1]
            rows = by_id[dispatch]["records"]
            if run.get("incomplete_save"):
                handoff["issues"].append(recovery(dispatch, run, [{"cause":"storage"}], {}))
                continue
            item = recovery(dispatch, run, rows, tasks.get((node["detail_plan"], key), {}), bool(state.get("pending")))
            handoff["issues"].append(item)
            holds = item["holds"]
            if holds[0]["code"] in ("delivery","repair","permission","change","decision","history","conflict","review"):
                node.update(label=holds[0]["label"], reasons=[r["label"] for r in holds])
                result["desktop_status"] = node["label"] + ("・改訂案承認待ち" if result["proposal"] else "")
                actions.append(node["title"]+"　"+"。".join(r["owner"]+"が"+r["resume"] for r in holds))
                if holds[0]["code"] == "delivery":
                    actions.append(f"現行計画は承認済み。再承認は不要です。呼出し{stats['calls']}回・本文{stats['bodies']}件・差し戻し{stats['returns']}回・受領0件。")
                continue
            if not rows:
                continue
            cause = rows[-1].get("cause") or "unknown"
            title,owner,next_step = ACTIONS.get(cause,ACTIONS["unknown"])
            node["reasons"] = [title]
            limit = "追加許可残り0回" if run.get("retry") else "差し戻し上限" if rows[-1].get("action")=="limit" else "保留"
            actions.append(f"{node['title']}　{title}（{limit}）　作成累計{count}回・受領0件。{owner}が{next_step}。")
    if state.get("questions") and not state.get("proposal") and not running and not blocked:
        result["desktop_status"] = "要対応・確認待ち" if state["stop"]=="approved" else result["desktop_status"]
    if actions:
        waiting = sum(n["pm_status"]=="waiting" for b in result["stages"] for n in b)
        if waiting:
            actions.append(f"前提待ちの工程は{waiting}件です。")
    if running and blocked:
        result["desktop_status"] = f"実行中{running}件・要対応{blocked}件"
    nodes = [n for batch in result["stages"] for n in batch]
    handoff.update(received=sum(n["pm_status"]=="done" for n in nodes), total=len(nodes) if handoff["current"] else 0)
    if handoff["issues"]:
        actions.append(f"現行版の受領 {handoff['received']} / {handoff['total']}件")
        if handoff["proposed"]:
            actions.append(f"{len(handoff['proposed'])}工程案　依頼者の判断待ち　" + " → ".join(handoff["proposed"]))
    from . import pm_incidents as incidents
    tickets = incidents.outstanding(root)
    decisions = []
    if result["proposal"] and not running:
        decisions.append(incidents.request("H03", result["proposal"]))
    if state.get("questions") and not state.get("inflight"):
        role = state.get("question_role") or ("H06" if state["stop"]=="incomplete_save" else "H09")
        decisions.append(incidents.request(role, revision))
        if role in ("H06","H09"):
            result["questions"] = []
    if not result["proposal"] and nodes and handoff["received"] == len(nodes) and result.get("approved"):
        decisions.append(incidents.request("H11", revision))
    for issue in handoff["issues"]:
        for hold in issue["holds"]:
            code = incidents.CODES.get(hold["code"], "H09")
            if code == "H03" and result["proposal"]:
                continue
            decisions.append(incidents.request(code, issue["task"]))
    for ticket in tickets:
        decisions.append({k:ticket[k] for k in ("id","code","target","owner","action","resume","due","acknowledged","raised")})
    if tickets:
        result["desktop_status"] = "技術対応待ち" + ("・改訂案承認待ち" if result["proposal"] else "")
        for node in nodes:
            if node["pm_status"] == "ready":
                node.update(label="着手保留", state="waiting", reasons=["未解決の保留あり"])
    handoff["technical"] = bool(tickets)
    handoff["decisions"] = decisions
    handoff["requester"] = [d for d in decisions if d["code"] in ("H01","H03")]
    handoff["stages"] = [{k:n[k] for k in ("task","title","label","state")} for n in nodes]
    result["actions"] = actions
    result["snapshot_id"] = sha256(_bytes(result)).hexdigest()
