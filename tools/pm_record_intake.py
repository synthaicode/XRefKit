"""Offline Desktop intake for trusted, dedicated lab directories only.

Supervise creates synthetic PM requester records under operator-pinned lab
rules. Neither these records nor Desktop messages grant execution permission.
"""

import argparse
import hashlib
import json
import re
import sqlite3
import stat
import threading
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import UUID, uuid4


def _legacy_t10(text):
    return isinstance(text, str) and re.fullmatch(
        r"(?:T10を実行してください|Run T10(?: now)?)[。.!！]?(?:\r?\n)?", text
    ) is not None


def _route(text):
    if _legacy_t10(text):
        return "pending"

    # Interpret only complete trailing exclusions, leaving the recorded text intact.
    action = r"(?:調査|確認|実装|実証|修正|追加|作成|検証|更新|提案)"
    operation = rf"(?:{action}|変更|マージ|削除|実行|デプロイ)"
    body = text.strip()
    excluded = set()
    while True:
        lead, sep, tail = body.removesuffix("。").rpartition("。")
        if not sep:
            break
        match = re.fullmatch(
            rf"(?:ただし、?)?(?:まだ)?(?:[一-龥ァ-ヶーA-Za-z0-9_./-]+の)?"
            rf"({operation}(?:[やと、]{operation})*)"
            r"(?:は|を)?(?:行わない|しない)でください", tail.strip())
        if not match:
            break
        excluded.update(re.split("[やと、]", match[1]))
        body = lead.strip() + sep
    if re.search(r'^[「『">]|^(?:例|例えば|Example)[:：、]|という例|しない|ないで|不要|禁止|do not', body, re.I):
        return "clarify"
    explicit = re.match(r"作業依頼[:：]\s*\S", body)
    request = re.search(rf"{action}してください[。！!]*$", body)
    implement = re.match(r"Implement\s+\S", body, re.I)
    if excluded:
        requested = set(re.findall(rf"{operation}(?!案|方針|方法|計画)", body))
        if implement:
            requested.add("実装")
        if not requested or requested & excluded:
            return "clarify"
    if explicit or request or implement:
        return "pending"
    if re.search(r"(?:は|ですか|ますか|でしょうか|何)[？?]$", body):
        return "question"
    return "clarify"


def _uuid(value):
    try:
        if isinstance(value, str) and str(UUID(value)) == value:
            return value
    except ValueError:
        pass
    return None


def _direct(payload, turn):
    link = payload.get("internal_chat_message_metadata_passthrough")
    parts = payload.get("content")
    if not (payload.get("type") == "message" and payload.get("role") == "user"
            and isinstance(payload.get("id"), str) and payload["id"].strip()
            and isinstance(link, dict) and link.get("turn_id") == turn
            and isinstance(parts, list) and len(parts) == 1):
        return None
    part = parts[0]
    if not isinstance(part, dict) or part.get("type") != "input_text":
        return None
    text = part.get("text")
    if not isinstance(text, str) or not text.strip() or re.search(r"[\ud800-\udfff]", text):
        return None
    if re.search(r"# AGENTS\.md instructions|<(?:INSTRUCTIONS|environment_context|"
                 r"codex_delegation|send_user_message_question_reply)\b", text, re.I):
        return None
    return text


def _consume(state, line, workspace):
    try:
        row = json.loads(line.decode("utf-8"))
        kind, p = row["type"], row["payload"]
        if not isinstance(p, dict):
            raise ValueError
    except (KeyError, TypeError, ValueError, RecursionError):
        state.clear()
        return

    if kind == "session_meta":
        state.clear()
        if (p.get("originator") == "Codex Desktop" and p.get("thread_source") == "user"
                and p.get("cwd") == workspace):
            state["session"] = _uuid(p.get("id"))
    elif kind == "event_msg" and p.get("type") in ("task_started", "task_complete", "turn_aborted"):
        state.pop("turn", None)
        state.pop("ready", None)
        turn = _uuid(p.get("turn_id"))
        attr = p.get("turn_attribution")
        required = dict(turn_id=turn, root_turn_id=turn, turn_trigger="composer",
                        parent_turn_id=None, initiating_agent_path=None)
        if (state.get("session") and p["type"] == "task_started" and turn
                and p.get("root_turn_id") == turn and isinstance(attr, dict)
                and all(k in attr and attr[k] == v for k, v in required.items())):
            state["turn"] = turn
    elif kind == "turn_context":
        if state.get("turn") and p.get("turn_id") == state["turn"] and p.get("cwd") == workspace:
            state["ready"] = True
        else:
            state.pop("turn", None)
            state.pop("ready", None)
    elif kind == "response_item" and state.get("ready"):
        text = _direct(p, state["turn"])
        if text:
            state.pop("ready")
            return state["session"], state.pop("turn"), text


def _local(path):
    if path.resolve() != path or path.is_symlink():
        raise ValueError("redirected lab path")
    try:
        info = path.stat()
    except FileNotFoundError:
        return path  # SQLite sidecars may disappear between checks.
    if stat.S_ISREG(info.st_mode) and info.st_nlink != 1:
        raise ValueError("shared lab file")
    return path


@contextmanager
def _database(path):
    for suffix in ("", "-journal", "-wal", "-shm"):
        _local(path.with_name(path.name + suffix))
    with closing(sqlite3.connect(path, timeout=30)) as db, db:
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("BEGIN IMMEDIATE")
        yield db


class Intake:
    def __init__(self, lab: Path, workspace: Path, sessions: Path):
        self.lab = _local(Path(lab).absolute())
        self.sessions = _local(Path(sessions).absolute())
        self.workspace = str(workspace)
        if not self.lab.is_dir() or not self.sessions.is_dir():
            raise ValueError("existing lab and sessions directories required")
        self.path = self.lab / "intake.sqlite"
        with _database(self.path) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS events(
                session TEXT, turn TEXT, run TEXT UNIQUE, body TEXT, status TEXT,
                ticket TEXT, PRIMARY KEY(session, turn))""")
            db.execute("""CREATE TABLE IF NOT EXISTS streams(
                name TEXT PRIMARY KEY, stamp TEXT, offset INTEGER, digest BLOB, state TEXT)""")
            db.execute("CREATE TABLE IF NOT EXISTS source(workspace TEXT, sessions TEXT)")
            source = self.workspace, str(self.sessions)
            saved = db.execute("SELECT * FROM source").fetchone()
            if saved is None:
                db.execute("INSERT INTO source VALUES (?,?)", source)
            elif saved != source:
                raise ValueError("lab belongs to another source")

    def scan(self) -> int:
        count = 0
        for path in sorted(self.sessions.glob("*.jsonl")):
            try:
                if path.is_file() and not path.is_symlink():
                    with _database(self.path) as db:
                        count += self._scan_file(db, path)
            except FileNotFoundError:
                continue  # Rotation between enumeration and open.
        return count

    def _scan_file(self, db, path):
        info = _local(path).stat()
        stamp = str((info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))
        saved = db.execute("SELECT * FROM streams WHERE name=?", (path.name,)).fetchone()
        if saved and saved[1] == stamp:
            return 0
        # Verify the consumed prefix even on same-inode truncate and regrowth.
        data = path.read_bytes()
        end = data.rfind(b"\n") + 1
        offset, state = 0, {}
        if saved and saved[2] <= end and hashlib.sha256(data[:saved[2]]).digest() == saved[3]:
            offset, state = saved[2], json.loads(saved[4])
        count = 0
        for line in data[offset:end].split(b"\n"):
            if not line.strip():
                continue
            event = _consume(state, line, self.workspace)
            if not event:
                continue
            session, turn, body = event
            status = _route(body)
            run = str(uuid4()) if status == "pending" else None
            inserted = db.execute("INSERT OR IGNORE INTO events VALUES (?,?,?,?,?,NULL)",
                                  (session, turn, run, body, status)).rowcount
            count += inserted
            if not inserted:
                db.execute("""UPDATE events SET status='held'
                    WHERE session=? AND turn=? AND body<>? AND status NOT IN ('running','done')""",
                           (session, turn, body))
        db.execute("INSERT OR REPLACE INTO streams VALUES (?,?,?,?,?)",
                   (path.name, stamp, end, hashlib.sha256(data[:end]).digest(), json.dumps(state)))
        return count

    def watch(self, stop, interval=0.2, *, after_scan=None):
        while not stop.is_set():
            self.scan()
            if after_scan is not None:
                after_scan(self)
            stop.wait(interval)

    def status(self, session, turn):
        with _database(self.path) as db:
            row = db.execute("SELECT status,run FROM events WHERE session=? AND turn=?",
                             (session, turn)).fetchone()
        status, run = row or ("missing", None)
        if status in ("submitting", "authorizing"):
            status = "held"  # No lease expiry or automatic recovery after a crash.
        return dict(status=status, run=run)

    def _move(self, run, before, after, ticket=None):
        with _database(self.path) as db:
            return db.execute("""UPDATE events SET status=?,ticket=coalesce(?,ticket)
                                 WHERE run=? AND status=?""", (after, ticket, run, before)).rowcount

    def drain(self, submit):
        with _database(self.path) as db:
            queue = db.execute("""SELECT session,turn,run,body FROM events
                                  WHERE status='pending' ORDER BY rowid""").fetchall()
        for session, turn, run, body in queue:
            # A crash leaves a non-retryable claim. Only confirmed offline can undo it.
            if not self._move(run, "pending", "submitting"):
                continue
            try:
                ticket = submit(session, turn, run, body)
            except ConnectionError:
                self._move(run, "submitting", "pending")
                continue
            except Exception:
                self._move(run, "submitting", "held")
                continue
            try:
                encoded = json.dumps(ticket, allow_nan=False)
                if not isinstance(ticket, dict) or ticket.get("run") != run or json.loads(encoded) != ticket:
                    raise ValueError("invalid PM ticket")
            except (ValueError, TypeError, RecursionError):
                self._move(run, "submitting", "held")
                continue
            self._move(run, "submitting", "assigned", encoded)

    def execute(self, session, turn, authorize, invoke):
        with _database(self.path) as db:
            row = db.execute("""SELECT run,ticket FROM events
                                WHERE session=? AND turn=? AND status='assigned'""",
                             (session, turn)).fetchone()
        if not row or not self._move(row[0], "assigned", "authorizing"):
            return
        run, encoded = row
        if authorize(json.loads(encoded)) is not True:
            self._move(run, "authorizing", "assigned")
            return
        if not self._move(run, "authorizing", "running"):
            return
        invoke(json.loads(encoded))
        self._move(run, "running", "done")


def mcp_server(intake):
    from mcp.server.fastmcp import FastMCP

    server = FastMCP("Offline Desktop intake")

    @server.tool()
    def start_work(session: str, turn: str) -> dict:
        """Refresh local records and return only the recorded status and run."""
        intake.scan()
        return intake.status(session, turn)

    return server


def _lab_drain(lab, workspace, pin):
    repo = _local(lab / "pm")
    project = workspace.resolve()
    if (not repo.is_dir() or repo.is_relative_to(project) or project.is_relative_to(repo)
            or not re.fullmatch("[0-9a-fA-F]{64}", pin)):
        raise ValueError("separate disposable PM directory and pinned SHA256 required")

    def drain(intake):
        # Leave the queue untouched while offline, even if the watcher is killed.
        try:
            rules = _local(_local(repo) / "rules.txt")
            if not rules.is_file() or hashlib.sha256(rules.read_bytes()).hexdigest() != pin.lower():
                return
            from xrefkit_skills_project_management import desktop_continuity
        except (OSError, ImportError):
            return

        def submit(session, turn, run, text):
            if not rules.is_file():
                raise ConnectionError("lab rules unavailable")
            try:
                with _database(lab / "pm.sqlite") as db:
                    return desktop_continuity.submit(
                        _local(repo), db, session=session, run=run, pm_ref=str(uuid4()), prompt=text,
                        scope=text, rules_ref="rules.txt",
                        rules_sha256=pin.lower(), ask=lambda _: '{"action":"clarify","index":null}',
                    )
            except ConnectionError as exc:
                raise RuntimeError("uncertain native submission") from exc

        intake.drain(submit)

    return drain


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("watch", "mcp", "supervise"))
    for name in ("lab", "workspace", "sessions"):
        parser.add_argument(name, type=Path)
    parser.add_argument("sha256", nargs="?")
    args = parser.parse_args()
    if (args.mode == "supervise") != bool(args.sha256):
        parser.error("supply SHA256 only and always for supervise")
    after_scan = None
    if args.mode == "supervise":
        after_scan = _lab_drain(_local(args.lab.absolute()), args.workspace, args.sha256)
    intake = Intake(args.lab, args.workspace, args.sessions)
    if args.mode == "mcp":
        mcp_server(intake).run(transport="stdio")
    else:
        intake.watch(threading.Event(), after_scan=after_scan)


if __name__ == "__main__":
    main()
