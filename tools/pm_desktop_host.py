"""Read Desktop receipts. Assignment and execution require separate host calls."""

import json
import math
import re
import sqlite3
import time
from contextlib import closing, contextmanager
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

from tools.pm_record_intake import Intake, _consume, _database, _local, _route, _uuid


_WAIT = "awaiting_authorization"
_MAX_LINE = 8 * 1024 * 1024


def _timestamp(value):
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.utcoffset() is None:
        raise ValueError("timestamp requires a timezone")
    return stamp


def _path(value):
    path = Path(str(value).removeprefix("\\\\?\\"))
    if not path.is_absolute():
        raise ValueError("absolute path required")
    return path


def _line(stream):
    line = stream.readline(_MAX_LINE + 1)
    if len(line) > _MAX_LINE or not line.endswith(b"\n"):
        raise ValueError("incomplete or oversized record")
    return line


def _latest_start(stream, start, end):
    """Find the newest boundary backwards, retaining at most one partial record."""
    pos, fragment = end, b""
    offset = end + 1  # split includes the empty field after the final newline.
    while pos > start:
        size = min(pos - start, 65536)
        pos -= size
        stream.seek(pos)
        lines = (stream.read(size) + fragment).split(b"\n")
        fragment = lines.pop(0) if pos > start else b""
        if len(fragment) > _MAX_LINE:
            raise ValueError("oversized record")
        for line in reversed(lines):
            offset -= len(line) + 1
            if not line.strip():
                continue
            row = json.loads(line.decode("utf-8"))
            if row["type"] == "session_meta":
                raise ValueError("session changed")
            if row["type"] == "event_msg" and row["payload"]["type"] == "task_started":
                return offset, _timestamp(row["timestamp"])
    raise ValueError("missing turn")


def _record(state, line, root):
    row = json.loads(line.decode("utf-8"))
    kind, payload = row["type"], row["payload"]
    if not isinstance(payload, dict):
        raise ValueError("invalid payload")
    if kind in ("session_meta", "turn_context"):
        if _path(payload["cwd"]) != root:
            raise ValueError("foreign workspace")
        payload["cwd"] = str(root)
        line = json.dumps(row).encode()
    return kind, payload, _consume(state, line, str(root))


def _bootstrap(payload, turn, root):
    """Recognize the linked Desktop preamble without consuming the direct request."""
    link = payload.get("internal_chat_message_metadata_passthrough")
    parts = payload.get("content")
    if not (payload.get("type") == "message" and isinstance(payload.get("id"), str)
            and payload["id"].strip() and isinstance(link, dict) and link.get("turn_id") == turn
            and isinstance(parts, list) and len(parts) == 2
            and all(isinstance(p, dict) and p.get("type") == "input_text"
                    and isinstance(p.get("text"), str) for p in parts)):
        return False

    agents, env = (p["text"].replace("\r\n", "\n") for p in parts)
    header = re.fullmatch(r"# AGENTS\.md instructions for ([^\r\n]+)\n\n"
                          r"<INSTRUCTIONS>\n.+\n</INSTRUCTIONS>", agents, re.DOTALL)
    context = re.fullmatch(r"<environment_context>\n[ \t]*<cwd>([^\r\n]+)</cwd>\n"
                           r"(?:.*\n)?</environment_context>", env, re.DOTALL)
    return bool(header and context and agents.count("</INSTRUCTIONS>") == 1
                and env.count("</environment_context>") == 1 and env.count("<cwd>") == 1
                and _path(header[1]) == root and _path(context[1]) == root)


@contextmanager
def _events(q):
    with _database(q.path) as db:
        owners = db.execute("SELECT workspace,sessions FROM source LIMIT 2").fetchall()
        if owners != [(q.workspace, str(q.sessions))]:
            raise ValueError("foreign intake database")
        yield db


class DesktopHost:
    def __init__(self, home, root, lab, *, since):
        self.since = _timestamp(since)
        if self.since.utcoffset() != timedelta(0):
            raise ValueError("UTC cutoff required")
        self.home = _path(home).resolve(strict=True)
        self.root = _path(root).resolve(strict=True)
        self.intake = Intake(lab, self.root, self.home / "sessions")

    def _threads(self):
        path = _local(self.home / "state_5.sqlite")
        return closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True))

    def _current(self, sid, requested, cwd, rollout):
        if not _uuid(sid) or (requested is not None and not _uuid(requested)):
            raise ValueError("invalid identifier")
        path = _path(rollout)
        if (_path(cwd) != self.root or not path.is_relative_to(self.intake.sessions)
                or not path.name.endswith(sid + ".jsonl") or not _local(path).is_file()):
            raise ValueError("foreign rollout")

        state = {}
        with path.open("rb") as stream:
            _record(state, _line(stream), self.root)
            if state.get("session") != sid:
                raise ValueError("session mismatch")
            start = stream.tell()
            end = stream.seek(0, 2)
            offset, stamp = _latest_start(stream, start, end)
            if stamp < self.since:
                return None
            stream.seek(offset)
            _record(state, _line(stream), self.root)
            turn = state.get("turn")
            if not turn or (requested is not None and turn != requested):
                return None

            context = event = None
            bootstrap_seen = False
            closure = None
            while stream.tell() < end:
                kind, payload, found = _record(state, _line(stream), self.root)
                if kind == "session_meta" or (
                        kind == "event_msg" and payload["type"] == "task_started"):
                    raise ValueError("rollout changed")
                if kind == "turn_context":
                    if payload.get("turn_id") != turn or context is not None:
                        raise ValueError("ambiguous context")
                    context = payload
                elif kind == "response_item" and payload.get("role") == "user":
                    if (state.get("ready") and not bootstrap_seen
                            and _bootstrap(payload, turn, self.root)):
                        bootstrap_seen = True
                        continue
                    if not found or event is not None:
                        raise ValueError("ambiguous input")
                    event = found
                elif kind == "event_msg" and payload["type"] in ("task_complete", "turn_aborted"):
                    if payload.get("turn_id", turn) != turn or closure is not None:
                        raise ValueError("ambiguous closure")
                    closure = payload["type"]
            if stream.seek(0, 2) != end or not event or event[:2] != (sid, turn):
                return None
            return turn, event[2], context, closure

    def _receive(self, sid, requested, cwd, rollout, *, monitor=False):
        from tools.pm_skill_dispatch import select

        item = self._current(sid, requested, cwd, rollout)
        if not item:
            return None
        turn, body, context, closure = item
        route = select(body)
        observe_only = closure is not None and not monitor
        if monitor and (not route or closure == "turn_aborted"):
            return None
        if observe_only and (requested is None or not route):
            return None
        with _events(self.intake) as db:
            row = db.execute("SELECT run,body,status FROM events WHERE session=? AND turn=?",
                             (sid, turn)).fetchone()
            if row:
                run, saved, status = row
                if saved != body:
                    raise ValueError("changed input")
            elif observe_only:
                return None
            else:
                status = _WAIT if route else _route(body)
                if status == "pending":
                    status = _WAIT
                run = str(uuid4()) if status == _WAIT else None
                db.execute("INSERT INTO events VALUES(?,?,?,?,?,NULL)",
                           (sid, turn, run, body, status))
        skill, view = route or (None, None)
        return dict(status=status, run=run, turn=turn, skill=skill, view=view), context, not row

    def scan(self):
        count = 0
        with self._threads() as db:
            for sid, cwd, path in db.execute(
                    "SELECT id,cwd,rollout_path FROM threads WHERE archived=0"):
                try:
                    receipt = self._receive(sid, None, cwd, path, monitor=True)
                    if receipt and receipt[2]:
                        count += 1
                except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
                    continue
        return count

    def watch(self, stop, interval=0.2):
        while not stop.is_set():
            try:
                self.scan()
            except (OSError, sqlite3.Error):
                pass  # Retry on the next pass during rotation or contention.
            stop.wait(interval)

    def _move(self, sid, turn, before, after):
        # Clarifications and questions have no run ID.
        with _events(self.intake) as db:
            return db.execute("""UPDATE events SET status=?
                                 WHERE session=? AND turn=? AND status=?""",
                              (after, sid, turn, before)).rowcount

    def handle(self, sid, turn, op, legacy, scope, audit):
        try:
            with self._threads() as db:
                row = db.execute("""SELECT cwd,rollout_path FROM threads
                                    WHERE id COLLATE BINARY=? AND archived=0""",
                                 (sid,)).fetchone()
            receipt = row and self._receive(sid, turn, *row)
            if not receipt:
                return dict(status="held", reason="No exact Desktop composer input")
            result, context, _ = receipt
            turn, status = result["turn"], result["status"]
            audit("record-intake", sid=sid, **result)
            if result["view"] or status not in (_WAIT, "clarify", "question"):
                return result
            try:
                if scope(context, sid, True) is False:
                    return result
            except ValueError:
                return result
            if not self._move(sid, turn, status, "legacy_claimed"):
                result.update(self.intake.status(sid, turn))
                return result
            try:
                reply = legacy(sid, turn, op)
            except Exception:
                self._move(sid, turn, "legacy_claimed", "held")
                raise
            self._move(sid, turn, "legacy_claimed", "legacy_returned")
            return reply
        except Exception as exc:
            audit("record-hold", sid=sid, error=type(exc).__name__)
            return dict(status="held", reason="PM intake requires reconciliation")


def _unexpired(expiry):
    return type(expiry) in (int, float) and time.time() < expiry < math.inf


def _ticket_live(ticket):
    return "expires_at" not in ticket or _unexpired(ticket["expires_at"])


def _active(q, ticket):
    from xrefkit_skills_project_management import desktop_continuity

    return desktop_continuity.active(q.lab / "pm", ticket).is_dir() and _ticket_live(ticket)


def issue(q, sid, turn, ticket):
    """Bind an existing PM assignment without granting execution permission."""
    from tools.pm_skill_dispatch import select

    if not _uuid(sid) or not _uuid(turn) or not isinstance(ticket, dict):
        return False
    encoded = json.dumps(ticket, allow_nan=False)
    ticket = json.loads(encoded)
    with _events(q) as db:
        row = db.execute("""SELECT run,body FROM events
                            WHERE session=? AND turn=? AND status=?""",
                         (sid, turn, _WAIT)).fetchone()
        if (not row or not _uuid(row[0]) or row[0] != ticket.get("run")
                or not select(row[1]) or not _active(q, ticket)):
            return False
        return db.execute("""UPDATE events SET status='assigned',ticket=?
                             WHERE session=? AND turn=? AND status=?""",
                          (encoded, sid, turn, _WAIT)).rowcount == 1


def run(q, sid, turn, *, order, permission, state, workspace, options=None):
    """Supply the same live gate to intake and both Runner checkpoints."""
    from tools.pm_skill_dispatch import dispatch, select

    if (not _uuid(sid) or not _uuid(turn)
            or not isinstance(order, dict) or not _unexpired(order.get("expires_at"))):
        return None
    with _events(q) as db:
        row = db.execute("""SELECT run,body,ticket FROM events
                            WHERE session=? AND turn=? AND status='assigned'""",
                         (sid, turn)).fetchone()
    route = select(row[1]) if row else None
    if not route:
        return None
    expected = json.loads(row[2])
    frozen = deepcopy(order)

    def permitted(ticket, skill, view):
        return (ticket == expected and ticket["run"] == row[0] and (skill, view) == route
                and order == frozen
                and _unexpired(frozen["expires_at"]) and _active(q, ticket)
                and permission(sid, turn, ticket, skill, view, deepcopy(frozen)) is True
                and _ticket_live(expected))

    return dispatch(q, sid, turn, authorize=permitted, orders={route[1]: frozen},
                    state=state, root=workspace, options=options)
