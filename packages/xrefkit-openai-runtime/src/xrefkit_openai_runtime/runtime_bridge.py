"""Opt-in Desktop adapter for trusted host permits and existing Desktop admissions.

The host authenticates permits and supplies current measurements. This module
does not issue permits, enable a transport, or maintain a second billing ledger.
"""

from collections.abc import Mapping
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
import sqlite3

from .desktop_admission import Request
from .desktop_dispatch import DesktopDispatch, _read_submission, verified_result
from .desktop_reconcile import reconcile_usage


_SCHEMA = """
CREATE TABLE IF NOT EXISTS desktop_runtime_call_v1 (
    execution TEXT PRIMARY KEY NOT NULL,
    call_id TEXT UNIQUE NOT NULL,
    logical_attempt TEXT NOT NULL,
    generation NOT NULL,
    digest TEXT NOT NULL,
    thread TEXT NOT NULL,
    turn TEXT NOT NULL,
    owner TEXT NOT NULL,
    physical_attempt TEXT UNIQUE,
    unsent_reason TEXT,
    stop_requested INTEGER NOT NULL DEFAULT 0,
    cancel_claimed INTEGER NOT NULL DEFAULT 0
)
"""


def _reply(execution, status="unknown", *reasons, **fields):
    return dict(external_id=execution, status=status, reasons=list(reasons),
                physical_attempt_id=None, receipt_id=None, usage=None,
                settlement="pending") | fields


def _name(value):
    return isinstance(value, str) and bool(value.strip())


def _time(value):
    return type(value) is int or type(value) is float and isfinite(value)


def _requirements(host, required, quote):
    """Check required features against host measurements, never caller declarations."""
    if not isinstance(required, (list, tuple)) or not all(map(_name, required)):
        return ["capability"]
    measured = getattr(host, "capabilities", None)
    if not isinstance(measured, Mapping):
        return ["capability"]
    reasons = []
    for feature in required:
        if feature in ("tokens", "microUSD"):
            if measured.get(feature) != "strict":
                reasons.append("capability")
        elif feature not in ("stop", "tools", "artifacts", "writes") or measured.get(feature) is not True:
            reasons.append("capability")
        elif feature == "stop" and not callable(getattr(host, "cancel", None)):
            reasons.append("capability")
    if (not isinstance(quote, Mapping) or "microUSD" not in quote
            or "tokens" in required and "tokens" not in quote
            or any(type(n) is not int or not 0 <= n < 2**63 for n in quote.values())):
        reasons.append("quote")
    return list(dict.fromkeys(reasons))


class DesktopBridge:
    """Bind common calls to a Desktop journal shared by successive adapter instances."""

    def __init__(self, dispatch: DesktopDispatch, journal: Path, host):
        self.dispatch = dispatch
        self.journal = Path(journal).resolve()
        self.host = host

    def _open(self, mode="ro"):
        db = sqlite3.connect(self.journal.as_uri() + "?mode=" + mode, uri=True)
        db.row_factory = sqlite3.Row
        return closing(db)

    def _obstructions(self, permit, origin, quote):
        reasons = _requirements(self.host, permit.get("required"), quote)
        try:
            now = self.host.clock()
            expiry = permit.get("expires_at")
            if not _time(now) or not _time(expiry) or now >= expiry:
                reasons.append("expired")
            if permit.get("independent") is not True and self.host.original_turn() != origin:
                reasons.append("origin_unconfirmed")
        except (AttributeError, OSError, TypeError, ValueError):
            reasons.append("authority_unconfirmed")
        return reasons

    def _claim(self, call, permit, origin, digest):
        """Commit a unique intent before entering dispatch. A replay can only read."""
        execution = call["external_id"]
        with self._open("rw") as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(_SCHEMA)
            owner = db.execute("SELECT owner FROM desktop_owner_v1 WHERE execution=?", (execution,)).fetchone()
            if not owner or owner[0] != origin[2]:
                return "owner_unconfirmed"
            prior = db.execute(
                "SELECT digest FROM desktop_runtime_call_v1 WHERE execution=? OR call_id=?",
                (execution, call["call_id"]),
            ).fetchall()
            if prior:
                return "replay" if len(prior) == 1 and prior[0][0] == digest else "binding_conflict"
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='desktop_submission_v1'").fetchone():
                if _read_submission(db, execution) is not None:
                    return "submission_unbound"
            db.execute("""
                INSERT INTO desktop_runtime_call_v1
                    (execution, call_id, logical_attempt, generation, digest, thread, turn, owner)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (execution, call["call_id"], call["attempt_id"], permit["generation"], digest, *origin))
        return "new"

    def start(self, call: dict, permit: dict) -> dict:
        """Start at most once, rechecking live conditions at Desktop's final send gate."""
        if not isinstance(call, Mapping) or not isinstance(permit, Mapping):
            return _reply(None, "held", "binding_unconfirmed")
        execution = call.get("external_id")
        origin = tuple(permit.get(key) for key in ("thread", "turn", "owner"))
        generation = permit.get("generation")
        if (permit.get("status") != "allowed" or permit.get("call_id") != call.get("call_id")
                or not (_name(generation) or type(generation) is int and 0 < generation < 2**63)
                or not all(map(_name, origin))
                or not all(_name(call.get(k)) for k in (
                    "external_id", "call_id", "attempt_id", "request_id", "model", "text"))):
            return _reply(execution, "held", "binding_unconfirmed")
        request = Request(call["request_id"], call["model"], call["text"])
        try:
            if not self.journal.is_file():
                return _reply(execution, "held", "journal_unavailable")
            admitted, _ = request.acquire(self.journal, *origin[:2], existing_only=True)
            if admitted != execution:
                return _reply(execution, "held", "binding_conflict")
            encoded = json.dumps([call, generation, origin], sort_keys=True, allow_nan=False)
            digest = sha256(encoded.encode()).hexdigest()
            claim = self._claim(call, permit, origin, digest)
        except (ValueError, TypeError):
            return _reply(execution, "held", "binding_unconfirmed")
        except (sqlite3.Error, OSError):
            return _reply(execution, "held", "journal_unavailable")
        if claim == "replay":
            return self.status(execution)
        if claim != "new":
            return _reply(execution, "held", claim)

        reasons = []
        quote = call.get("quote")
        bound = False

        def can_send():
            reasons[:] = self._obstructions(permit, origin, quote)
            if permit.get("generation") != generation or permit.get("status") != "allowed":
                reasons.append("permit_changed")
            # Earlier probes run inside Desktop's reservation transaction.
            if bound:
                with self._open() as db:
                    if not db.execute("""
                        SELECT 1 FROM desktop_runtime_call_v1
                        WHERE execution=? AND digest=? AND stop_requested=0
                    """, (execution, digest)).fetchone():
                        reasons.append("stop_requested")
            return not reasons

        def bind_attempt(attempt):
            nonlocal bound
            # Desktop has committed its reservation, but has not called submit yet.
            with self._open("rw") as db, db:
                if not db.execute("""
                    UPDATE desktop_runtime_call_v1 SET physical_attempt=?
                    WHERE execution=? AND digest=? AND physical_attempt IS NULL
                """, (attempt, execution, digest)).rowcount:
                    raise OSError("Desktop attempt binding unavailable")
            bound = True

        def checked_quote(req):
            price = self.dispatch.quote(req)
            if type(price.reservation_microusd) is int and price.reservation_microusd > quote["microUSD"]:
                reasons.append("quote")
                return replace(price, reservation_microusd=0)
            return price

        try:
            outcome = replace(self.dispatch, quote=checked_quote).execute(
                self.journal, execution, request, can_send, arm_watch=bind_attempt,
            )
            if outcome["status"] == "hold":
                reason = reasons[0] if reasons else outcome["reason"]
                with self._open("rw") as db, db:
                    db.execute("UPDATE desktop_runtime_call_v1 SET unsent_reason=? WHERE execution=?",
                               (reason, execution))
        except (sqlite3.Error, OSError, ValueError):
            return _reply(execution, "unknown", "dispatch_unconfirmed")
        return self.status(execution)

    def _snapshot(self, execution):
        """Read the mapping and original attempt in one consistent local snapshot."""
        with self._open() as db:
            db.execute("BEGIN")
            row = db.execute("""
                SELECT b.* FROM desktop_runtime_call_v1 b
                JOIN desktop_request_v1 q USING (execution, thread, turn)
                JOIN desktop_owner_v1 o USING (execution, owner)
                WHERE b.execution=?
            """, (execution,)).fetchone()
            if row is None:
                return None, _reply(execution, "unknown", "binding_unconfirmed")
            attempt = row["physical_attempt"]
            reply = _reply(execution, physical_attempt_id=attempt, generation=row["generation"],
                           call_id=row["call_id"], attempt_id=row["logical_attempt"])
            if row["unsent_reason"]:
                return row, dict(reply, status="held", reasons=[row["unsent_reason"]], settlement="unsent")
            if not attempt:
                return row, reply
            current = db.execute("""
                SELECT attempt_id, not_sent FROM desktop_attempt_v1
                WHERE execution=? ORDER BY sequence DESC LIMIT 1
            """, (execution,)).fetchone()
            submission = _read_submission(db, execution)
            if not current or current[0] != attempt or not submission:
                return row, dict(reply, reasons=["attempt_unconfirmed"])
            receipt, state, cost = submission
            if current[1] and tuple(submission) == (None, "not_submitted", 0):
                return row, dict(reply, status="held", reasons=["generation_preflight_failed"],
                                 settlement="unsent")
            reply.update(receipt_id=receipt, provider_status=state)
            if receipt and cost is not None:
                reply.update(usage={"microUSD": cost}, settlement="settled")
                if state != "completed" or verified_result(db, execution) is not None:
                    reply.update(status="settled", outcome="success" if state == "completed" else state)
            return row, reply

    def status(self, external_id: str) -> dict:
        """Read local status without provider calls, schema changes or audit writes."""
        try:
            return self._snapshot(external_id)[1]
        except (sqlite3.Error, OSError):
            return _reply(external_id, "unknown", "journal_unavailable")

    def lookup(self, external_id: str) -> dict:
        """Retrieve only the recorded response and let Desktop audit and settle it."""
        try:
            row, reply = self._snapshot(external_id)
            if not reply["receipt_id"] or reply["status"] != "unknown":
                return reply
            retrieve = getattr(self.host, "retrieve", None)
            if not callable(retrieve):
                return dict(reply, reasons=["retrieval_unavailable"])
            result = reconcile_usage(self.journal, external_id, row["thread"], row["turn"], row["owner"],
                                     retrieve)
            reply = self.status(external_id)
            if reply["status"] == "unknown" and result.get("reason"):
                reply["reasons"] = [result["reason"]]
            return reply
        except (sqlite3.Error, OSError):
            return _reply(external_id, "unknown", "reconciliation_unavailable")

    def cancel(self, external_id: str) -> dict:
        """Persist stop intent once. Only reconciliation can confirm a terminal result."""
        try:
            row, reply = self._snapshot(external_id)
            if row is None or reply["status"] != "unknown":
                return reply
            with self._open("rw") as db, db:
                db.execute("UPDATE desktop_runtime_call_v1 SET stop_requested=1 WHERE execution=?",
                           (external_id,))
            if not reply["receipt_id"]:
                return dict(reply, reasons=["response_unconfirmed"])
            if reply.get("provider_status") not in ("queued", "in_progress"):
                return dict(reply, reasons=["cancellation_unavailable"])
            cancel = getattr(self.host, "cancel", None)
            measurements = getattr(self.host, "capabilities", None)
            if (not callable(cancel) or not isinstance(measurements, Mapping)
                    or measurements.get("stop") is not True):
                return dict(reply, reasons=["capability"])
            with self._open("rw") as db, db:
                first = db.execute("""
                    UPDATE desktop_runtime_call_v1 SET cancel_claimed=1
                    WHERE execution=? AND cancel_claimed=0 AND EXISTS (
                        SELECT 1 FROM desktop_submission_v1 WHERE execution=? AND response_id=?
                        AND provider_status IN ('queued', 'in_progress')
                    )
                """, (external_id, external_id, reply["receipt_id"])).rowcount
            if first:
                cancel(reply["receipt_id"])
            return dict(reply, status="stop_requested")
        except (sqlite3.Error, OSError, ValueError):
            return _reply(external_id, "unknown", "cancellation_unconfirmed")
