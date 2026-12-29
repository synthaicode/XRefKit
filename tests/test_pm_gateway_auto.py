"""Offline checks for one-shot automatic Gateway review consumption."""

from contextlib import closing
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import DEFAULT, Mock, call
from uuid import uuid4

import pytest

from test_pm_gateway import REVIEW, assert_rejected, offline_gateway, race, turn_event, worker
from test_pm_gateway_runner import corrupt, no_verdict, setup_review
from test_pm_skill_dispatch import COLLECT, DESIGN
from tools import pm_gateway as gateway, pm_gateway_runner as runner


def jobs(path):
    # Observe committed state independently, including from inside callbacks.
    if not path.exists():
        return []
    with closing(sqlite3.connect(path)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='jobs'").fetchone():
            return []
        return db.execute("SELECT run,session,turn,status,result FROM jobs").fetchall()


@pytest.fixture
def automatic(setup_review, monkeypatch):
    from tools import pm_gateway_auto as auto

    def seed(body=COLLECT, verdict="pass"):
        e = setup_review(body, verdict)
        e.journal = e.home / "jobs.sqlite3"
        e.identity = (e.reply["run"], *e.key)
        e.request = call(*e.key, body, e.reply)
        e.policy = Mock(return_value=True)
        e.config = dict(ticket=e.ticket, order=e.order, state=e.state, workspace=e.root)
        e.prepare = Mock(return_value=e.config)
        e.gates = []
        real_run = runner.run

        def trace_run(*args, permission, **kwargs):
            def gate(*values):
                before = e.policy.call_count, e.permission.call_count
                decision = permission(*values)
                e.gates.append((e.policy.call_count - before[0],
                                e.permission.call_count - before[1]))
                return decision

            e.outcome = real_run(*args, permission=gate, **kwargs)
            return e.outcome

        e.receipt = Mock(wraps=gateway._receipt)
        e.issue_spy = Mock(wraps=runner.issue)
        e.run_spy = Mock(wraps=trace_run)
        for module, name, spy in ((gateway, "_receipt", e.receipt),
                                  (runner, "issue", e.issue_spy), (runner, "run", e.run_spy)):
            if getattr(auto, name, None) is getattr(module, name):
                monkeypatch.setattr(auto, name, spy)
            monkeypatch.setattr(module, name, spy)

        def sweep(**kwargs):
            results = auto.sweep(e.home, e.journal, policy=e.policy, prepare=e.prepare,
                                 permission=e.permission, **kwargs)
            assert isinstance(results, list) and all(isinstance(r, dict) for r in results)
            return results

        e.sweep = sweep
        return e

    return seed


def check_recovery(e, status, identity=None):
    before = jobs(e.journal)
    row, = before
    assert row[:4] == (identity or e.identity) + (status,)
    result = json.loads(row[4])
    if status == "hold":
        assert isinstance(result, dict) and result and result.get("verdict") is None
        assert result.get("status") != "completed"

    watched = (e.prepare, e.issue_spy, e.run_spy, e.entry, e.formal, e.finish)
    counts = [m.call_count for m in watched]
    e.policy.side_effect = e.permission.side_effect = e.prepare.side_effect = None
    e.policy.return_value = e.permission.return_value = True
    e.prepare.return_value = e.config
    e.issue_spy.return_value = DEFAULT
    e.run_spy.return_value = DEFAULT
    e.sweep()
    assert jobs(e.journal) == before
    assert [m.call_count for m in watched] == counts
    return result


@pytest.mark.parametrize("body,verdict", [(COLLECT, "pass"), (DESIGN, "fail")])
def test_completion_and_live_checks(automatic, body, verdict):
    e = automatic(body, verdict)
    trace = []

    def observe(name):
        def record(*args, **kwargs):
            trace.append((name, [row[:4] for row in jobs(e.journal)]))
            return DEFAULT
        return record

    e.receipt.side_effect = observe("receipt")
    e.policy.side_effect = observe("policy")
    e.prepare.side_effect = observe("prepare")
    e.issue_spy.side_effect = observe("issue")
    transport = Mock(wraps=e.entry)
    result, = e.sweep(transport=transport) if body == DESIGN else e.sweep()
    claimed = [(*e.identity, "claimed")]
    assert trace[0][0] == "receipt"
    assert [event for event in trace if event[0] != "receipt"][:4] == [
        ("policy", []), ("policy", claimed), ("prepare", claimed), ("issue", claimed)]
    assert all(c == e.request for c in e.policy.call_args_list)
    e.prepare.assert_called_once_with(*e.request.args)
    e.issue_spy.assert_called_once()
    e.run_spy.assert_called_once()
    assert len(e.gates) >= 3 and all(pair == (1, 1) for pair in e.gates)
    expected = call(*e.key, e.ticket, e.skill, e.view, e.order)
    assert e.permission.call_args_list == [expected] * len(e.gates)
    e.entry.assert_called_once()
    assert e.entry.call_args.args == (e.state, e.order, e.root)
    e.formal.assert_called_once()
    if body == DESIGN:
        transport.assert_called_once()
        assert e.dispatch.call_args.kwargs["transport"] is transport
        assert transport.call_args.kwargs["options"].test_id == "D"
    else:
        assert e.formal.call_args.kwargs["options"] is None
    e.finish.assert_called_once()
    evidence = f"{e.skill}/{e.view}/{e.order['plan']['attempt_id']}/{verdict}"
    assert e.finish.call_args.args == (e.pm, e.ticket, evidence)
    saved = check_recovery(e, "completed")
    fields = dict(run=e.ticket["run"], dispatch=e.ticket["dispatch"], skill=e.skill,
                  view=e.view, status="completed", verdict=verdict)
    for outcome in (e.outcome, result, saved):
        assert fields.items() <= outcome.items()


def test_only_verified_waiting_reviews(automatic):
    e = automatic()
    for fault in ("assigned", "collision", "row", "digest", "result"):
        event, meta = turn_event(COLLECT, sid=e.key[0])
        gateway.hook(e.home, event)
        reply = gateway.evaluate(e.home, meta, REVIEW.copy())
        key = meta["threadId"], meta["turnId"]
        assert reply["status"] == "awaiting_authorization"
        if fault == "assigned":
            assert runner.issue(e.home, *key, dict(e.ticket, run=reply["run"]))
        else:
            corrupt(SimpleNamespace(home=e.home, event=event, key=key), fault)
    for field in ("ticket", "order", "workspace", "permission", "transport"):
        assert_rejected(e.home, COLLECT, dict(REVIEW, **{field: "injected"}))
    e.receipt.reset_mock()
    e.issue_spy.reset_mock()
    e.sweep()
    assert all(c == e.request for c in e.policy.call_args_list)
    e.prepare.assert_called_once_with(*e.request.args)
    e.issue_spy.assert_called_once()
    e.run_spy.assert_called_once()
    check_recovery(e, "completed")


@pytest.mark.parametrize("decision", [False, 1, RuntimeError("offline")])
@pytest.mark.parametrize("claimed", [False, True])
def test_policy_before_claim_and_prepare(automatic, decision, claimed):
    e = automatic()
    e.policy.side_effect = ([True] if claimed else []) + [decision]
    e.sweep()
    assert e.receipt.called
    assert e.policy.call_args_list == [e.request] * (1 + claimed)
    e.prepare.assert_not_called()
    e.issue_spy.assert_not_called()
    e.run_spy.assert_not_called()
    if claimed:
        check_recovery(e, "hold")
    else:
        assert jobs(e.journal) == []


@pytest.mark.parametrize("stage", ["execution", "publication"])
@pytest.mark.parametrize("authority,decision", [
    ("policy", False), ("policy", 1), ("policy", RuntimeError("offline")),
    ("permission", False),
])
def test_revoked_at_live_gate(automatic, stage, authority, decision):
    e = automatic()
    check = getattr(e, authority)
    revoked = []

    def revoke(*args, **kwargs):
        revoked.append(check.call_count)
        if isinstance(decision, Exception):
            check.side_effect = decision
        else:
            check.return_value = decision
        return DEFAULT

    boundary = e.entry if stage == "execution" else e.formal
    boundary.side_effect = revoke
    results = e.sweep()
    assert len(revoked) == 1 and check.call_count > revoked[0]
    no_verdict(e, e.outcome, int(stage == "publication"))
    assert all(r.get("verdict") is None and r.get("status") != "completed" for r in results)
    assert check_recovery(e, "hold")["stage"] == "run"


def test_concurrent_sweeps(automatic):
    e = automatic()
    race(e.sweep, e.sweep)
    for action in (e.prepare, e.issue_spy, e.run_spy, e.formal, e.finish):
        action.assert_called_once()
    check_recovery(e, "completed")


class Interrupted(BaseException):
    pass


@pytest.mark.parametrize("conflict", ["both", "run", "pair"])
def test_interrupted_claim_excludes_replay(automatic, conflict):
    e = automatic()
    observed = []

    def interrupt(*args):
        observed.extend(jobs(e.journal))
        raise Interrupted

    e.prepare.side_effect = interrupt
    with pytest.raises(Interrupted):
        e.sweep()
    assert [row[:4] for row in observed] == [(*e.identity, "claimed")]
    assert jobs(e.journal) == observed
    with gateway._transaction(e.home) as db:
        assert gateway._receipt(db, e.key)[1] == "awaiting_authorization"
    identity = e.identity
    if conflict == "run":
        identity = (identity[0], str(uuid4()), str(uuid4()))
    elif conflict == "pair":
        identity = (str(uuid4()), *e.key)
    if conflict != "both":
        with closing(sqlite3.connect(e.journal)) as db, db:
            db.execute("UPDATE jobs SET run=?,session=?,turn=?", identity)
    check_recovery(e, "claimed", identity)
    e.prepare.assert_called_once()
    e.issue_spy.assert_not_called()
    e.run_spy.assert_not_called()


@pytest.mark.parametrize("fault", ["malformed", "exception", "issue", "run"])
def test_failure_is_durable(automatic, fault):
    e = automatic()
    if fault == "malformed":
        e.prepare.return_value = dict(ticket=e.ticket)
    elif fault == "exception":
        e.prepare.side_effect = RuntimeError("preparation unavailable")
    elif fault == "issue":
        e.issue_spy.return_value = False
    else:
        e.run_spy.return_value = None
    results = e.sweep()
    e.prepare.assert_called_once()
    assert e.issue_spy.call_count == int(fault in ("issue", "run"))
    assert e.run_spy.call_count == int(fault == "run")
    e.entry.assert_not_called()
    e.finish.assert_not_called()
    e.formal.assert_not_called()
    assert all(r.get("verdict") is None and r.get("status") != "completed" for r in results)
    stage = "prepare" if fault in ("malformed", "exception") else fault
    assert check_recovery(e, "hold")["stage"] == stage


@pytest.mark.parametrize("alias", [False, True])
def test_invalid_journal(automatic, alias):
    e = automatic()
    if alias:
        e.journal = e.home / ".pm_gateway.sqlite3"
    else:
        e.journal.write_bytes(b"broken journal")
    before = e.journal.read_bytes()
    e.sweep()
    assert e.journal.read_bytes() == before
    e.prepare.assert_not_called()
    e.issue_spy.assert_not_called()
    e.run_spy.assert_not_called()
