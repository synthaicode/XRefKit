"""Desktop intake for one dedicated checkout and its private host database.

Use one connection per worker. The host enforces the reader deadline and
serializes context, policy and PM changes through confirmation and execution.
Only the host supplies the fixed reader, human decisions and operation runner.
"""

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from math import isfinite
from pathlib import Path
from secrets import token_urlsafe
from typing import Protocol

from . import desktop_continuity, desktop_permissions, impact_control, process, question_intake
from .question_intake import Candidate, Ref, Result

Ticket = dict[str, str]


@dataclass(frozen=True, slots=True)
class Context:
    repository: Path
    workspace: str
    copy: str
    caller: str
    session: str


@dataclass(frozen=True, slots=True)
class Assignment(Context):
    project: str
    question: str
    revision: int
    scope: str
    item: str
    attempt: int
    token: str
    expires_at: float


@dataclass(frozen=True, slots=True)
class Report:
    assignment: Assignment
    evidence: str
    completed_at: float


@dataclass(frozen=True, slots=True)
class Policy:
    ref: Ref
    scope: str
    actor: str
    decision: str
    decided_at: float


@dataclass(frozen=True, slots=True)
class Readiness:
    planning: bool
    dispatch: bool
    permission: bool
    blockers: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Usage:
    attempts_used: int
    execution_seconds: float
    external_outcome_known: bool


class Clock(Protocol):
    def now(self) -> float: ...


class TrustedHost(Protocol):
    context: Context
    allowed_projects: frozenset[str]
    required_items: tuple[str, ...]
    current_policy: Policy | None

    def decision_live(self, policy: Policy) -> bool: ...
    def assignment_current(self, assignment: Assignment) -> bool: ...
    def permit_read(self, assignment: Assignment) -> bool: ...
    def read(self, assignment: Assignment, deadline: float) -> Report | None: ...
    def plan_for(self, ref: Ref, scope: str) -> str | None: ...
    def ticket_for(self, ref: Ref, scope: str) -> Ticket | None: ...
    def permission_current(self, ticket: Ticket, operation: str) -> bool: ...
    def verify_apply(self, ticket: Ticket) -> bool: ...
    def confirm(self) -> bool: ...
    def execute(self) -> object: ...


def _text(value: object) -> bool:
    return type(value) is str and bool(value.strip())


def _valid_ref(ref: object) -> bool:
    return (type(ref) is tuple and len(ref) == 2 and _text(ref[0])
            and type(ref[1]) is int and ref[1] > 0)


def _same_reader(ctx: Context, fields: dict) -> bool:
    return (fields.get("repository") == str(ctx.repository)
            and fields.get("workspace") == ctx.workspace and fields.get("copy") == ctx.copy
            and fields.get("caller") == ctx.caller)


def _require(ok: bool) -> None:
    if not ok:
        raise PermissionError("Unavailable or stale Desktop assignment")


def _encode(value: Context) -> str:
    return json.dumps(asdict(value), default=str, sort_keys=True, allow_nan=False)


class TrustedStore:
    """Question UUIDs identify revisions within this host's private database."""

    def __init__(self, db: sqlite3.Connection):
        self.db = db
        db.execute("""CREATE TABLE IF NOT EXISTS desktop_selections(
            question TEXT, revision INTEGER, context TEXT, project TEXT,
            PRIMARY KEY(question, revision, context))""")
        db.execute("""CREATE TABLE IF NOT EXISTS desktop_reads(
            question TEXT, revision INTEGER, scope TEXT, item TEXT, attempt INTEGER,
            token TEXT UNIQUE, binding TEXT, information TEXT, expires REAL,
            claimed INTEGER DEFAULT 0, known INTEGER DEFAULT 0, seconds REAL DEFAULT 0,
            evidence TEXT, completed REAL, received REAL,
            PRIMARY KEY(question, revision, scope, item, attempt))""")

    @contextmanager
    def transaction(self, *, read_only: bool = False):
        # A savepoint inside a caller transaction could undo a spent claim.
        _require(not self.db.in_transaction)
        self.db.execute("BEGIN" if read_only else "BEGIN IMMEDIATE")
        try:
            yield
            self.db.execute("COMMIT")
        except BaseException:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            raise

    def usage(self, ref: Ref, scope: str, item: str) -> Usage:
        count, seconds, known = self.db.execute("""
            SELECT count(*), coalesce(sum(seconds), 0), coalesce(min(known), 1)
            FROM desktop_reads WHERE question=? AND revision=? AND scope=?
            AND item=? AND claimed=1""", (*ref, scope, item)).fetchone()
        return Usage(count, seconds, bool(known))

    def received_at(self, report: Report) -> float | None:
        row = self.db.execute("""
            SELECT received FROM desktop_reads WHERE token=? AND binding=? AND known=1
            AND evidence=? AND completed=?""",
            (report.assignment.token, _encode(report.assignment), report.evidence,
             report.completed_at)).fetchone()
        return row[0] if row else None

    def recorded_before(self, report: Report, decision: float) -> bool:
        received = self.received_at(report)
        return received is not None and received < decision

    def reports(self, ref: Ref, scope: str) -> tuple[Report, ...]:
        # A newer pending, failed or unknown attempt supersedes prior evidence.
        rows = self.db.execute("""
            SELECT binding, evidence, completed FROM desktop_reads AS r
            WHERE question=? AND revision=? AND scope=? AND evidence IS NOT NULL
            AND NOT EXISTS (SELECT 1 FROM desktop_reads AS n
                WHERE n.question=r.question AND n.revision=r.revision
                AND n.scope=r.scope AND n.item=r.item AND n.attempt>r.attempt)
            ORDER BY item""", (*ref, scope))
        reports = []
        for binding, evidence, completed in rows:
            fields = json.loads(binding)
            fields["repository"] = Path(fields["repository"])
            reports.append(Report(Assignment(**fields), evidence, completed))
        return tuple(reports)


class DesktopIntake:
    def __init__(self, host: TrustedHost, store: TrustedStore, clock: Clock):
        self.host, self.store, self.clock = host, store, clock
        self.db = store.db
        self._ready = None

    def _origin(self, ctx: Context, question: str) -> str | None:
        # Later selections grant session access only. They cannot change ownership.
        row = self.db.execute("""
            SELECT project, context FROM desktop_selections
            WHERE question=? AND revision=1 ORDER BY rowid LIMIT 1""", (question,)).fetchone()
        if row and row[0] in self.host.allowed_projects and _same_reader(ctx, json.loads(row[1])):
            return row[0]
        return None

    def _resume_head(self, ctx: Context, project: str, question: str) -> question_intake.Revision | None:
        history = question_intake.history(self.db, str(ctx.repository), question,
                                          project=project, allowed=self.host.allowed_projects)
        if not history:
            return None
        head = history[-1]
        rows = self.db.execute("""
            SELECT context FROM desktop_selections
            WHERE question=? AND revision=? AND project=?""", (question, head.version, project))
        if any(_same_reader(ctx, json.loads(row[0])) for row in rows):
            return head
        return None

    def resume_choices(self, project: str) -> tuple[tuple[Ref, str | None], ...]:
        with self.store.transaction(read_only=True):
            ctx = self.host.context
            if not _text(project) or project not in self.host.allowed_projects:
                return ()
            rows = self.db.execute("""
                SELECT DISTINCT question FROM desktop_selections
                WHERE project=? AND revision=1 ORDER BY question""", (project,))
            choices = []
            for (question,) in rows:
                if self._origin(ctx, question) != project:
                    continue
                head = self._resume_head(ctx, project, question)
                if head is not None:
                    choices.append(((question, head.version), head.candidate.goal))
            return tuple(choices)

    def confirm_resume(self, utterance: str, project: str, selected: Ref | None = None) -> dict:
        unavailable = {"status": "unavailable"}
        if not _text(utterance) or not _text(project):
            return unavailable
        if selected is None:
            choices = self.resume_choices(project)
            if not choices:
                return unavailable
            return dict(status="clarify", choices=choices,
                        prompt="再開する質問を候補から一つ選んでください。")
        if not _valid_ref(selected):
            return unavailable
        candidate = Candidate("resume", "resume", project, *selected)
        result, = self.receive(utterance, (candidate,), selected=selected)
        if result.status == "resumed":
            return dict(status="resumed", ref=selected)
        return unavailable

    def _target_allowed(self, ctx: Context, item: Candidate, selected: Ref | None) -> bool:
        if item.kind not in ("resume", "correct", "child"):
            return True
        if not _valid_ref(selected) or selected != (item.question, item.expected):
            return False
        project = self._origin(ctx, item.question)
        if project is None or item.project not in (None, project):
            return False
        # Corrections and branches retain question_intake's replay and stale results.
        if item.kind != "resume":
            return True
        head = self._resume_head(ctx, project, item.question)
        return head is not None and head.version == item.expected

    def receive(self, utterance: str, candidates: tuple[Candidate, ...], *,
                selected: Ref | None) -> tuple[Result, ...]:
        with self.store.transaction():
            ctx = self.host.context
            if not all(self._target_allowed(ctx, c, selected) for c in candidates):
                return tuple(Result(c.segment, "unavailable", None) for c in candidates)
            results = question_intake.intake(
                self.db, str(ctx.repository), ctx.session, utterance, candidates,
                allowed=self.host.allowed_projects)
            for result in results:
                rev = result.revision
                if rev is not None:
                    self.db.execute("INSERT OR IGNORE INTO desktop_selections VALUES(?,?,?,?)",
                                    (rev.question, rev.version, _encode(ctx), rev.project))
            return results

    def _project(self, ctx: Context, ref: Ref, scope: str) -> str:
        _require(ctx == self.host.context and _text(scope) and type(ref[1]) is int)
        row = self.db.execute("""
            SELECT project FROM desktop_selections
            WHERE question=? AND revision=? AND context=?""", (*ref, _encode(ctx))).fetchone()
        _require(row is not None)
        history = question_intake.history(self.db, str(ctx.repository), ref[0],
                                          project=row[0], allowed=self.host.allowed_projects)
        _require(bool(history) and history[-1].version == ref[1])
        return row[0]

    def investigation_summary(self, ref: Ref, scope: str, item: str) -> dict[str, object]:
        """Show claimed attempts and missing latest reports without exposing assignments."""
        with self.store.transaction(read_only=True):
            ctx = self.host.context
            project = self._project(ctx, ref, scope)
            required = self.host.required_items
            _require(_text(item) and item in required)
            rows = self.db.execute("""
                SELECT attempt, information, seconds, evidence, completed, binding
                FROM desktop_reads WHERE question=? AND revision=? AND scope=?
                AND item=? AND claimed=1 ORDER BY attempt""", (*ref, scope, item))
            attempts = []
            for number, information, seconds, evidence, completed, binding in rows:
                # Explicit reselection may change the session, but not the reader's identity.
                fields = json.loads(binding)
                _require(fields["project"] == project and _same_reader(ctx, fields))
                attempts.append(dict(attempt=number, information=information, seconds=seconds,
                                     evidence=evidence, completed_at=completed))

            usage = self.store.usage(ref, scope, item)
            reason = None
            if not usage.external_outcome_known:
                reason = "unknown_outcome"
            elif not impact_control.remaining_execution_seconds(usage.execution_seconds):
                reason = "execution_time_limit"
            elif not impact_control.can_investigate(
                    usage.attempts_used, usage.execution_seconds, True, True, False):
                reason = "attempt_limit"
            reported = {r.assignment.item for r in self.store.reports(ref, scope)}
            return dict(attempts=tuple(attempts), stop_reason=reason,
                        outstanding=tuple(i for i in required if i not in reported))

    def issue(self, ref: Ref, scope: str, item: str, information: str) -> Assignment:
        with self.store.transaction():
            ctx = self.host.context
            project = self._project(ctx, ref, scope)
            _require(_text(item) and item in self.host.required_items and _text(information))
            key = (*ref, scope, item)
            now = self.clock.now()
            self.db.execute("""DELETE FROM desktop_reads WHERE question=? AND revision=?
                AND scope=? AND item=? AND claimed=0 AND expires<=?""", (*key, now))
            conflict = self.db.execute("""SELECT 1 FROM desktop_reads WHERE question=?
                AND revision=? AND scope=? AND item=? AND (claimed=0 OR information=?)""",
                (*key, information.strip())).fetchone()
            usage = self.store.usage(ref, scope, item)
            _require(conflict is None and impact_control.can_investigate(
                usage.attempts_used, usage.execution_seconds, True,
                usage.external_outcome_known, False))
            remaining = impact_control.remaining_execution_seconds(usage.execution_seconds)
            a = Assignment(**asdict(ctx), project=project, question=ref[0], revision=ref[1],
                           scope=scope, item=item, attempt=usage.attempts_used + 1,
                           token=token_urlsafe(), expires_at=now + remaining)
            self.db.execute("""INSERT INTO desktop_reads
                (question, revision, scope, item, attempt, token, binding, information, expires)
                VALUES(?,?,?,?,?,?,?,?,?)""",
                (*key, a.attempt, a.token, _encode(a), information.strip(), a.expires_at))
            return a

    def _claim(self, a: Assignment) -> float:
        with self.store.transaction():
            ctx = self.host.context
            ref = (a.question, a.revision)
            _require(self._project(ctx, ref, a.scope) == a.project
                     and a.item in self.host.required_items
                     and Context(a.repository, a.workspace, a.copy, a.caller, a.session) == ctx)
            usage = self.store.usage(ref, a.scope, a.item)
            _require(a.attempt == usage.attempts_used + 1 and impact_control.can_investigate(
                usage.attempts_used, usage.execution_seconds, True,
                usage.external_outcome_known, False))
            changed = self.db.execute("""UPDATE desktop_reads SET claimed=1
                WHERE token=? AND binding=? AND claimed=0 AND expires>?""",
                (a.token, _encode(a), self.clock.now()))
            _require(changed.rowcount == 1 and self.host.assignment_current(a) is True
                     and self.host.permit_read(a) is True and self.host.context == ctx
                     and self.clock.now() < a.expires_at)
            return impact_control.remaining_execution_seconds(usage.execution_seconds)

    def investigate(self, assignment: Assignment) -> Report:
        a = assignment
        _require(type(a) is Assignment)
        remaining = self._claim(a)
        # The committed default is unknown. Even process loss cannot enable retry.
        start = self.clock.now()
        deadline = min(a.expires_at, start + remaining)
        known = False
        valid = None
        try:
            _require(start < deadline)
            report = self.host.read(a, deadline)
            end = self.clock.now()
            if report is None:
                raise RuntimeError("Unknown investigation outcome")
            known = type(report) is Report and report.assignment == a and end >= start
            if end > deadline:
                raise TimeoutError("Investigation deadline exceeded")
            if not (known and _text(report.evidence)
                    and type(report.completed_at) in (int, float)
                    and start <= report.completed_at <= end):
                raise ValueError("Invalid investigation report")
            valid = report
            return report
        finally:
            received = self.clock.now()
            elapsed = received - start
            _require(isfinite(elapsed) and elapsed >= 0)
            with self.store.transaction():
                self.db.execute("""UPDATE desktop_reads SET seconds=?, known=?,
                    evidence=?, completed=?, received=? WHERE token=?""",
                    (elapsed, known, valid.evidence if valid else None,
                     valid.completed_at if valid else None, received, a.token))

    def _planning_blocker(self, ctx: Context, project: str, ref: Ref, scope: str,
                          policy: Policy | None) -> str | None:
        required = self.host.required_items
        reports = self.store.reports(ref, scope)
        if not required or len(required) != len(set(required)):
            return "repair_reports"
        receipts = {}
        for report in reports:
            if type(report) is not Report or type(report.assignment) is not Assignment:
                return "repair_reports"
            a = report.assignment
            if not (a.item in required and a.item not in receipts
                    and (a.question, a.revision) == ref and a.scope == scope
                    and a.project == project and a.repository == ctx.repository
                    and a.workspace == ctx.workspace and a.copy == ctx.copy
                    and a.caller == ctx.caller and _text(report.evidence)):
                return "repair_reports"
            received = self.store.received_at(report)
            if received is None or not isfinite(received):
                return "repair_reports"
            receipts[a.item] = received
        for item in required:
            if item not in receipts:
                return f"collect_report:{item}"
        if not (type(policy) is Policy and policy.ref == ref and policy.scope == scope
                and _text(policy.actor) and policy.decision == "proceed"
                and type(policy.decided_at) in (int, float)
                and policy.decided_at <= self.clock.now()
                and self.host.current_policy == policy and self.host.decision_live(policy) is True):
            return "obtain_decision"
        if policy.decided_at <= max(receipts.values()):
            return "renew_decision_after_reports"
        return None

    def _dispatch(self, ctx: Context, project: str, scope: str,
                  plan: str | None, ticket: Ticket | None) -> bool:
        if not (_text(plan) and type(ticket) is dict and ticket.get("plan") == plan
                and ticket.get("project") == project
                and all(type(v) is str for v in ticket.values())):
            return False
        try:
            root = desktop_continuity.active(ctx.repository, ticket)
            turn = self.db.execute("""SELECT run, revision, session FROM project_turns
                WHERE project=? ORDER BY rowid DESC LIMIT 1""", (project,)).fetchone()
            return (turn is not None and tuple(turn) == (ticket["run"], plan, ctx.session)
                    and process.current(root)["plan"]["requirements"][-1]["text"] == scope)
        except (ValueError, KeyError, IndexError, TypeError, OSError, sqlite3.OperationalError):
            return False

    def _check(self, ctx: Context, ref: Ref, scope: str, policy: Policy | None,
               operation: str) -> tuple[Readiness, Ticket | None]:
        try:
            project = self._project(ctx, ref, scope)
        except PermissionError:
            return Readiness(False, False, False, ("unavailable",)), None
        blocker = self._planning_blocker(ctx, project, ref, scope, policy)
        if blocker:
            return Readiness(False, False, False, (blocker,)), None
        host = self.host
        plan = host.plan_for(ref, scope)
        if not _text(plan):
            return Readiness(True, False, False, ("approve_plan",)), None
        ticket = host.ticket_for(ref, scope)
        if not self._dispatch(ctx, project, scope, plan, ticket):
            return Readiness(True, False, False, ("assign_dispatch",)), None
        if not (operation in ("investigate", "edit", "test", "apply_local")
                and host.permission_current(ticket, operation) is True):
            return Readiness(True, True, False, ("request_permission",)), None
        if operation == "apply_local" and host.verify_apply(ticket) is not True:
            return Readiness(True, True, False, ("verify_apply",)), None
        return Readiness(True, True, True, ()), ticket.copy()

    def readiness(self, ref: Ref, scope: str, policy: Policy | None,
                  operation: str) -> Readiness:
        self._ready = None
        ctx = self.host.context
        state, ticket = self._check(ctx, ref, scope, policy, operation)
        if ticket is not None:
            self._ready = (ctx, ref, scope, policy, operation, ticket)
        return state

    def operate(self, ref: Ref, scope: str, ticket: Ticket, operation: str, *,
                start: bool = False, reservation=None) -> object:
        host = self.host
        ctx, policy = host.context, host.current_policy
        _require(start is True and type(ticket) is dict
                 and self._ready == (ctx, ref, scope, policy, operation, ticket))
        _, current = self._check(ctx, ref, scope, policy, operation)
        _require(current == ticket and ctx == host.context and policy == host.current_policy
                 and host.decision_live(policy) is True)
        self._ready = None
        return desktop_permissions.run(
            ctx.repository, self.db, session=ctx.session, ticket=ticket,
            operation=operation, confirm=host.confirm, execute=host.execute,
            verified=operation == "apply_local",
            **({"reservation": reservation} if reservation is not None else {}))
