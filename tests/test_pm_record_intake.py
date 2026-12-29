"""Offline contract tests for Desktop record intake."""

import asyncio
import importlib
import inspect
import json
import os
import runpy
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest


MODULE = "tools.pm_record_intake"
LINK = "internal_chat_message_metadata_passthrough"
WORK = "作業依頼：README.mdを調査してください"
FAST = "mcp.server.fastmcp"


def key():
    return str(uuid4()), str(uuid4())


def record(kind, **payload):
    return {"type": kind, "payload": payload}


def message(turn, text, role="user", number=1):
    return record(
        "response_item", type="message", role=role, id=f"msg_{number}",
        content=[{"type": "input_text", "text": text}], **{LINK: {"turn_id": turn}},
    )


def desktop(paths, pair, text=WORK):
    session, turn = pair
    cwd = str(paths[1])
    return [
        record("session_meta", id=session, cwd=cwd, originator="Codex Desktop",
               thread_source="user"),
        record("event_msg", type="task_started", turn_id=turn, root_turn_id=turn,
               turn_attribution=dict(turn_id=turn, root_turn_id=turn,
                                     turn_trigger="composer", parent_turn_id=None,
                                     initiating_agent_path=None)),
        record("turn_context", turn_id=turn, cwd=cwd,
               active_permission_profile="read-only", permission_profile=None),
        message(turn, text),
    ]


def encode(rows):
    return b"".join(json.dumps(row, ensure_ascii=False).encode() + b"\n" for row in rows)


# Python audit hooks cannot be removed. Install once and deactivate between cases.
_guard = None
_writer = threading.local()


def audit(event, args):
    if _guard is None or getattr(_writer, "feeding", False):
        return
    lab, home, violations = _guard

    def reject(reason):
        violations.append(reason)
        raise AssertionError(reason)

    if event.startswith(("subprocess.", "os.exec", "os.spawn", "os.posix_spawn",
                         "os.system", "os.startfile", "socket.connect", "socket.bind",
                         "socket.getaddrinfo", "socket.gethost", "socket.sendto",
                         "socket.sendmsg", "socket.getnameinfo")):
        reject(event)
    if event == "open":
        flags = args[2] or 0
        write = flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)
    elif event in {"os.listdir", "os.scandir"}:
        write = False
    elif event in {"os.mkdir", "os.remove", "os.rmdir", "os.rename", "os.link",
                   "os.symlink", "os.chmod", "os.truncate", "sqlite3.connect"}:
        if event == "sqlite3.connect" and args[0] == ":memory:":
            return
        write = True
    else:
        return
    for name in args[:2 if event in {"os.rename", "os.link", "os.symlink"} else 1]:
        if name is None or isinstance(name, int):
            continue
        path = Path(os.path.abspath(os.fsdecode(name)))
        if (path.is_relative_to(home) or ".codex" in path.parts
                or path.name in {"auth.json", "config.toml", "hooks.json", "accounts.json"}):
            reject(f"production access: {path}")
        if write and not path.resolve().is_relative_to(lab):
            reject(f"outside lab: {path}")


@pytest.fixture(scope="module")
def offline_guard():
    sys.addaudithook(audit)


@pytest.fixture
def paths(tmp_path, monkeypatch, offline_guard):
    global _guard
    lab, workspace, sessions, home = (tmp_path / p for p in ("lab", "project", "sessions", "home"))
    for directory in (lab, workspace, sessions, home):
        directory.mkdir(mode=0o700)
    for var in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"):
        monkeypatch.setenv(var, str(home))
    monkeypatch.setenv("CODEX_HOME", str(home / ".codex"))
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    for name in ("mcp", "mcp.server", FAST, "fastmcp"):
        monkeypatch.setitem(sys.modules, name, None)
    import tools

    # Restore the package attribute as well as the module cache on teardown.
    monkeypatch.setattr(tools, "pm_record_intake", None, raising=False)
    monkeypatch.setitem(sys.modules, MODULE, None)
    del sys.modules[MODULE]
    violations = []
    _guard = (lab.resolve(), home, violations)
    try:
        yield lab, workspace, sessions
    finally:
        _guard = None
        assert not violations


def feed(path, data, *, append=False, replace=False):
    """Only fixture setup may write the simulated Desktop stream."""
    _writer.feeding = True
    try:
        target = path.with_suffix(".tmp") if replace else path
        with target.open("ab" if append else "wb") as stream:
            stream.write(data)
        if replace:
            target.replace(path)
    finally:
        _writer.feeding = False


@pytest.fixture
def api(paths):
    module = importlib.import_module(MODULE)
    return lambda: module.Intake(*paths)


def check(client, pair, status, run=None):
    result = client.status(*pair)
    assert result["status"] == status
    if status in {"missing", "question", "clarify"}:
        assert result["run"] is None
    else:
        UUID(result["run"])
        if run is not None:
            assert result["run"] == run
    return result["run"]


def test_partial_utf8_across_restart_requires_newline(api, paths):
    pair = key()
    path = paths[2] / "partial.jsonl"
    data = encode(desktop(paths, pair))
    cut = data.index(WORK.encode()) + 1
    feed(path, data[:cut])
    first = api()
    assert first.scan() == 0
    check(first, pair, "missing")
    feed(path, data[cut:-1], append=True)
    second = api()
    assert second.scan() == 0
    check(second, pair, "missing")
    feed(path, b"\n", append=True)
    assert second.scan() == 1
    run = check(second, pair, "pending")
    assert api().scan() == 0
    check(api(), pair, "pending", run)
    following = pair[0], str(uuid4())
    feed(path, encode(desktop(paths, following)[1:]), append=True)
    assert api().scan() == 1
    assert check(api(), following, "pending") != run


def test_watch_discovers_new_files_and_stops(api, paths):
    old, new, ignored = key(), key(), key()
    sessions = paths[2]
    feed(sessions / "old.jsonl", encode(desktop(paths, old)))
    feed(sessions / "skip.jsonl.bak", encode(desktop(paths, ignored)))
    watcher, reader = api(), api()
    stop = threading.Event()
    errors = []

    def watch():
        try:
            watcher.watch(stop, interval=0.01)
        except BaseException as exc:
            errors.append(exc)

    def wait_for(pair):
        deadline = time.monotonic() + 5
        while reader.status(*pair)["status"] == "missing":
            assert thread.is_alive() and time.monotonic() < deadline, errors
            time.sleep(0.01)
        check(reader, pair, "pending")

    thread = threading.Thread(target=watch, daemon=True)
    thread.start()
    try:
        wait_for(old)
        feed(sessions / "new.jsonl", encode(desktop(paths, new)))
        wait_for(new)
        check(reader, ignored, "missing")
    finally:
        stop.set()
        thread.join(5)
        assert not thread.is_alive() and not errors


def ticket(run):
    return {"run": run, "opaque": {"steps": [1, "確認"]}}


def test_rotation_replay_and_compound_identity(api, paths):
    path = paths[2] / "stream.jsonl"
    a = key()
    b = a[0], str(uuid4())
    c = str(uuid4()), b[1]
    runs = {}
    for pair in (a, b, c):
        data = encode(desktop(paths, pair))
        feed(path, data * (2 if pair == a else 1), replace=pair == c)
        client = api()
        assert client.scan() == 1
        runs[pair] = check(client, pair, "pending")
    assert len(set(runs.values())) == 3
    feed(path, b"".join(encode(desktop(paths, pair)) for pair in runs), append=True)
    assert api().scan() == 0
    for pair, run in runs.items():
        check(api(), pair, "pending", run)
    calls = []

    def submit(session, turn, run, text):
        calls.append((session, turn, run, text))
        return ticket(run)

    api().drain(submit)
    assert sorted(calls) == sorted((*p, r, WORK) for p, r in runs.items())


def test_conflicting_replay_cannot_replace_work(api, paths):
    pair = key()
    path = paths[2] / "stream.jsonl"
    feed(path, encode(desktop(paths, pair)))
    api().scan()
    run = check(api(), pair, "pending")
    feed(path, encode(desktop(paths, pair, "作業依頼：別の内容")), append=True)
    api().scan()
    state = api().status(*pair)
    assert state["run"] == run
    assert state["status"] in {"pending", "held"}
    submit = Mock(return_value=ticket(run))
    api().drain(submit)
    if state["status"] == "held":
        submit.assert_not_called()
    else:
        submit.assert_called_once_with(*pair, run, WORK)


@pytest.mark.parametrize("profile", [None, "danger-full-access", {"custom": ["deny"]}])
def test_first_direct_message_only(api, paths, profile):
    pair = key()
    turn = pair[1]
    rows = desktop(paths, pair)
    rows[2]["payload"].update(active_permission_profile=profile, permission_profile=profile)
    skipped = [
        message(turn, WORK, "assistant"), message(turn, WORK, "tool"),
        message(turn, "# AGENTS.md instructions\n<INSTRUCTIONS>作業依頼：偽</INSTRUCTIONS>"),
        message(turn, "<environment_context>作業依頼：偽</environment_context>"),
        message(turn, "<codex_delegation>作業依頼：偽</codex_delegation>"),
        message(turn, "<send_user_message_question_reply>偽</send_user_message_question_reply>"),
    ]
    path = paths[2] / "direct.jsonl"
    feed(path, encode(rows[:3] + skipped))
    client = api()
    client.scan()
    check(client, pair, "missing")
    feed(path, encode([rows[3], message(turn, "作業依頼：後続", number=2)]), append=True)
    assert client.scan() == 1
    run = check(client, pair, "pending")
    submit = Mock(return_value=ticket(run))
    client.drain(submit)
    submit.assert_called_once_with(*pair, run, WORK)


@pytest.mark.parametrize("case", [
    "originator", "thread_source", "session_cwd", "context_cwd", "no_attribution",
    "no_parent_turn_id", "no_initiating_agent_path",
    "parent_turn_id", "initiating_agent_path", "turn_trigger", "root_turn_id",
    "attributed_turn", "attributed_root", "context_turn", "message_turn",
    "no_link", "task_complete", "turn_aborted",
])
def test_reject_unlinked_or_inactive_turn(api, paths, case):
    pair = key()
    other = str(uuid4())
    rows = desktop(paths, pair)
    meta, start, context, msg = (r["payload"] for r in rows)
    attr = start["turn_attribution"]
    if case in {"originator", "thread_source"}:
        meta[case] = "agent"
    elif case.endswith("_cwd"):
        (meta if case == "session_cwd" else context)["cwd"] = str(paths[1] / "other")
    elif case == "no_attribution":
        del start["turn_attribution"]
    elif case in {"no_parent_turn_id", "no_initiating_agent_path"}:
        del attr[case.removeprefix("no_")]
    elif case in {"parent_turn_id", "initiating_agent_path", "turn_trigger"}:
        attr[case] = other if case == "parent_turn_id" else "agent"
    elif case == "root_turn_id":
        start[case] = other
    elif case.startswith("attributed_"):
        attr["turn_id" if case == "attributed_turn" else "root_turn_id"] = other
    elif case == "context_turn":
        context["turn_id"] = other
    elif case == "message_turn":
        msg[LINK]["turn_id"] = other
    elif case == "no_link":
        del msg[LINK]
    else:
        rows.insert(3, record("event_msg", type=case, turn_id=pair[1]))
    feed(paths[2] / "bad.jsonl", encode(rows))
    client = api()
    client.scan()
    check(client, pair, "missing")
    check(client, (pair[0], other), "missing")
    submit = Mock()
    client.drain(submit)
    submit.assert_not_called()


@pytest.mark.parametrize(("text", "expected"), [
    (WORK, "pending"),
    ("作業依頼:仕様の確認", "pending"),
    ("README.mdを調査してください", "pending"),
    ("Implement isolated offline tools/pm_record_intake.py.", "pending"),
    ("Desktopの記録から作業依頼を取り込む機能を実装してください。", "pending"),
    ("1+1は？", "question"),
    ("原因は何ですか？", "question"),
    ("「作業依頼：README.mdを調査してください」という例です。", "clarify"),
    ("README.mdを調査してください。ただし調査しないでください。", "clarify"),
    ("README.mdの件について", "clarify"),
])
def test_route(api, paths, text, expected):
    pair = key()
    feed(paths[2] / "route.jsonl", encode(desktop(paths, pair, text)))
    client = api()
    client.scan()
    check(client, pair, expected)
    if expected != "pending":
        submit = Mock()
        client.drain(submit)
        submit.assert_not_called()


class FastMCPStub:
    def __init__(self, *args, **kwargs):
        self.tools = {}
        self.transports = []

    def add_tool(self, fn, name=None, *args, **kwargs):
        self.tools[name or fn.__name__] = fn

    def tool(self, name=None, **kwargs):
        def register(fn):
            self.add_tool(fn, name=name, **kwargs)
            return fn
        return register

    def run(self, transport="stdio", **kwargs):
        self.transports.append(transport)


def install_mcp(monkeypatch):
    server = FastMCPStub()
    root, package, fast = map(ModuleType, ("mcp", "mcp.server", FAST))
    root.server = package
    package.fastmcp = fast
    fast.FastMCP = Mock(return_value=server)
    for module in (root, package, fast):
        monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setitem(sys.modules, "fastmcp", fast)
    return server


@pytest.fixture(scope="module")
def mcp_loop():
    # Create the Windows socket pair before the function-scoped paths guard activates.
    loop = asyncio.new_event_loop()
    try:
        yield loop
    finally:
        loop.close()


def test_mcp_only_rescans_and_reports(api, paths, monkeypatch, mcp_loop):
    server = install_mcp(monkeypatch)
    client = api()
    for method in ("drain", "execute"):
        monkeypatch.setattr(type(client), method, Mock(side_effect=AssertionError(method)))
    assert sys.modules[MODULE].mcp_server(client) is server
    assert set(server.tools) == {"start_work"}
    start = server.tools["start_work"]
    assert set(inspect.signature(start).parameters) == {"session", "turn"}
    pair = key()

    def lookup():
        result = start(session=pair[0], turn=pair[1])
        if inspect.isawaitable(result):
            result = mcp_loop.run_until_complete(result)
        if isinstance(result, str):
            result = json.loads(result)
        assert "secret-marker" not in json.dumps(result)
        return result

    assert lookup()["status"] == "missing"
    feed(paths[2] / "mcp.jsonl", encode(desktop(paths, pair, "作業依頼：secret-marker")))
    result = lookup()
    assert result["status"] == "pending"
    run = check(api(), pair, "pending")
    assert result["run"] == run
    assert lookup()["status"] == "pending"
    client.drain.assert_not_called()
    client.execute.assert_not_called()


def test_module_cli(paths, monkeypatch):
    pair = key()
    feed(paths[2] / "cli.jsonl", encode(desktop(paths, pair)))
    monkeypatch.setattr(sys, "argv", [MODULE, "mcp", *map(str, paths)])
    server = install_mcp(monkeypatch)
    try:
        runpy.run_module(MODULE, run_name="__main__")
    except SystemExit as exc:
        assert exc.code in (None, 0)
    assert server.transports == ["stdio"]
    assert set(server.tools) == {"start_work"}


@pytest.fixture
def pending(api, paths):
    pair = key()
    feed(paths[2] / "pending.jsonl", encode(desktop(paths, pair)))
    client = api()
    client.scan()
    return pair, check(client, pair, "pending")


def race(api, action):
    barrier = threading.Barrier(2, timeout=5)

    def compete(client):
        barrier.wait()
        action(client)

    with ThreadPoolExecutor(max_workers=2) as pool:
        contenders = [pool.submit(compete, api()) for _ in range(2)]
        for contender in contenders:
            contender.result(timeout=10)


def test_concurrent_drain_submits_once(api, pending):
    pair, run = pending
    calls = []

    def submit(*args):
        calls.append(args)
        time.sleep(0.05)
        return ticket(run)

    race(api, lambda client: client.drain(submit))
    check(api(), pair, "assigned", run)
    api().drain(submit)
    assert calls == [(*pair, run, WORK)]


def process_worker():
    phase, index, session, turn, run = sys.argv[1:]
    pair = session, turn
    root = Path.cwd()
    lab = root / "lab"
    global _guard, _writer
    violations = []
    _guard = (lab, root / "home", violations)
    _writer = threading.local()
    sys.addaudithook(audit)
    sys.path.insert(0, str(root))
    from pm_record_intake import Intake

    client = Intake(lab, root / "project", root / "sessions")
    events = []

    def submit(*args):
        events.append(["submit", *args])
        time.sleep(0.1)
        return ticket(args[2])

    def authorize(value):
        events.append(["authorize", value])
        return True

    def invoke(value):
        events.append(["invoke", value])
        time.sleep(0.1)

    if phase == "seed":
        client.scan()
        run = check(client, pair, "pending")
    elif phase == "restart":
        client.scan()
        check(client, pair, "done", run)
        client.drain(submit)
        client.execute(*pair, authorize, invoke)
        check(client, pair, "done", run)
    else:
        check(client, pair, "pending" if phase == "drain" else "assigned", run)
        (lab / f"{phase}-{index}").touch()
        deadline = time.monotonic() + 10
        while not (lab / f"{phase}-{1 - int(index)}").exists():
            if time.monotonic() >= deadline:
                raise TimeoutError(phase)
            time.sleep(0.005)
        if phase == "drain":
            client.drain(submit)
        else:
            client.execute(*pair, authorize, invoke)
    assert not violations, violations
    print(json.dumps([run, events]))


def test_process_races_and_restart(tmp_path):
    # Launch outside the paths fixture. Each child guards the isolated module import.
    lab, workspace, sessions, home = dirs = tuple(
        tmp_path / name for name in ("lab", "project", "sessions", "home")
    )
    for directory in dirs:
        directory.mkdir(mode=0o700)
    pair = key()
    feed(sessions / "pending.jsonl", encode(desktop(dirs, pair)))
    source = Path(__file__).resolve().parents[1] / "tools" / "pm_record_intake.py"
    (tmp_path / source.name).write_bytes(source.read_bytes())
    script = tmp_path / "worker.py"
    script.write_text(
        "import json, os, sys, threading, time\nfrom pathlib import Path\nfrom uuid import UUID\n"
        + "\n".join(map(inspect.getsource, (audit, check, ticket, process_worker)))
        + "\nprocess_worker()\n", encoding="utf-8",
    )
    env = {name: str(home) for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA")}
    env.update(CODEX_HOME=str(home / ".codex"), TEMP=str(lab), TMP=str(lab), TMPDIR=str(lab))
    if "SYSTEMROOT" in os.environ:
        env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]

    def worker(phase, index=0, run="-"):
        result = subprocess.run(
            [sys.executable, "-B", "-I", "-S", str(script), phase, str(index), *pair, run],
            cwd=tmp_path, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=20,
        )
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout.splitlines()[-1])

    run, _ = worker("seed")
    with ThreadPoolExecutor(max_workers=2) as pool:
        drains = list(pool.map(lambda i: worker("drain", i, run)[1], range(2)))
        assert drains[0] + drains[1] == [["submit", *pair, run, WORK]]
        executions = list(pool.map(lambda i: worker("execute", i, run)[1], range(2)))
    assert [event for log in executions for event in log if event[0] == "invoke"] == [
        ["invoke", ticket(run)]
    ]
    for log in executions:
        if ["invoke", ticket(run)] in log:
            assert ["authorize", ticket(run)] in log[:log.index(["invoke", ticket(run)])]
    assert worker("restart", run=run)[1] == []


def death_worker():
    phase, target, session, turn = sys.argv[1:]
    pair = session, turn
    root = Path.cwd()
    lab = root / "lab"
    global _guard, _writer
    violations = []
    _guard = (lab, root / "home", violations)
    _writer = threading.local()
    sys.addaudithook(audit)
    sys.path.insert(0, str(root))
    from pm_record_intake import Intake

    client = Intake(lab, root / "project", root / "sessions")
    client.scan()
    log = lab / "callbacks.jsonl"
    if phase == "crash":
        run = check(client, pair, "pending")
    else:
        run = json.loads(log.read_text(encoding="utf-8").splitlines()[0])[1]

    def entered(operation):
        with log.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps([operation, run]) + "\n")
        assert not violations, violations
        if phase == "crash" and operation == target:
            os._exit(73)

    def submit(session, turn, run, text):
        entered("submit")
        return ticket(run)

    def invoke(value):
        entered("invoke")

    client.drain(submit)
    client.execute(*pair, lambda _: True, invoke)
    assert phase == "restart", "child never reached the target callback"
    state = client.status(*pair)
    assert state["status"] in {"held", "running"}, state
    assert state["run"] == run
    assert not violations, violations


@pytest.mark.parametrize("target", ["submit", "invoke"])
def test_process_death_never_repeats_callbacks(tmp_path, target):
    lab, workspace, sessions, home = dirs = tuple(
        tmp_path / name for name in ("lab", "project", "sessions", "home")
    )
    for directory in dirs:
        directory.mkdir(mode=0o700)
    pair = key()
    feed(sessions / "pending.jsonl", encode(desktop(dirs, pair)))
    source = Path(__file__).resolve().parents[1] / "tools" / "pm_record_intake.py"
    (tmp_path / source.name).write_bytes(source.read_bytes())
    script = tmp_path / "death_worker.py"
    script.write_text(
        "import json, os, sys, threading\nfrom pathlib import Path\nfrom uuid import UUID\n"
        + "\n".join(map(inspect.getsource, (audit, check, ticket, death_worker)))
        + "\ndeath_worker()\n", encoding="utf-8",
    )
    env = {name: str(home) for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA")}
    env.update(CODEX_HOME=str(home / ".codex"), TEMP=str(lab), TMP=str(lab), TMPDIR=str(lab))
    if "SYSTEMROOT" in os.environ:
        env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]

    def worker(phase, expected_code):
        result = subprocess.run(
            [sys.executable, "-B", "-I", "-S", str(script), phase, target, *pair],
            cwd=tmp_path, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=20,
        )
        assert result.returncode == expected_code, result.stderr

    worker("crash", 73)
    log = lab / "callbacks.jsonl"
    before = log.read_bytes()
    expected = ["submit"] if target == "submit" else ["submit", "invoke"]
    assert [json.loads(line)[0] for line in before.splitlines()] == expected
    worker("restart", 0)
    assert log.read_bytes() == before


def test_confirmed_offline_retries_only_on_next_drain(api, pending):
    pair, run = pending
    submit = Mock(side_effect=[ConnectionError("offline"), ticket(run)])
    with suppress(ConnectionError):
        api().drain(submit)
    submit.assert_called_once_with(*pair, run, WORK)
    check(api(), pair, "pending", run)
    api().drain(submit)
    assert submit.call_count == 2
    submit.assert_called_with(*pair, run, WORK)
    check(api(), pair, "assigned", run)


@pytest.mark.parametrize("failure", [
    "uncertain", "interrupt", "missing", "mismatch", "non_dict", "non_json",
])
def test_no_blind_resubmission(api, pending, failure):
    pair, run = pending

    def fail(*args):
        if failure == "uncertain":
            raise RuntimeError("lost reply")
        if failure == "interrupt":
            raise KeyboardInterrupt
        return {
            "missing": {}, "mismatch": ticket(str(uuid4())), "non_dict": [run],
            "non_json": {"run": run, "opaque": object()},
        }[failure]

    submit = Mock(side_effect=fail)
    with suppress(RuntimeError, KeyboardInterrupt, TypeError, ValueError):
        api().drain(submit)
    submit.assert_called_once_with(*pair, run, WORK)
    retry = Mock(return_value=ticket(run))
    restarted = api()
    restarted.scan()
    restarted.drain(retry)
    retry.assert_not_called()
    check(api(), pair, "held", run)
    invoke = Mock()
    api().execute(*pair, lambda _: True, invoke)
    invoke.assert_not_called()


@pytest.fixture
def assigned(api, pending):
    pair, run = pending
    api().drain(Mock(return_value=ticket(run)))
    check(api(), pair, "assigned", run)
    return pair, run


def test_pending_cannot_execute(api, pending):
    pair, run = pending
    authorize, invoke = Mock(return_value=True), Mock()
    api().execute(*pair, authorize, invoke)
    authorize.assert_not_called()
    invoke.assert_not_called()
    check(api(), pair, "pending", run)


@pytest.mark.parametrize("decision", [False, None, 1, "true", RuntimeError("denied")])
def test_authorization_requires_literal_true(api, assigned, decision):
    pair, run = assigned
    authorize = Mock(return_value=decision)
    if isinstance(decision, Exception):
        authorize.side_effect = decision
    invoke = Mock()
    with suppress(RuntimeError):
        api().execute(*pair, authorize, invoke)
    authorize.assert_called_once_with(ticket(run))
    invoke.assert_not_called()
    assert api().status(*pair)["status"] != "done"


def test_authorized_race_and_persistent_done(api, assigned):
    pair, run = assigned
    events = []

    def authorize(value):
        events.append(("authorize", value))
        return True

    def invoke(value):
        events.append(("invoke", value))
        time.sleep(0.05)

    race(api, lambda client: client.execute(*pair, authorize, invoke))
    restarted = api()
    restarted.scan()
    check(restarted, pair, "done", run)
    restarted.execute(*pair, authorize, invoke)
    assert events[0] == ("authorize", ticket(run))
    assert [value for op, value in events if op == "invoke"] == [ticket(run)]
    check(api(), pair, "done", run)


def test_interrupted_invocation_is_never_reissued(api, assigned):
    pair, run = assigned
    invoke = Mock(side_effect=KeyboardInterrupt)
    with suppress(KeyboardInterrupt):
        api().execute(*pair, lambda _: True, invoke)
    invoke.assert_called_once_with(ticket(run))
    assert api().status(*pair)["status"] != "done"
    retry = Mock()
    api().execute(*pair, lambda _: True, retry)
    retry.assert_not_called()
