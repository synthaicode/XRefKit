"""Case permissions for a trusted Desktop host.

Keep the submit ticket, session and SQLite database private to the host.
Serialize PM writers and permission decisions per repository. The host selects
the operation and binds a zero-argument runner to that exact local action.
Never derive approval, verification or executable commands from a prompt,
model response or client arguments. Only explicit human approval of all four
operations for this repository and case may make confirm() return True.
Explain that linked conversations share this approval. Always supply the
actual caller session. Any registered participant may revoke the shared grant.
Before intake, call validate_custom_profile(ctx, repo=repo, config_sha256=pin)
with trusted host context and a separately approved SHA256 hex digest.

For example, Codex calls an MCP start_work tool once. Inside the server the
host obtains a desktop_continuity.submit ticket and routes each step through
the same gate. The first call asks for approval once through the host UI.

    def step(operation, runner, verified=False):
        return run(repo, db, session=session, ticket=ticket, operation=operation,
                   confirm=ui.approve_case_operations, execute=runner, verified=verified)

    step("investigate", host.investigate)
    step("edit", host.edit)
    results = step("test", host.test)
    checked = host.verify_pinned_review_unchanged_targets_and_passing_tests(results)
    step("apply_local", host.apply_local, verified=checked)

The server enforces target and action limits inside its runners. No client
shell write requests or sandbox changes are needed. Acceptance stays human.
Call revoke on external case closure. Commit any outer transaction before
handoff. Rolling back SQLite cannot undo runner effects.
"""

import hashlib
import sqlite3
import tomllib
from contextlib import contextmanager, nullcontext
from pathlib import Path

from . import desktop_continuity, process, schedule

__all__ = ["run", "revoke", "validate_custom_profile"]

_OPERATIONS = ("investigate", "edit", "test", "apply_local")
_POLICY = ("desktop-v1", _OPERATIONS, "verified-apply-only")
_PROFILE = {
    "type": "managed", "network": "restricted",
    "file_system": {
        "type": "restricted",
        "entries": [{"path": {"type": "special", "value": {"kind": "root"}},
                     "access": "read"}],
    },
}


def validate_custom_profile(ctx, *, repo, config_sha256):
    """Check the pinned repository config and effective Desktop permissions."""
    try:
        root = Path(repo)
        if root.is_symlink():
            raise PermissionError("Redirected repository")
        root = root.resolve(strict=True)
        path = root / ".codex" / "config.toml"
        if (path.parent.is_symlink() or path.is_symlink()
                or path.resolve(strict=True) != path or not path.is_file()):
            raise PermissionError("Redirected or missing Desktop config")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != config_sha256:
            raise PermissionError("Unpinned Desktop config")
        config = tomllib.loads(data.decode("utf-8"))
        cwd = Path(ctx["cwd"])
        if (cwd.is_absolute() and cwd.resolve(strict=True) == root
                and "active_permission_profile" not in ctx
                and ctx["permission_profile"] == _PROFILE
                and ctx["approval_policy"] == config["approval_policy"] == "on-request"
                and ctx["approvals_reviewer"] == config["approvals_reviewer"] == "auto_review"
                and config["default_permissions"] == "xrefkit-pm"
                and config["permissions"]["xrefkit-pm"]["extends"] == ":read-only"):
            return True
    except (KeyError, TypeError, ValueError, OSError, RuntimeError) as exc:
        raise PermissionError("Invalid Desktop profile") from exc
    raise PermissionError("Unexpected Desktop profile")


def _scope(repo, session, project):
    desktop_continuity._key(session)
    desktop_continuity._key(project)
    try:
        path = Path(repo).resolve(strict=True)
        info = path.stat()
    except (OSError, RuntimeError) as exc:
        raise ValueError("Unavailable repository") from exc
    if not info.st_ino:
        raise PermissionError("Repository identity unavailable")
    return (str(path), session, project), (info.st_dev, info.st_ino)


def _validate(repo, db, session, ticket):
    try:
        key, identity = _scope(repo, session, ticket["project"])
        root = desktop_continuity.active(Path(key[0]), ticket)
        desktop_continuity._ensure_bindings(db)
        turn = db.execute(
            """SELECT t.run, t.revision, t.session, b.owner FROM project_turns t
               LEFT JOIN desktop_bindings b USING(run, session, project)
               WHERE t.project=? ORDER BY t.rowid DESC LIMIT 1""",
            (ticket["project"],),
        ).fetchone()
        if turn is None or tuple(turn)[:3] != (ticket["run"], ticket["plan"], session):
            raise ValueError("Stale or unrelated Desktop turn")
        # Even reassignment to the owner must not select the shared key.
        principal = turn[3] or f"independent:{session}"
        return (key[0], principal, key[2]), identity, root
    except sqlite3.OperationalError as exc:
        if "no such table: project_turns" in str(exc):
            raise ValueError("Missing Desktop turn registry") from exc
        raise
    except (OSError, KeyError, IndexError, TypeError, AttributeError) as exc:
        raise ValueError("Invalid Desktop assignment") from exc


def _ensure_table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS desktop_permissions(
        repo TEXT NOT NULL, session TEXT NOT NULL, project TEXT NOT NULL,
        generation INTEGER NOT NULL, event_count INTEGER, entry_count INTEGER,
        digest TEXT, PRIMARY KEY(repo, session, project))""")


def _lookup(db, key):
    row = db.execute(
        """SELECT generation, event_count, entry_count, digest
           FROM desktop_permissions WHERE repo=? AND session=? AND project=?""",
        key,
    ).fetchone()
    return tuple(row) if row else (0, None, None, None)


@contextmanager
def _savepoint(db):
    db.execute("SAVEPOINT desktop_permission")
    try:
        yield
        db.execute("RELEASE desktop_permission")
    except BaseException:
        db.execute("ROLLBACK TO desktop_permission")
        db.execute("RELEASE desktop_permission")
        raise


def _store(db, key, grant, generation=None):
    # A revoked row retains its generation so a pending prompt cannot undo it.
    changed = db.execute(
        """INSERT INTO desktop_permissions
           (repo, session, project, generation, event_count, entry_count, digest)
           VALUES (?, ?, ?, 1, ?, ?, ?)
           ON CONFLICT(repo, session, project) DO UPDATE SET
               generation=generation+1, event_count=excluded.event_count,
               entry_count=excluded.entry_count, digest=excluded.digest
           WHERE ? IS NULL OR generation=?""",
        (*key, *grant, generation, generation),
    )
    if changed.rowcount != 1:
        raise PermissionError("Permission changed during approval")


def revoke(repo, db, *, session, project):
    """Revoke linked project permission and the caller's independent grants."""
    key, _ = _scope(repo, session, project)
    desktop_continuity._ensure_bindings(db)
    _ensure_table(db)
    with _savepoint(db):
        linked = db.execute("""SELECT owner FROM desktop_bindings
                               WHERE session=? AND project=? LIMIT 1""",
                            (session, project)).fetchone()
        if linked:
            _store(db, (key[0], linked[0], project), (None, None, None))
        # Retain a generation even if the first confirmation is still pending.
        _store(db, (key[0], f"independent:{session}", project), (None, None, None))


def _digest(key, identity, ticket, events, entries):
    binding = (_POLICY, key, identity, ticket["rules_ref"], ticket["rules_sha256"].lower(),
               events, entries)
    if key[1].startswith("independent:"):
        binding += (ticket["run"],)
    return process._hash(process._bytes(binding))


def run(repo, db, *, session, ticket, operation, confirm, execute, verified=False):
    """Authorize one trusted host operation and return its runner's result."""
    if type(operation) is not str or operation not in _OPERATIONS:
        raise PermissionError("Excluded Desktop operation")
    if operation == "apply_local" and verified is not True:
        raise PermissionError("Local application requires host verification")
    if type(ticket) is not dict or any(type(v) is not str for v in ticket.values()):
        raise ValueError("Invalid Desktop ticket")

    original = ticket.copy()
    key, identity, root = _validate(repo, db, session, original)
    events = process._events(root)
    entries = schedule.read_history(root)["entries"]
    _ensure_table(db)
    prior = _lookup(db, key)
    generation, n, m, digest = prior
    # Plan approval clears current reviews. Inspect the append-only suffix
    # so a later extension cannot carry permission across a human review.
    reusable = (
        digest is not None and 0 < n <= len(events) and 0 < m <= len(entries)
        and not any(event["operation"] in ("review", "close", "closure") for event in events[n:])
        and digest == _digest(key, identity, original, events[:n], entries[:m])
    )
    if not reusable and confirm() is not True:
        raise PermissionError("Case approval denied")

    if ticket != original or _lookup(db, key) != prior:
        raise PermissionError("Desktop assignment or permission changed")
    # Roll back only our grant if the live claim changed during confirmation.
    with nullcontext() if reusable else _savepoint(db):
        if not reusable:
            grant = (len(events), len(entries), _digest(key, identity, original, events, entries))
            _store(db, key, grant, generation)
        if _validate(repo, db, session, ticket) != (key, identity, root):
            raise PermissionError("Repository changed")
    return execute()


def check_assignment(authorize, project, revision, task, dispatch_id=None):
    """The host supplies a capability check before approval and again at dispatch."""
    if not callable(authorize) or authorize(project, revision, task["detail_plan"],
                                            task["id"], task["skill"], dispatch_id) is not True:
        raise PermissionError(f"担当または権限がありません {task['id']} / {task['skill']}")
