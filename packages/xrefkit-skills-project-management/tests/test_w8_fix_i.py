"""Offline W8 Desktop intake contracts."""

import json
import re
import sqlite3
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from unittest.mock import Mock
from uuid import uuid4

import pytest

from xrefkit_skills_project_management import reservations
from .test_desktop_intake import (
    APPLY, NEW, PROJECT, SCOPE, Candidate, Case, Readiness, Result, TrustedStore,
    case, eligible, legacy, pending, process, schedule, target,
)
from .test_reservations import connect
from .test_w7_intake import history, resume, switch


def snapshot(db):
    return db.total_changes, tuple(db.iterdump())


def tree(repo):
    return {p: p.read_bytes() for p in repo.rglob("*") if p.is_file()}


def forbid_dispatch(monkeypatch):
    traps = []
    for module, name in ((legacy, "_begin"), (schedule, "save"),
                         (process, "record"), (process, "advance")):
        trap = Mock(side_effect=AssertionError(name))
        monkeypatch.setattr(module, name, trap)
        traps.append(trap)
    return traps


@pytest.mark.parametrize("stage", ["pending", "reports", "premature", "valid"])
def test_protected_submit_cannot_approve(pending, tmp_path, monkeypatch, stage):
    c = pending
    if stage != "pending":
        c.collect()
        if stage == "premature":
            c.decide()
        c.collect("B")
        if stage == "valid":
            c.decide()
    rules = c.repo / "rules.txt"
    rules.write_bytes(b"Record the result.")
    # Seed an independent existing project for explicit extend/resume routes.
    existing = legacy.submit(
        c.repo, c.db, session=c.host.context.session, run=str(uuid4()),
        pm_ref=str(uuid4()), prompt="seed", scope="seed", rules_ref=rules.name,
        rules_sha256=sha256(rules.read_bytes()).hexdigest(),
        ask=lambda _: '{"action":"new","index":null}',
    )["project"]
    with connect(tmp_path) as db:
        service = reservations.Service(db, str(c.repo.resolve()), Mock(), c.clock.now)
        reservations.protect_repository(c.repo, service)
    c.reopen()
    assert reservations.protected(c.repo)
    before = tree(c.repo)
    with monkeypatch.context() as patch:
        traps = forbid_dispatch(patch)
        choose = Mock(side_effect=AssertionError("routing"))
        patch.setattr(legacy, "_choose", choose)
        original = snapshot(c.db)
        with pytest.raises(legacy.NeedsDecision):
            c.dispatch()
        assert snapshot(c.db) == original
        assert tree(c.repo) == before
        switch(c)
        with closing(sqlite3.connect(tmp_path / "fresh.sqlite")) as fresh:
            for db in (c.db, fresh):
                for action in ("new", "extend", "resume"):
                    ask = Mock(return_value=json.dumps(dict(
                        action=action, index=None if action == "new" else 0)))
                    state = snapshot(db)
                    with pytest.raises(legacy.NeedsDecision):
                        legacy.submit(
                            c.repo, db, session=c.host.context.session, run=str(uuid4()),
                            pm_ref=str(uuid4()), prompt=action, scope="changed",
                            rules_ref=rules.name, rules_sha256=sha256(rules.read_bytes()).hexdigest(),
                            ask=ask, project_id=None if action == "new" else existing,
                        )
                    ask.assert_not_called()
                    assert snapshot(db) == state
                    assert tree(c.repo) == before
        for trap in (*traps, choose):
            trap.assert_not_called()
    other = Case(tmp_path / "unrelated")
    try:
        monkeypatch.chdir(other.repo)
        assert other.dispatch()["project"] == PROJECT
    finally:
        other.db.close()


def check(c, code=None, planning=False, dispatch=False):
    assert c.ready() == Readiness(planning, dispatch, code is None, (code,) if code else ())
    c.spies["run"].assert_not_called()
    c.host.confirm.assert_not_called()
    c.host.execute.assert_not_called()


def test_readiness_names_next_action(pending):
    c = pending
    c.host.required_items = ("B", "A")
    check(c, "collect_report:B")
    c.collect()
    check(c, "collect_report:B")
    early = c.decide()
    c.collect("B")
    check(c, "renew_decision_after_reports")
    c.host.current_policy = replace(early, decided_at=c.clock.now())
    check(c, "renew_decision_after_reports")
    c.host.current_policy = None
    check(c, "obtain_decision")
    policy = c.decide()
    for change in (dict(scope="other"), dict(decision="hold")):
        c.host.current_policy = replace(policy, **change)
        check(c, "obtain_decision")
    c.host.current_policy = policy
    c.host.decision_authorized = False
    check(c, "obtain_decision")
    c.host.decision_authorized = True
    check(c, "approve_plan", planning=True)
    c.host.approved_plan = "approved"
    check(c, "assign_dispatch", planning=True)


@pytest.mark.parametrize("problem", ["duplicate", "empty", "misbound"])
def test_repair_reports(pending, monkeypatch, problem):
    c = pending
    a, b = c.collect(), c.collect("B")
    bad = {"duplicate": a, "empty": replace(b, evidence=""),
           "misbound": replace(b, assignment=replace(b.assignment, scope="other"))}
    monkeypatch.setattr(TrustedStore, "reports", Mock(return_value=(a, bad[problem])))
    check(c, "repair_reports")


def test_dispatch_and_permission_blockers(eligible):
    c = eligible
    ticket = c.host.assigned_ticket
    c.host.assigned_ticket = dict(ticket, dispatch="other")
    check(c, "assign_dispatch", planning=True)
    c.host.assigned_ticket = ticket
    for field, code in (("permitted", "request_permission"), ("verified", "verify_apply")):
        setattr(c.host, field, False)
        check(c, code, planning=True, dispatch=True)
        setattr(c.host, field, True)
        check(c, planning=True, dispatch=True)


def test_operate_forwards_reservation(eligible):
    c = eligible
    gate = c.spies["run"]
    gate.return_value = object()
    reservation = object()
    result = c.api.operate(c.ref, SCOPE, c.host.assigned_ticket, APPLY,
                           start=True, reservation=reservation)
    assert result is gate.return_value
    gate.assert_called_once()
    assert gate.call_args.kwargs["reservation"] is reservation
    c.host.execute.assert_not_called()


def clarify(c, expected):
    before = snapshot(c.db)
    choices = c.api.resume_choices(PROJECT)
    assert isinstance(choices, tuple) and len(choices) == len(expected)
    assert set(choices) == set(expected)
    answer = c.api.confirm_resume("続きお願い", PROJECT)
    assert answer["status"] == "clarify" and answer["choices"] == choices
    assert re.search(r"[ぁ-んァ-ン一-龯]", answer["prompt"])
    assert snapshot(c.db) == before


def denied(c, candidate, selected):
    before = snapshot(c.db)
    assert c.api.receive("deny", (candidate,), selected=selected) == (
        Result(candidate.segment, "unavailable", None),)
    assert snapshot(c.db) == before


def unavailable(c, project, selected=None):
    before = snapshot(c.db)
    assert c.api.confirm_resume("続きお願い", project, selected=selected) == {
        "status": "unavailable"}
    assert snapshot(c.db) == before


def test_resume_choices_revalidate(case, monkeypatch):
    c = case
    traps = forbid_dispatch(monkeypatch)
    a, b = c.api.receive("pair", (NEW, replace(NEW, segment="two", goal="期限")),
                         selected=None)
    first, second = (a.revision.question, 1), (b.revision.question, 1)
    for c.ref in (first, second):
        c.collect()
    allowed = c.host.allowed_projects
    c.host.allowed_projects = allowed | {"private"}
    secret, = c.api.receive("secret", (replace(NEW, project="private", goal="非公開"),),
                            selected=None)
    private = (secret.revision.question, 1)
    c.host.allowed_projects = allowed | {"unknown"}
    c.reopen()
    switch(c)
    before = snapshot(c.db)
    clarify(c, ((first, NEW.goal), (second, "期限")))
    denied(c, Candidate("one", "resume", PROJECT, None, 1), None)
    for project in ("private", "unknown"):
        assert c.api.resume_choices(project) == ()
        unavailable(c, project)
    unavailable(c, "private", private)
    denied(c, Candidate("one", "resume", "private", *private), private)
    denied(c, Candidate("one", "resume", PROJECT, *first), second)
    unavailable(c, PROJECT, private)
    assert snapshot(c.db) == before

    c.host.allowed_projects = frozenset()
    assert c.api.resume_choices(PROJECT) == ()
    unavailable(c, PROJECT, second)
    denied(c, Candidate("one", "resume", PROJECT, *second), second)
    c.host.allowed_projects = allowed
    correction = replace(target(first), goal="変更後")
    fixed, = c.api.receive("fix", (correction,), selected=first)
    assert fixed.status == "corrected"
    latest = (first[0], 2)
    switch(c)
    unavailable(c, PROJECT, first)
    denied(c, Candidate("one", "resume", PROJECT, *first), first)
    clarify(c, ((latest, "変更後"), (second, "期限")))

    def records():
        return [(history(c, ref[0]), c.store.usage(ref, SCOPE, "A"))
                for ref in (first, latest, second)]

    saved = records()
    for turn in ("select", "again"):
        resume(c, turn, b.revision)
        assert records() == saved
        assert len(c.api.investigation_summary(second, SCOPE, "A")["attempts"]) == 1
        with pytest.raises(PermissionError):
            c.api.investigation_summary(latest, SCOPE, "A")
    switch(c)
    with pytest.raises(PermissionError):
        c.api.investigation_summary(second, SCOPE, "A")
    resume(c, "reselect", b.revision)
    assert records() == saved
    for trap in (*traps, c.spies["run"], c.host.confirm, c.host.execute):
        trap.assert_not_called()


@pytest.mark.parametrize("field", ["repository", "workspace", "copy", "caller"])
def test_foreign_context_cannot_resume(pending, field, tmp_path):
    c = pending
    c.reopen()
    switch(c)
    clarify(c, ((c.ref, NEW.goal),))
    other = tmp_path / "foreign"
    other.mkdir()
    c.host.context = replace(c.host.context, **{field: other if field == "repository" else "other"})
    before = snapshot(c.db)
    assert c.api.resume_choices(PROJECT) == ()
    unavailable(c, PROJECT)
    unavailable(c, PROJECT, c.ref)
    denied(c, Candidate("one", "resume", PROJECT, *c.ref), c.ref)
    assert snapshot(c.db) == before


def test_single_choice_requires_confirmation_through_receive(pending, monkeypatch):
    c = pending
    c.collect()
    c.reopen()
    switch(c)
    clarify(c, ((c.ref, NEW.goal),))
    denied(c, Candidate("one", "resume", PROJECT, *c.ref), None)
    with pytest.raises(PermissionError):
        c.api.investigation_summary(c.ref, SCOPE, "A")
    receive = Mock(wraps=c.api.receive)
    monkeypatch.setattr(c.api, "receive", receive)
    answer = c.api.confirm_resume("再開", PROJECT, selected=c.ref)
    assert answer["status"] == "resumed" and answer["ref"] == c.ref
    receive.assert_called_once()
    assert receive.call_args.kwargs["selected"] == c.ref
    assert c.api.investigation_summary(c.ref, SCOPE, "A")["attempts"]
    c.spies["run"].assert_not_called()
    c.host.execute.assert_not_called()
