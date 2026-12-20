"""Desktop dispatch checks. A worker's diagnosis is a claim, never a permission."""
import re


ROUTES = {
    "history": ("実行履歴・要照合", "Runner", "委任と試行を照合し既存結果と帰属を確定"),
    "permission": ("操作許可待ち", "権限管理者", "この版・操作の有効な許可を確認"),
    "change": ("変更判断待ち", "PM・依頼者", "変更の影響と適用版を確定"),
    "decision": ("業務判断待ち", "運用責任者", "開始に必要な判断を記録"),
    "delivery": ("委任情報の照合待ち", "PM・Runner", "送信根拠を回収、または正本から指示を再構築し検査"),
    "repair": ("委任情報の修正待ち", "PM・Runner", "正本との差分を記録し送信前検査に合格"),
    "conflict": ("申告と承認記録の矛盾", "作成担当・PM", "同一版の根拠を確認し再試行条件を照合"),
    "requirements": ("要件確認待ち", "要件分析担当・判断者", "衝突する成果条件を解決"),
    "storage": ("保存状態要照合", "Runner", "検証済み原本から復元し再読込"),
    "review": ("審査結果要照合", "Reviewer", "同じ本文の全条件を再審査"),
    "content": ("成果条件未達", "作成担当", "指摘と根拠、残数を確認"),
    "limit": ("差し戻し上限", "PM", "原因解消と追加許可を確認"),
    "unknown": ("原因照合待ち", "PM", "申告の対象と根拠を確認"),
}


def routes(keys):
    return [dict(code=k, label=v[0], owner=v[1], resume=v[2])
            for k, v in ROUTES.items() if k in keys]


def decision_mode(work):
    text = str(work.get("goal", "")) + str(work.get("completion", ""))
    if re.search("後続.*(?:決定|判断).*(?:必要|必須)|(?:決定|判断).*後続の開始に必要", text):
        return "successor"
    if re.search("決定が必須|決定後に着手|決定を前提|開始に(?:判断|決定)が必要", text):
        return "before"
    return "record" if re.search("判断待ち|未決|未確定", text) else "none"


def assignment(data):
    work = data["work"]
    clauses = list(dict.fromkeys(
        part.strip() for field in ("completion", "verification", "acceptance")
        for part in re.split(r"[。\n]", str(work.get(field, "")).split("原文抜粋")[0]) if part.strip()))
    return dict(work={k: work[k] for k in ("purpose", "goal", "completion", "verification", "outputs") if k in work},
                conditions={f"C{i}": v for i, v in enumerate(clauses or [work.get("goal", "本文作成")], 1)},
                decision=decision_mode(work), boundary=data.get("delivery_boundary", "本文作成と内容審査のみ"),
                sources=data.get("source_sections", []), inputs=data.get("input_content", {}),
                **{k: data[k] for k in ("previous_candidate", "review_feedback", "checker_feedback") if k in data})


def rebuild(expected, actual):
    """Only rebuild from the canonical job. Never infer a grant from a model response."""
    keys = set(expected) | set(actual)
    return expected.copy(), {k: {"before": actual.get(k), "after": expected.get(k)}
                             for k in sorted(keys) if expected.get(k) != actual.get(k)}


def wire(data):
    if "assignment" in data:
        return dict(assignment=assignment(data["assignment"]), candidate=data["candidate"])
    return assignment(data)


def inspect_claim(reason, scope, at, approved, transmission, blockers=(), mode="none"):
    facts = []
    def add(subject, state, evidence):
        facts.append(dict(subject=subject, target=scope, at=at, rule="DR4.1/1", state=state, evidence=evidence))
    add("plan", "verified" if approved else "unverified", "process-history.json#approve" if approved else "承認根拠不足")
    add("scope_sent", transmission, {"not_applicable":"送信前に保留", "unverified":"送信資料の全体が不明"}.get(
        transmission, "execution-send.json"))
    if mode == "record":
        add("decision", "not_applicable", "未決のまま記載する成果条件")
    cause = reason.split()[0].rstrip(":：") if reason.strip() else "unknown"
    explicit = re.fullmatch(r"(?:authority[:：]?\s*)?(?:対象版|当該版|この計画版|"+re.escape(scope["plan_hash"])+r")(?:は|が)未承認(?:です)?[。.]?", reason.strip())
    keys = list(blockers)
    if explicit and approved:
        add("claim", "contradicted", "対象版の委任時の承認イベント")
        keys.append("conflict")
    elif cause == "authority":
        add("claim", "unverified", "資料の解釈と操作権限を分離")
        keys.append("delivery")
    elif reason.strip():
        add("claim", "unverified", "原因申告のみ・独立した証拠が必要")
    if transmission == "contradicted":
        keys = [k for k in keys if k not in ("delivery", "conflict")] + ["repair"]
    if "permission" in keys:
        add("operation_denied", "verified", "permission.json#blockers")
    if "change" in keys:
        add("pending_change", "verified", "desktop-intake.json#pending")
    return dict(facts=facts, holds=routes(keys or ["unknown"]), claim=reason)


def review_rows(reason, conditions):
    rows = {}
    for line in reason.splitlines():
        match = re.fullmatch(r"(C\d+)\s+(PASS|FAIL)\s+(\S.*)", line.strip())
        if not match or match[1] in rows:
            raise ValueError("invalid condition judgment")
        rows[match[1]] = dict(verdict=match[2], evidence=match[3])
    if set(rows) != set(conditions):
        raise ValueError("incomplete review")
    return rows


def recovery(dispatch, run, rows, work, pending=False):
    row = rows[-1] if rows else {}
    keys = [v["code"] for v in row.get("holds") or []]
    reason = run.get("reason", "")
    if not keys and reason.startswith("authority"):
        result = inspect_claim(reason, dict(plan_hash=run["plan_hash"], task=run["task"], dispatch=dispatch),
                               row.get("at", "dispatch"), True, "unverified", mode=decision_mode(work))
        row = {**row, **result}
        keys = ["delivery"]
    if not keys:
        keys = ["limit" if row.get("action") == "limit" else
                "review" if row.get("review_error") else
                "history" if run["status"] == "running" else
                row.get("cause") if row.get("cause") in ROUTES else "unknown"]
    reasons = routes(keys)
    if pending and "change" not in keys:
        reasons.extend(routes(["change"]))
    return dict(dispatch=dispatch, attempt=row.get("attempt"), task=run["task"], facts=row.get("facts") or [],
                holds=reasons, next_operation="照合・根拠確認", plan_hash=run["plan_hash"])


def blocked_jobs(root, master):
    from .desktop_status import attempts
    tasks = {(t["detail_plan"], t["id"]): t for g in master["plan"]["work_groups"] for t in g["tasks"]}
    return [recovery(k, r, attempts(root, k), tasks.get((r["detail_plan"], r["task"]), {}))
            for k, r in master["executions"].items() if r["status"] == "blocked"]
