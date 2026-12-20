"""Desktop PM exceptions. Only the host owns effects and authority."""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import json
import sqlite3

from .schedule import _bytes, _hash, _require

ROLES = {
    "H01": ("依頼者", "継続先または新規を選択", "選択とアクセス権を照合"),
    "H02": ("業務責任者", "業務ルールと例外を判断", "決定と適用範囲を記録"),
    "H03": ("計画承認者・依頼者", "現行維持・改訂・延期・中止を判断", "対象の全体版について決定"),
    "H04": ("資料管理者・業務責任者", "資料の補完または正本の指定", "版と利用可否を再検査"),
    "H05": ("権限管理者", "限定許可・代替担当・拒否を判断", "操作・権限・担当・期限を再照合"),
    "H06": ("技術運用担当", "履歴・書込み担当・原本を照合", "保存先の整合性と反映範囲を検証"),
    "H07": ("連携先管理者・技術運用担当", "連携先で反映有無を確認", "結果回収または未反映を確認し再判定"),
    "H08": ("上限承認者", "追加枠・対象縮小・中止を判断", "対象・追加量・期限を記録し原因解消を確認"),
    "H09": ("PM運用責任者・保守担当", "担当確保・実装修正・保留を判断", "担当能力または修正効果を検証"),
    "H10": ("障害対応責任者・権限管理者", "影響確認・隔離・通知を判断", "対象保全・再開条件・許可を記録"),
    "H11": ("指定受入責任者", "受入・差し戻し・保留を判断", "成果物版と判断を記録"),
}
CODES = dict(permission="H05", storage="H06", history="H06", change="H03", decision="H02",
             requirements="H02", delivery="H06", repair="H06", review="H06", conflict="H09",
             limit="H08", unknown="H09", content="H09", input="H04", ability="H09")


def request(code, target, *, due=None, delegate=None, owner=None):
    role, action, resume = ROLES[code]
    return dict(code=code, target=target, owner=owner or role, action=action, resume=resume,
                due=due, delegate=delegate)


def now():
    return datetime.now(timezone.utc).isoformat()


def _path(root):
    path = root / ".desktop-incidents.sqlite"
    _require(path.resolve() == path, "redirected incident ledger")
    return path


@contextmanager
def transaction(root):
    with closing(sqlite3.connect(_path(root), timeout=5)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS tickets(id TEXT PRIMARY KEY, data TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS attempts(id TEXT PRIMARY KEY, data TEXT NOT NULL)")
        yield db


def put(db, key, data):
    db.execute("INSERT OR REPLACE INTO tickets VALUES(?,?)", (key, _bytes(data).decode()))


def report(root, code, target, cause, *, receipt, facts, missing, evidence, impact="案件の新規委任を保留",
           due=None, delegate=None, directory=None, at=None, cost=None):
    """A ticket is a local role inbox. No external notification or implicit decision."""
    key = _hash(_bytes([code, target, cause]))
    stamp = at or now()
    owner = None if directory is None else directory.get(code) or "PM運用責任者（判断先特定）"
    with transaction(root) as db:
        saved = db.execute("SELECT data FROM tickets WHERE id=?", (key,)).fetchone()
        ticket = json.loads(saved[0]) if saved else {}
        if not ticket or ticket.get("resolved"):
            prior = ticket.get("history", [])
            ticket = dict(request(code, target, due=due, delegate=delegate, owner=owner),
                          id=key, cause=cause, opened=stamp, acknowledged=None, resolved=None,
                          raised=None, history=prior, impact=impact, events=[], cost=cost)
        event = dict(receipt=receipt, facts=facts, missing=missing, evidence=evidence)
        if not any(all(old.get(k) == v for k,v in event.items()) for old in ticket["events"]):
            ticket["events"].append(dict(event, at=stamp))
        put(db, key, ticket)
    return key


def outstanding(root):
    path = _path(root)
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True)) as db:
        rows = [json.loads(r[0]) for r in db.execute("SELECT data FROM tickets ORDER BY id")]
    # The read-only dashboard must route overdue items even between controller ticks.
    stamp = now()
    for t in rows:
        _raise_if_due(t, stamp)
    return [t for t in rows if not t["resolved"]]


def _raise_if_due(t, stamp):
    if not t["due"] or t["raised"] or t["resolved"] or t["acknowledged"]:
        return False
    if datetime.fromisoformat(stamp) < datetime.fromisoformat(t["due"]):
        return False
    t.update(raised=t["due"], initial_owner=t["owner"], owner=t["delegate"] or "PM運用責任者")
    return True


def escalate_due(root, stamp=None):
    if not _path(root).exists():
        return
    stamp = stamp or now()
    with transaction(root) as db:
        for key, raw in db.execute("SELECT id,data FROM tickets").fetchall():
            t = json.loads(raw)
            if _raise_if_due(t, stamp):
                put(db, key, t)


def respond(root, key, actor, authorize, *, resolution=None, verify=None):
    """Acknowledge and resolve separately. Neither operation approves or dispatches work."""
    with transaction(root) as db:
        t = json.loads(db.execute("SELECT data FROM tickets WHERE id=?", (key,)).fetchone()[0])
        _raise_if_due(t, now())
        _require(not t["resolved"] and authorize(actor, t["owner"], key) is True, "unauthorized response")
        if resolution is None:
            t.update(acknowledged=t["acknowledged"] or now(), actor=actor)
        else:
            _require(t["acknowledged"] and verify and verify(t, resolution) is True, "resolution not verified")
            t.update(resolved=now(), resolution=resolution, resolved_by=actor)
            t["history"].append({k:v for k,v in t.items() if k!="history"})
        put(db, key, t)


# Host predicates are supplied by trusted adapters, never by the analysis reply.
RULES = {
    "REFRESH": ("read",), "RECONCILE": ("read",),
    "REBUILD_CONTEXT": ("authoritative", "unchanged_scope"),
    "RECHECK": ("same_artifact",),
    "RETRY": ("cause_removed", "operation_allowed"),
    "REASSIGN": ("approved_candidate", "capable", "independent", "no_overlap", "operation_allowed"),
}


def permitted(operation, context):
    if operation not in RULES:
        return False
    required = ("current", "authorized", "within_limits", "safe") + RULES[operation]
    if not all(context.get(k) is True for k in required):
        return False
    if operation == "RETRY":
        return context.get("not_applied") is True or context.get("deduplicated") is True
    return True


def recover(root, incident, *, analyze, inspect, procedures, verify):
    """One durable reservation per evidence set, including crashes and rejected proposals."""
    key = _hash(_bytes([incident[k] for k in ("receipt","target","cause","evidence")]))
    def handoff(code, reason):
        report(root, code, incident["target"], incident["cause"], receipt=incident["receipt"],
               facts=[incident["observed"],reason], missing=incident.get("missing", []),
               evidence=incident["evidence"])
        return dict(status="hold", code=code, reason=reason)
    if incident.get("severe"):
        return handoff("H10", "影響拡大の疑い")
    if incident.get("owner_code") in ROLES:
        return handoff(incident["owner_code"], "担当判断が必要")
    if incident.get("ai_failure"):
        return handoff("H06", "AI応答の検査不能")
    with transaction(root) as db:
        row = db.execute("SELECT data FROM attempts WHERE id=?", (key,)).fetchone()
        if not row:
            db.execute("INSERT INTO attempts VALUES(?,?)", (key, '{"status":"reserved"}'))
    if row:
        previous = json.loads(row[0])
        if previous["status"] == "reserved":
            return handoff("H06", "前回の復旧結果が不明")
        return previous
    log = dict(opened=now(), evidence=incident["evidence"], analyzed=False, cycles=0,
               receipt=incident["receipt"], target=incident["target"], cause=incident["cause"])
    try:
        op = incident.get("known")
        if op is None:
            preflight = inspect()
            _require(all(preflight.get(k) is True for k in
                        ("analysis_allowed","authorized","current","safe","within_limits")), "analysis unavailable")
            log["analyzed"] = True
            proposal = analyze({k:incident[k] for k in ("expected","observed","evidence","cause")} |
                               {"available":sorted(set(procedures) & set(RULES))})
            fields = {"hypothesis","counterevidence","missing","operation"}
            _require(isinstance(proposal,dict) and set(proposal)==fields and
                     all(isinstance(v,str) and v.strip() for v in proposal.values()), "invalid analysis")
            op = proposal["operation"]
            log["proposal"] = proposal
        log["operation"] = op
        if op in ("HOLD","ESCALATE"):
            outcome = handoff("H09", "復旧保留")
        elif op not in procedures or op not in RULES:
            outcome = handoff("H09", "未登録操作を拒否")
        elif not permitted(op, inspect()):
            outcome = handoff("H06", "許可・安全条件・上限の不足")
        else:
            log["cycles"] = 1
            result = procedures[op]()
            outcome = dict(status="recovered") if verify(result) is True else handoff("H06","事後条件不成立")
    except Exception as error:
        outcome = handoff("H06", "復旧または分析の失敗 "+type(error).__name__)
    outcome.update(log, finished=now())
    with transaction(root) as db:
        db.execute("UPDATE attempts SET data=? WHERE id=?", (_bytes(outcome).decode(),key))
    return outcome


def metrics(root):
    if not _path(root).exists():
        return {}
    with closing(sqlite3.connect(_path(root).as_uri()+"?mode=ro", uri=True)) as db:
        rows = [json.loads(r[0]) for r in db.execute("SELECT data FROM attempts")]
        tickets = [json.loads(r[0]) for r in db.execute("SELECT data FROM tickets")]
    def rate(ai):
        selected = [r for r in rows if r.get("analyzed")==ai]
        return dict(attempts=len(selected), recovered=sum(r["status"]=="recovered" for r in selected))
    return dict(known=rate(False), proposed=rate(True), tickets=len(tickets),
                repeat=sum(len(t["history"])+int(not t["resolved"])>1 for t in tickets),
                seconds=[(datetime.fromisoformat(r["finished"])-datetime.fromisoformat(r["opened"])).total_seconds()
                         for r in rows if r.get("finished")],
                cost=[t["cost"] for t in tickets], unnecessary_questions=None, misassigned=None,
                incorrect_recovery=None,
                knowledge_candidates=[dict(cause=t["cause"], xid="78C2A5F1D903", evidence=t["events"],
                                           condition=t["target"], action=t["action"], result=t.get("resolution"),
                                           exclude="権限・証拠不足時。検証と承認前は定型化しない")
                                      for t in tickets if t["code"]=="H10" or len(t["history"])+int(not t["resolved"])>1])
