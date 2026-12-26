"""Offline routing for oracle verdicts and locally pinned human decisions."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from xrefkit import knowledge_ports
from xrefkit.runtime_control.ledger import digest


_SCOPE = ("project", "domain", "target_version", "rules_rev", "condition", "signal")
_REASONS = {
    "uncertain_phase": "処理状態が未確定です。",
    "outside_contract": "この観測結果に適用する判定ルールがありません。",
    "invalid_utf8_input": "入力をUTF-8で表せません。",
    "delivery_race": "配信処理が競合しています。",
}
_SIGNALS = {
    "policy_limit": "requirements",
    "provider_gap": "guarantee",
    "trace_gap": "behavior",
    "execution_error": "environment",
    "rule_gap": "criteria",
}
_OWNERS = {
    "requirements": "requirements_owner",
    "guarantee": "design_owner",
    "behavior": "tester",
    "environment": "runtime",
    "criteria": "test_designer",
}
_REVIEW = (
    "対象範囲が変わった場合、期限が切れた場合、承認が取り消された場合、判断が競合した場合、"
    "または承認者の権限や承認記録に変更があった場合は再確認してください。"
)


def _text(value):
    return value if type(value) is str and value.strip() else ""


def _positive(value):
    return type(value) is int and value > 0


def _classify(kind, code, signal, evidence):
    if kind not in ("A", "B", "C") or signal not in _SIGNALS or not evidence:
        return "criteria"
    if kind == "C" and code == "invalid_utf8_input":
        return "requirements"
    if kind == "B" and code == "delivery_race":
        return "behavior"
    if code in ("uncertain_phase", "outside_contract"):
        return _SIGNALS[signal]
    return "criteria"


def _guidance(kind, cause, condition, code):
    """Return the gap, next action and recommended check for the reader."""
    if cause == "requirements":
        if code == "invalid_utf8_input":
            return ("UTF-8で表せない入力の扱いが未定です。",
                    "要件として入力を拒否しますか、それとも変換して保存しますか？",
                    "変換による情報の欠落と拒否時の通知方法を確認してください。")
        if kind == "A" and condition == "lost_start":
            return ("起動応答を受け取れなかった場合の再試行条件が未定です。",
                    "要件として、起動応答が失われた場合、どの条件で起動を再試行できますか？",
                    "まず要求IDで起動記録を照合し、二重起動を防げる場合に限って再試行を検討してください。")
        if kind == "A" and condition == "uncertain_open_24h":
            return ("処理を保留できる期限が未定です。",
                    "要件としていつまで待機し、期限後は処理を継続しますか、終了しますか？",
                    "待機の上限と期限後の通知先を決めてください。")
        return ("この条件で求められる処理を特定できません。",
                "この条件では、要件としてどのような処理と結果を求めますか？",
                "観測内容と要件を照合し、許容する結果を明記してください。")
    if cause == "guarantee":
        if kind == "A" and condition == "uncertain_open_24h":
            return ("提供側が受領を確定する期限を確認できません。",
                    "提供側はいつまでに受領を確定し、結果を通知することを保証しますか？",
                    "提供側の契約で応答期限と結果照会の方法を確認してください。")
        if kind == "A" and condition == "initialized":
            return ("initialized が実行開始を意味するか確認できません。",
                    "提供側は initialized の時点で実行が始まっていることを保証しますか？",
                    "状態遷移の仕様で初期化と実行開始を区別し、開始を示す記録を確認してください。")
        if kind == "A" and condition == "exit_range":
            return ("終了コードに許される数値範囲が不明です。",
                    "提供側は終了コードがどの数値範囲に収まることを保証しますか？",
                    "仕様で終了コードの下限と上限を確認し、境界値を含むか明記してください。")
        if kind == "B" and condition == "unexpected_status":
            return ("送信時の応答から送信要求が受理されたか判断できません。",
                    "提供側はこの送信ステータスで要求の受理を保証しますか？",
                    "送信時のステータス定義と提供側の受付記録を照合してください。")
        if kind == "B" and condition == "unexpected_poll":
            return ("状態照会の応答から配信が完了したか判断できません。",
                    "提供側はこの照会ステータスで配信の完了を保証しますか？",
                    "照会結果の定義を確認し、配信完了を示す状態と照合してください。")
        if kind == "B" and condition == "expired":
            return ("照会の有効期限切れが未配信を意味するか確認できません。",
                    "照会期限が切れた場合、提供側は未配信であることを保証しますか？",
                    "照会の有効期間と配信結果を区別し、再送前に配信記録を照合してください。")
        if kind == "B" and condition == "after_done_timeout":
            return ("完了後のタイムアウトでも完了記録が残るか確認できません。",
                    "提供側は完了後にタイムアウトしても完了状態が永続化されることを保証しますか？",
                    "完了記録を書き込む時点を確認し、保存先で完了状態を照合してください。")
        if kind == "B" and condition == "before_retry_timeout":
            return ("再試行前のタイムアウト時に再試行が予約されたか確認できません。",
                    "提供側はこのタイムアウト時点で再試行が予約済みであることを保証しますか？",
                    "再試行の予約記録を照合し、予約の有無が判明するまで追加の予約を控えてください。")
        return ("この条件で提供側が保証する結果を特定できません。",
                "この条件で提供側はどのような結果を保証しますか？",
                "提供側の仕様と観測内容を照合し、保証の範囲を明記してください。")
    if cause == "behavior":
        gap = ("完了順序を確定できません。"
               if code == "delivery_race" else "処理の経過を追える記録が不足しています。")
        return (gap, "テスト担当者が同じ条件で再現してください。",
                "処理の開始、完了、受領の記録を時刻順に照合してください。")
    if cause == "environment":
        return ("実行エラーで結果を確認できません。", "実行環境のエラーを調査してください。",
                "ログと処理先の記録を照合し、処理済みの内容と再実行の安全性を確認するまで再試行を控えてください。")
    return ("この条件に適用できる判定基準を特定できません。",
            "テスト設計者が判定条件と根拠を確認してください。",
            "理由コードと観測記録を照合し、期待する結果を明記してください。")


def route(row, context, *, store=None):
    """Use only oracle codes and coordinator-supplied context for routing."""
    verdict = _text(row.get("verdict"))
    if verdict in ("pass", "fail"):
        return dict(verdict=verdict, status="unchanged")

    context = context or {}
    scope = {key: _text(context.get(key)) for key in _SCOPE}
    reasons = row.get("reasons")
    code = _text(reasons[0]) if type(reasons) is list and len(reasons) == 1 else ""
    kind = _text(row.get("kind"))
    if code not in _REASONS:
        code = ""
    if kind not in ("A", "B", "C"):
        kind = ""
    evidence = _text(context.get("evidence"))
    facts = _text(context.get("facts"))
    impact = _text(context.get("impact"))
    when = context.get("evaluated_at")
    complete = verdict == "unresolved" and all(scope.values()) and facts and impact and _positive(when)
    cause = _classify(kind, code, scope["signal"], evidence) if complete else "criteria"
    scope.update(kind=kind, reason=code, cause=cause)
    human = cause in ("requirements", "guarantee")
    gap, action, recommendation = _guidance(kind, cause, scope["condition"], code)
    subject = f"条件「{scope['condition'] or '未指定'}」での観測内容は「{facts or '記録なし'}」です。"
    reason = _REASONS.get(code, "理由コードを特定できません。") + subject
    ticket = dict(
        verdict="unresolved", status="escalated" if human else "routed",
        cause=cause, owner=_OWNERS[cause], scope=scope, review_if=_REVIEW,
        facts=facts, evidence=evidence, impact=impact, evaluated_at=when if _positive(when) else None,
        reason=reason + gap,
        action="担当者に判断を依頼してください。" if human else action,
        question=subject + action if human else "", recommendation=recommendation,
    )
    if human and store is not None:
        knowledge = store._lookup(ticket)
        if knowledge:
            ticket.update(status="reused", knowledge=knowledge, question="",
                          reason=reason + "同じ条件に対する担当者の判断を確認しました。",
                          action=f"判断「{knowledge['decision']}」を後続の判定担当者に伝えてください。",
                          recommendation="この判断に基づいて再評価し、合否を別途確認してください。")
    return ticket


def _validate_ticket(ticket):
    # Rebuild from structured fields so changing status or owner cannot grant authority.
    if type(ticket) is not dict or type(ticket.get("scope")) is not dict:
        raise ValueError("missing ticket scope")
    scope = ticket["scope"]
    row = dict(verdict="unresolved", kind=scope.get("kind"), reasons=[scope.get("reason")])
    context = {key: ticket.get(key) for key in ("facts", "evidence", "impact", "evaluated_at")}
    expected = route(row, {**scope, **context})
    if expected["status"] != "escalated" or expected != ticket:
        raise ValueError("expected a complete human escalation")


def _encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)


def _valid(ticket, receipt, identity):
    scope = ticket["scope"]
    query = dict(scope=sorted(scope), rules_rev=scope["rules_rev"],
                 input_rev=scope["target_version"], evaluated_at=ticket["evaluated_at"])
    trusted = dict(scope, input_rev=scope["target_version"], manifest=scope)
    pinned = receipt["scope"]
    record = dict(identity, manifest=pinned, conditions=pinned,
                  evidence={key: receipt["evidence"] for key in pinned})
    result = knowledge_ports.decide_validity(query, record, trusted)
    return (result["verdict"] == "reusable"
            and result["pins"] == [dict(identity, manifest=scope)])


class KnowledgeStore:
    """Local immutable receipt snapshots. Only save writes to SQLite."""

    def __init__(self, path, resolve):
        self.path = Path(path)
        self.resolve = resolve

    def _receipt(self, ticket, rid):
        if not _text(rid):
            raise ValueError("missing receipt id")
        try:
            receipt = self.resolve(rid)
        except Exception as exc:
            raise ValueError("authority unavailable") from exc
        if (type(receipt) is not dict
                or receipt.get("receipt_id") != rid
                or receipt.get("role") != ticket["owner"]
                or receipt.get("human") is not True
                or receipt.get("approved") is not True
                or receipt.get("revoked") is not False
                or receipt.get("scope") != ticket["scope"]
                or receipt.get("review_if") != ticket["review_if"]
                or not _positive(receipt.get("expires_at"))
                or receipt["expires_at"] <= ticket["evaluated_at"]
                or not all(_text(receipt.get(k)) for k in ("actor", "decision", "rationale", "evidence"))):
            raise ValueError("invalid or expired human receipt")
        return receipt

    @staticmethod
    def _identity(receipt):
        return dict(xid=knowledge_ports.knowledge_xid("pm_review", receipt["scope"]),
                    revision=digest(receipt))

    def save(self, ticket, receipt_id):
        _validate_ticket(ticket)
        receipt = self._receipt(ticket, receipt_id)
        identity = self._identity(receipt)
        values = (_encode(receipt["scope"]), identity["xid"], identity["revision"], _encode(receipt))
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS review_decisions(
                receipt_id TEXT PRIMARY KEY, scope TEXT NOT NULL, xid TEXT NOT NULL,
                revision TEXT NOT NULL, receipt TEXT NOT NULL)""")
            db.execute("""INSERT INTO review_decisions VALUES (?, ?, ?, ?, ?)
                          ON CONFLICT(receipt_id) DO NOTHING""", (receipt_id, *values))
            stored = db.execute("""SELECT scope, xid, revision, receipt FROM review_decisions
                                   WHERE receipt_id = ?""", (receipt_id,)).fetchone()
            if stored != values:
                raise ValueError("receipt differs from pinned content")
        return identity

    def _lookup(self, ticket):
        scope = ticket["scope"]
        match = None
        try:
            uri = self.path.resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True)) as db:
                rows = db.execute("""SELECT receipt_id, xid, revision, receipt
                                     FROM review_decisions WHERE scope = ?
                                     ORDER BY receipt_id""", (_encode(scope),)).fetchall()
            for rid, xid, revision, snapshot in rows:
                receipt = self._receipt(ticket, rid)
                identity = dict(xid=xid, revision=revision)
                if (_encode(receipt) != snapshot or self._identity(receipt) != identity
                        or not _valid(ticket, receipt, identity)):
                    return None
                if match and match["decision"] != receipt["decision"]:
                    return None
                if not match:
                    match = {k: receipt[k] for k in
                             ("actor", "decision", "rationale", "evidence", "review_if")}
                    match.update(identity)
        except (sqlite3.Error, OSError, ValueError, TypeError, KeyError):
            return None
        return match
