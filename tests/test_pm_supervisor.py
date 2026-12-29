"""P3c active supervision, durable ownership and bounded cleanup."""

import sqlite3
from contextlib import closing, contextmanager

import pytest

from tools import pm_attempts as pm

if __package__:
    from . import test_pm_attempt_finalization as prior
else:
    import test_pm_attempt_finalization as prior


trial = prior.trial
started = prior.started
decided_case = prior.decided_case
ARGS = ("case", "rev", "ok")


@pytest.fixture
def active_run(trial, monkeypatch):
    t = trial
    t.polls, t.delays, t.inspects = [], [], []
    check = pm.PodmanRunner.check

    def step(runner, aid):
        assert len(t.polls) < 100, "monitor did not stop"
        t.polls.append(t.now)
        t.sleeps.clear()
        try:
            return check(runner, aid)
        finally:
            # Monitor delays fall outside the stopped window's 30 sleeps.
            t.sleeps.clear()

    def sleep(delay):
        assert delay > 0 and len(t.delays) < 150
        t.delays.append(delay)
        t.sleep(delay)

    def cli(*args):
        assert len(t.events) < 3000
        if t.started and args[0] == "container":
            t.inspects.append(t.now)
        return t.podman(*args)

    monkeypatch.setattr(pm.PodmanRunner, "check", step)
    monkeypatch.setattr(pm.time, "sleep", sleep)
    monkeypatch.setattr(pm, "_podman", cli)
    return t


def test_run_spans_multiple_stopped_windows(active_run):
    t = active_run
    t.script = [("running", None)] + [("stopped", 0)] * 65
    aid, outcome = t.runner.run(*ARGS, 10)
    assert (aid, outcome) == (t.aid, "accepted")
    assert t.events.count("create") == t.events.count("start") == 1
    assert t.events.count("stopped") == 65
    assert len(t.polls) >= 4 and t.polls[1] > t.polls[0]
    assert t.events.index("exited") < t.events.index("output") < t.events.index("rm")
    t.evidence("accepted", "succeeded", "done")


@pytest.mark.parametrize("allowed", [True, False])
def test_monitor_rechecks_unknown_permission(active_run, allowed):
    t = active_run
    t.begin_trial()
    t.allowed = None
    t.after_sleep = lambda: setattr(t, "allowed", allowed)
    assert t.runner.monitor(t.aid) == ("accepted" if allowed else "rejected")
    assert t.polls[1] > t.polls[0]
    if allowed:
        t.evidence("accepted", "succeeded", "done")
    else:
        t.evidence("rejected", "unknown", "done", "revoked")


@pytest.mark.parametrize("status", ["running", "stopped"])
@pytest.mark.parametrize("reserve", [.08, .20])
def test_start_cost_and_finalization_reserve(active_run, status, reserve):
    t = active_run
    runner = pm.PodmanRunner(t.store.root, t.authorize, poll_interval=1,
                             finalization_budget=reserve)
    t.start_cost = .75
    t.script = [(status, 0)]
    aid, outcome = runner.run(*ARGS, 1)
    assert (aid, outcome) == (t.aid, "accepted")
    assert t.inspects[0] == .75
    assert .75 < t.inspects[1] <= 1 - reserve + 1e-9
    assert t.delays


def test_permanent_running_rejects_only_at_deadline(active_run):
    t = active_run
    t.status = "running"
    aid, outcome = t.runner.run(*ARGS, .35)
    assert (aid, outcome) == (t.aid, "rejected")
    assert .35 <= t.now <= .45
    assert len(t.polls) >= 2 and all(a < b for a, b in zip(t.polls, t.polls[1:]))
    assert t.store.evidence(aid)["reason"] == "deadline"
    assert "rm" not in t.events and t.store.begin("next", "rev", True) is None


@pytest.mark.parametrize("frozen", [True, False])
def test_monitor_holds_on_stalled_clock_or_identity_loss(active_run, frozen):
    t = active_run
    t.status, t.frozen = "running", frozen
    if not frozen:
        t.after_sleep = lambda: setattr(t, "absent", True)
    aid, outcome = t.runner.run(*ARGS, 1)
    assert (aid, outcome) == (t.aid, "held")
    assert t.delays and "rm" not in t.events
    assert t.store._lookup(aid)["state"] == "held"
    assert t.store.begin("next", "rev", True) is None


def test_startup_outcomes(active_run, monkeypatch):
    t = active_run
    t.allowed = False
    assert t.runner.run(*ARGS, 1) == (None, "inactive")
    t.allowed = True
    monkeypatch.setattr(pm, "_podman", lambda *args: "true" if args[0] == "info" else None)
    assert t.runner.run(*ARGS, 1) == (None, "held")
    assert t.store.begin("next", "rev", True) is None


def observed_at(t, aid):
    runner = t.restart()
    if hasattr(runner, "observation"):
        observation = runner.observation(aid)
        if isinstance(observation, (int, float)):
            return observation
        return observation["observed_at"]
    return runner.store._lookup(aid)["observed_at"]


def test_expiry_preserves_last_inspect_completion(started):
    t = started
    t.status, t.inspect_cost = "running", .125
    assert t.check() == "running"
    t.now, t.status, t.allowed = 60, "exited", None
    t.absent = True
    assert t.check() == "rejected"
    store = pm.Attempts(t.store.root)
    row = store._lookup(t.aid)
    assert (row["status"], observed_at(t, t.aid), row["reason"]) == ("running", .125, "deadline")
    t.allowed, t.absent = True, False
    assert t.check() != "accepted"
    t.restart().recover()
    assert store.receipt(t.aid) is None
    assert observed_at(t, t.aid) == .125


def test_writer_delay_keeps_inspect_time(active_run, monkeypatch):
    t = active_run
    t.inspect_cost = .125
    transaction = pm.Attempts._transaction

    @contextmanager
    def delayed(store):
        if "output" in t.events:
            t.now = 1
        with transaction(store) as db:
            yield db

    monkeypatch.setattr(pm.Attempts, "_transaction", delayed)
    aid, outcome = t.runner.run(*ARGS, 1)
    assert outcome == "rejected"
    assert observed_at(t, aid) == .125
    t.evidence("rejected", "succeeded", "done", "deadline")


@pytest.mark.parametrize("phase", ["reservation", "started", "legacy", "cid_only"])
@pytest.mark.parametrize("action", ["stop", "recover"])
def test_direct_apis_cannot_release_managed_slot(trial, monkeypatch, phase, action):
    t = trial
    root = t.store.root
    if phase == "reservation":
        transaction = pm.Attempts._transaction

        @contextmanager
        def first_commit(store):
            with transaction(store) as db:
                yield db
            with closing(sqlite3.connect(t.db)) as reader:
                row = reader.execute("SELECT aid, managed, cid FROM attempts").fetchone()
            if row:
                t.aid, managed, cid = row
                assert managed == 1 and cid is None
                raise prior.Crash

        with monkeypatch.context() as patch:
            patch.setattr(pm.Attempts, "_transaction", first_commit)
            with pytest.raises(prior.Crash):
                t.runner.begin(*ARGS, 60)
        assert "create" not in t.events
    elif phase == "legacy":
        root = root / "legacy"
        root.mkdir()
        t.aid = "a" * 32
        with closing(sqlite3.connect(root / "attempts.sqlite")) as db, db:
            db.execute("""CREATE TABLE attempts (
                aid TEXT PRIMARY KEY, subject TEXT, revision TEXT, state TEXT,
                receipt BLOB, digest TEXT, cid TEXT, terminal INTEGER DEFAULT 0)""")
            db.execute("INSERT INTO attempts(aid,state,cid) VALUES(?, 'active', ?)",
                       (t.aid, prior.CID))
    elif phase == "cid_only":
        t.aid = t.store.begin("case", "rev", True)
        with t.store._transaction() as db:
            db.execute("UPDATE attempts SET cid=? WHERE aid=?", (prior.CID, t.aid))
    else:
        t.begin_trial()
    store = pm.Attempts(root)
    before = dict(store._lookup(t.aid))
    assert before["state"] == "active"
    for ended in (False, True):
        assert store.finish(t.aid, ended, 0, True) is False
        assert dict(store._lookup(t.aid)) == before
    if action == "stop":
        store.stop(t.aid)
    else:
        store.recover()
    assert store.confirm(t.aid, True) is False
    assert store.begin("next", "rev", True) is None


@pytest.mark.parametrize("fault,state", [
    ("lost", "confirmed"), ("rollback", "pending"), ("unreadable", "unavailable"),
])
def test_reconcile_decision_ack(decided_case, monkeypatch, fault, state):
    t = decided_case
    transaction = pm.Attempts._transaction
    writes, reads = [], {}
    injected = False
    read_failures = []
    observe = t.on_remove

    def removing():
        assert reads == {"decision": t.decision, "cleanup": "removing"}
        observe()

    t.on_remove = removing

    @contextmanager
    def intercept(store):
        nonlocal injected
        with transaction(store) as db:
            factory = db.row_factory

            def fetch(cursor, row):
                fields = dict(zip((c[0].lower() for c in cursor.description), row))
                if injected and "decision" in fields and fault == "unreadable":
                    read_failures.append(True)
                    raise sqlite3.OperationalError("cannot read decision")
                if injected:
                    reads.update((k, fields[k]) for k in ("decision", "cleanup") if k in fields)
                return factory(cursor, row)

            db.row_factory = fetch
            db.set_trace_callback(lambda sql: writes.append(sql) if prior.is_decision(sql) else None)
            yield db
            fail = bool(writes) and not injected
            if fail and fault == "rollback":
                injected = True
                raise sqlite3.OperationalError("before commit")
        if fail:
            injected = True
            raise sqlite3.OperationalError("ack lost")

    with monkeypatch.context() as patch:
        patch.setattr(pm.Attempts, "_transaction", intercept)
        assert t.check() == (t.decision if state == "confirmed" else state)
        assert injected
        if fault == "unreadable":
            assert read_failures
        else:
            assert reads["decision"] == ("open" if fault == "rollback" else t.decision)
        reads.clear()
        assert t.runner.reconcile(t.aid) == state
        assert len(writes) == 1
    if state != "confirmed":
        assert "rm" not in t.events and t.store.begin("next", "rev", True) is None
    if state == "pending":
        assert t.store.evidence(t.aid)["decision"] == "open"
        assert t.store.receipt(t.aid) is None
    else:
        t.on_remove = observe
        assert t.restart().reconcile(t.aid) == "confirmed"
        assert t.restart().recover() is None
        prior.verify_done(t, 1)


@pytest.mark.parametrize("limit", [1, 3])
def test_automatic_removal_limit_and_durable_inbox(active_run, limit):
    t = active_run
    options = {} if limit == 3 else {"max_removals": limit}
    runner = pm.PodmanRunner(t.store.root, t.authorize, **options)
    t.rm_result = None
    aid, outcome = runner.run(*ARGS, 5)
    assert (aid, outcome) == (t.aid, "accepted")
    assert t.events.count("rm") == limit and runner.inbox() == (aid,)
    for _ in range(3):
        restarted = t.restart()
        assert restarted.inbox() == (aid,)
        assert restarted.recover() == aid
        assert restarted.inbox() == (aid,)
        assert t.store.confirm(aid, True) is False
        assert t.store.begin("next", "rev", True) is None
        assert t.store.receipt(aid) == t.raw
    assert t.events.count("rm") == limit
    t.absent, t.ps = True, None
    assert restarted.recover() == aid
    assert t.store.begin("next", "rev", True) is None
    t.ps = ""
    assert restarted.recover() is None
    assert t.events.count("rm") == limit
    assert t.store.begin("next", "rev", True)


def test_dispatch_crash_counts_across_restarts(decided_case):
    t = decided_case
    prior.interrupt_removal(t, False)
    t.rm_result = None
    for count in (2, 3, 3, 3):
        runner = t.restart()
        assert runner.recover() == t.aid
        assert t.events.count("rm") == count
        assert runner.inbox() == ((t.aid,) if count == 3 else ())
        assert t.store.begin("next", "rev", True) is None
        assert t.store.evidence(t.aid)["decision"] == t.decision


def test_absence_without_termination_spends_no_removals(started):
    t = started
    t.absent, t.ps = True, ""
    for _ in range(5):
        assert t.restart().recover() == t.aid
        assert t.store.begin("next", "rev", True) is None
    assert "rm" not in t.events
    t.absent, t.rm_result = False, None
    for count in (1, 2):
        assert t.restart().recover() == t.aid
        assert t.events.count("rm") == count
    t.rm_result = ""
    assert t.restart().recover() is None
    assert t.events.count("rm") == 3
    assert t.store.begin("next", "rev", True)
