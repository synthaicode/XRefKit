"""One-shot review consumption for a trusted management process.

Keep the journal in a private persistent directory across all polls and workers.
An interrupted claim requires reconciliation outside this consumer. For live D
reviews the trusted transport supplies deployment-specific runner settings.
"""

from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

from tools import pm_chat, pm_gateway as gateway, pm_gateway_runner as gateway_runner


_SCHEMA = """CREATE TABLE jobs(
    run TEXT NOT NULL PRIMARY KEY, session TEXT NOT NULL, turn TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('claimed','completed','hold')),
    result TEXT NOT NULL, UNIQUE(session,turn))"""


@contextmanager
def _journal(home, path):
    pm_chat._directory(home, private=True)
    pm_chat._directory(path.parent, private=True)
    name = path.name.lower()
    if (not name or ":" in name or name.endswith((" ", ".", "-journal", "-wal", "-shm"))
            or name.startswith(".pm_gateway.sqlite3") or path.is_reserved()):
        raise ValueError("unsafe journal")
    for suffix in ("", "-journal", "-wal", "-shm"):
        try:
            pm_chat._file(path.with_name(path.name + suffix))
        except FileNotFoundError:
            pass
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA synchronous=EXTRA")
        with db:
            db.execute("BEGIN IMMEDIATE")
            schema = db.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL").fetchall()
            if not schema and db.execute("PRAGMA schema_version").fetchone() == (0,):
                db.execute(_SCHEMA)
            elif schema != [(_SCHEMA,)]:
                raise ValueError("unexpected journal schema")
        yield db


def _waiting(home, key):
    with gateway._transaction(home) as db:
        response, status, _, digest, body, semantic = gateway._receipt(db, key)
        if status != "awaiting_authorization" or response["view"] not in ("T10", "D"):
            raise ValueError("unavailable receipt")
        return body, response, digest, semantic


def _consume(home, key, receipt, policy, prepare, permission, transport):
    body, response, _, semantic = receipt
    run = response["run"]
    stage = "policy"

    def hold():
        return dict(run=run, status="hold", stage=stage, verdict=None)

    def allowed():
        return policy(*key, body, response.copy()) is True

    try:
        if _waiting(home, key) != receipt or not allowed():
            return hold()
        stage = "prepare"
        config = prepare(*key, body, response.copy())
        if type(config) is not dict or config.keys() != {"ticket", "order", "state", "workspace"}:
            return hold()
        ticket, order = config["ticket"], config["order"]
        state, workspace = config["state"], config["workspace"]
        view = response["view"]
        if (type(ticket) is not dict or type(order) is not dict or ticket.get("run") != run
                or not all(isinstance(p, Path) and p.is_absolute() for p in (state, workspace))
                or order["plan"]["view"] != view or order["plan"]["attempt_id"] != "audit-" + run
                or order["plan"]["project"] != ticket["project"]):
            return hold()

        stage = "issue"
        if _waiting(home, key) != receipt or gateway_runner.issue(home, *key, ticket) is not True:
            return hold()

        stage = "run"

        def permit(sid, turn, current, skill, route, candidate):
            if ((sid, turn) != key or current != ticket or candidate != order
                    or (skill, route) != (response["skill"], view)):
                return False
            # Semantic receipts also require policy in the queue adapter.
            if not semantic and not allowed():
                return False
            return permission(sid, turn, current, skill, route, candidate) is True

        result = gateway_runner.run(
            home, *key, order=order, permission=permit, policy=policy,
            state=state, workspace=workspace,
            options=SimpleNamespace(test_id="D") if view == "D" else None, transport=transport)
        expected = dict(run=run, dispatch=ticket["dispatch"], skill=response["skill"],
                        view=view, status="completed")
        if (type(result) is dict and expected.items() <= result.items()
                and result.get("verdict") in ("pass", "fail")):
            return dict(expected, verdict=result["verdict"])
    except Exception:
        # Leave process interruptions as claimed. Never persist exception text.
        pass
    return hold()


def sweep(home: Path, journal: Path, *, policy, prepare, permission, transport=None) -> list[dict]:
    """Return newly finalized results. Both identities exclude replay in every status."""
    results = []
    if not all(map(callable, (policy, prepare, permission))) or (
            transport is not None and not callable(transport)):
        return results
    try:
        with _journal(home, journal) as db:
            with gateway._transaction(home) as source:
                keys = source.execute("""SELECT session,turn FROM events
                                         WHERE status='awaiting_authorization'""").fetchall()
            for key in keys:
                try:
                    receipt = _waiting(home, key)
                    body, response, _, _ = receipt
                    identity = (response["run"], *key)
                    if db.execute("SELECT 1 FROM jobs WHERE run=? OR (session=? AND turn=?)",
                                  identity).fetchone():
                        continue
                    if policy(*key, body, response.copy()) is not True:
                        continue
                except Exception:
                    continue
                with db:
                    claimed = db.execute("""INSERT INTO jobs VALUES(?,?,?,'claimed','{}')
                                            ON CONFLICT DO NOTHING""", identity).rowcount
                if claimed != 1:
                    continue
                result = _consume(home, key, receipt, policy, prepare, permission, transport)
                with db:
                    changed = db.execute("""UPDATE jobs SET status=?,result=?
                        WHERE run=? AND session=? AND turn=? AND status='claimed'""",
                        (result["status"], json.dumps(result), *identity)).rowcount
                    if changed != 1:
                        raise ValueError("lost claim")
                results.append(result)
    except Exception:
        # Storage failure must never trigger an unjournaled dispatch.
        pass
    return results


def serve(home: Path, journal: Path, *, policy, prepare, permission, stop,
          transport=None, on_result=None, interval=1.0):
    """Poll until a threading.Event is set, reporting each committed result."""
    if (type(interval) not in (int, float) or not 0 < interval <= 60
            or (on_result is not None and not callable(on_result))):
        raise ValueError("invalid polling configuration")
    while not stop.is_set():
        results = sweep(home, journal, policy=policy, prepare=prepare,
                        permission=permission, transport=transport)
        if on_result is not None:
            for result in results:
                on_result(result)
        if stop.wait(interval):
            break
