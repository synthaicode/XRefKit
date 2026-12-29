"""Route persisted Desktop requests to operator-provided review orders."""

import re
import sqlite3
import stat
from contextlib import closing, contextmanager
from copy import deepcopy

from tools import pm_runner_entry as entry


_REQUEST = re.compile(
    r"作業依頼：(?:(?P<collection>テストの収集漏れを(?:確認|点検))|設計書を(?:審査|レビュー))"
    r"してください。(?:監視側で実行します。ツールを使わず「受信」とだけ回答してください。?)?(?:\r?\n)?"
)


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


def _legacy_t10(text):
    return isinstance(text, str) and re.fullmatch(
        r"(?:T10を実行してください|Run T10(?: now)?)[。.!！]?(?:\r?\n)?", text
    ) is not None


def select(text):
    if _legacy_t10(text):
        return "test_flow", "T10"
    match = _REQUEST.fullmatch(text) if isinstance(text, str) else None
    if not match:
        return None
    return ("test_flow", "T10") if match["collection"] else ("design_flow", "D")


def dispatch(intake, session, turn, *, authorize, orders, state, root, options=None,
             transport=None):
    """Only the operator may supply a transport implementing entry.execute."""
    with _database(intake.path) as db:
        row = db.execute("""SELECT run,body FROM events
                            WHERE session=? AND turn=? AND status='assigned'""",
                         (session, turn)).fetchone()
    route = select(row[1]) if row else None
    if not route:
        return None

    skill, view = route
    run = row[0]
    kwargs = {"options": options} if view == "D" else {}
    try:
        order = deepcopy(orders[view])
        plan = order["plan"]
        if plan["view"] != view or plan["attempt_id"] != "audit-" + run:
            return None
        entry._validate(order, root, kwargs.get("options"), None)
    except (KeyError, TypeError, ValueError, OSError, AttributeError):
        return None

    from xrefkit_skills_project_management import desktop_continuity

    def permitted(ticket):
        if (ticket.get("run") != run or ticket.get("project") != plan["project"]
                or not ticket.get("dispatch")):
            return False
        try:
            return authorize(deepcopy(ticket), skill, view) is True
        except Exception:
            return False

    record = None

    def review(ticket):
        nonlocal record

        def live(candidate):
            return candidate == order and permitted(ticket)

        runner = entry.execute if transport is None else transport
        verdict = None
        try:
            result = runner(state, deepcopy(order), root, authorize=live, **kwargs)
            if (isinstance(result, dict) and result.get("status") == "completed"
                    and result.get("verdict") in ("pass", "fail")):
                verdict = result["verdict"]
        except Exception:
            # The runner may have started. Record a hold without retrying.
            verdict = None

        status = "completed" if verdict else "hold"
        evidence = f"{skill}/{view}/{plan['attempt_id']}/{verdict or status}"
        blocked = None if verdict == "pass" else f"Review outcome: {verdict or status}"
        desktop_continuity.finish(intake.lab / "pm", ticket, evidence, blocked=blocked)
        record = dict(skill=skill, view=view, run=run, dispatch=ticket["dispatch"],
                      status=status, verdict=verdict)

    intake.execute(session, turn, permitted, review)
    return record
