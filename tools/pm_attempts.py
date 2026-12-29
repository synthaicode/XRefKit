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


def _exit_code(value):
    # SQLite binds bool as an integer and cannot bind oversized integers.
    return value if type(value) is int and -(1 << 63) <= value < (1 << 63) else None


def _execution(status, code):
    if status != "exited" or code is None:
        return "unknown"
    return "succeeded" if code == 0 else "failed"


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
            columns = {r["name"] for r in db.execute("PRAGMA table_info(attempts)")}
            for field in ("managed INTEGER NOT NULL DEFAULT 0", "observed_at REAL",
                          "removals INTEGER NOT NULL DEFAULT 0", "removal_limit INTEGER",
                          "escalation TEXT"):
                if field.split()[0] not in columns:
                    db.execute(f"ALTER TABLE attempts ADD COLUMN {field}")
            if "managed" not in columns:
                db.execute("UPDATE attempts SET managed=1 WHERE cid IS NOT NULL")
            if "decision" not in columns:
                for field in ("status TEXT", "exit_code INTEGER",
                              "execution TEXT DEFAULT 'unknown'", "decision TEXT DEFAULT 'open'",
                              "reason TEXT", "cleanup TEXT DEFAULT 'pending'"):
                    db.execute(f"ALTER TABLE attempts ADD COLUMN {field}")
                # Legacy rows have no inspect evidence. Preserve all receipt bytes.
                db.execute("""UPDATE attempts SET cleanup='done', reason='legacy',
                              decision=CASE WHEN receipt IS NULL THEN 'rejected' ELSE 'accepted' END
                              WHERE state='closed'""")

    @contextmanager
    def _transaction(self):
        with closing(sqlite3.connect(self.root / "attempts.sqlite")) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            yield db

    def begin(self, case, revision, allowed):
        return self._reserve(case, revision, allowed, None)

    def _reserve(self, case, revision, allowed, removal_limit):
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
                db.execute("""INSERT INTO attempts(aid,subject,revision,state,managed,removal_limit)
                              VALUES(?,?,?,'active',?,?)""",
                           (aid, case, revision, removal_limit is not None, removal_limit))
                return aid

    def stop(self, id):
        with self._transaction() as db:
            return db.execute("UPDATE attempts SET state='held' WHERE aid=? AND state='active'",
                              (_key(id),)).rowcount == 1

    def confirm(self, id, ended):
        with self._transaction() as db:
            return ended is True and db.execute(
                """UPDATE attempts SET state='closed', cleanup='done',
                   decision='rejected', reason='stopped'
                   WHERE aid=? AND state='held' AND cleanup='pending'
                     AND managed=0 AND cid IS NULL""",
                (_key(id),)).rowcount == 1

    def recover(self):
        with self._transaction() as db:
            db.execute("UPDATE attempts SET state='held' WHERE state='active'")
            row = db.execute("SELECT aid FROM attempts WHERE state='held'").fetchone()
            return row[0] if row else None

    def finish(self, id, ended, exit_code, authorized):
        with self._transaction() as db:
            if not db.execute("""SELECT 1 FROM attempts WHERE aid=? AND state='active'
                                 AND managed=0 AND cid IS NULL""",
                              (_key(id),)).fetchone():
                return False
            if ended is not True:
                db.execute("UPDATE attempts SET state='held' WHERE aid=?", (id,))
                return False
            exit_code = _exit_code(exit_code)
            execution = _execution("exited", exit_code)
            raw = None
            if authorized is not True:
                reason = "unauthorized"
            elif execution != "succeeded":
                reason = "nonzero" if execution == "failed" else "invalid_exit"
            else:
                raw = _result(self.root / id / "output", id)
                reason = None if raw else "invalid_output"
            db.execute("""UPDATE attempts SET state='closed', cleanup='done', status='exited',
                          exit_code=?, execution=?, decision=?, reason=?, receipt=?, digest=? WHERE aid=?""",
                       (exit_code, execution,
                        "accepted" if raw else "rejected", reason, raw,
                        hashlib.sha256(raw).hexdigest() if raw else None, id))
            return raw is not None

    def evidence(self, aid):
        row = self._lookup(aid)
        if row is None:
            return None
        return {key: row[key] for key in ("status", "exit_code", "execution", "decision",
                                          "reason", "cleanup", "cid", "digest")}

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

    run() supervises synchronously. Use begin()/check() for manual steps,
    and recover() under exclusive ownership after a restart.
    """

    def __init__(self, root: Path, authorize, *, poll_interval=.1,
                 finalization_budget=.05, max_removals=3):
        if (not 0 < poll_interval < math.inf or not 0 <= finalization_budget < math.inf
                or type(max_removals) is not int or not 1 <= max_removals < 1 << 63):
            raise ValueError("invalid supervision limits")
        self.poll_interval = poll_interval
        self.finalization_budget = finalization_budget
        self.max_removals = max_removals
        self.store = Attempts(root)
        self.authorize = authorize
        self.current = None
        self._startup_held = False

    def run(self, case, revision, mode, seconds):
        aid = self.begin(case, revision, mode, seconds)
        if aid is None:
            return None, "held" if self._startup_held else "inactive"
        return aid, self.monitor(aid)

    def _delay(self, now):
        # Once inside the reserve, continue polling up to the actual deadline.
        target = self.deadline - self.finalization_budget
        return min(self.poll_interval, (target if target > now else self.deadline) - now)

    def monitor(self, aid):
        while True:
            outcome = self.check(aid)
            if outcome != "running":
                break
            now = time.monotonic()
            delay = self._delay(now)
            if delay > 0:
                time.sleep(delay)
                if time.monotonic() <= now:
                    self.store.stop(aid)
                    return "held"

        if outcome in ("accepted", "rejected"):
            self._retry_cleanup(aid)
        return outcome

    def _retry_cleanup(self, aid):
        # check() already tried once. Bound consecutive inconclusive probes
        # independently of the durable dispatch limit.
        probes = 0
        row = self.store._lookup(aid)
        while True:
            if row["state"] != "held":
                return
            if row["removals"] >= (row["removal_limit"] or self.max_removals):
                return
            if probes >= 2:
                self._notify(aid, "cleanup unconfirmed")
                return
            time.sleep(min(self.poll_interval, .05))
            if self._clean(aid):
                return
            after = self.store._lookup(aid)
            probes = probes + 1 if after["removals"] == row["removals"] else 0
            row = after

    def _notify(self, aid, reason):
        with self.store._transaction() as db:
            db.execute("""UPDATE attempts SET escalation=?
                          WHERE aid=? AND state='held' AND escalation IS NULL""", (reason, aid))

    def inbox(self):
        with self.store._transaction() as db:
            return tuple(row[0] for row in db.execute(
                "SELECT aid FROM attempts WHERE escalation IS NOT NULL ORDER BY rowid"))

    def _allowed(self, case, revision):
        try:
            value = self.authorize(case, revision)
            return value if type(value) is bool else None
        except Exception:
            return None

    def begin(self, case, revision, mode, seconds):
        self._startup_held = False
        if (not _valid(case, revision) or type(mode) is not str or mode not in _SCRIPTS
                or isinstance(seconds, bool) or not isinstance(seconds, Real)
                or not 0 < seconds < math.inf or not self._allowed(case, revision)):
            return None
        if _podman("info", "--format", "{{.Host.Security.Rootless}}") != "true":
            return None
        aid = self.store._reserve(case, revision, True, self.max_removals)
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
        self._startup_held = not self.stop(aid)
        return None

    def _clean(self, aid, info=None):
        # A fresh transaction is mandatory even when check just committed.
        row = self.store._lookup(aid)
        if not row or row["state"] != "held":
            return False
        if self._try_cleanup(aid, row, info):
            return True
        # A crash on the final dispatch may leave only an inconclusive probe.
        with self.store._transaction() as db:
            db.execute("""UPDATE attempts SET escalation='removal limit'
                          WHERE aid=? AND state='held' AND escalation IS NULL
                            AND removals >= removal_limit""", (aid,))
        return False

    def _try_cleanup(self, aid, row, info):
        cid = row["cid"]
        if info is None:
            info = _inspect(aid, cid)
        if info and cid and info[0] != cid:
            return False
        if info and info[1] == "running":
            cid = info[0]
            if _podman("kill", "--signal", "KILL", cid) is not None:
                _podman("wait", cid)
            info = _inspect(aid, cid)

        if not info:
            # Only a previously recorded termination permits absence as proof.
            if (not row["terminal"] or not cid
                    or _podman("ps", "-aq", "--no-trunc", "--filter", "id=" + cid) != ""):
                return False
        elif info[1] == "running" or (cid and info[0] != cid):
            return False
        else:
            cid = info[0]

        # Stops, interrupted starts and running timeouts may still need proof.
        if row["cleanup"] == "pending" or not row["terminal"]:
            with self.store._transaction() as db:
                if row["cleanup"] == "pending":
                    db.execute("""UPDATE attempts SET decision='rejected', reason='stopped',
                                  cleanup='removing', terminal=1, cid=?
                                  WHERE aid=? AND state='held' AND cleanup='pending'""", (cid, aid))
                else:
                    db.execute("""UPDATE attempts SET terminal=1 WHERE aid=? AND cid=?
                                  AND state='held' AND cleanup='removing'""", (aid, cid))
            row = self.store._lookup(aid)

        if (row["decision"] not in ("accepted", "rejected") or row["cleanup"] != "removing"
                or not row["terminal"] or row["cid"] != cid):
            return False
        if info:
            # Charge before dispatch, including a crash before acknowledgement.
            limit = row["removal_limit"] or self.max_removals
            with self.store._transaction() as db:
                charged = db.execute("""UPDATE attempts SET removals=removals+1, removal_limit=?
                                        WHERE aid=? AND state='held' AND cleanup='removing'
                                          AND terminal=1 AND cid=? AND removals < ?""",
                                     (limit, aid, cid, limit)).rowcount
            if not charged or _podman("rm", cid) is None:
                return False
        with self.store._transaction() as db:
            return db.execute("""UPDATE attempts SET state='closed', cleanup='done'
                                 WHERE aid=? AND state='held' AND cleanup='removing' AND cid=?""",
                              (aid, cid)).rowcount == 1

    def stop(self, id):
        return self.store.stop(id) and self._clean(id)

    def recover(self):
        aid = self.store.recover()
        self.current = None
        return aid if aid and not self._clean(aid) else None

    def _reconcile(self, aid):
        try:
            row = self.store._lookup(aid)
        except sqlite3.Error:
            return "unavailable", None
        if row is None:
            return "unavailable", None
        if row["decision"] in ("accepted", "rejected"):
            return "confirmed", row["decision"]
        return "pending", None

    def reconcile(self, aid):
        return self._reconcile(aid)[0]

    def _record(self, aid, info, observed_at=None, revoked=False):
        try:
            outcome = self._decide(aid, info, observed_at, revoked)
        except sqlite3.Error:
            # A COMMIT error alone cannot distinguish rollback from a lost ack.
            state, outcome = self._reconcile(aid)
            if state != "confirmed":
                return state
        if outcome in ("accepted", "rejected"):
            self._clean(aid, info)
        return outcome

    def _decide(self, aid, info, observed_at, revoked):
        """Record an observation or a poll-time denial under the writer lock."""
        raw = None
        if info:
            _, status, code = info
            code = _exit_code(code)
            execution = _execution(status, code)
            if execution == "succeeded":
                raw = _result(self.store.root / aid / "output", aid)
        digest = hashlib.sha256(raw).hexdigest() if raw else None

        with self.store._transaction() as db:
            row = db.execute("SELECT * FROM attempts WHERE aid=?", (aid,)).fetchone()
            if row["state"] != "active":
                return "held" if row["state"] == "held" else "inactive"
            if info is None:
                observed_at = row["observed_at"]
                status, code, execution = row["status"], row["exit_code"], row["execution"]
            elif info[0] != row["cid"]:
                db.execute("UPDATE attempts SET state='held' WHERE aid=?", (aid,))
                return "held"

            terminal = bool(info and status != "running")
            allowed = False if revoked else self._allowed(row["subject"], row["revision"])
            if self.current != aid:
                return "inactive"
            if time.monotonic() >= self.deadline:
                reason = "deadline"
            elif allowed is False:
                reason = "revoked"
            elif allowed is None or execution == "unknown" or info is None:
                db.execute("""UPDATE attempts SET status=?, exit_code=?, execution=?, observed_at=?
                              WHERE aid=?""", (status, code, execution, observed_at, aid))
                return "poll" if allowed and status == "stopped" else "running"
            elif execution == "failed":
                reason = "nonzero"
            else:
                reason = None if raw else "invalid_output"

            decision = "rejected" if reason else "accepted"
            db.execute("""UPDATE attempts SET state='held', status=?, exit_code=?, execution=?,
                          decision=?, reason=?, receipt=?, digest=?, cleanup='removing', terminal=?,
                          observed_at=?
                          WHERE aid=?""",
                       (status, code, execution, decision, reason, None if reason else raw,
                        None if reason else digest, terminal, observed_at, aid))

        return decision

    def check(self, id):
        until = time.monotonic() + 3
        for observation in range(31):
            row = self.store._lookup(id)
            if not row or row["state"] == "closed":
                return "inactive"
            if row["state"] == "held":
                return "held"
            if id != self.current:
                return "inactive"
            allowed = self._allowed(row["subject"], row["revision"])
            now = time.monotonic()
            if allowed is False or now >= self.deadline:
                return self._record(id, None, revoked=allowed is False)
            if allowed is None or now >= until:
                return "running"

            info = _inspect(id, row["cid"])
            observed_at = time.monotonic()
            if not info or info[0] != row["cid"]:
                self.store.stop(id)
                return "held"
            outcome = self._record(id, info, observed_at)
            if outcome != "poll":
                return outcome

            # Stopped can precede publication of the final exit. Exhausting
            # this short window leaves the same attempt active for check().
            now = time.monotonic()
            if now >= self.deadline:
                return self._record(id, info, observed_at)
            if observation == 30 or now >= until:
                return "running"
            time.sleep(min(self._delay(now), until - now))
