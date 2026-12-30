"""Parent-selected review intent through the offline Desktop Gateway and Runner."""

from contextlib import closing
from copy import deepcopy
from hashlib import sha256
import json
import sqlite3
import time
from types import SimpleNamespace
from unittest.mock import DEFAULT, Mock, call
from uuid import uuid4

import pytest

from test_pm_gateway import (
    LITERAL, REVIEW, assert_receipt, denied, intake, offline_gateway, race,
    turn_event, waiting, worker,
)
from test_pm_gateway_auto import check_recovery, jobs
from test_pm_gateway_runner import no_verdict
from test_pm_runner_entry import prepare
from test_pm_chat_mcp import no_legacy_database
from test_pm_skill_dispatch import COLLECT, DESIGN
from tools import pm_gateway as gateway, pm_gateway_auto as auto
from tools import pm_gateway_runner as runner, pm_skill_dispatch as skills


COLLECTION = "review_collection"
DESIGN_ACTION = "review_design"
T10 = ("test_flow", "T10")
D = ("design_flow", "D")
REQUEST = "収集漏れを調べて"
STATUS = "収集漏れの調査は終わりましたか？"
CASES = [
    ("拾えていないテストを洗い出して", COLLECTION, T10),
    (REQUEST, COLLECTION, T10),
    ("設計案を査読して", DESIGN_ACTION, D),
    ("設計書に目を通して評価して", DESIGN_ACTION, D),
]


def submit(home, body):
    event, meta = turn_event(body)
    output = gateway.hook(home, event.copy())["hookSpecificOutput"]
    assert output["hookEventName"] == "UserPromptSubmit"
    return event, meta, output["additionalContext"]


def no_events(home):
    with gateway._transaction(home) as db:
        assert db.execute("SELECT * FROM events").fetchall() == []


def receive(home, body, action, route):
    event, meta, policy = submit(home, body)
    assert action in policy
    key = event["session_id"], event["turn_id"]
    decision = dict(REVIEW, action=action)
    reply = gateway.evaluate(home, meta, decision.copy())
    run = waiting(reply, *route)
    assert reply == dict(status="awaiting_authorization", run=run, skill=route[0], view=route[1])
    assert_receipt(home, meta, body, decision, run)
    with gateway._transaction(home) as db:
        snapshot, skill, encoded, result = db.execute(
            "SELECT snapshot,skill,decision,result FROM turns").fetchone()
        digest = gateway._digest(*key, body, snapshot, sha256(skill).hexdigest())
        assert db.execute("SELECT session,turn,digest FROM submissions").fetchall() == [(*key, digest)]
        assert json.loads(result) == reply
        receipt = gateway._digest(digest, encoded, result)
        assert db.execute("SELECT session,turn,run,body,status,ticket,receipt,assignment "
                          "FROM events").fetchall() == [
            (*key, run, body, "awaiting_authorization", None, receipt, None)]
    return SimpleNamespace(home=home, event=event, meta=meta, key=key, body=body,
                           decision=decision, reply=reply, skill=route[0], view=route[1])


@pytest.mark.parametrize("body,action,route", CASES)
@pytest.mark.parametrize("ending", ["", "\n", "\r\n"])
def test_exact_original_and_replay(tmp_path, intake, body, action, route, ending):
    body += ending
    assert skills.select(body) is None
    e = receive(tmp_path, body, action, route)
    opposite = DESIGN_ACTION if action == COLLECTION else COLLECTION
    denied(gateway.evaluate(tmp_path, e.meta, dict(REVIEW, action=opposite)))
    for field in ("threadId", "turnId"):
        denied(gateway.evaluate(tmp_path, dict(e.meta, **{field: str(uuid4())}), e.decision))
    assert gateway.hook(tmp_path, e.event.copy())
    assert gateway.evaluate(tmp_path, e.meta, e.decision) == e.reply
    with gateway._transaction(tmp_path) as db:
        assert db.execute("SELECT status,ticket,assignment FROM events").fetchall() == [
            ("awaiting_authorization", None, None)]


@pytest.mark.parametrize("action,route", [(COLLECTION, T10), (DESIGN_ACTION, D)])
def test_route_comes_from_parent(tmp_path, intake, action, route):
    body = "前に相談した件を審査してください"
    assert skills.select(body) is None
    e = receive(tmp_path, body, action, route)
    assert gateway.evaluate(tmp_path, e.meta, e.decision) == e.reply


@pytest.mark.parametrize("action", [COLLECTION, DESIGN_ACTION])
def test_exact_decision_schema(tmp_path, intake, action):
    decision = dict(REVIEW, action=action)
    invalid = [
        {}, {"action": action}, {"classification": "PM_REQUIRED"},
        *(dict(decision, classification=k) for k in
          ("UNKNOWN", "MIXED", "ANSWER_ONLY", "CLARIFY", "PM_REQUIRED\0", 1)),
        *(dict(decision, action=a) for a in ("unknown", action + "\0", None, [], 1)),
        *(dict(decision, **{field: value})
          for field in ("case", "scope", "ticket", "config", "skill", "view", "order",
                        "authorization", "permission", "run", "prompt", "workspace", "transport")
          for value in ("", "injected")),
    ]
    for candidate in invalid:
        _, meta, _ = submit(tmp_path, REQUEST)
        denied(gateway.evaluate(tmp_path, meta, candidate))
    no_events(tmp_path)


@pytest.mark.parametrize("body,action", [
    (DESIGN, COLLECTION), (COLLECT, DESIGN_ACTION), ("Run T10", DESIGN_ACTION),
    (LITERAL, DESIGN_ACTION),
])
def test_conflicting_legacy_route(tmp_path, intake, body, action):
    assert skills.select(body) is not None
    _, meta, _ = submit(tmp_path, body)
    denied(gateway.evaluate(tmp_path, meta, dict(REVIEW, action=action)))
    no_events(tmp_path)


@pytest.mark.parametrize("action", ["review", "t10"])
def test_literal_mixed_compatibility(tmp_path, intake, action):
    _, meta, _ = submit(tmp_path, LITERAL)
    decision = dict(REVIEW, classification="MIXED", action=action)
    denied(gateway.evaluate(tmp_path, meta, dict(decision, action=COLLECTION)))
    no_events(tmp_path)
    reply = gateway.evaluate(tmp_path, meta, decision)
    waiting(reply, *T10)
    assert gateway.evaluate(tmp_path, meta, decision) == reply


@pytest.mark.parametrize("fault", ["empty", "blank", "missing", "altered"])
def test_original_required(tmp_path, intake, fault):
    if fault in ("empty", "blank"):
        event, meta = turn_event("" if fault == "empty" else " \r\n\t")
        assert gateway.hook(tmp_path, event) == {}
    else:
        _, meta, _ = submit(tmp_path, REQUEST)
        with gateway._transaction(tmp_path) as db:
            if fault == "missing":
                db.execute("DELETE FROM submissions")
            else:
                db.execute("UPDATE submissions SET digest=?", ("0" * 64,))
    denied(gateway.evaluate(tmp_path, meta, dict(REVIEW, action=COLLECTION)))
    no_events(tmp_path)


@pytest.mark.parametrize("body,kind", [
    ("「設計案を査読して」と書いてあった", "ANSWER_ONLY"),
    ("収集漏れは調べないで", "ANSWER_ONLY"), (STATUS, "ANSWER_ONLY"),
    ("あれを見て", "CLARIFY"), ("設計案を査読して収集漏れも調べて", "CLARIFY"),
])
def test_parent_abstains(tmp_path, intake, body, kind):
    _, meta, policy = submit(tmp_path, body)
    assert policy == gateway.POLICY
    # Required Japanese guidance in the delivered prompt, independent of POLICY.
    for sentence in (
        "親のあなたが定型文との一致に頼らず、依頼の意図で判断してください。",
        "テストの収集漏れの確認には review_collection（test_flow/T10）を選びます。",
        "設計の審査には review_design（design_flow/D）を選びます。",
        "引用、否定、状況確認では ANSWER_ONLY / none を選び、実行しないでください。",
        "曖昧な依頼や複合依頼では CLARIFY / none を選び、実行しないでください。",
    ):
        assert sentence in policy.splitlines()
    result = gateway.evaluate(tmp_path, meta, dict(classification=kind, action="none"))
    assert result == dict(status="clarify" if kind == "CLARIFY" else "answered",
                          classification=kind)
    no_events(tmp_path)


@pytest.fixture
def review(tmp_path, monkeypatch, worker):
    monkeypatch.syspath_prepend(str(gateway.ROOT / "packages/xrefkit-skills-project-management/src"))
    from xrefkit_skills_project_management import desktop_continuity as continuity

    def seed(body=REQUEST, action=COLLECTION, route=T10, *, approved=None):
        e = receive(tmp_path, body, action, route)
        run = e.reply["run"]
        e.pm = tmp_path / "pm"
        e.pm.mkdir(mode=0o700)
        e.journal = tmp_path / "jobs.sqlite3"
        e.identity = (run, *e.key)
        e.state, e.order, e.root = prepare(tmp_path, e.view)
        e.order["plan"]["attempt_id"] = "audit-" + run
        e.order["expires_at"] = time.time() + 600
        e.ticket = dict(run=run, project="example", pm=str(uuid4()), dispatch=str(uuid4()))
        e.config = dict(ticket=e.ticket, order=e.order, state=e.state, workspace=e.root)
        # Freeze the operator's approval separately from the mutable preparation output.
        request = (*e.key, approved if approved is not None else body, e.reply.copy())
        scope = deepcopy((*e.key, e.ticket, *route, e.order))
        e.policy = Mock(side_effect=lambda *args: args == request)
        e.permission = Mock(side_effect=lambda *args: args == scope)
        e.prepare = Mock(return_value=e.config)
        e.finish = Mock()
        e.formal = Mock(return_value=dict(
            e.order["plan"], status="completed", verdict="pass",
            provenance="live-podman" if route == D else "deterministic"))
        e.entry = Mock(wraps=skills.entry.execute)
        e.dispatch = Mock(wraps=skills.dispatch)
        e.issue_spy = Mock(wraps=runner.issue)
        e.run_spy = Mock(wraps=runner.run)
        monkeypatch.setattr(continuity, "active", Mock(return_value=e.pm))
        monkeypatch.setattr(continuity, "finish", e.finish)
        monkeypatch.setattr(skills.entry.formal, "dispatch", e.formal)
        monkeypatch.setattr(skills.entry, "execute", e.entry)
        monkeypatch.setattr(skills, "dispatch", e.dispatch)
        monkeypatch.setattr(runner, "issue", e.issue_spy)
        monkeypatch.setattr(runner, "run", e.run_spy)
        e.sweep = lambda: auto.sweep(tmp_path, e.journal, policy=e.policy,
                                     prepare=e.prepare, permission=e.permission)
        e.replay = lambda: gateway.evaluate(tmp_path, e.meta, e.decision)
        return e

    yield seed
    worker.assert_not_called()


def standalone(e):
    # Identical body, run, order and permissive callbacks, but no verified Gateway queue.
    queue = SimpleNamespace(path=e.home / "standalone.sqlite", lab=e.home, execute=Mock())
    with closing(sqlite3.connect(queue.path)) as db, db:
        db.execute("CREATE TABLE events(session,turn,run,body,status)")
        db.execute("INSERT INTO events VALUES (?,?,?,?,?)",
                   (*e.key, e.reply["run"], e.body, "assigned"))
    authorize = Mock(return_value=True)
    for copied in (False, True):
        if copied:
            queue.response = e.reply.copy()
            queue.ticket = e.ticket.copy()
        assert skills.dispatch(queue, *e.key, authorize=authorize,
                               orders={e.view: e.order}, state=e.state, root=e.root,
                               options=SimpleNamespace(test_id="D") if e.view == "D" else None) is None
        for operation in (queue.execute, authorize, e.run_spy, e.entry, e.formal, e.finish):
            operation.assert_not_called()
        with closing(sqlite3.connect(queue.path)) as db:
            assert db.execute("SELECT status FROM events").fetchall() == [("assigned",)]
    e.dispatch.reset_mock()


@pytest.mark.parametrize("body,action,route", CASES)
def test_automatic_single_use(review, body, action, route):
    e = review(body, action, route)
    assert skills.select(body) is None
    standalone(e)
    first, second = race(e.sweep, e.sweep)
    result, = first + second
    assert result == dict(run=e.reply["run"], dispatch=e.ticket["dispatch"], skill=e.skill,
                          view=e.view, status="completed", verdict="pass")
    assert gateway.hook(e.home, e.event.copy())
    assert e.replay() == e.reply
    assert check_recovery(e, "completed") == result
    e.prepare.assert_called_once_with(*e.key, body, e.reply)
    e.issue_spy.assert_called_once_with(e.home, *e.key, e.ticket)
    for operation in (e.run_spy, e.dispatch, e.entry, e.formal):
        operation.assert_called_once()
    assert e.entry.call_args.args == (e.state, e.order, e.root)
    options = SimpleNamespace(test_id="D") if route == D else None
    e.formal.assert_called_once_with(e.state, e.order["plan"], e.root, options=options, invoke=None)
    assert e.permission.call_count >= 3
    assert all(c == call(*e.key, e.ticket, *route, e.order) for c in e.permission.call_args_list)
    assert e.policy.call_count >= 2 + e.permission.call_count
    assert all(c == call(*e.key, body, e.reply) for c in e.policy.call_args_list)
    evidence = f"{e.skill}/{e.view}/audit-{e.reply['run']}/pass"
    e.finish.assert_called_once_with(e.pm, e.ticket, evidence, blocked=None)
    assert not runner.issue(e.home, *e.key, e.ticket)


def unclaimed(e):
    assert e.sweep() == []
    assert jobs(e.journal) == []
    for operation in (e.prepare, e.issue_spy, e.run_spy, e.dispatch, e.permission,
                      e.entry, e.formal, e.finish):
        operation.assert_not_called()


def test_status_misclassified_by_parent(review):
    e = review(STATUS, approved=REQUEST)
    assert e.replay() == e.reply
    unclaimed(e)
    e.policy.assert_called_once_with(*e.key, STATUS, e.reply)


@pytest.mark.parametrize("body,action,route", CASES)
@pytest.mark.parametrize("approval", ["missing", "different_body", "truthy"])
def test_direct_runner_requires_body_approval(review, body, action, route, approval):
    e = review(body, action, route, approved=body + "\n" if approval == "different_body" else body)
    assert runner.issue(e.home, *e.key, e.ticket)
    assert e.replay() == e.reply
    assert e.permission(*e.key, e.ticket, *route, e.order) is True
    e.permission.reset_mock()
    if approval == "truthy":
        e.policy = Mock(return_value=1)
    kwargs = {} if approval == "missing" else dict(policy=e.policy)
    assert runner.run(e.home, *e.key, order=e.order, permission=e.permission,
                      state=e.state, workspace=e.root,
                      options=SimpleNamespace(test_id="D") if route == D else None,
                      **kwargs) is None
    if approval != "missing":
        e.policy.assert_any_call(*e.key, body, e.reply)
    for operation in (e.entry, e.formal, e.finish):
        operation.assert_not_called()


@pytest.mark.parametrize("fault", ["body", "result", "receipt", "decision", "route", "digest"])
def test_invalid_receipt_before_policy(review, fault):
    e = review()
    with gateway._transaction(e.home) as db:
        if fault == "route":
            digest, = db.execute("SELECT digest FROM submissions").fetchone()
            decision, = db.execute("SELECT decision FROM turns").fetchone()
            result = json.dumps(dict(e.reply, skill=D[0], view=D[1]))
            db.execute("UPDATE turns SET result=?", (result,))
            db.execute("UPDATE events SET receipt=?", (gateway._digest(digest, decision, result),))
        elif fault == "decision":
            db.execute("UPDATE turns SET decision=?",
                       (json.dumps(dict(REVIEW, action=DESIGN_ACTION)),))
        elif fault == "result":
            db.execute("UPDATE turns SET result='{}'")
        elif fault == "digest":
            db.execute("DELETE FROM submissions")
        else:
            db.execute(f"UPDATE events SET {fault}='changed'")
    denied(e.replay())
    unclaimed(e)
    e.policy.assert_not_called()
    assert not runner.issue(e.home, *e.key, e.ticket)


def test_assignment_and_session_binding(review):
    e = review()
    wrong = str(uuid4()), e.key[1]
    assert not runner.issue(e.home, *wrong, e.ticket)
    assert runner.issue(e.home, *e.key, e.ticket)
    kwargs = dict(order=e.order, permission=e.permission, policy=e.policy,
                  state=e.state, workspace=e.root)
    assert runner.run(e.home, *wrong, **kwargs) is None
    with gateway._transaction(e.home) as db:
        db.execute("UPDATE events SET assignment='changed'")
    denied(e.replay())
    assert runner.run(e.home, *e.key, **kwargs) is None
    e.dispatch.assert_not_called()
    e.permission.assert_not_called()
    e.finish.assert_not_called()


@pytest.mark.parametrize("stage", ["order", "claim", "execution", "publication"])
def test_permission_denied_after_claim(review, stage):
    e = review()
    if stage == "order":
        # Still structurally valid, but outside the approved revision.
        e.config["order"] = deepcopy(e.order)
        e.config["order"]["plan"]["revision"] = "cd" * 20
    elif stage == "claim":
        e.permission.side_effect = None
        e.permission.return_value = False
    else:
        def revoke(*args, **kwargs):
            e.permission.side_effect = None
            e.permission.return_value = False
            return DEFAULT

        boundary = e.entry if stage == "execution" else e.formal
        boundary.side_effect = revoke

    result, = e.sweep()
    assert result["status"] == "hold" and result["stage"] == "run"
    assert e.permission.called
    assert e.entry.call_count == int(stage in ("execution", "publication"))
    no_verdict(e, result, int(stage == "publication"))
    if stage in ("order", "claim"):
        e.finish.assert_not_called()
    assert check_recovery(e, "hold") == result
    e.run_spy.assert_called_once()
