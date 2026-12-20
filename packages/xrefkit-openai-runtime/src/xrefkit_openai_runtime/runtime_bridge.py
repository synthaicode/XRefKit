"""Opt-in Desktop adapter for trusted host permits and existing Desktop admissions.

The host authenticates permits and supplies current measurements. This module
does not issue permits, enable a transport, or maintain a second billing ledger.
"""

from collections.abc import Mapping
from contextlib import closing
from copy import deepcopy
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
                    binding = db.execute("""
                        SELECT b.stop_requested FROM desktop_runtime_call_v1 b
                        JOIN desktop_request_v1 q USING (execution, thread, turn)
                        JOIN desktop_owner_v1 o USING (execution, owner)
                        WHERE b.execution=? AND b.digest=?
                          AND b.call_id=? AND b.thread=? AND b.turn=? AND b.owner=?
                    """, (execution, digest, call["call_id"], *origin)).fetchone()
                    if binding is None:
                        reasons.append("binding_unconfirmed")
                    elif binding[0]:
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

    def _snapshot(self, execution, origin=None):
        """Read the mapping and original attempt in one consistent local snapshot."""
        with self._open() as db:
            db.execute("BEGIN")
            row = db.execute("""
                SELECT b.* FROM desktop_runtime_call_v1 b
                JOIN desktop_request_v1 q USING (execution, thread, turn)
                JOIN desktop_owner_v1 o USING (execution, owner)
                WHERE b.execution=?
            """, (execution,)).fetchone()
            if row is None or (origin is not None and
                               (row["thread"], row["turn"], row["owner"]) != origin):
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

    def status(self, external_id: str, *, origin=None) -> dict:
        """Read local status without provider calls, schema changes or audit writes."""
        try:
            return self._snapshot(external_id, origin)[1]
        except (sqlite3.Error, OSError):
            return _reply(external_id, "unknown", "journal_unavailable")

    def lookup(self, external_id: str, *, origin=None) -> dict:
        """Retrieve only the recorded response and let Desktop audit and settle it."""
        try:
            row, reply = self._snapshot(external_id, origin)
            if not reply["receipt_id"] or reply["status"] != "unknown":
                return reply
            retrieve = getattr(self.host, "retrieve", None)
            if not callable(retrieve):
                return dict(reply, reasons=["retrieval_unavailable"])
            result = reconcile_usage(self.journal, external_id, row["thread"], row["turn"], row["owner"],
                                     retrieve)
            reply = self.status(external_id, origin=origin)
            if reply["status"] == "unknown" and result.get("reason"):
                reply["reasons"] = [result["reason"]]
            return reply
        except (sqlite3.Error, OSError):
            return _reply(external_id, "unknown", "reconciliation_unavailable")

    def cancel(self, external_id: str, *, origin=None) -> dict:
        """Persist stop intent once. Only reconciliation can confirm a terminal result."""
        try:
            row, reply = self._snapshot(external_id, origin)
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


def _valid_evidence(evidence, outcome):
    """Limit journal data to verification references and the PM task receipt."""
    if evidence.keys() - {"pm_result", "verified", "evidence_refs"}:
        return False
    refs = evidence.get("evidence_refs")
    verified = evidence.get("verified", {})
    if (not isinstance(refs, list) or not all(map(_name, refs))
            or not isinstance(verified, dict)
            or not all(_name(k) and _name(v) for k, v in verified.items())):
        return False
    if "pm_result" not in evidence:
        return True
    pm = evidence["pm_result"]
    fields = {"dispatch_id", "status", "finished_on", "reason", "evidence_refs",
              "skill_run", "products"}
    if (outcome != "success" or not isinstance(pm, dict) or pm.keys() - fields
            or not _name(pm.get("dispatch_id")) or pm.get("status") not in ("done", "blocked")
            or pm.get("evidence_refs") != refs or not refs
            or any(not _name(pm[k]) for k in ("finished_on", "reason") if k in pm)):
        return False
    products = pm.get("products", {})
    if not isinstance(products, dict) or not all(map(_name, products)):
        return False
    files = list(products.values())
    if "skill_run" in pm:
        files.append(pm["skill_run"])
    return all(isinstance(item, dict) and item.keys() == {"path", "sha256"}
               and all(map(_name, item.values())) for item in files)


class ManagedDesktop:
    """Expose an admitted Desktop request to Control without sharing its contents.

    The host authenticates the permit and fixes the authorized origin. Its
    assignment callback supplies only request_id and text. The result callback
    supplies journal-safe PM evidence for the original, settled call.
    """

    def __init__(self, bridge: DesktopBridge, *, origin, assignment, result):
        if (not isinstance(origin, (tuple, list)) or len(origin) != 3
                or not all(map(_name, origin))):
            raise ValueError("Desktop origin required")
        self._bridge = bridge
        self._origin = tuple(origin)
        self._assignment = assignment
        self._result = result

    @property
    def capabilities(self) -> dict:
        """Report current host measurements without exposing mutable host state."""
        measured = getattr(self._bridge.host, "capabilities", None)
        if not isinstance(measured, Mapping):
            return {}
        features = ("stop", "tools", "artifacts", "writes", "tokens", "microUSD")
        snapshot = {key: measured[key] for key in features if key in measured}
        if not callable(getattr(self._bridge.host, "cancel", None)):
            snapshot["stop"] = False
        return snapshot

    def start(self, call: dict, permit: dict) -> dict:
        """Resolve private inputs locally and use Desktop's durable send claim."""
        held = {"status": "held", "reasons": ["binding_unconfirmed"]}
        if not isinstance(call, Mapping) or not isinstance(permit, Mapping):
            return held
        public = deepcopy(dict(call))
        authorization = deepcopy(dict(permit))
        cid = public.get("call_id")
        binding = dict(zip(("thread", "turn", "owner"), self._origin))
        binding["call_id"] = cid
        generation = authorization.get("generation")
        if (authorization.get("status") != "allowed" or not _name(cid)
                or not all(_name(public.get(k)) for k in ("external_id", "attempt_id", "model"))
                or not (_name(generation) or type(generation) is int and 0 < generation < 2**63)
                or authorization.get("independent", False) is not False
                or any(source.get(k, v) != v for source in (public, authorization)
                       for k, v in binding.items())
                or "text" in public or "request_id" in public):
            return held
        authorization.update(binding)
        authorization.setdefault("required", public.get("required", []))
        try:
            reasons = self._bridge._obstructions(authorization, self._origin, public.get("quote"))
            if reasons:
                return {"status": "held", "reasons": reasons}
            private = dict(self._assignment(cid))
        except Exception:
            # Host exceptions can contain request material.
            return {"status": "held", "reasons": ["assignment_unconfirmed"]}
        if set(private) != {"request_id", "text"} or not all(map(_name, private.values())):
            return held
        try:
            reply = self._bridge.start(public | private, authorization)
        except Exception:
            # A provider error may occur after submission.
            return {"status": "unknown"}
        if reply["status"] == "held":
            return {key: reply[key] for key in ("status", "settlement", "reasons")}
        acknowledged = (reply["status"] == "settled"
                        or reply.get("provider_status") in ("queued", "in_progress"))
        if (acknowledged and reply.get("receipt_id") and reply.get("call_id") == cid
                and reply.get("external_id") == public["external_id"]
                and reply.get("attempt_id") == public["attempt_id"]
                and reply.get("generation") == generation):
            return {"status": "running", "external_id": reply["external_id"]}
        return {"status": "unknown"}

    def lookup(self, external_id: str) -> dict:
        """Reconcile the original receipt and project only authorized result fields."""
        try:
            receipt = self._bridge.lookup(external_id, origin=self._origin)
        except Exception:
            return {"status": "unknown"}
        if receipt["settlement"] == "unsent":
            return {key: receipt[key] for key in ("status", "settlement", "reasons")}
        if receipt["status"] != "settled":
            return {"status": "unknown"}
        try:
            view = deepcopy(receipt)
            evidence = deepcopy(dict(self._result(receipt["call_id"], view)))
        except Exception:
            return {"status": "unknown"}
        if (view != receipt or not _valid_evidence(evidence, receipt["outcome"])
                or self._bridge.status(external_id, origin=self._origin) != receipt):
            return {"status": "unknown"}
        result = {key: receipt[key] for key in (
            "call_id", "attempt_id", "generation", "physical_attempt_id",
            "external_id", "receipt_id", "usage", "outcome"
        )}
        return result | evidence

    def cancel(self, external_id: str) -> dict:
        """Request cancellation without treating a request as proof of stopping."""
        try:
            reply = self._bridge.cancel(external_id, origin=self._origin)
        except Exception:
            return {"status": "unknown"}
        return {"status": "requested" if reply["status"] == "stop_requested" else "unknown"}
