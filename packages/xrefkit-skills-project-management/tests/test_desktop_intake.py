"""Offline contract for Desktop question intake, investigation and explicit start."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from threading import Barrier
from unittest.mock import Mock
from uuid import uuid4

import pytest

from xrefkit_skills_project_management import (
    desktop_continuity as legacy,
    desktop_permissions as permissions,
    impact_control as impact,
    process,
    question_intake as questions,
    schedule,
)
from xrefkit_skills_project_management.desktop_intake import (
    Assignment, Clock, Context, DesktopIntake, Policy, Readiness, Report,
    TrustedHost, TrustedStore,
)
from xrefkit_skills_project_management.question_intake import Candidate, Ref, Result

PROJECT = "11111111-1111-4111-8111-111111111111"
SCOPE = "upgrade"
APPLY = "apply_local"
NEW = Candidate("one", "new", PROJECT, None, 0, goal="upgrade")
Ticket = dict[str, str]


@dataclass
class Time:
    seconds: float = 1_800_000_000.0

    def now(self) -> float:
        return self.seconds


class Host:
    def __init__(self, repo: Path, clock: Time):
        self.clock = clock
        self.context = Context(repository=repo, workspace="ws", copy="local",
                               caller="owner", session=str(uuid4()))
        self.allowed_projects = frozenset({PROJECT})
        self.required_items = ("A", "B")
        self.current_policy: Policy | None = None
        self.decision_authorized = True
        self.assignment_live = self.read_allowed = True
        self.approved_plan: str | None = None
        self.assigned_ticket: Ticket | None = None
        self.permitted = self.verified = False
        self.confirm = Mock(return_value=True)
        self.execute = Mock(return_value=object())
        self.events = []
        self.duration = 1.0
        self.outcome = "ok"

    def decision_live(self, policy: Policy) -> bool:
        return self.decision_authorized and policy == self.current_policy

    def assignment_current(self, assignment: Assignment) -> bool:
        return self.assignment_live

    def permit_read(self, assignment: Assignment) -> bool:
        self.events.append(("permit", assignment))
        return self.read_allowed

    def read(self, assignment: Assignment, deadline: float) -> Report | None:
        self.events.append(("read", assignment, deadline))
        self.clock.seconds += self.duration
        if self.outcome == "error":
            raise OSError("reader failed")
        if self.outcome == "unknown":
            return None
        return Report(assignment=assignment, evidence="" if self.outcome == "invalid"
                      else "observed", completed_at=self.clock.now())

    def plan_for(self, ref: Ref, scope: str) -> str | None:
        return self.approved_plan

    def ticket_for(self, ref: Ref, scope: str) -> Ticket | None:
        return self.assigned_ticket

    def permission_current(self, ticket: Ticket, operation: str) -> bool:
        return self.permitted

    def verify_apply(self, ticket: Ticket) -> bool:
        return self.verified


def client(host: TrustedHost, store: TrustedStore, clock: Clock) -> DesktopIntake:
    return DesktopIntake(host, store, clock)


class Case:
    ref: Ref

    def __init__(self, root: Path):
        self.repo = root / "checkout"
        (self.repo / "work").mkdir(parents=True)
        self.path = root / "private.sqlite"
        self.clock = Time()
        self.host = Host(self.repo, self.clock)
        self.open()

    def open(self):
        self.db = sqlite3.connect(self.path)
        self.store = TrustedStore(self.db)
        self.api = client(self.host, self.store, self.clock)

    def reopen(self):
        self.db.close()
        self.open()

    def issue(self, item="A", information="first") -> Assignment:
        return self.api.issue(self.ref, SCOPE, item, information)

    def collect(self, item="A", information="first") -> Report:
        return self.api.investigate(self.issue(item, information))

    def decide(self) -> Policy:
        self.clock.seconds += 1
        policy = Policy(ref=self.ref, scope=SCOPE, actor="owner",
                        decision="proceed", decided_at=self.clock.now())
        self.host.current_policy = policy
        return policy

    def ready(self) -> Readiness:
        return self.api.readiness(self.ref, SCOPE, self.host.current_policy, APPLY)

    def dispatch(self) -> Ticket:
        rules = self.repo / "rules.txt"
        rules.write_bytes(b"Record the result.")
        return legacy.submit(
            self.repo, self.db, session=self.host.context.session, run=PROJECT,
            pm_ref=str(uuid4()), prompt=SCOPE, scope=SCOPE, rules_ref=rules.name,
            rules_sha256=sha256(rules.read_bytes()).hexdigest(),
            ask=lambda _: '{"action":"new","index":null}',
        )


@pytest.fixture
def case(tmp_path, monkeypatch):
    c = Case(tmp_path)
    monkeypatch.chdir(c.repo)

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(c.clock.now(), tz or timezone.utc)

    monkeypatch.setattr(legacy, "datetime", Frozen)
    c.spies = {}
    for module, name in ((questions, "intake"), (questions, "history"),
                         (impact, "can_investigate"), (impact, "remaining_execution_seconds"),
                         (permissions, "run")):
        spy = Mock(wraps=getattr(module, name))
        monkeypatch.setattr(module, name, spy)
        c.spies[name] = spy
    try:
        yield c
    finally:
        c.db.close()


@pytest.fixture
def pending(case: Case) -> Case:
    result, = case.api.receive("turn", (NEW,), selected=None)
    assert result.status == "created"
    case.ref = (result.revision.question, 1)
    return case


def target(ref: Ref, kind="correct") -> Candidate:
    return Candidate("one", kind, PROJECT, *ref, goal="upgrade")


def test_explicit_selection_and_revision_isolation(case: Case):
    c = case
    pair = (NEW, replace(NEW, segment="two"))
    results: tuple[Result, ...] = c.api.receive("same", pair, selected=None)
    c.spies["intake"].assert_called_once()
    first, second = (result.revision for result in results)
    assert first.question != second.question

    def history(question):
        return questions.history(c.db, str(c.repo), question, project=PROJECT,
                                 allowed=frozenset({PROJECT}))

    for revision in (first, second):
        assert revision.version == 1
        assert history(revision.question) == (revision,)
    conflict, = c.api.receive("same", (replace(NEW, goal="different"),), selected=None)
    assert conflict == Result("one", "conflict", None)
    c.ref = old = (first.question, 1)
    c.collect()
    unused = c.issue("B")
    c.host.context = replace(c.host.context, session=str(uuid4()))
    for question in (first.question, second.question):
        denied, = c.api.receive("same", (target((question, 1)),), selected=None)
        assert denied == Result("one", "unavailable", None)
    c.host.allowed_projects = frozenset()
    denied, = c.api.receive("private", (target(old),), selected=old)
    assert denied == Result("one", "unavailable", None)
    c.host.allowed_projects = frozenset({PROJECT})
    conflict, = c.api.receive("mixed", (target((second.question, 1)),), selected=old)
    assert conflict.revision is None
    assert history(first.question) == (first,)
    assert history(second.question) == (second,)

    corrected, = c.api.receive("fix", (target(old),), selected=old)
    latest = corrected.revision
    assert (latest.question, latest.version, latest.prior) == (first.question, 2, 1)
    c.ref = (first.question, 2)
    stale, = c.api.receive("late", (target(c.ref),), selected=old)
    assert stale.revision is None
    assert history(first.question) == (first, latest)
    assert history(second.question) == (second,)
    session_b = c.host.context
    c.host.context = replace(session_b, session=unused.session)
    with pytest.raises(PermissionError):
        c.api.investigate(unused)
    c.host.context = session_b
    assert len(reads(c)) == 1
    assert c.store.reports(c.ref, SCOPE) == ()
    c.collect("B")
    c.decide()
    assert not c.ready().planning


def test_intake_never_creates_or_approves_work(case: Case, monkeypatch):
    c = case
    plan = c.repo / "work" / f"desktop-pm-{PROJECT}" / "process-history.json"
    plan.parent.mkdir()
    plan.write_bytes(b"[]")
    traps = []
    for module, name in ((legacy, "submit"), (legacy, "_begin"), (schedule, "save"),
                         (process, "record"), (process, "advance"), (permissions, "run")):
        trap = Mock(side_effect=AssertionError(name))
        monkeypatch.setattr(module, name, trap)
        traps.append(trap)
    result, = c.api.receive("turn", (NEW,), selected=None)
    c.ref = (result.revision.question, 1)
    c.collect()
    c.collect("B")
    assert not c.ready().planning
    for trap in (*traps, c.host.confirm, c.host.execute):
        trap.assert_not_called()
    assert c.host.assigned_ticket is None
    assert {p: p.read_bytes() for p in c.repo.rglob("*") if p.is_file()} == {plan: b"[]"}


def test_legacy_submit_still_returns_outstanding_dispatch(case: Case):
    ticket = case.dispatch()
    assert type(ticket) is dict and ticket["project"] == PROJECT
    root = legacy.active(case.repo, ticket)
    assert process.current(root)["executions"][ticket["dispatch"]]["status"] == "running"


def reads(c: Case):
    return [event for event in c.host.events if event[0] == "read"]


@pytest.mark.parametrize("field", [
    "repository", "workspace", "copy", "project", "question", "revision", "scope",
    "caller", "session", "item", "attempt", "token", "expired", "revoked", "permission",
])
def test_denied_before_read(pending: Case, field):
    c = pending
    a = c.issue()
    if field == "expired":
        c.clock.seconds = a.expires_at
    elif field == "revoked":
        c.host.assignment_live = False
    elif field == "permission":
        c.host.read_allowed = False
    else:
        other = {"repository": c.repo.parent, "revision": 2, "attempt": 2,
                 "item": "B"}.get(field, str(uuid4()))
        a = replace(a, **{field: other})
    with pytest.raises(PermissionError):
        c.api.investigate(a)
    assert not reads(c)
    c.spies["run"].assert_not_called()


def test_fixed_read_only(pending: Case):
    c = pending
    a = c.issue()
    assert (a.repository, a.workspace, a.copy, a.project, a.question, a.revision,
            a.scope, a.caller, a.session, a.item, a.attempt) == (
        c.repo, "ws", "local", PROJECT, *c.ref, SCOPE, "owner", c.host.context.session, "A", 1)
    c.host.events.clear()
    deadline = c.clock.now() + 900
    report = c.api.investigate(a)
    assert c.host.events == [("permit", a), ("read", a, deadline)]
    assert report.assignment == a
    assert c.spies["history"].called and c.spies["can_investigate"].called
    assert c.spies["remaining_execution_seconds"].called
    assert c.store.reports(c.ref, SCOPE) == (report,)
    c.spies["run"].assert_not_called()
    c.host.confirm.assert_not_called()
    c.host.execute.assert_not_called()


@pytest.mark.parametrize("extra", ["callback", "edit", "test", APPLY])
def test_no_caller_supplied_action(pending: Case, extra):
    c = pending
    callback = Mock()
    kwargs = {"execute": callback} if extra == "callback" else {"operation": extra}
    assignment = c.issue()
    with pytest.raises(TypeError):
        c.api.investigate(assignment, **kwargs)
    callback.assert_not_called()
    assert not reads(c)
    c.spies["run"].assert_not_called()


def test_single_consumer_across_connections(pending: Case):
    c = pending
    assignment = c.issue()
    barrier = Barrier(2, timeout=5)

    def consume(_):
        with closing(sqlite3.connect(c.path)) as db:
            api = client(c.host, TrustedStore(db), c.clock)
            barrier.wait()
            try:
                return api.investigate(assignment)
            except PermissionError:
                return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(consume, range(2)))
    assert results.count(None) == 1
    assert sum(isinstance(r, Report) for r in results) == 1
    c.reopen()
    with pytest.raises(PermissionError):
        c.api.investigate(assignment)
    assert len(reads(c)) == 1
    assert c.store.usage(c.ref, SCOPE, "A").attempts_used == 1


@pytest.mark.parametrize(("outcome", "error"), [
    ("error", OSError), ("unknown", RuntimeError), ("invalid", ValueError),
    ("late", TimeoutError),
])
def test_failed_reads_charge_but_never_enable_planning(pending: Case, outcome, error):
    c = pending
    c.collect("B")
    c.host.outcome = outcome
    c.host.duration = 901 if outcome == "late" else 17
    assignment = c.issue()
    with pytest.raises(error):
        c.api.investigate(assignment)
    c.reopen()
    usage = c.store.usage(c.ref, SCOPE, "A")
    assert (usage.attempts_used, usage.execution_seconds) == (1, c.host.duration)
    c.decide()
    assert not c.ready().planning
    with pytest.raises(PermissionError):
        c.api.investigate(assignment)
    if outcome in ("error", "unknown"):
        assert not usage.external_outcome_known
        with pytest.raises(PermissionError):
            c.issue(information="changed")
    assert len(reads(c)) == 2


def test_execution_budget_survives_reselection_and_waiting(pending: Case):
    c = pending
    c.host.duration = 600
    c.collect()
    c.reopen()
    c.clock.seconds += 86400
    c.host.context = replace(c.host.context, session=str(uuid4()))
    resumed, = c.api.receive("again", (target(c.ref, "resume"),), selected=c.ref)
    assert resumed.status == "resumed"
    with pytest.raises(PermissionError):
        c.issue()
    c.host.duration = 300
    deadline = c.clock.now() + 300
    report = c.collect(information="new observation")
    assert reads(c)[-1] == ("read", report.assignment, deadline)
    assert c.store.usage(c.ref, SCOPE, "A").execution_seconds == 900
    with pytest.raises(PermissionError):
        c.issue(information="third")
    assert len(reads(c)) == 2


def test_attempt_limit_is_per_item(pending: Case):
    c = pending
    for number in (1, 2, 3):
        assert c.collect(information=str(number)).assignment.attempt == number
    with pytest.raises(PermissionError):
        c.issue(information="fourth")
    assert len(reads(c)) == 3
    deadline = c.clock.now() + 900
    first = c.collect("B").assignment
    assert first.attempt == 1
    assert reads(c)[-1] == ("read", first, deadline)


@pytest.mark.parametrize("variant", [
    "omit", "duplicate", "invalid", "misbound", "premature", "unauthorized",
    "wrong_scope", "stale", "exact",
])
def test_planning_needs_complete_reports_then_live_policy(pending: Case, variant, monkeypatch):
    c = pending
    a = c.collect()
    if variant == "premature":
        policy = c.decide()
    if variant != "omit":
        b = c.collect("B")
        if variant in ("duplicate", "invalid", "misbound"):
            substitute = {
                "duplicate": a,
                "invalid": replace(b, evidence=""),
                "misbound": replace(b, assignment=replace(b.assignment, scope="other")),
            }[variant]
            monkeypatch.setattr(TrustedStore, "reports", Mock(return_value=(a, substitute)))
    if variant != "premature":
        policy = c.decide()
        if variant == "unauthorized":
            c.host.decision_authorized = False
        elif variant == "wrong_scope":
            policy = c.host.current_policy = replace(policy, scope="other")
        elif variant == "stale":
            c.decide()  # Supersede a previously authorized decision.
    before = list(c.host.events)
    state = c.api.readiness(c.ref, SCOPE, policy, APPLY)
    assert state.planning is (variant == "exact")
    if variant != "exact":
        assert state.blockers
    assert not state.dispatch and not state.permission
    assert c.host.events == before
    c.spies["run"].assert_not_called()
    c.host.confirm.assert_not_called()
    c.host.execute.assert_not_called()


@pytest.fixture
def eligible(pending: Case) -> Case:
    c = pending
    c.collect()
    c.collect("B")
    c.decide()
    ticket = c.dispatch()
    c.host.approved_plan = ticket["plan"]
    c.host.assigned_ticket = ticket
    c.host.permitted = c.host.verified = True
    state = c.ready()
    assert state.planning and state.dispatch and state.permission and not state.blockers
    c.spies["run"].assert_not_called()
    c.host.confirm.assert_not_called()
    c.host.execute.assert_not_called()
    return c


@pytest.mark.parametrize("missing", [
    "approved_plan", "assigned_ticket", "mismatch", "permitted", "verified", "start",
])
def test_operation_rechecks_every_gate(eligible: Case, missing):
    c = eligible
    h = c.host
    ticket = h.assigned_ticket
    if missing == "mismatch":
        h.assigned_ticket = dict(ticket, dispatch="another")
    elif missing != "start":
        setattr(h, missing, None if missing in ("approved_plan", "assigned_ticket") else False)
    with pytest.raises(PermissionError):
        if missing == "start":
            c.api.operate(c.ref, SCOPE, ticket, APPLY)
        else:
            c.api.operate(c.ref, SCOPE, ticket, APPLY, start=True)
    h.approved_plan, h.assigned_ticket = ticket["plan"], ticket
    h.permitted = h.verified = True
    assert not c.ready().blockers
    c.spies["run"].assert_not_called()
    h.confirm.assert_not_called()
    h.execute.assert_not_called()


@pytest.mark.parametrize("consent", [True, False])
def test_only_permission_gate_can_run_explicit_start(eligible: Case, consent):
    c = eligible
    h = c.host
    ticket = h.assigned_ticket
    h.confirm.return_value = consent
    if consent:
        result = c.api.operate(c.ref, SCOPE, ticket, APPLY, start=True)
        assert result is h.execute.return_value
        h.execute.assert_called_once_with()
    else:
        with pytest.raises(PermissionError, match="Case approval denied"):
            c.api.operate(c.ref, SCOPE, ticket, APPLY, start=True)
        h.execute.assert_not_called()
    h.confirm.assert_called_once_with()
    gate = c.spies["run"]
    gate.assert_called_once_with(c.repo, c.db, session=h.context.session, ticket=ticket,
                                 operation=APPLY, confirm=h.confirm, execute=h.execute,
                                 verified=True)
    assert gate.call_args.kwargs["ticket"] is ticket
