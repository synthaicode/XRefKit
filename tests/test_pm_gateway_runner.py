"""Offline operator authorization for reviews received through the Gateway."""

from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import time
from types import SimpleNamespace
from unittest.mock import DEFAULT, Mock, call
from uuid import uuid4

import pytest

from test_pm_gateway import LITERAL, REVIEW, offline_gateway, race, turn_event, waiting, worker
from test_pm_runner_entry import prepare
from test_pm_skill_dispatch import COLLECT, DESIGN
from tools import pm_gateway as gateway, pm_skill_dispatch as routes


@pytest.fixture
def setup_review(tmp_path, monkeypatch, worker):
    src = Path(gateway.__file__).resolve().parents[1] / "packages/xrefkit-skills-project-management/src"
    monkeypatch.syspath_prepend(str(src))
    from xrefkit_skills_project_management import desktop_continuity as continuity
    from tools import pm_gateway_runner as api

    home = tmp_path
    pm = home / "pm"
    pm.mkdir(mode=0o700)
    e = SimpleNamespace(home=home, pm=pm, now=1893456060, active=Mock(return_value=pm),
                        finish=Mock(), formal=Mock(), permission=Mock(return_value=True),
                        dispatch=Mock(wraps=routes.dispatch), entry=Mock(wraps=routes.entry.execute))
    monkeypatch.setattr(time, "time", lambda: e.now)
    monkeypatch.setattr(continuity, "active", e.active)
    monkeypatch.setattr(continuity, "finish", e.finish)
    if getattr(api, "dispatch", None) is routes.dispatch:
        monkeypatch.setattr(api, "dispatch", e.dispatch)
    monkeypatch.setattr(routes, "dispatch", e.dispatch)
    monkeypatch.setattr(routes.entry, "execute", e.entry)
    monkeypatch.setattr(routes.entry.formal, "dispatch", e.formal)

    def seed(body=COLLECT, verdict="pass", action="review", *, key=(None, None)):
        e.event, meta = turn_event(body, *key)
        e.key = meta["threadId"], meta["turnId"]
        e.skill, e.view = ("design_flow", "D") if body == DESIGN else ("test_flow", "T10")
        gateway.hook(home, e.event)
        reply = gateway.evaluate(home, meta, dict(REVIEW, action=action))
        e.reply = reply
        run = waiting(reply, e.skill, e.view)
        e.state, e.order, e.root = prepare(tmp_path, e.view)
        e.order["plan"]["attempt_id"] = "audit-" + run
        e.order["expires_at"] = e.now + 600
        e.ticket = dict(run=run, project="example", pm=str(uuid4()), dispatch=str(uuid4()),
                        expires_at=e.now + 60)
        e.options = SimpleNamespace(test_id="D") if e.view == "D" else None
        provenance = "live-podman" if e.view == "D" else "deterministic"
        e.formal.return_value = dict(e.order["plan"], status="completed", verdict=verdict,
                                     provenance=provenance)
        e.issue = lambda: api.issue(home, *e.key, deepcopy(e.ticket))
        e.run = lambda **kw: api.run(home, *e.key, order=e.order, permission=e.permission,
                                     state=e.state, workspace=e.root, options=e.options, **kw)
        return e

    yield seed
    worker.assert_not_called()


def assign(e):
    assert e.issue() is True
    e.active.assert_called_with(e.pm, e.ticket)
    e.dispatch.assert_not_called()
    e.entry.assert_not_called()
    e.formal.assert_not_called()
    e.finish.assert_not_called()


def no_verdict(e, result, calls=0):
    assert result is None or (result.get("verdict") is None and result["status"] != "completed")
    assert e.formal.call_count == calls
    assert e.finish.call_count <= 1
    for publication in e.finish.call_args_list:
        assert publication.kwargs["blocked"] and publication.args[2].endswith("/hold")


@pytest.mark.parametrize("body,action", [(DESIGN, "review"), (COLLECT, "t10"), (LITERAL, "review")])
@pytest.mark.parametrize("verdict", ["pass", "fail"])
def test_operator_review(setup_review, body, action, verdict):
    e = setup_review(body, verdict, action)
    assign(e)
    ticket, order = deepcopy(e.ticket), deepcopy(e.order)
    result = e.run()
    expected = dict(status="completed", verdict=verdict, skill=e.skill, view=e.view,
                    run=ticket["run"], dispatch=ticket["dispatch"])
    assert expected.items() <= result.items()
    assert e.run() is None
    assert not e.issue()
    e.dispatch.assert_called_once()
    e.entry.assert_called_once()
    assert e.entry.call_args.args == (e.state, order, e.root)
    e.formal.assert_called_once_with(e.state, order["plan"], e.root, options=e.options, invoke=None)
    assert e.permission.call_count >= 3
    assert all(c == call(*e.key, ticket, e.skill, e.view, order) for c in e.permission.call_args_list)
    assert all(c == call(e.pm, ticket) for c in e.active.call_args_list)
    e.finish.assert_called_once()
    evidence = f"{e.skill}/{e.view}/{order['plan']['attempt_id']}/{verdict}"
    assert e.finish.call_args.args == (e.pm, ticket, evidence)
    blocked = e.finish.call_args.kwargs["blocked"]
    if verdict == "pass":
        assert blocked is None
    else:
        assert blocked


def test_operator_transport(setup_review):
    e = setup_review(DESIGN)
    assign(e)
    transport = Mock(wraps=e.entry)
    assert e.run(transport=transport)["verdict"] == "pass"
    transport.assert_called_once()
    assert e.dispatch.call_args.kwargs["transport"] is transport
    assert transport.call_args.args == (e.state, e.order, e.root)
    assert transport.call_args.kwargs["options"] == e.options
    e.formal.assert_called_once()


def reject_issue(e):
    try:
        assert not e.issue()
    except ValueError:
        pass


@pytest.mark.parametrize("fault", ["session", "turn", "run", "missing", "expired", "inactive"])
def test_invalid_issue(setup_review, fault):
    e = setup_review()
    original = e.key
    if fault == "session":
        e.key = str(uuid4()), original[1]
    elif fault == "turn":
        e.key = original[0], str(uuid4())
    elif fault == "run":
        e.ticket["run"] = str(uuid4())
    elif fault == "missing":
        e.ticket = None
    elif fault == "expired":
        e.now += 61
    else:
        e.active.side_effect = ValueError("revoked")
    reject_issue(e)
    e.key = original
    e.active.side_effect = None
    if fault == "expired":
        e.now -= 61
    no_verdict(e, e.run())
    e.dispatch.assert_not_called()
    e.finish.assert_not_called()


@pytest.mark.parametrize("fault", [
    "unassigned", "dispatch", "session", "turn", "ticket_expiry", "replacement",
    "order_expiry", "project", "view", "attempt_id", "bytes",
])
def test_invalid_run(setup_review, fault, tmp_path):
    e = setup_review(DESIGN)
    if fault == "dispatch":
        del e.ticket["dispatch"]
        try:
            e.issue()
        except ValueError:
            pass
    elif fault != "unassigned":
        assign(e)
    plan = e.order["plan"]
    if fault == "session":
        e.key = str(uuid4()), e.key[1]
    elif fault == "turn":
        e.key = e.key[0], str(uuid4())
    elif fault == "ticket_expiry":
        e.now += 61
    elif fault == "replacement":
        e.active.side_effect = ValueError("PM replaced")
    elif fault == "order_expiry":
        e.order["expires_at"] = e.now
    elif fault == "project":
        plan["project"] = "another"
    elif fault == "view":
        _, other, _ = prepare(tmp_path / "other", "T10")
        other["plan"]["attempt_id"] = plan["attempt_id"]
        other["expires_at"] = e.order["expires_at"]
        e.order, e.options = other, None
    elif fault == "attempt_id":
        plan["attempt_id"] = "audit-" + str(uuid4())
    elif fault == "bytes":
        (e.root / plan["files"]["design"]["path"]).write_bytes(b"changed")
    no_verdict(e, e.run())
    e.entry.assert_not_called()
    e.finish.assert_not_called()


@pytest.mark.parametrize("decision", [1, False, RuntimeError("unavailable")])
def test_permission_requires_true(setup_review, decision):
    e = setup_review()
    assign(e)
    e.permission.side_effect = [decision]
    no_verdict(e, e.run())
    e.permission.assert_called_once_with(*e.key, e.ticket, e.skill, e.view, e.order)
    e.entry.assert_not_called()
    e.finish.assert_not_called()


def corrupt(e, field):
    alternate = COLLECT.replace("確認", "点検")
    if field == "collision":
        assert gateway.hook(e.home, dict(e.event, prompt=alternate)) == {}
        return

    where = " WHERE session_id=? AND turn_id=?"
    with closing(sqlite3.connect(e.home / ".pm_gateway.sqlite3")) as db, db:
        if field == "row":
            assert db.execute("DELETE FROM turns" + where, e.key).rowcount == 1
            return

        db.row_factory = sqlite3.Row
        row, = db.execute("SELECT * FROM turns" + where, e.key)
        assert row["prompt"] == COLLECT
        mode, _, column = field.rpartition("_")
        if mode == "empty":
            value = ""
        elif mode == "null":
            assert row[column] is not None
            value = None
        elif field == "prompt":
            value = alternate
        elif field in ("instruction", "digest"):
            column = "snapshot"
            snapshot = json.loads(row[column])
            assessment = snapshot["assessment"]
            if field == "instruction":
                assessment["instruction"] = alternate
            else:
                source, = (s for s in assessment["sources"] if s["kind"] == "instruction")
                source["sha256"] = "0" * 64
            value = json.dumps(snapshot, ensure_ascii=False)
        elif field == "decision":
            value = json.dumps(dict(json.loads(row[column]), action="t10"))
        else:
            assert field == "result"
            value = json.dumps(dict(json.loads(row[column]), run=str(uuid4())))
        assert value != row[column]
        assert db.execute(f"UPDATE turns SET {column}=?" + where, (value, *e.key)).rowcount == 1


@pytest.mark.parametrize("assigned", [False, True])
@pytest.mark.parametrize("field", [
    "prompt", "decision", "result", "collision", "instruction", "digest",
    "empty_prompt", "empty_decision", "empty_result", "row", "null_decision", "null_result",
])
def test_receipt_required(setup_review, assigned, field):
    e = setup_review()
    if assigned:
        assign(e)
    corrupt(e, field)
    if not assigned:
        reject_issue(e)
    no_verdict(e, e.run())
    e.entry.assert_not_called()


@pytest.mark.parametrize("stage", ["execution", "publication"])
@pytest.mark.parametrize("fault", [
    "permission", "expiry", "replacement", "order_expiry", "prompt", "decision", "result", "collision",
])
def test_live_gates(setup_review, stage, fault):
    e = setup_review(verdict="fail" if fault == "result" else "pass")
    if fault == "order_expiry":
        e.order["expires_at"] = e.now + 10
    assign(e)
    changed = []

    def invalidate(*args, **kwargs):
        if fault == "permission":
            e.permission.return_value = False
        elif fault == "expiry":
            e.now += 61
        elif fault == "replacement":
            e.active.side_effect = ValueError("PM replaced")
        elif fault == "order_expiry":
            e.now += 11
        else:
            corrupt(e, fault)
        changed.append(fault)
        return DEFAULT

    if stage == "execution":
        e.entry.side_effect = invalidate
    else:
        e.formal.side_effect = invalidate

    result = e.run()
    assert changed == [fault]
    e.entry.assert_called_once()
    no_verdict(e, result, int(stage == "publication"))
    calls = [e.dispatch, e.entry, e.formal, e.finish]
    counts = [mock.call_count for mock in calls]
    assert e.run() is None
    assert [mock.call_count for mock in calls] == counts


@pytest.mark.parametrize("substitute", [False, True])
def test_operator_staged_workspace(setup_review, tmp_path, substitute):
    e = setup_review(DESIGN)
    assign(e)
    staged = e.root
    expected = (*e.key, e.ticket, "design_flow", "D", e.order)
    e.permission.side_effect = lambda *args: args == expected

    def event():
        with closing(sqlite3.connect(e.home / ".pm_gateway.sqlite3")) as db:
            db.row_factory = sqlite3.Row
            row, = db.execute("SELECT * FROM events")
            return dict(row)

    before = event()
    assert before["status"] == "assigned"
    if substitute:
        _, _, e.root = prepare(tmp_path / "other", "D")
        assert e.root != staged
        (e.root / e.order["plan"]["files"]["design"]["path"]).write_bytes(b"changed")
        assert e.run() is None
        e.entry.assert_not_called()
        e.formal.assert_not_called()
        e.finish.assert_not_called()
        assert event() == before
    else:
        assert e.run()["verdict"] == "pass"
        e.formal.assert_called_once_with(e.state, e.order["plan"], staged,
                                         options=e.options, invoke=None)
        assert e.permission.call_count >= 3
        assert all(c == call(*expected) for c in e.permission.call_args_list)
        e.finish.assert_called_once()
        assert e.finish.call_args.kwargs["blocked"] is None


@pytest.mark.parametrize("throws", [False, True])
def test_single_claim(setup_review, throws):
    e = setup_review()
    assert sorted(race(e.issue, e.issue)) == [False, True]
    e.entry.assert_not_called()
    e.formal.assert_not_called()
    if throws:
        e.formal.side_effect = RuntimeError("response lost")
    replies = race(e.run, e.run)
    assert e.run() is None
    assert not e.issue()
    e.entry.assert_called_once()
    e.formal.assert_called_once()
    if throws:
        for result in replies:
            no_verdict(e, result, 1)
    else:
        assert sum(bool(r and r.get("verdict") == "pass") for r in replies) == 1
        e.finish.assert_called_once()
