"""Dedicated judgment_pm stdio server.

Install the MCP Python SDK in a trusted interpreter. Run only for a trusted
host that supplies authenticated thread and turn metadata and prevents tool
callers from overriding it. Keep the script checkout and interpreter outside
caller control. Launch with absolute local paths using

    python -I -B -X utf8 ABS/tools/pm_chat_mcp.py ABS_HOME

Provision ABS_HOME privately (0700 on POSIX, restricted ACL on Windows),
outside the isolated trusted Git checkout and outside caller write access.
Use ordinary local directories without links or redirects.
Create UTF-8 policy.json in ABS_HOME with an absolute checkout path, a full
lowercase commit SHA and initially empty access, for example

    {"repo":"/srv/review","revision":"<full SHA>","access":{}}

Atomically replace policy.json to add or revoke access. Each access key is
a canonical chat UUID with a value shaped like

    {"select":["<case UUID>"],"run":{}}

Owners may continue directly. Other chats need select access to continue.
Preserve .chat across restarts. Desktop t10 only observes the authenticated
turn in ABS_HOME/intake.sqlite using Intake's default rollback journal.
Intake and skill dispatch own execution.
"""

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import pm_chat, pm_skill_dispatch


_WORKER_ACTIONS = ("new", "continue")


def _unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate metadata key")
    return obj


def _identity(meta, nested, name, alias, nested_name, *, require_top=False):
    values = [meta[key] for key in (name, alias) if key in meta]
    if require_top and not values:
        raise ValueError("missing top-level identity")
    if nested_name in nested:
        values.append(nested[nested_name])
    if not values or any(type(value) is not str or not value.strip()
                         or value != values[0] for value in values):
        raise ValueError("missing or conflicting metadata")
    return values[0]


def _validate_attempt(summary):
    pm_chat.fixed._exact(summary, "attempt_id revision status provenance verdict".split())
    pm_chat.fixed._revision(summary["revision"])
    pm_chat._require(pm_chat.fixed._TOKEN.fullmatch(summary["attempt_id"]))
    pm_chat._require(summary["provenance"] == "deterministic")
    if summary["status"] == "hold":
        pm_chat._require(summary["verdict"] is None)
    else:
        pm_chat._require(summary["status"] == "completed" and
                         summary["verdict"] in ("pass", "fail", "unknown"))


def _validate_result(result, action, case, scope):
    if result == {"status": "denied"}:
        return
    status = result["status"]
    if status == "needs_choice":
        pm_chat.fixed._exact(result, ("status", "cases"))
        choices = result["cases"]
        pm_chat._require(action == "continue" and not case and
                         type(choices) is list and len(choices) != 1)
        pm_chat._require(len({pm_chat._uuid(item) for item in choices}) == len(choices))
        return
    selected = pm_chat._uuid(result["case"])
    pm_chat._require(not case or selected == case)
    pm_chat._require(status == "routed" and type(result["scope"]) is str)
    if action == "new":
        pm_chat.fixed._exact(result, ("status", "case", "scope"))
        pm_chat._require(not case and scope.strip() and result["scope"] == scope)
    else:
        pm_chat._require(action == "continue")
        pm_chat.fixed._exact(result, ("status", "case", "scope", "last_attempt"))
        if result["last_attempt"] is not None:
            _validate_attempt(result["last_attempt"])


def _run_worker(home, chat, action, case, scope):
    if action not in _WORKER_ACTIONS:
        return dict(status="denied")
    try:
        if not sys.executable or not Path(sys.executable).is_absolute():
            raise ValueError("expected absolute interpreter")
        child = subprocess.run(
            [sys.executable, "-I", "-B", "-X", "utf8", str(Path(__file__).resolve()),
             "--worker", str(home), chat, action, case, scope],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            shell=False, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        if child.returncode != 0:
            return dict(status="denied")
        result = json.loads(child.stdout.decode("utf-8"), object_pairs_hook=_unique_object)
        _validate_result(result, action, case, scope)
        return result
    except Exception:
        return dict(status="denied")


def _observe_t10(home, chat, turn_id):
    pm_chat._directory(home, private=True)
    path = home / "intake.sqlite"
    pm_chat._file(path)
    for suffix in ("-journal", "-wal", "-shm"):
        try:
            pm_chat._file(path.with_name(path.name + suffix))
        except FileNotFoundError:
            pass

    # Intake uses rollback journaling. Even a read-only WAL connection can
    # create shared-memory files, so require the rollback format here.
    with path.open("rb") as source:
        header = source.read(20)
        pm_chat._require(header[:16] == b"SQLite format 3\0" and header[18:20] == b"\x01\x01")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        (row,) = db.execute(
            "SELECT session, turn, run, body, status FROM events WHERE session=? AND turn=?",
            (chat, turn_id),
        ).fetchmany(2)
    session, turn, run, body, status = row
    pm_chat._require((session, turn) == (chat, turn_id))
    pm_chat._uuid(run)
    pm_chat._require(status in ("assigned", "running", "done", "held"))
    pm_chat._require(pm_skill_dispatch.select(body) == ("test_flow", "T10"))
    return dict(status="observed", run=run, intake_status=status)


def main():
    if sys.argv[1:2] == ["--worker"]:
        if len(sys.argv) != 7 or not Path(sys.argv[2]).is_absolute():
            raise SystemExit("invalid worker arguments")
        if sys.argv[4] in _WORKER_ACTIONS:
            result = pm_chat.turn(Path(sys.argv[2]), *sys.argv[3:])
        else:
            result = dict(status="denied")
        print(json.dumps(result, allow_nan=False))
        return

    from mcp.server.fastmcp import Context, FastMCP

    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("expected one absolute PM home")
    home = Path(sys.argv[1])
    server = FastMCP("judgment_pm")

    @server.tool()
    def turn(ctx: Context, action: str, case: str = "", scope: str = "") -> dict:
        """Start or continue a case, or observe this turn's t10 with case and scope empty."""
        try:
            meta = ctx.request_context.meta.model_dump()
            nested = meta.get("x-codex-turn-metadata", {})
            if isinstance(nested, str):
                nested = json.loads(nested, object_pairs_hook=_unique_object)
            if not isinstance(nested, dict):
                raise ValueError("invalid turn metadata")
            chat = pm_chat._uuid(_identity(
                meta, nested, "threadId", "codex/thread-id", "thread_id", require_top=True
            ))
            turn_id = _identity(meta, nested, "turnId", "codex/turn-id", "turn_id")
            if action == "t10" and case == scope == "":
                result = _observe_t10(home, chat, pm_chat._uuid(turn_id))
                return dict(result, chat=chat, turn_id=turn_id, action=action)
        except Exception:
            return dict(action=action, status="denied")
        result = _run_worker(home, chat, action, case, scope)
        return dict(result, chat=chat, turn_id=turn_id, action=action)

    server.run(transport="stdio")


if __name__ == "__main__":
    main()
