"""Gateway claims and uncertain outcomes across independent Python processes."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
from uuid import uuid4

CRASH = 73
REVIEW = dict(classification="PM_REQUIRED", action="review")
WAIT = "awaiting_authorization"


def child(phase, barrier, index):
    home = Path.cwd()

    def forbidden(*args, **kwargs):
        os._exit(91)  # Gateway catches ordinary callback exceptions.

    def offline(event, args):
        if event.startswith(("subprocess.", "os.exec", "os.spawn", "os.posix_spawn",
                             "os.system", "os.startfile", "socket.connect", "socket.bind",
                             "socket.get", "socket.send")):
            forbidden()

    sys.addaudithook(offline)
    repo = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(repo), str(repo / "packages/xrefkit-skills-project-management/src")]
    from tools import pm_chat_mcp, pm_gateway as gateway, pm_gateway_runner as api
    from tools import pm_runner_entry
    from xrefkit.mcp import gateway as model
    from xrefkit_skills_project_management import desktop_continuity as continuity

    data = json.loads((home / "inputs.json").read_text(encoding="utf-8"))
    event, meta, decision = data["event"], data["meta"], data["decision"]
    key = meta["threadId"], meta["turnId"]
    ticket, order = data["ticket"], data["order"]

    def record(name):
        with closing(sqlite3.connect(home / "callbacks.sqlite")) as db, db:
            db.execute("INSERT INTO calls VALUES (?)", (name,))

    def worker(directory, session, action, case, scope):
        record(action)
        assert (directory, session, action, case, scope) == (
            home, key[0], decision["action"], "", decision.get("scope", ""))
        if phase == "worker_death":
            os._exit(CRASH)
        forbidden()

    def transport(state, candidate, root, *, authorize):
        record("invoke")
        if candidate != order or authorize(candidate) is not True:
            forbidden()
        if phase == "invoke_death":
            os._exit(CRASH)
        return dict(status="completed", verdict="pass")

    def finish(directory, actual, evidence, *, blocked):
        record("finish")
        if (directory != home / "pm" or actual != ticket or blocked is not None
                or evidence != f"test_flow/T10/audit-{ticket['run']}/pass"):
            forbidden()
        if phase == "lost_finish":
            raise RuntimeError("finish response lost")

    def permission(*args):
        record("permission")
        return args == (*key, ticket, "test_flow", "T10", order)

    pm_chat_mcp._run_worker = worker
    model.route_gateway = continuity.submit = pm_runner_entry.execute = forbidden
    continuity.active = lambda directory, actual: home / "pm"
    continuity.finish = finish

    def evaluate():
        assert gateway.hook(home, event)
        return gateway.evaluate(home, meta, decision)

    def issue():
        return api.issue(home, *key, ticket)

    def run():
        return api.run(home, *key, order=order, permission=permission,
                       state=home / "out", workspace=home / "cache", transport=transport)

    if barrier:
        (home / f"{barrier}-{index}").touch()
        deadline = time.monotonic() + 15
        while not (home / f"{barrier}-{1 - int(index)}").exists():
            if time.monotonic() >= deadline:
                raise TimeoutError("peer did not reach start barrier")
            time.sleep(.01)

    if phase in ("evaluate", "worker_death"):
        return evaluate()
    if phase == "worker_restart":
        return [evaluate(), gateway.evaluate(home, meta, dict(decision, classification="MIXED"))]
    if phase == "issue":
        return issue()
    if phase == "restart":
        return [evaluate(), issue(), run()]
    if phase == "waiting":
        return [evaluate(), run()]
    assert phase in ("run", "invoke_death", "lost_finish")
    return run()


if __name__ == "__main__":
    print(json.dumps(child(*sys.argv[1:])))
    sys.exit(0)


import pytest


@pytest.fixture
def process(tmp_path):
    from test_pm_gateway import turn_event
    from test_pm_runner_entry import prepare

    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    (home / "pm").mkdir(mode=0o700)
    _, order, _ = prepare(home, "T10")
    order["expires_at"] = 4102444800
    with closing(sqlite3.connect(home / "callbacks.sqlite")) as db, db:
        db.execute("CREATE TABLE calls(name TEXT)")
    env = {k: str(home) for k in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
                                  "TEMP", "TMP", "TMPDIR")}
    env["CODEX_HOME"] = str(home / ".codex")
    if "SYSTEMROOT" in os.environ:
        env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]

    def launch(phase, barrier="", index=0, *, expected=0):
        result = subprocess.run(
            [sys.executable, "-I", "-B", str(Path(__file__).resolve()), phase, barrier, str(index)],
            cwd=home, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
        assert result.returncode == expected, result.stderr
        if not expected:
            return json.loads(result.stdout)

    def race(phase):
        barrier = str(uuid4())
        with ThreadPoolExecutor(2) as pool:
            return list(pool.map(lambda i: launch(phase, barrier, i), range(2)))

    def calls():
        with closing(sqlite3.connect(home / "callbacks.sqlite")) as db:
            return [name for name, in db.execute("SELECT name FROM calls ORDER BY rowid")]

    def seed(body="Run T10 now!", decision=REVIEW):
        event, meta = turn_event(body)
        ticket = dict(project="example", pm=str(uuid4()), dispatch=str(uuid4()))

        def save():
            data = dict(event=event, meta=meta, decision=decision, ticket=ticket, order=order)
            (home / "inputs.json").write_text(json.dumps(data), encoding="utf-8")

        save()
        if decision == REVIEW:
            from test_pm_gateway import assert_receipt, waiting

            first, second = race("evaluate")
            assert first == second
            run = waiting(first, "test_flow", "T10")
            assert_receipt(home, meta, body, decision, run)
            ticket["run"] = run
            order["plan"]["attempt_id"] = "audit-" + run
            save()
            return first

    return home, seed, launch, race, calls


def check_event(home, reply, status):
    data = json.loads((home / "inputs.json").read_text(encoding="utf-8"))
    event = data["event"]
    with closing(sqlite3.connect(home / ".pm_gateway.sqlite3")) as db:
        assert db.execute("SELECT session,turn,run,body,status FROM events").fetchall() == [
            (event["session_id"], event["turn_id"], reply["run"], event["prompt"], status)]


@pytest.mark.parametrize("phase", ["run", "invoke_death", "lost_finish"])
def test_process_claim_and_restart(process, phase):
    home, seed, launch, race, calls = process
    reply = seed()
    assert launch("waiting") == [reply, None]
    check_event(home, reply, WAIT)
    assert sorted(race("issue")) == [False, True]
    check_event(home, reply, "assigned")
    assert calls() == []

    expected = ["permission", "invoke", "permission"]
    if phase == "invoke_death":
        launch(phase, expected=CRASH)
    else:
        expected.append("finish")
        if phase == "lost_finish":
            assert launch(phase) is None
        else:
            results = race(phase)
            assert results.count(None) == 1
            winner, = (result for result in results if result is not None)
            assert winner["run"] == reply["run"]
            assert (winner["status"], winner["verdict"]) == ("completed", "pass")

    status = "done" if phase == "run" else "running"
    check_event(home, reply, status)
    assert calls() == expected
    assert launch("restart") == [reply, False, None]
    check_event(home, reply, status)
    assert calls() == expected


@pytest.mark.parametrize("action", ["new", "continue"])
def test_committed_worker_death(process, action):
    home, seed, launch, _, calls = process
    decision = dict(classification="PM_REQUIRED", action=action)
    if action == "new":
        decision["scope"] = "importer"
    seed("Review importer", decision)
    launch("worker_death", expected=CRASH)
    assert calls() == [action]
    with closing(sqlite3.connect(home / ".pm_gateway.sqlite3")) as db:
        (saved, result), = db.execute("SELECT decision,result FROM turns")
        assert json.loads(saved) == dict({"case": "", "scope": ""}, **decision)
        assert result is None
    assert launch("worker_restart") == [
        dict(status="hold", classification="PM_REQUIRED"), dict(status="denied")]
    assert calls() == [action]
