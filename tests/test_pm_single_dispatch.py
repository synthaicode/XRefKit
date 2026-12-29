"""Desktop T10 observes the durable intake mapping and never dispatches."""

import json
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest

from test_pm_chat_mcp import CASE, CHAT, NESTED, TURN, metadata, turn
from test_pm_gateway import REVIEW, offline_gateway, worker
from test_pm_gateway_runner import assign, setup_review
from test_pm_skill_dispatch import COLLECT, DESIGN
from tools import pm_chat_mcp as chat, pm_skill_dispatch as skills
from tools import pm_gateway as gateway


DENIED = {"status": "denied"}
JP = "T10を実行してください"


@pytest.mark.parametrize("action", ["t10", "unknown"])
def test_no_worker_spawn(tmp_path, monkeypatch, action):
    spawn = Mock()
    monkeypatch.setattr(chat.subprocess, "run", spawn)
    monkeypatch.setattr(chat.subprocess, "Popen", spawn)
    assert chat._run_worker(tmp_path, CHAT, action, "", "") == DENIED
    spawn.assert_not_called()


@pytest.mark.parametrize("action", ["t10", "unknown"])
def test_worker_rejects_direct_invocation(tmp_path, monkeypatch, capsys, action):
    direct = Mock(return_value={"status": "unexpected"})
    monkeypatch.setattr(chat.pm_chat, "turn", direct)
    monkeypatch.setattr(sys, "argv", [chat.__file__, "--worker", str(tmp_path),
                                      CHAT, action, "", ""])
    try:
        code = chat.main()
    except SystemExit as exc:
        code = exc.code
    assert code is None or code == 0
    assert json.loads(capsys.readouterr().out) == DENIED
    direct.assert_not_called()


@pytest.mark.parametrize("action", ["new", "continue"])
def test_allowed_workers(tmp_path, monkeypatch, capsys, action):
    case, scope = ("", "review") if action == "new" else (CASE, "")
    args = (CHAT, action, case, scope)
    result = dict(status="routed", case=CASE, scope="review")
    if case:
        result["last_attempt"] = None
    direct = Mock(return_value=result)
    monkeypatch.setattr(chat.pm_chat, "turn", direct)

    def child(argv, **kwargs):
        monkeypatch.setattr(sys, "argv", argv[argv.index("--worker") - 1:])
        chat.main()
        return Mock(returncode=0, stdout=capsys.readouterr().out.encode())

    monkeypatch.setattr(chat.subprocess, "run", child)
    assert chat._run_worker(tmp_path, *args) == result
    direct.assert_called_once_with(tmp_path, *args)


@pytest.mark.parametrize("body", [JP, "Run T10", "Run T10 now"])
@pytest.mark.parametrize("ending", ["", "\n", "。", ".", "!\n", "！\r\n"])
def test_standalone_commands(body, ending):
    assert skills.select(body + ending) == ("test_flow", "T10")


@pytest.mark.parametrize("body", [
    f"Run T10 {CASE}", f"{CASE}の{JP}", f"{JP} {CASE}", "Run T100", "Run T10 now please",
    "Run T10!!", "Run T10?", JP + "？", f"「{JP}」", '"Run T10"',
    "Do not Run T10", "T10を実行しないでください", "Run T10\nRun T10",
    JP + "。その後に報告", "Run T10 and deploy",
])
def test_non_standalone_commands(body):
    assert skills.select(body) is None


def forbidden(*args, **kwargs):
    pytest.fail("unexpected side effect during Desktop turn")


@pytest.fixture
def observe(turn, metadata, tmp_path, monkeypatch):
    ctx = Mock()
    ctx.request_context.meta.model_dump.return_value = metadata
    path = tmp_path / "intake.sqlite"

    def check(state=None, run=CASE, *, case="", scope="", no_db=False):
        before = {p: p.read_bytes() for p in tmp_path.glob("intake.sqlite*")}
        connect = sqlite3.connect
        reads = []

        def readonly(database, *args, **kwargs):
            if no_db or not kwargs.get("uri") or "mode=ro" not in str(database):
                pytest.fail(f"unexpected SQLite access: {database}")
            db = connect(database, *args, **kwargs)
            reads.append(Path(db.execute("PRAGMA database_list").fetchone()[2]))
            return db

        worker = Mock(wraps=chat._run_worker)
        with monkeypatch.context() as patch:
            patch.setattr(sqlite3, "connect", readonly)
            patch.setattr(chat, "_run_worker", worker)
            for obj, names in [
                (chat.subprocess, ["run", "Popen"]), (chat.pm_chat, ["turn", "_policy", "_run"]),
                (skills, ["dispatch"]), (skills.entry, ["execute"]),
            ]:
                for name in names:
                    patch.setattr(obj, name, forbidden)
            result = turn(ctx, "t10", case=case, scope=scope)
        if case or scope:
            worker.assert_called_once_with(tmp_path, CHAT, "t10", case, scope)
        else:
            worker.assert_not_called()
        assert before == {p: p.read_bytes() for p in tmp_path.glob("intake.sqlite*")}
        assert all(p == path for p in reads)
        if state:
            assert reads
            assert result == dict(status="observed", run=run, intake_status=state,
                                  chat=CHAT, turn_id=TURN, action="t10")
        else:
            assert result["status"] == "denied"
        return result

    return check


@pytest.fixture
def stored(tmp_path):
    path = tmp_path / "intake.sqlite"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TABLE events(
            session TEXT, turn TEXT, run TEXT UNIQUE, body TEXT, status TEXT, ticket TEXT,
            PRIMARY KEY(session,turn))""")
        db.execute("INSERT INTO events VALUES (?,?,?,?,?,NULL)",
                   (CHAT, TURN, CASE, COLLECT, "assigned"))
    return path


@pytest.mark.parametrize("case,scope", [(CASE, ""), ("", "review"), (CASE, "review")])
def test_explicit_target(stored, observe, case, scope):
    assert observe(case=case, scope=scope, no_db=True) == dict(
        DENIED, chat=CHAT, turn_id=TURN, action="t10")


@pytest.mark.parametrize("top,nested", [("threadId", "thread_id"), ("turnId", "turn_id")])
@pytest.mark.parametrize("invalid", ["conflict", "bad-uuid", "missing"])
def test_auth_before_lookup(stored, observe, metadata, top, nested, invalid):
    if invalid == "conflict":
        metadata[NESTED][nested] = CASE
    elif invalid == "missing":
        del metadata[top], metadata[NESTED][nested]
    else:
        metadata[top] = metadata[NESTED][nested] = invalid
    observe(no_db=True)


@pytest.mark.parametrize("state", ["assigned", "running", "done", "held"])
def test_visible_states(stored, observe, state):
    with closing(sqlite3.connect(stored)) as db, db:
        db.execute("UPDATE events SET status=?", (state,))
    observe(state)


@pytest.mark.parametrize("column,value", [
    ("session", CASE), ("turn", CASE), ("run", None), ("run", "bad"),
    ("run", CASE.replace("-", "")), ("body", None), ("body", COLLECT.encode()),
    ("body", DESIGN), ("body", "Implement T10"), ("body", f"Run T10 {CASE}"),
    *[("status", s) for s in (None, "pending", "submitting", "authorizing",
                              "clarify", "question", "unknown", b"done")],
])
def test_unobservable_rows(stored, observe, column, value):
    with closing(sqlite3.connect(stored)) as db, db:
        db.execute(f"UPDATE events SET {column}=?", (value,))
    observe()


def test_selection_required(stored, observe, monkeypatch):
    select = Mock(return_value=None)
    monkeypatch.setattr(skills, "select", select)
    observe()
    select.assert_called_with(COLLECT)


@pytest.mark.parametrize("kind", ["corrupt", "hardlink", "symlink"])
def test_invalid_database(stored, observe, kind):
    if kind == "corrupt":
        stored.write_bytes(b"not sqlite")
    else:
        target = stored.rename(stored.with_suffix(".other"))
        if kind == "hardlink":
            stored.hardlink_to(target)
        else:
            try:
                stored.symlink_to(target)
            except OSError as exc:
                pytest.skip(str(exc))
    observe()


def test_missing_database(observe):
    observe(no_db=True)


def test_observe_across_reopen(stored, observe):
    for status in ("running", "done"):
        with closing(sqlite3.connect(stored)) as db, db:
            db.execute("UPDATE events SET status=?", (status,))
        observe(status)
        observe(status)


def test_gateway_dispatch_and_replay(setup_review, observe):
    e = setup_review("Run T10 now!", key=(CHAT, TURN))
    run = e.ticket["run"]
    meta = dict(threadId=CHAT, turnId=TURN)

    def check_row(status):
        with closing(sqlite3.connect(e.home / ".pm_gateway.sqlite3")) as db:
            assert db.execute("SELECT session,turn,run,status FROM events").fetchall() == [
                (CHAT, TURN, run, status)]
        assert not (e.home / "intake.sqlite").exists()
        observe(no_db=True)

    assign(e)
    check_row("assigned")
    entered, release = Event(), Event()

    def transport(state, order, root, *, authorize):
        assert authorize(order) is True
        entered.set()
        assert release.wait(15)
        return dict(status="completed", verdict="pass")

    runner = Mock(side_effect=transport)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(e.run, transport=runner)
        try:
            assert entered.wait(10)
            check_row("running")
            assert not future.done()
        finally:
            release.set()
        assert future.result(timeout=10)["verdict"] == "pass"

    check_row("done")
    assert gateway.hook(e.home, e.event.copy())
    assert gateway.evaluate(e.home, meta, REVIEW) == e.reply
    check_row("done")
    assert e.issue() is False
    assert e.run(transport=runner) is None
    check_row("done")
    e.dispatch.assert_called_once()
    runner.assert_called_once()
    assert e.permission.call_count == 2
    e.finish.assert_called_once_with(e.pm, e.ticket, f"test_flow/T10/audit-{run}/pass", blocked=None)
