import hashlib
import json
import logging
import math
import os
import re
import secrets
import sqlite3
import stat
import subprocess
import sys
import time
from contextlib import closing, contextmanager
from numbers import Real
from pathlib import Path


def _valid(case, revision):
    return all(isinstance(s, str) and s for s in (case, revision))


def _key(aid):
    return aid if type(aid) is str and re.fullmatch("[0-9a-f]{32}", aid) else None


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate key")
    return obj


def _result(folder, aid):
    # Only read after termination, with no other writers to the private tree.
    try:
        if not stat.S_ISDIR(folder.lstat().st_mode):
            return None
        path, = folder.iterdir()
        if path.name != "result.json":
            return None
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 1 <= info.st_size <= 16384:
            return None
        raw = path.read_bytes()
        obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        if (isinstance(obj, dict) and set(obj) == {"attempt", "value"}
                and obj["attempt"] == aid and isinstance(obj["value"], str)
                and obj["value"].encode("utf-8")):
            return raw
    except (ValueError, OSError, RecursionError):
        pass
    return None


class Attempts:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        with self._transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS attempts (
                aid TEXT PRIMARY KEY, subject TEXT, revision TEXT, state TEXT,
                receipt BLOB, digest TEXT, cid TEXT, terminal INTEGER DEFAULT 0)""")
            db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS slot ON attempts ((1))
                          WHERE state IN ('active','held')""")

    @contextmanager
    def _transaction(self):
        with closing(sqlite3.connect(self.root / "attempts.sqlite")) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            yield db

    def begin(self, case, revision, allowed):
        if allowed is not True or not _valid(case, revision):
            return None
        with self._transaction() as db:
            if db.execute("SELECT 1 FROM attempts WHERE state IN ('active','held')").fetchone():
                return None
            while True:
                aid = secrets.token_hex(16)
                if db.execute("SELECT 1 FROM attempts WHERE aid=?", (aid,)).fetchone():
                    continue
                try:
                    (self.root / aid).mkdir(mode=0o700)
                except FileExistsError:
                    continue
                (self.root / aid / "output").mkdir(mode=0o700)
                db.execute("INSERT INTO attempts(aid,subject,revision,state) VALUES(?,?,?,'active')",
                           (aid, case, revision))
                return aid

    def stop(self, id):
        with self._transaction() as db:
            return db.execute("UPDATE attempts SET state='held' WHERE aid=? AND state='active'",
                              (_key(id),)).rowcount == 1

    def confirm(self, id, ended):
        with self._transaction() as db:
            return ended is True and db.execute(
                "UPDATE attempts SET state='closed' WHERE aid=? AND state='held'",
                (_key(id),)).rowcount == 1

    def recover(self):
        with self._transaction() as db:
            db.execute("UPDATE attempts SET state='held' WHERE state='active'")
            row = db.execute("SELECT aid FROM attempts WHERE state='held'").fetchone()
            return row[0] if row else None

    def finish(self, id, ended, exit_code, authorized):
        if ended is not True:
            self.stop(id)
            return False
        with self._transaction() as db:
            if not db.execute("UPDATE attempts SET state='closed' WHERE aid=? AND state='active'",
                              (_key(id),)).rowcount:
                return False
            if authorized is not True or type(exit_code) is not int or exit_code != 0:
                return False
            raw = _result(self.root / id / "output", id)
            if raw is None:
                return False
            db.execute("UPDATE attempts SET receipt=?, digest=? WHERE aid=?",
                       (raw, hashlib.sha256(raw).hexdigest(), id))
            return True

    def _lookup(self, aid):
        with self._transaction() as db:
            return db.execute("SELECT * FROM attempts WHERE aid=?", (_key(aid),)).fetchone()

    def receipt(self, id):
        row = self._lookup(id)
        return row["receipt"] if row else None


_LOG = logging.getLogger(__name__)
_IMAGE = "0e5f10e5de2b14379e457261a748add8e527b1829d85fcaf4178bcc2daa9213b"
_LABEL = "p3c.attempt"
_SCRIPTS = {
    "ok": """printf '{"attempt":"%s","value":"ok"}' "$1" > /out/result.json""",
    "bad": "printf '{' > /out/result.json",
    "wait": """
        trap '' TERM
        busybox mkfifo /out/tick || exit 1
        exec 3<>/out/tick
        busybox rm /out/tick || exit 1
        printf '{' > /out/result.json
        sh -c 'trap "" TERM
               while :; do
                   echo child >> /out/heartbeat
                   echo tick >&3
                   busybox sleep 1
               done' &
        while read -r tick <&3; do echo parent >> /out/heartbeat; done
    """,
}


def _podman(*args):
    if sys.platform != "linux" or os.getuid() != 1003 or os.geteuid() != 1003:
        return None
    operation = "inspect" if args[:2] == ("container", "inspect") else "unknown"
    if args and args[0] in ("info", "create", "start", "rm", "kill", "wait", "ps"):
        operation = args[0]
    timeout = 30 if operation in ("info", "create", "start") else 10
    started = time.monotonic()
    try:
        return subprocess.run(["podman", "--remote=false", *args], check=True, timeout=timeout,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL).stdout.decode().strip()
    except subprocess.TimeoutExpired:
        failure = "timeout"
    except subprocess.CalledProcessError as exc:
        failure = f"returncode={exc.returncode:d}"
    except OSError:
        failure = "OSError"
    except (subprocess.SubprocessError, ValueError):
        failure = "invalid response"
    _LOG.warning("podman %s failed: %s elapsed=%.3fs", operation, failure, time.monotonic() - started)
    return None


def _inspect(aid, cid):
    name = "p3c-" + aid
    try:
        info, = json.loads(_podman("container", "inspect", cid or name) or "[]")
        full = info["Id"]
        if (not re.fullmatch("[0-9a-f]{64}", full) or (cid and full != cid)
                or info["Name"].lstrip("/") != name or info["Config"]["Labels"][_LABEL] != aid
                or info["Image"].removeprefix("sha256:") != _IMAGE
                or info["HostConfig"]["RestartPolicy"]["Name"] not in ("", "no", "none")):
            _LOG.warning("podman inspect identity or policy mismatch")
            return None
        state = info["State"]
        if state["Status"] == "running" and state["Running"] is True:
            return full, "running", None
        if (state["Running"] is False and state["Status"] in ("exited", "stopped", "created", "configured")
                and state["Pid"] == 0 and state.get("Restarting") is False):
            return full, state["Status"], state.get("ExitCode")
    except (KeyError, TypeError, ValueError, AttributeError, RecursionError):
        pass
    _LOG.warning("podman inspect returned unexpected state")
    return None


class PodmanRunner:
    """One exclusive PM supervisor serializes commands for a private, trusted root.

    The supervisor must poll check() periodically for revocation and timeout.
    After replacement or uncertain cleanup, call recover() under exclusive
    ownership. An ambiguous create can leave the slot held until the supervisor
    verifies termination and confirms the held attempt.
    """

    def __init__(self, root: Path, authorize):
        self.store = Attempts(root)
        self.authorize = authorize
        self.current = None

    def _allowed(self, case, revision):
        try:
            return self.authorize(case, revision) is True
        except Exception:
            return False

    def begin(self, case, revision, mode, seconds):
        if (not _valid(case, revision) or type(mode) is not str or mode not in _SCRIPTS
                or isinstance(seconds, bool) or not isinstance(seconds, Real)
                or not 0 < seconds < math.inf or not self._allowed(case, revision)):
            return None
        if _podman("info", "--format", "{{.Host.Security.Rootless}}") != "true":
            return None
        aid = self.store.begin(case, revision, True)
        if not aid:
            return None
        output = self.store.root / aid / "output"
        cid = _podman("create", "--pull=never", "--restart=no", "--network=none",
                      "--userns=keep-id", "--cap-drop=all", "--security-opt=no-new-privileges",
                      "--pid=private", "--http-proxy=false", "--read-only",
                      "--read-only-tmpfs=false",
                      "--name", "p3c-" + aid, "--label", f"{_LABEL}={aid}",
                      "--volume", f"{output}:/out:rw", "--entrypoint", "sh",
                      _IMAGE, "-c", _SCRIPTS[mode], "sh", aid)
        if cid and re.fullmatch("[0-9a-f]{64}", cid):
            with self.store._transaction() as db:
                db.execute("UPDATE attempts SET cid=? WHERE aid=?", (cid, aid))
            info = _inspect(aid, cid)
            if (info and info[1] in ("created", "configured") and self._allowed(case, revision)
                    and self.store._lookup(aid)["state"] == "active"):
                self.current = aid
                self.deadline = time.monotonic() + seconds
                if _podman("start", cid) is not None:
                    return aid
        self.stop(aid)
        return None

    def _remove(self, aid, cid):
        # Preserve proof across a crash between removal and slot release.
        with self.store._transaction() as db:
            db.execute("UPDATE attempts SET terminal=1,cid=? WHERE aid=?", (cid, aid))
        return _podman("rm", cid) is not None

    def _clean(self, aid):
        row = self.store._lookup(aid)
        cid = row["cid"]
        info = _inspect(aid, cid)
        if info and info[1] == "running":
            cid = info[0]
            if _podman("kill", "--signal", "KILL", cid) is not None:
                _podman("wait", cid)
            info = _inspect(aid, cid)
        if info:
            if info[1] == "running" or not self._remove(aid, info[0]):
                return False
        elif not row["terminal"] or _podman("ps", "-aq", "--no-trunc", "--filter", "id=" + cid) != "":
            return False
        return self.store.confirm(aid, True)

    def stop(self, id):
        return self.store.stop(id) and self._clean(id)

    def recover(self):
        aid = self.store.recover()
        self.current = None
        return aid if aid and not self._clean(aid) else None

    def check(self, id):
        row = self.store._lookup(id)
        if not row or row["state"] == "closed":
            return "inactive"
        if row["state"] == "held":
            return "held"
        if id != self.current:
            return "inactive"

        def permitted():
            return (self._allowed(row["subject"], row["revision"])
                    and id == self.current and time.monotonic() < self.deadline)

        if not permitted():
            return "rejected" if self.stop(id) else "held"

        # Podman can report stopped before cleanup publishes the final exit.
        until = time.monotonic() + 3

        def remaining():
            if not permitted() or self.store._lookup(id)["state"] != "active":
                return 0
            return min(until, self.deadline) - time.monotonic()

        def hold():
            self.store.stop(id)
            return "held"

        for observation in range(31):
            info = _inspect(id, row["cid"])
            if not info or info[0] != row["cid"]:
                return hold()
            cid, status, code = info
            if status != "stopped" or type(code) is not int or code != 0:
                if observation and remaining() <= 0:
                    return hold()
                break
            delay = min(0.1, remaining())
            if delay <= 0 or observation == 30:
                _LOG.warning("podman inspect still stopped at end of wait")
                return hold()
            time.sleep(delay)
            if remaining() <= 0:
                _LOG.warning("podman inspect wait ended without confirmation")
                return hold()

        if status == "running":
            if permitted():
                return "running"
            return "rejected" if self.stop(id) else "held"
        if not self._remove(id, cid):
            return hold()
        accepted = self.store.finish(id, True, code, status == "exited" and permitted())
        return "accepted" if accepted else "rejected"
