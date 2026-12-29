"""Local P3c checks with scripted container observations and a virtual clock."""

import json
import logging
import re
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tools import pm_attempts as pm


CID = "ab" * 32
STOPPED = (CID, "stopped", 0)
EXITED = (CID, "exited", 0)
RUNNING = (CID, "running", None)
RM = ("rm", CID)
REAL_INSPECT = pm._inspect


class Scenario:
    now = 0
    allowed = True
    frozen = False
    inspect_cost = 0
    start_cost = 0
    rm_result = ""
    change_at = None

    def __init__(self, root):
        self.runner = pm.PodmanRunner(root, lambda case, rev: self.allowed)
        self.store = self.runner.store
        self.calls = []
        self.observations = []
        self.sleeps = []
        self.script = []

    def write_result(self):
        self.path = self.store.root / self.aid / "output" / "result.json"
        self.raw = (json.dumps({"attempt": self.aid, "value": "ok"}) + "\n").encode()
        self.path.write_bytes(self.raw)

    def sleep(self, delay):
        assert len(self.sleeps) < 30
        self.sleeps.append(delay)
        if not self.frozen:
            self.now = round(self.now + delay, 9)
        if self.change_at == "sleep":
            self.change()

    def inspect(self, aid, cid):
        assert (aid, cid) == (self.aid, CID)
        self.observations.append(self.store._lookup(aid)["state"])
        self.now += self.inspect_cost
        assert self.script, "unexpected inspect"
        return self.script.pop(0)

    def podman(self, *args):
        self.calls.append(args)
        if args == RM:
            if self.change_at == "rm":
                self.change()
            return self.rm_result
        if args in (("kill", "--signal", "KILL", CID), ("wait", CID)):
            return ""
        if args[0] == "info":
            return "true"
        if args[0] == "create":
            self.aid = args[-1]
            return CID
        if args == ("start", CID):
            self.write_result()
            self.now += self.start_cost
            return CID
        pytest.fail(f"unexpected operation {args[0]}")

    def assert_held(self, calls=()):
        assert self.store._lookup(self.aid)["state"] == "held"
        before = self.observations.copy()
        assert self.runner.check(self.aid) == "held"
        assert self.observations == before
        assert self.calls == list(calls)
        assert self.store.receipt(self.aid) is None
        assert self.store.begin("next", "rev", True) is None


@pytest.fixture
def scenario(tmp_path, monkeypatch):
    s = Scenario(tmp_path)
    monkeypatch.setattr(pm, "time", SimpleNamespace(monotonic=lambda: s.now, sleep=s.sleep))
    monkeypatch.setattr(pm, "_inspect", s.inspect)
    monkeypatch.setattr(pm, "_podman", s.podman)
    return s


@pytest.fixture
def active(scenario):
    s = scenario
    s.aid = s.store.begin("case", "rev", True)
    s.runner.current = s.aid
    s.runner.deadline = s.now + 60
    with s.store._transaction() as db:
        db.execute("UPDATE attempts SET cid=? WHERE aid=?", (CID, s.aid))
    s.write_result()
    return s


@pytest.mark.parametrize("removed", [True, False])
def test_fast_exit(active, removed):
    s = active
    s.script = [STOPPED, STOPPED, EXITED]
    s.rm_result = "" if removed else None
    outcome = s.runner.check(s.aid)
    assert s.sleeps == pytest.approx([0.1, 0.1])
    assert not s.script and s.calls == [RM]
    assert outcome == "accepted"
    assert s.store.receipt(s.aid) == s.raw
    if not removed:
        assert s.store.begin("next", "rev", True) is None


@pytest.mark.parametrize("start_cost", [0, 2])
def test_single_start_counts_against_deadline(scenario, start_cost):
    s = scenario
    s.start_cost = start_cost
    s.script = [(CID, "created", 0), STOPPED, EXITED]
    aid = s.runner.begin("case", "rev", "ok", 1)
    if start_cost:
        if aid is not None:
            assert s.runner.check(aid) in ("held", "rejected")
        assert s.store.receipt(s.aid) is None
        assert not s.sleeps
    else:
        assert aid == s.aid and s.runner.check(aid) == "accepted"
        assert s.store.receipt(aid) == s.raw
        assert s.sleeps == pytest.approx([0.1])
    assert [args[0] for args in s.calls] == ["info", "create", "start", "rm"]


@pytest.mark.parametrize("frozen,cost,count", [(False, 0, 31), (True, 0, 31), (False, 1.5, 2)])
def test_stopped_is_bounded_and_holds_slot(active, frozen, cost, count):
    s = active
    s.frozen, s.inspect_cost = frozen, cost
    s.script = [STOPPED] * count
    assert s.runner.check(s.aid) == "running"
    # A deadline check may prevent the final inspect exactly at 3 seconds.
    if not frozen and not cost:
        assert len(s.observations) in (30, 31)
    else:
        assert len(s.observations) == count
    assert s.sleeps == pytest.approx([0.1] * (count - 1))
    if not frozen:
        assert s.now >= 3
    assert s.store._lookup(s.aid)["state"] == "active"
    assert not s.calls and s.store.receipt(s.aid) is None
    assert s.store.begin("next", "rev", True) is None


def inspect_json(aid, status, cid=CID):
    return json.dumps([{
        "Id": cid, "Name": "p3c-" + aid, "Config": {"Labels": {pm._LABEL: aid}},
        "Image": pm._IMAGE, "HostConfig": {"RestartPolicy": {"Name": "no"}},
        "State": {"Status": status, "Running": False, "Pid": 0, "Restarting": False,
                  "ExitCode": 0},
    }])


@pytest.mark.parametrize("prior", [0, 1])
@pytest.mark.parametrize("mismatch", [False, True])
def test_unknown_or_wrong_identity_stops_immediately(active, prior, mismatch, monkeypatch):
    s = active
    replies = [inspect_json(s.aid, "stopped")] * prior
    replies.append(inspect_json(s.aid, "exited", "cd" * 32) if mismatch else None)

    def cli(*args):
        assert args == ("container", "inspect", CID)
        return replies.pop(0)

    monkeypatch.setattr(pm, "_inspect", REAL_INSPECT)
    monkeypatch.setattr(pm, "_podman", cli)
    assert s.runner.check(s.aid) == "held"
    assert not replies and s.sleeps == pytest.approx([0.1] * prior)
    s.assert_held()


@pytest.mark.parametrize("when", ["sleep", "rm"])
@pytest.mark.parametrize("loss", ["deadline", "authorization", "current", "held"])
def test_eligibility_race(active, when, loss):
    s = active
    s.script = [STOPPED, EXITED]

    def change():
        if loss == "deadline":
            s.now = s.runner.deadline
        elif loss == "authorization":
            s.allowed = False
        elif loss == "current":
            s.runner.current = "f" * 32
        else:
            assert s.store.stop(s.aid) is (when == "sleep")

    s.change_at, s.change = when, change
    outcome = s.runner.check(s.aid)
    assert s.sleeps == pytest.approx([0.1])
    if when == "rm":
        assert s.observations == ["active", "active"] and s.calls == [RM]
        assert outcome == "accepted" and s.store.receipt(s.aid) == s.raw
        return
    assert outcome in ("inactive", "held", "rejected")
    assert s.store.receipt(s.aid) is None
    assert s.observations in (["active"], ["active", "held"])
    assert s.calls == ([RM] if len(s.observations) == 2 else [])
    if loss == "held":
        s.assert_held()
    elif loss in ("deadline", "authorization"):
        assert outcome == "rejected"
        reason = "revoked" if loss == "authorization" else "deadline"
        evidence = pm.Attempts(s.store.root).evidence(s.aid)
        assert (evidence["decision"], evidence["reason"]) == ("rejected", reason)
        state = s.store._lookup(s.aid)["state"]
        assert state == "held" or (state == "closed" and s.calls == [RM])
        s.change_at = None
        s.allowed = True
        assert s.runner.check(s.aid) != "accepted"
        assert s.store.receipt(s.aid) is None
        persisted = pm.Attempts(s.store.root).evidence(s.aid)
        assert (persisted["decision"], persisted["reason"]) == ("rejected", reason)


def test_nonzero_exit_after_stopped(active):
    s = active
    s.script = [STOPPED, (CID, "exited", 7)]
    assert s.runner.check(s.aid) == "rejected"
    assert s.sleeps == pytest.approx([0.1])
    assert not s.script and s.calls == [RM]
    assert s.store._lookup(s.aid)["state"] == "closed"
    assert s.store.receipt(s.aid) is None


@pytest.mark.parametrize("info,bad_output", [
    (RUNNING, None), ((CID, "exited", 7), None), ((CID, "exited", False), None),
    ((CID, "exited", "0"), None), (EXITED, "{"),
    (EXITED, json.dumps({"attempt": "0" * 32, "value": "ok"})),
])
def test_existing_outcomes(active, info, bad_output):
    s = active
    running = info == RUNNING or type(info[2]) is not int
    s.script = [info] * (31 if running else 1)
    if bad_output:
        s.path.write_text(bad_output, encoding="utf-8")
    assert s.runner.check(s.aid) == ("running" if running else "rejected")
    assert s.store._lookup(s.aid)["state"] == ("active" if running else "closed")
    assert s.calls == ([] if running else [RM])
    if not running or info == RUNNING:
        assert not s.sleeps
    assert s.store.receipt(s.aid) is None


def test_stop_and_recover_need_termination_proof(active):
    s = active
    s.script = [None, None, RUNNING, STOPPED]
    assert not s.runner.stop(s.aid)
    s.assert_held()
    assert s.runner.recover() == s.aid
    s.assert_held()
    assert s.runner.recover() is None
    assert s.calls == [("kill", "--signal", "KILL", CID), ("wait", CID), RM]
    assert not s.sleeps and s.store.receipt(s.aid) is None
    assert s.store.begin("next", "rev", True)


@pytest.fixture
def cli_run(monkeypatch):
    monkeypatch.setattr(pm, "time", SimpleNamespace(monotonic=lambda: 1.0))
    monkeypatch.setattr(pm, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(pm, "os", SimpleNamespace(getuid=lambda: 1003, geteuid=lambda: 1003))
    run = Mock(return_value=subprocess.CompletedProcess([], 0, stdout=b"ok\n"))
    monkeypatch.setattr(pm.subprocess, "run", run)
    return run


@pytest.mark.parametrize("operation,seconds", [
    ("info", 30), ("create", 30), ("start", 30), ("container inspect", 10),
    ("rm", 10), ("kill", 10), ("wait", 10), ("ps", 10),
])
def test_cli_timeout(cli_run, operation, seconds):
    assert pm._podman(*operation.split(), CID) == "ok"
    cli_run.assert_called_once()
    assert cli_run.call_args.kwargs["timeout"] == seconds


def diagnostics(caplog, *markers):
    records = [r for r in caplog.records if r.name == pm.__name__]
    assert records
    for record in caplog.records:
        content = f"{record.getMessage()} {record.args!r} {caplog.text}"
        for marker in ("--remote=false", CID, pm._IMAGE, *markers):
            assert marker not in content
    return " ".join(r.getMessage() for r in records).lower()


@pytest.mark.parametrize("failure,pattern", [
    (subprocess.TimeoutExpired, r"time.?out|timed out"),
    (OSError, r"os.?error"),
    (subprocess.CalledProcessError, r"\b47\b"),
])
def test_cli_failure_diagnostic(cli_run, failure, pattern, caplog):
    caplog.set_level(logging.DEBUG, logger=pm.__name__)
    path = "/private/mount-secret"
    args = ("rm", "--argument-secret", path, CID)
    cmd = ["podman", "--remote=false", *args]
    if failure is OSError:
        cli_run.side_effect = OSError(5, "stderr-secret", path)
    elif failure is subprocess.TimeoutExpired:
        cli_run.side_effect = failure(cmd, 10, stderr=b"stderr-secret")
    else:
        cli_run.side_effect = failure(47, cmd, stderr=b"stderr-secret")
    assert pm._podman(*args) is None
    cli_run.assert_called_once()
    message = diagnostics(caplog, "argument-secret", "mount-secret", "stderr-secret")
    assert re.search(r"\brm\b", message) and re.search(pattern, message)
    assert re.search(r"elapsed.*\d|\d\s*(?:ms|s|seconds)\b", message)


def test_unexpected_status_diagnostic(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG, logger=pm.__name__)
    aid = "ef" * 16
    cli = Mock(return_value=inspect_json(aid, "status-secret"))
    monkeypatch.setattr(pm, "_podman", cli)
    assert pm._inspect(aid, CID) is None
    cli.assert_called_once_with("container", "inspect", CID)
    message = diagnostics(caplog, aid, "status-secret")
    assert "inspect" in message and re.search("state|status|unexpected|unknown", message)
