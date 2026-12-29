"""Route authenticated PM turns using private operator policy and durable case links."""

from contextlib import closing, contextmanager
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import time
from uuid import UUID, uuid4

from . import pm_fixed_review as fixed, pm_runner_entry as entry


def _require(condition):
    if not condition:
        raise ValueError("invalid PM authority")


def _uuid(value):
    _require(type(value) is str and str(UUID(value)) == value)
    return value


def _directory(path, *, private=False):
    _require(path.is_absolute() and not str(path).startswith(("//", "\\\\")))
    if os.name == "nt":
        import ctypes
        _require(len(path.drive) == 2 and ctypes.windll.kernel32.GetDriveTypeW(
            ctypes.c_wchar_p(path.anchor)) in (2, 3, 6))
        _require(all(":" not in part and not part.endswith((" ", "."))
                     for part in path.parts[1:]))
    _require(".." not in path.parts)
    for part in (*reversed(path.parents), path):
        info = part.lstat()
        _require(stat.S_ISDIR(info.st_mode) and
                 not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    _require(path.resolve(strict=True) == path)
    if private and os.name != "nt":
        _require(info.st_uid == os.geteuid() and not info.st_mode & 0o077)


def _file(path):
    info = path.lstat()
    _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    _require(not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _policy(home, chat):
    _directory(home, private=True)
    path = home / "policy.json"
    _file(path)
    raw = path.read_bytes()
    policy = json.loads(raw.decode("utf-8"), object_pairs_hook=fixed._unique)
    fixed._exact(policy, ("repo", "revision", "access"))
    revision = policy["revision"]
    fixed._revision(revision)
    repo = Path(policy["repo"])
    _directory(repo)
    _require(home != repo and home not in repo.parents and repo not in home.parents)
    git = repo / ".git"
    _directory(git)
    _directory(git / "objects")
    _file(git / "config")
    _file(git / "HEAD")
    for name in ("commondir", "objects/info/alternates", "objects/info/http-alternates"):
        _require(not os.path.lexists(git / name))
    env = fixed._audit_env()
    env.update(GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1", GIT_ALLOW_PROTOCOL="")
    commit = subprocess.run(["git", "cat-file", "-t", revision], cwd=repo, env=env,
                            capture_output=True, check=True, timeout=10)
    _require(commit.stdout.strip() == b"commit")
    if os.path.lexists(home / "runner"):
        _directory(home / "runner", private=True)

    access = policy["access"]
    _require(type(access) is dict)
    for principal, rights in access.items():
        _uuid(principal)
        fixed._exact(rights, ("select", "run"))
        _require(type(rights["select"]) is list and type(rights["run"]) is dict)
        for key in rights["select"]:
            _uuid(key)
        for key, grant in rights["run"].items():
            _uuid(key)
            fixed._exact(grant, ("attempt", "expires"))
            expiry = grant["expires"]
            _require(type(expiry) in (int, float) and 0 < expiry < math.inf)
            _require(type(grant["attempt"]) is str and fixed._TOKEN.fullmatch(grant["attempt"]))
    rights = access.get(chat, {"select": [], "run": {}})
    return repo, revision, rights, raw


def _unchanged(home, raw):
    # Git validation or waiting for SQLite can span an operator policy update.
    _directory(home, private=True)
    path = home / "policy.json"
    _file(path)
    _require(path.read_bytes() == raw)


@contextmanager
def _state(home):
    path = home / ".chat"
    for suffix in ("", "-journal", "-wal", "-shm"):
        candidate = path.with_name(path.name + suffix)
        if os.path.lexists(candidate):
            _file(candidate)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS cases (
            id TEXT PRIMARY KEY, owner TEXT NOT NULL, scope TEXT NOT NULL,
            repo TEXT NOT NULL, revision TEXT NOT NULL, last_attempt TEXT)""")
        db.execute("""CREATE TABLE IF NOT EXISTS links (
            chat TEXT, case_id TEXT, PRIMARY KEY(chat, case_id))""")
        yield db


def _linked(db, chat, repo, revision, rights):
    rows = db.execute("""SELECT id, owner FROM links JOIN cases ON id=case_id
                         WHERE chat=? AND repo=? AND revision=? ORDER BY id""",
                      (chat, str(repo), revision))
    return [_uuid(key) for key, owner in rows if owner == chat or key in rights["select"]]


def _order(repo, revision, rights, case):
    grant = rights["run"][case]
    _require(time.time() < grant["expires"])
    plan = dict(project=case, revision=revision, attempt_id=grant["attempt"],
                version="9.11", view="T10", files={})
    order = dict(plan=plan, runner="pm_fixed_review", artifacts={},
                 checklist_sha256=sha256(b'{"T10":"collection"}').hexdigest(),
                 expires_at=grant["expires"])
    entry._validate(order, repo, None, None)
    return order


def _run(home, chat, case, repo, revision, order):
    frozen = json.dumps(order, sort_keys=True)
    attempt = order["plan"]["attempt_id"]

    def authorize(candidate):
        current, pin, rights, raw = _policy(home, chat)
        if (current, pin) != (repo, revision):
            return False
        with _state(home) as db:
            if case not in _linked(db, chat, current, pin, rights):
                return False
        _unchanged(home, raw)
        live = _order(current, pin, rights, case)
        return json.dumps(candidate, sort_keys=True) == frozen == json.dumps(live, sort_keys=True)

    # The entry point owns both authorization checks and the durable denial record.
    result = entry.execute(home / "runner", order, repo, authorize=authorize)
    summary = dict(attempt_id=attempt, revision=revision, status=result["status"],
                   provenance="deterministic", verdict=result.get("verdict"))
    # A held replay must not leave a stale verdict as the latest attempt.
    current, pin, rights, raw = _policy(home, chat)
    _require((current, pin) == (repo, revision))
    with _state(home) as db:
        _unchanged(home, raw)
        if result["status"] == "completed":
            _require(case in _linked(db, chat, current, pin, rights))
            _require(json.dumps(_order(current, pin, rights, case), sort_keys=True) == frozen)
        changed = db.execute("""UPDATE cases SET last_attempt=?
                                WHERE id=? AND repo=? AND revision=?""",
                             (json.dumps(summary), case, str(repo), revision))
        _require(changed.rowcount == 1)
    if result["status"] == "hold":
        return dict(status="hold", verdict=None)
    return dict(case=case, **summary)


def turn(home: Path, chat: str, action: str, case: str = "", scope: str = "") -> dict:
    """Accept chat only from authenticated transport metadata."""
    try:
        _uuid(chat)
        _require(type(action) is str and action in ("new", "continue", "t10"))
        _require(type(case) is str and type(scope) is str)
        if case:
            _uuid(case)
        if action == "new":
            _require(not case and scope.strip())
        repo, revision, rights, raw = _policy(home, chat)
        with _state(home) as db:
            _unchanged(home, raw)
            if action == "new":
                case = str(uuid4())
                db.execute("INSERT INTO cases(id,owner,scope,repo,revision) VALUES(?,?,?,?,?)",
                           (case, chat, scope, str(repo), revision))
                db.execute("INSERT INTO links VALUES(?,?)", (chat, case))
                return dict(status="routed", case=case, scope=scope)

            linked = _linked(db, chat, repo, revision, rights)
            if not case:
                if len(linked) != 1:
                    return dict(status="needs_choice", cases=linked)
                case = linked[0]
            if action == "continue":
                row = db.execute("""SELECT scope,last_attempt FROM cases
                                    WHERE id=? AND repo=? AND revision=?""",
                                 (case, str(repo), revision)).fetchone()
                _require(row is not None)
                if case not in linked:
                    _require(case in rights["select"])
                    db.execute("INSERT INTO links VALUES(?,?)", (chat, case))
                return dict(status="routed", case=case, scope=row[0],
                            last_attempt=json.loads(row[1]) if row[1] else None)
            _require(case in linked)
            order = _order(repo, revision, rights, case)
    except Exception:
        return dict(status="denied")

    try:
        return _run(home, chat, case, repo, revision, order)
    except Exception:
        return dict(status="hold", verdict=None)
