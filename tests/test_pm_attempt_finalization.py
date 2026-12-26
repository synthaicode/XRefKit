"""P3c runner decisions and cleanup with real SQLite and scripted Podman."""

import hashlib
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from threading import Event
from types import SimpleNamespace

import pytest

from tools import pm_attempts as pm

if __package__:
    from . import test_pm_attempt_wait as wait
else:
    import test_pm_attempt_wait as wait


CID = wait.CID
MISSING = object()


class Trial(wait.Scenario):
    status = "exited"
    code = 0
    started = False
    absent = False
    ps = ""
    on_remove = after_result = after_sleep = None

    def __init__(self, root):
        super().__init__(root)
        self.events = []
        self.runner.authorize = self.authorize
        self.db = root / "attempts.sqlite"

    def authorize(self, case, revision):
        self.events.append("authorize")
        if isinstance(self.allowed, Exception):
            raise self.allowed
        return self.allowed

    def clock(self):
        self.events.append("clock")
        return self.now

    def sleep(self, delay):
        super().sleep(delay)
        if self.after_sleep:
            self.after_sleep()

    def podman(self, *args):
        if args == ("container", "inspect", CID):
            if self.absent:
                self.events.append("missing")
                return None
            status, code = "created", 0
            if self.started:
                self.now += self.inspect_cost
                status, code = self.script.pop(0) if self.script else (self.status, self.code)
            self.events.append(status)
            data = json.loads(wait.inspect_json(self.aid, status))
            state = data[0]["State"]
            if code is MISSING:
                del state["ExitCode"]
            else:
                state["ExitCode"] = code
            state["Running"] = status == "running"
            return json.dumps(data)
        self.events.append(args[0])
        if args[0] == "ps":
            assert args == ("ps", "-aq", "--no-trunc", "--filter", "id=" + CID)
            return self.ps
        if args == wait.RM and self.on_remove:
            self.on_remove()
        if args == ("start", CID):
            self.started = True
        return super().podman(*args)

    def begin_trial(self):
        assert self.runner.begin("case", "rev", "ok", 60) == self.aid

    def check(self):
        self.sleeps.clear()
        return self.runner.check(self.aid)

    def restart(self):
        return pm.PodmanRunner(self.store.root, self.authorize)

    def evidence(self, decision, execution, cleanup, reason=None):
        store = pm.Attempts(self.store.root)
        raw = self.raw if decision == "accepted" else None
        assert store.receipt(self.aid) == raw
        e = store.evidence(self.aid)
        assert isinstance(e, dict)
        assert (e["decision"], e["execution"], e["cleanup"]) == (decision, execution, cleanup)
        assert e["cid"] == CID
        assert e["digest"] == (hashlib.sha256(raw).hexdigest() if raw else None)
        assert {"status", "exit_code", "reason"} <= e.keys()
        if reason:
            assert e["reason"] == reason
        if execution != "unknown":
            assert e["status"] == "exited"
            assert type(e["exit_code"]) is int and e["exit_code"] == self.code
        return e

    def waiting(self, execution="unknown"):
        assert self.check() == "running"
        assert {"rm", "kill", "wait"}.isdisjoint(self.events)
        assert self.store._lookup(self.aid)["state"] == "active"
        assert self.store.begin("other", "rev", True) is None
        return self.evidence("open", execution, "pending")

    def accept(self):
        assert self.check() == "accepted"
        assert self.events.count("start") == self.events.count("rm") == 1
        assert self.events.index("exited") < self.events.index("output") < self.events.index("rm")
        self.evidence("accepted", "succeeded", "done")


@pytest.fixture
def trial(tmp_path, monkeypatch):
    t = Trial(tmp_path)
    result = pm._result

    def read(*args, **kwargs):
        raw = result(*args, **kwargs)
        t.events.append("output")
        if t.after_result:
            t.after_result()
        return raw

    monkeypatch.setattr(pm, "_result", read)
    monkeypatch.setattr(pm, "_inspect", wait.REAL_INSPECT)
    monkeypatch.setattr(pm, "_podman", t.podman)
    monkeypatch.setattr(pm, "time", SimpleNamespace(monotonic=t.clock, sleep=t.sleep))
    return t


@pytest.fixture
def started(trial):
    trial.begin_trial()
    return trial


@pytest.mark.parametrize("windows,frozen", [(0, False), (2, False), (2, True)])
def test_p1_confirm_after_stopped(started, windows, frozen):
    t = started
    t.frozen = frozen
    t.status = "stopped"
    for _ in range(windows):
        before = t.events.count("stopped")
        e = t.waiting()
        assert e["status"] == "stopped" and e["exit_code"] == 0
        assert t.events.count("stopped") - before in ((31,) if frozen else (30, 31))
        assert sum(t.sleeps) == pytest.approx(3)
        assert "output" not in t.events
    t.status = "exited"
    t.script = [("stopped", 0)] * 2
    t.accept()
    assert t.sleeps == pytest.approx([0.1, 0.1])


@pytest.mark.parametrize("during", ["start", "sleep", "inspect"])
def test_p2_deadline_is_permanent(trial, during):
    t = trial
    t.status = "stopped"
    t.start_cost = 60 if during == "start" else 0
    t.begin_trial()
    if during == "sleep":
        t.now = 59.95
    if during == "inspect":
        t.inspect_cost = 60
    assert t.check() == "rejected"
    assert t.now >= 60 and "output" not in t.events
    assert t.store.receipt(t.aid) is None
    t.status = "exited"
    assert t.check() != "accepted"
    t.restart().recover()
    t.evidence("rejected", "unknown", "done", "deadline")


@pytest.mark.parametrize("status,code", [
    ("exited", MISSING), ("exited", None), ("configured", 0), ("created", 0),
])
def test_p3_incomplete_observation(started, status, code):
    t = started
    t.status, t.code = status, code
    e = t.waiting()
    assert e["status"] == status and "output" not in t.events
    if status == "exited":
        assert e["exit_code"] is None
    t.status, t.code = "exited", 0
    t.accept()


@pytest.mark.parametrize("permission", [None, OSError("lookup")])
@pytest.mark.parametrize("phase", ["poll", "sleep", "final"])
@pytest.mark.parametrize("expire", [False, True])
def test_p4_permission_unknown(started, permission, phase, expire):
    t = started

    def lose_permission():
        t.allowed = permission

    if phase == "final":
        t.after_result = lose_permission
    elif phase == "sleep":
        t.status = "stopped"
        t.after_sleep = lose_permission
    else:
        lose_permission()
    t.waiting("succeeded" if phase == "final" else "unknown")
    assert ("output" in t.events) == (phase == "final")
    t.after_sleep = t.after_result = None
    if expire:
        t.now = 60
        assert t.check() == "rejected"
        execution = "succeeded" if phase == "final" else "unknown"
        t.evidence("rejected", execution, "done", "deadline")
    else:
        t.status, t.allowed = "exited", True
        t.accept()


def test_p4_revoked(started):
    started.allowed = False
    assert started.check() == "rejected"
    started.evidence("rejected", "unknown", "done", "revoked")


@pytest.mark.parametrize("code", [False, 0.0, "0"])
def test_p5_noninteger_waits_until_expiry(started, code):
    t = started
    t.code = code
    t.waiting()
    assert "output" not in t.events
    t.now = 60
    assert t.check() == "rejected"
    t.evidence("rejected", "unknown", "done", "deadline")


@pytest.mark.parametrize("code,bad,reason", [
    (0, None, None), (7, None, "nonzero"), (0, b"{", "invalid_output"),
    (0, b'{"attempt":"ffffffffffffffffffffffffffffffff","value":"ok"}', "invalid_output"),
])
def test_p5_execution_and_admissibility(started, code, bad, reason):
    t = started
    t.code = code
    if bad:
        t.path.write_bytes(bad)
    if reason is None:
        t.accept()
    else:
        assert t.check() == "rejected"
        t.evidence("rejected", "failed" if code else "succeeded", "done", reason)


@pytest.mark.parametrize("reason", ["deadline", "revoked"])
def test_p5_change_during_output(started, reason):
    t = started

    def change():
        if reason == "deadline":
            t.now = 60
        else:
            t.allowed = False

    t.after_result = change
    assert t.check() == "rejected"
    assert t.events.index("output") < t.events.index("rm")
    t.evidence("rejected", "succeeded", "done", reason)


def is_decision(sql):
    sql = sql.lower().lstrip()
    return sql.startswith("update attempts") and any(
        value in sql for value in ("'accepted'", "'rejected'")
    )


def test_p5_deadline_after_writer_wait(started, monkeypatch):
    t = started
    connect = sqlite3.connect
    inspected, locked, waiting = Event(), Event(), Event()

    def pause():
        inspected.set()
        assert locked.wait(5)

    t.after_result = pause

    class Trace(sqlite3.Connection):
        def execute(self, sql, *args, **kwargs):
            begin = sql.strip().upper().startswith("BEGIN IMMEDIATE")
            if begin and inspected.is_set():
                t.events.append("waiting")
                waiting.set()
            cursor = super().execute(sql, *args, **kwargs)
            if begin:
                t.events.append("locked")
            return cursor

    def traced(*args, **kwargs):
        db = connect(*args, **kwargs, factory=Trace)
        db.set_trace_callback(lambda sql: t.events.append("decision") if is_decision(sql) else None)
        return db

    with closing(connect(t.db, timeout=1)) as writer, ThreadPoolExecutor(1) as pool:
        monkeypatch.setattr(sqlite3, "connect", traced)
        future = pool.submit(t.check)
        try:
            assert inspected.wait(5)
            writer.execute("BEGIN IMMEDIATE")
            locked.set()
            assert waiting.wait(5)
            assert "decision" not in t.events
            t.now = 60
        finally:
            locked.set()
            writer.rollback()
        assert future.result(timeout=5) == "rejected"
    events = t.events[:t.events.index("decision")]
    last_lock = len(events) - 1 - events[::-1].index("locked")
    assert events.index("output") < events.index("waiting") < last_lock
    assert "authorize" in events[last_lock + 1:-1] and events[-1] == "clock"
    assert t.events.index("decision") < t.events.index("rm")
    t.evidence("rejected", "succeeded", "done", "deadline")


class Crash(BaseException):
    pass


@pytest.fixture(params=["accepted", "rejected"])
def decided_case(started, request):
    t = started
    t.decision = request.param
    if t.decision == "rejected":
        t.path.write_bytes(b"{")
    t.snapshots = []

    def observe():
        e = snapshot(t, "removing")
        assert pm.Attempts(t.store.root).begin("next", "rev", True) is None
        t.snapshots.append(e)

    t.on_remove = observe
    return t


def snapshot(t, cleanup):
    reason = "invalid_output" if t.decision == "rejected" else None
    e = t.evidence(t.decision, "succeeded", cleanup, reason)
    with closing(sqlite3.connect(t.db)) as db:
        counts = db.execute("SELECT count(*), count(receipt) FROM attempts").fetchone()
        assert counts == (1, int(t.decision == "accepted"))
    return e


def verify_done(t, removals):
    expected = dict(t.snapshots[0], cleanup="done")
    for _ in range(2):
        assert t.restart().recover() is None
        assert snapshot(t, "done") == expected
    assert t.events.count("rm") == removals
    assert t.events.count("output") == 1
    assert pm.Attempts(t.store.root).begin("next", "rev", True)


@pytest.mark.parametrize("failed", [False, True])
def test_p6_committed_before_remove(decided_case, failed):
    t = decided_case
    observe = t.on_remove

    def change():
        observe()
        t.now, t.allowed = 60, False

    t.on_remove = change
    t.rm_result = None if failed else ""
    assert t.check() == t.decision
    assert t.events.index("output") < t.events.index("rm")
    assert t.events.count("rm") == 1
    if failed:
        assert snapshot(t, "removing") == t.snapshots[0]
        assert t.store.begin("next", "rev", True) is None
        t.rm_result = ""
    else:
        assert snapshot(t, "done") == dict(t.snapshots[0], cleanup="done")
    verify_done(t, 2 if failed else 1)


def interrupt_removal(t, absent):
    observe = t.on_remove

    def crash():
        observe()
        t.absent = absent
        raise Crash

    t.on_remove = crash
    with pytest.raises(Crash):
        t.check()
    assert snapshot(t, "removing") == t.snapshots[0]
    assert t.store.begin("next", "rev", True) is None
    t.on_remove = observe
    t.allowed, t.now = False, 61
    t.path.write_bytes(b"changed")


def test_p7_restart_before_deletion(decided_case):
    t = decided_case
    interrupt_removal(t, False)
    verify_done(t, 2)
    retry = t.events[t.events.index("rm") + 1:]
    assert retry.index("exited") < retry.index("rm")
    assert t.snapshots[0] == t.snapshots[1]


@pytest.mark.parametrize("ambiguous", [None, CID, ""])
def test_p8_restart_after_deletion(decided_case, ambiguous):
    t = decided_case
    interrupt_removal(t, True)
    t.ps = ambiguous
    if ambiguous != "":
        assert t.restart().recover() == t.aid
        assert snapshot(t, "removing") == t.snapshots[0]
        assert t.store.begin("next", "rev", True) is None
        assert t.events.count("rm") == 1
        t.ps = ""
    before = len(t.events)
    verify_done(t, 1)
    tail = t.events[before:]
    assert tail.index("missing") < tail.index("ps")


@pytest.mark.parametrize("fault", ["rollback", "lost", "unreadable"])
def test_p9_commit_acknowledgement(decided_case, monkeypatch, fault):
    t = decided_case
    transaction = pm.Attempts._transaction
    attempts = []
    unreadable = fault == "unreadable"
    reads = {}
    removal_reads = []
    observe = t.on_remove

    def removing():
        removal_reads.append(reads.copy())
        reads.clear()
        # The fixture's independent receipt and slot probes cannot count as runner reads.
        with monkeypatch.context() as probe:
            probe.setattr(pm.Attempts, "_transaction", transaction)
            observe()

    t.on_remove = removing

    @contextmanager
    def inject(store):
        before = len(attempts)
        with transaction(store) as db:
            factory = db.row_factory
            selecting = False

            def trace(sql):
                nonlocal selecting
                if is_decision(sql):
                    attempts.append(sql)
                selecting = sql.lstrip().lower().startswith("select") and "attempts" in sql.lower()

            def fetched(cursor, row):
                if selecting and "fault" in t.events:
                    fields = {col[0].lower(): value for col, value in zip(cursor.description, row)}
                    if unreadable and "decision" in fields:
                        t.events.append("decision unavailable")
                        raise sqlite3.OperationalError("decision unavailable")
                    for key in ("decision", "cleanup"):
                        if key in fields:
                            reads[key] = fields[key]
                return factory(cursor, row) if factory else row

            db.set_trace_callback(trace)
            db.row_factory = fetched
            yield db
            decision = len(attempts) > before and "fault" not in t.events
            if decision and fault == "rollback":
                t.events.append("fault")
                raise sqlite3.OperationalError("before commit")
        if decision:
            t.events.append("fault")
            raise sqlite3.OperationalError("lost acknowledgement")

    def run(operation):
        reads.clear()
        with monkeypatch.context() as patch:
            patch.setattr(pm.Attempts, "_transaction", inject)
            return operation()

    try:
        outcome = run(t.check)
    except sqlite3.OperationalError:
        outcome = MISSING
    assert "fault" in t.events and len(attempts) == 1
    if fault != "lost":
        assert "rm" not in t.events
    elif "rm" in t.events and outcome is not MISSING:
        assert outcome == t.decision

    if fault == "rollback":
        assert outcome not in ("accepted", "rejected")
        assert t.store.receipt(t.aid) is None
        assert t.store.evidence(t.aid)["decision"] == "open"
        assert t.store.begin("next", "rev", True) is None
        return
    cleanup = "done" if "rm" in t.events else "removing"
    durable = snapshot(t, cleanup)
    if cleanup == "removing":
        assert t.store.begin("next", "rev", True) is None
        if unreadable:
            with inject(t.store) as db:
                row = db.execute("SELECT cid FROM attempts WHERE aid=?", (t.aid,)).fetchone()
                assert row[0] == CID
            before = len(t.events)
            try:
                run(lambda: t.restart().recover())
            except sqlite3.OperationalError:
                pass
            assert "decision unavailable" in t.events[before:]
            assert "rm" not in t.events
            assert snapshot(t, "removing") == durable
            unreadable = False
        assert run(lambda: t.restart().recover()) is None
    assert removal_reads == [{"decision": t.decision, "cleanup": "removing"}]
    assert len(attempts) == 1
    assert snapshot(t, "done") == dict(durable, cleanup="done")
    verify_done(t, 1)
