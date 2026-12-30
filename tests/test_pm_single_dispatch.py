"""Strict standalone selection and single-use Desktop Gateway receipts."""

import json
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event
from unittest.mock import Mock

import pytest

from test_pm_chat_mcp import CASE, CHAT, TURN, no_legacy_database
from test_pm_gateway import REVIEW, denied, offline_gateway, turn_event, worker
from test_pm_gateway_runner import assign, setup_review
from test_pm_skill_dispatch import COLLECT, DESIGN, check_skipped, setup_turn
from tools import pm_chat_mcp as chat, pm_skill_dispatch as skills
from tools import pm_gateway as gateway


DENIED = {"status": "denied"}
JP = "T10を実行してください"


@pytest.mark.parametrize("action", ["t10", "unknown", "review", "review_design", "review_collection"])
def test_no_worker_spawn(tmp_path, monkeypatch, action):
    spawn = Mock()
    monkeypatch.setattr(chat.subprocess, "run", spawn)
    monkeypatch.setattr(chat.subprocess, "Popen", spawn)
    assert chat._run_worker(tmp_path, CHAT, action, "", "") == DENIED
    spawn.assert_not_called()


@pytest.mark.parametrize("action", ["t10", "unknown", "review", "review_design", "review_collection"])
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


@pytest.mark.parametrize("fault", ["duplicate", "case", "scope", "last_attempt"])
def test_invalid_worker_stdout(tmp_path, monkeypatch, capsys, fault):
    if fault == "scope":
        args = (CHAT, "new", "", "review")
        result = dict(status="routed", case=CASE, scope="changed")
    else:
        args = (CHAT, "continue", CASE, "")
        result = dict(status="routed", case=CASE, scope="review", last_attempt=None)
        if fault == "case":
            result["case"] = TURN
        elif fault == "last_attempt":
            result["last_attempt"] = dict(attempt_id="audit-1", revision="ab" * 20,
                                          provenance="deterministic", status="hold", verdict="pass")
    stdout = json.dumps(result)
    if fault == "duplicate":
        # A last-key-wins parser would accept the otherwise valid routed result.
        stdout = '{"status":"denied",' + stdout[1:]
    child = Mock(return_value=Mock(returncode=0, stdout=stdout.encode()))
    monkeypatch.setattr(chat.subprocess, "run", child)
    assert chat._run_worker(tmp_path, *args) == DENIED
    child.assert_called_once()
    assert capsys.readouterr() == ("", "")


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
def test_non_standalone_commands(setup_turn, body):
    assert skills.select(body) is None
    case = setup_turn(body)
    check_skipped(case)
    case.execute.assert_not_called()
    case.auth.assert_not_called()


@pytest.mark.parametrize("args", [[], ["relative", CHAT, "new", "", "review"]])
def test_invalid_worker_arguments(monkeypatch, args):
    direct = Mock()
    monkeypatch.setattr(chat.pm_chat, "turn", direct)
    monkeypatch.setattr(sys, "argv", [chat.__file__, "--worker", *args])
    with pytest.raises(SystemExit) as error:
        chat.main()
    assert error.value.code not in (0, None)
    direct.assert_not_called()


@pytest.mark.parametrize("case,scope", [(CASE, ""), ("", "review"), (CASE, "review")])
def test_explicit_target(tmp_path, worker, case, scope):
    event, meta = turn_event(JP)
    assert gateway.hook(tmp_path, event)
    decision = dict(REVIEW, action="t10")
    if case:
        decision["case"] = case
    if scope:
        decision["scope"] = scope
    denied(gateway.evaluate(tmp_path, meta, decision))
    with gateway._transaction(tmp_path) as db:
        assert not db.execute("SELECT * FROM events").fetchall()
    worker.assert_not_called()


def assigned(setup_review, body, action):
    e = setup_review(body, action=action, key=(CHAT, TURN))
    e.path = e.home / ".pm_gateway.sqlite3"
    e.replay = lambda: gateway.evaluate(e.home, dict(threadId=CHAT, turnId=TURN),
                                        dict(REVIEW, action=action))
    assign(e)
    return e


@pytest.fixture
def stored(setup_review):
    return assigned(setup_review, COLLECT, "t10")


def rejected(e):
    denied(e.replay())
    assert not e.issue()
    assert e.run() is None
    for check in (e.permission, e.dispatch, e.entry, e.formal, e.finish):
        check.assert_not_called()


@pytest.mark.parametrize("column,value", [
    ("session", CASE), ("turn", CASE), ("run", None), ("run", "bad"),
    ("run", CASE.replace("-", "")), ("body", None), ("body", COLLECT.encode()),
    ("body", DESIGN), ("body", "Implement T10"), ("body", f"Run T10 {CASE}"),
    *[("status", s) for s in (None, "pending", "submitting", "authorizing",
                              "clarify", "question", "unknown", b"done")],
])
def test_unobservable_rows(stored, column, value):
    with gateway._transaction(stored.home) as db:
        if value is None:
            # Simulate a damaged schema without the NOT NULL constraints.
            db.execute("ALTER TABLE events RENAME TO original")
            db.execute("CREATE TABLE events AS SELECT * FROM original")
        assert db.execute(f"UPDATE events SET {column}=?", (value,)).rowcount == 1
    rejected(stored)


def test_legacy_selection_required(stored, monkeypatch):
    select = Mock(return_value=None)
    monkeypatch.setattr(skills, "select", select)
    rejected(stored)
    select.assert_any_call(COLLECT)


@pytest.mark.parametrize("kind", ["missing", "corrupt", "hardlink", "symlink"])
def test_invalid_database(stored, kind):
    path = stored.path
    target = path.rename(path.with_suffix(".other"))
    if kind == "corrupt":
        path.write_bytes(b"not sqlite")
    elif kind == "hardlink":
        path.hardlink_to(target)
    elif kind == "symlink":
        try:
            path.symlink_to(target)
        except OSError as exc:
            pytest.skip(str(exc))
    before = target.read_bytes()
    rejected(stored)
    assert target.read_bytes() == before


def check_reopen(e, status):
    def row():
        with closing(sqlite3.connect(e.path)) as db:
            event, = db.execute("SELECT * FROM events")
            return event

    before = row()
    assert before[:5] == (CHAT, TURN, e.reply["run"], e.event["prompt"], status)
    calls = (e.dispatch, e.permission, e.entry, e.formal, e.finish)
    counts = [m.call_count for m in calls]
    assert gateway.hook(e.home, e.event.copy())
    assert e.replay() == e.replay() == e.reply
    assert not e.issue()
    assert row() == before
    assert [m.call_count for m in calls] == counts


def test_held_replay(stored):
    with gateway._transaction(stored.home) as db:
        db.execute("UPDATE events SET status='held'")
    check_reopen(stored, "held")
    assert stored.run() is None
    stored.dispatch.assert_not_called()


def test_gateway_dispatch_and_replay(setup_review):
    e = assigned(setup_review, "Run T10 now!", "review")
    run = e.ticket["run"]
    check_reopen(e, "assigned")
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
            check_reopen(e, "running")
            assert not future.done()
        finally:
            release.set()
        assert future.result(timeout=10)["verdict"] == "pass"

    check_reopen(e, "done")
    assert e.run(transport=runner) is None
    check_reopen(e, "done")
    e.dispatch.assert_called_once()
    runner.assert_called_once()
    assert e.permission.call_count == 2
    e.finish.assert_called_once_with(e.pm, e.ticket, f"test_flow/T10/audit-{run}/pass", blocked=None)
