"""Opt-in, synchronous control endpoint for one supervisor-owned pipe pair."""

from __future__ import annotations

import json
import re
from typing import BinaryIO

from . import Control

MAX_FRAME = 65536  # Bytes including LF, in either direction.
_ID = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
_READ = {"get_status", "get_overview", "events"}
_TICKS = {"monitor", "controller", "delivery", "updater"}
_METHODS = {
    "pm": _READ | {"submit", "check_acceptance", "reconcile"},
    "controller": _READ | {"reserve", "start", "renew", "record_result", "stop",
                           "reconcile", "resume", "ingest", "tick"},
    "monitor": _READ | {"stop", "ingest", "tick"},
    "delivery": {"tick"},
    "updater": {"tick"},
    "adapter": {"ingest"},
    "host": {"ingest"},
    "owner": _READ | {"acknowledge", "decide", "stop", "ingest"},
}
_CAPTURE = {"observation", "criterion", "usage", "collection_complete",
            "heartbeat", "log", "violation"}
_KINDS = {
    "controller": _CAPTURE | {"candidate", "resolved", "invalidated"},
    "adapter": _CAPTURE,
    "monitor": {"probe", "violation"},
    "host": {"host_verification"},
    "owner": {"review", "exclude"},
}
_SIGNATURES = {
    "get_status": (list,), "get_overview": (str,), "events": (list,),
    "submit": (dict,), "check_acceptance": (list,), "reconcile": (list,),
    "reserve": (list, dict), "start": (str, str), "renew": (str, str),
    "record_result": (str, str, dict), "stop": (list, str),
    "resume": (list, str), "ingest": (dict,), "tick": (str,),
    "acknowledge": (str,), "decide": (str, int, str, (list, dict)),
}


def _role(control: Control) -> str | None:
    try:
        actor = control._actor()
    except Exception:
        # Principal lookup failure must never grant a default identity.
        return None
    if not isinstance(actor, str) or not actor.strip() or actor in {"worker", "reviewer"}:
        return None
    if actor in _METHODS and actor != "owner":
        return actor
    return "owner" if actor == control.policy.get("owner") else None


def _allowed(role: str | None, method: str, args: list) -> bool:
    if method not in _METHODS.get(role, ()):
        return False
    signature = _SIGNATURES[method]
    if len(args) != len(signature):
        return False
    for value, expected in zip(args, signature):
        if isinstance(value, bool) or not isinstance(value, expected):
            return False
        if isinstance(value, str) and not value.strip():
            return False
        if expected is list and (len(value) != 2 or
                                 not all(isinstance(k, str) and k.strip() for k in value)):
            return False
        if isinstance(value, dict) and value.keys() & {
            "actor", "role", "principal", "db", "db_path", "text", "prompt"
        }:
            return False
    if method == "tick":
        return role in _TICKS and args[0] == role
    if method == "ingest":
        event = args[0]
        return (event.get("kind") in _KINDS[role]
                and isinstance(event.get("payload"), dict)
                and type(event.get("seq")) is int and event["seq"] > 0
                and all(isinstance(event.get(k), str) and event[k].strip()
                        for k in ("event_id", "subject", "source")))
    return True


def _object(pairs: list) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def _reject_constant(_: str) -> None:
    raise ValueError("invalid number")


def _encode(message: dict) -> bytes:
    data = (json.dumps(message, allow_nan=False, ensure_ascii=False,
                       separators=(",", ":")) + "\n").encode("utf-8")
    if len(data) > MAX_FRAME:
        raise ValueError("frame too large")
    return data


def _reply(control: Control, role: str | None, line: bytes) -> bytes:
    rid = None
    try:
        message = json.loads(line.decode("utf-8"), object_pairs_hook=_object,
                             parse_constant=_reject_constant)
        if not isinstance(message, dict) or message.keys() != {"id", "method", "args"}:
            raise ValueError("invalid envelope")
        method, args = message["method"], message["args"]
        if not isinstance(message["id"], str) or not _ID.fullmatch(message["id"]):
            raise ValueError("invalid id")
        rid = message["id"]
        if not isinstance(method, str) or not isinstance(args, list):
            raise ValueError("invalid request")
        # Validate decoded Unicode and reject float overflow before any side effect.
        _encode(message)
        if not _allowed(role, method, args) or role != _role(control):
            return _encode({"id": rid, "error": "denied"})
    except (ValueError, TypeError, RecursionError, OverflowError):
        return _encode({"id": rid, "error": "invalid_request"})
    try:
        result = getattr(control, method)(*args)
        return _encode({"id": rid, "result": result})
    except Exception:
        # A mutation may already have committed. Never echo port or ledger errors.
        return _encode({"id": rid, "error": "outcome_unknown"})


def serve(control: Control, reader: BinaryIO, writer: BinaryIO) -> None:
    """Serve blocking binary pipes until EOF. The supervisor owns all handles.

    Bind a dedicated Control with a stable trusted principal before calling.
    A transport failure propagates so the supervisor can retire the pair.
    """
    role = _role(control)
    while line := reader.readline(MAX_FRAME + 1):
        if len(line) > MAX_FRAME or not line.endswith(b"\n"):
            while line and not line.endswith(b"\n"):
                line = reader.readline(MAX_FRAME + 1)
            response = _encode({"id": None, "error": "invalid_frame"})
        else:
            response = _reply(control, role, line)
        remaining = memoryview(response)
        while remaining:
            count = writer.write(remaining)
            if not count:
                raise OSError("pipe write failed")
            remaining = remaining[count:]
        writer.flush()


def _text(value) -> str:
    if value is None or isinstance(value, dict):
        return "unknown"
    if isinstance(value, list):
        return ", ".join(map(_text, value)) or "none"
    if isinstance(value, bool):
        return "yes" if value else "no"
    return "".join(ch if ch.isprintable() else ascii(ch)[1:-1] for ch in str(value))


def _fields(row: dict, names: str) -> str:
    return " | ".join(f"{name}={_text(row.get(name))}" for name in names.split())


def _budgets(row: dict) -> list[str]:
    return [f"  {_text(unit)} | {_fields(values, 'remaining reserved used limit')}"
            for unit, values in sorted(row.get("totals", {}).items())]


def render_overview(view: dict) -> str:
    """Render a deterministic operational summary from Control.get_overview()."""
    lines = ["Case overview | affected=" + _text(view.get("affected")), *_budgets(view)]
    for wid, work in sorted(view.get("works", {}).items()):
        lines.append(f"Work {_text(wid)} | " + _fields(
            work, "objective status route coverage held holds reasons next_action"))
        lines.extend(_budgets(work))
        lines.append("  Scope | " + _fields(work, "omitted investigate remaining_stages"))
        lines.append("  Validity | " + _fields(work.get("validity") or {},
                                                "verdict decision_id reasons"))
        for pin in work.get("pins", []):
            lines.append("  Reference | " + _fields(pin, "xid revision status"))
        lines.append("  Collection | " + _fields(
            work, "pending_delivery missing gaps oldest_outstanding last_collected_seq unresolved"))
        for receipt in work.get("receipts", []):
            lines.append("  Receipt | " + _fields(receipt, "observation_id receipt_id"))
        lines.append("  Review | " + _fields(work.get("review", {}),
                                              "xid revision status owner due_at"))
        publication = work.get("publication") or {}
        if publication:
            lines.append("  Publication | " + _fields(publication, "xid expected affected")
                         + " | " + _fields(publication.get("observed", {}),
                                           "graph document service index"))
        lines.append(f"  Attempts={len(work.get('attempts', []))} | "
                     + _fields(work, "attempt_limit active_seconds generation execution_id"))
        for attempt in work.get("attempts", []):
            lines.append("    " + _fields(attempt, "attempt_id result evidence_refs"))
        for call in work.get("calls", []):
            lines.append("  Call | " + _fields(call, "call_id external_id generation status"))
    for incident in view.get("incidents", []):
        lines.append("Incident | " + _fields(
            incident, "incident_id scope rule first_at owner delivered acknowledged"))
        deadline = next((incident[key] for key in (
            "receipt_at", "receipt_deadline", "ack_at", "delegate_at"
        ) if key in incident), None)
        lines.append(f"  Receipt deadline={_text(deadline)} | " + _fields(
            incident, "decide_at decision_id action resolved closed"))
        conditions = incident.get("conditions")
        if isinstance(conditions, dict):
            conditions = conditions.get("scope")
        lines.append("  " + _fields(incident, "resume_conditions evidence_refs")
                     + " | conditions=" + _text(conditions))
    lines.append("Monitor | " + _fields(view.get("health", {}),
                                       "last_good watermark blind blind_intervals"))
    return "\n".join(lines)
