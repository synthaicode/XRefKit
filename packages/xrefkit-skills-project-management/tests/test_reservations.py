"""W6 host contract. Run from PM with source importable, offline.

Binding is a dict. live(binding) returns current pins plus host observation
(changes or None), rechecked and permitted. inspect() returns repository rows
with active Resource objects in scopes, even for unresolved executions.
Receipt binds the two durable IDs and dispatch_id. Amendments are approved
Change objects and notifications are delivered owner IDs.
"""

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import closing, contextmanager, suppress
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
import socket
import sqlite3
from threading import Barrier, Event
from uuid import uuid4

import pytest

from xrefkit_skills_project_management import (
    desktop_continuity, desktop_permissions, process, process_blocks,
    request_ledger as ledger, reservations, role_process,
)
from .test_desktop_permissions import intake
from .test_role_process import DAY, Host, Interrupted, approved, events, ref, reopen


X = ledger.Resource("file", "shared")
Y = ledger.Resource("file", "extra")
DENIED = (ValueError, PermissionError)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def deny(*args, **kwargs):
        pytest.fail("unexpected network access")

    monkeypatch.setattr(socket, "getaddrinfo", deny)
    for name in ("connect", "connect_ex", "bind", "sendto"):
        monkeypatch.setattr(socket.socket, name, deny)


def digest(text):
    return sha256(text.encode()).hexdigest()


def request(name, *writes, reads=(), effect="write", missing=()):
    return ledger.Request(name, "owner-" + name, ("verified",), reads,
                          tuple(ledger.Change(r, effect) for r in writes), missing)


def connect(tmp):
    # process_blocks hands off to a runner thread after the start gate.
    return closing(sqlite3.connect(tmp / "host.db", check_same_thread=False))


def seed(tmp, left, right=None, repo="R"):
    if right is None:
        right = request("control-" + left.id, ledger.Resource("file", "other-" + left.id))
    with connect(tmp) as db:
        a, b = [ledger.save(db, repo, r, expected=0).ref for r in (left, right)]
        evidence = ledger.analyze(db, repo, a, b)
        ledger.deliver(db, repo, evidence)
        return evidence


class Project(Host):
    def template(self, envelope):
        return dict(super().template(envelope), project=self.root.name)


class Job:
    def __init__(self, tmp, req, *, repo="R", phase="publish", desktop=False):
        self.tmp, self.req, self.repo = tmp, req, repo
        self.root = tmp / ("p" + uuid4().hex[:8])
        self.root.mkdir()
        self.now = 1000
        self.log = self.root / "sends"
        ticket = None
        if desktop:
            (self.root / "work").mkdir()
            (self.root / "rules.txt").write_text("Record evidence.", encoding="utf-8")
            self.session = str(uuid4())
            with connect(tmp) as db:
                ticket = intake(self.root, db, self.session)
                desktop_continuity.active(self.root, ticket)
            project, task = ticket["project"], ticket["task"]
            plan, evidence = ticket["plan"], ticket["history"]
            authority, operation = self.session, "edit"
        else:
            self.host = Project(self.root)
            self.client, self.issue = approved(self.host)
            authority = self.host.grant(self.issue, "start", "s1")
            project, task = self.root.name, ref()
            plan, evidence = self.issue.plan_hash, self.issue.digest
            operation = "start"
        self.binding = dict(request=(req.id, 1), project=project, task=task, phase=phase,
                            plan_hash=plan, evidence_digest=evidence, input_hash=digest(req.id),
                            owner=req.owner, authority=authority, operation=operation,
                            ticket=ticket, ledger_version=1, baseline=digest("before"))
        self.current = dict(deepcopy(self.binding), permitted=True, rechecked=False, changes=None)

    @contextmanager
    def service(self):
        with connect(self.tmp) as db:
            yield reservations.Service(db, self.repo, lambda binding: deepcopy(self.current),
                                       lambda: self.now)

    def rows(self):
        with self.service() as service:
            return list(service.inspect())

    def row(self):
        row, = [r for r in self.rows() if r["dispatch_id"] == self.dispatch()]
        assert row["reservationID"] and row["executionID"]
        return row

    def dispatch(self):
        if self.binding["ticket"]:
            return self.binding["ticket"]["dispatch"]
        event, = events(self.root, "dispatch")
        return process._hash(process._bytes(event))

    def sent(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def send(self, dispatch):
        with self.log.open("a") as stream:
            print(dispatch, file=stream)

    def start(self, pause=None, legacy=False, service=None):
        if service is None and not legacy:
            with self.service() as service:
                return self.start(pause, service=service)

        def runner(message):
            key = message["dispatch_id"]
            self.send(key)
            if pause:
                pause()
            return dict(dispatch_id=key, status="blocked", reason="handoff", evidence_refs=[key])

        options = {} if legacy else dict(reservation=(service, deepcopy(self.binding)))
        return self.client.start(self.issue, ref(), "s1", DAY, runner, **options)

    def desktop(self, *, legacy=False, **overrides):
        def execute():
            self.send(self.dispatch())
            self.current["changes"] = () if self.binding["phase"] == "draft" else self.req.changes
            return "executed"

        with self.service() as service, connect(self.tmp) as db:
            options = dict(session=self.session, ticket=self.binding["ticket"].copy(),
                           operation="edit", confirm=lambda: True, execute=execute)
            if not legacy:
                options["reservation"] = service, deepcopy(self.binding)
            return desktop_permissions.run(self.root, db, **{**options, **overrides})

    def reconcile(self, **updates):
        row = self.row()
        receipt = {k: row[k] for k in ("reservationID", "executionID", "dispatch_id")}
        args = dict(receipt=receipt, changes=self.current["changes"], baseline=digest("after"),
                    amendments=(), notifications=())
        with self.service() as service:
            service.reconcile(row["executionID"], **{**args, **updates})


@pytest.mark.parametrize("legacy", [False, True])
def test_start_controls(tmp_path, legacy):
    req = request("one", X)
    seed(tmp_path, req)
    role = Job(tmp_path, req)
    role.start(legacy=legacy)
    assert role.sent() == [role.dispatch()]
    assert len(events(role.root, "task_result")) == 1
    desktop = Job(tmp_path, req, desktop=True)
    if legacy:
        assert desktop.desktop(legacy=True) == "executed"
        assert desktop.sent() == [desktop.dispatch()]
        assert not role.rows()
    else:
        assert set(role.row()["scopes"]) == {X}
        with pytest.raises(DENIED):
            desktop.desktop()
        assert not desktop.sent()


def at_reserve(monkeypatch, action):
    original = role_process._gated

    def wrap(gate, method, *args, **kwargs):
        def intercept(*a, **kw):
            if kw.get("reserve"):
                action()
            return gate(*a, **kw)
        return original(intercept, method, *args, **kwargs)

    monkeypatch.setattr(role_process, "_gated", wrap)


@pytest.mark.parametrize("late", [False, True])
@pytest.mark.parametrize("field", [
    "head", "request", "project", "task", "phase", "plan_hash", "evidence_digest",
    "input_hash", "owner", "authority", "operation", "ledger_version", "permitted", "grant",
])
def test_live_fence(tmp_path, monkeypatch, field, late):
    req = request("one", X)
    seed(tmp_path, req)
    job = Job(tmp_path, req)
    hit = []

    def change():
        hit.append(field)
        if field == "head":
            with connect(tmp_path) as db:
                ledger.save(db, "R", replace(req, criteria=("new",)), expected=1)
        elif field == "grant":
            job.host.allowed.remove("s1")
        else:
            values = dict(request=("one", 2), task=ref("build"), phase="draft",
                          ledger_version=2, permitted=False)
            job.current[field] = values.get(field, digest("changed"))

    if late:
        original = process_blocks._run

        def run(*args, **kwargs):
            assert set(job.row()["scopes"]) == {X}
            change()
            return original(*args, **kwargs)

        monkeypatch.setattr(process_blocks, "_run", run)
    else:
        at_reserve(monkeypatch, change)
    with suppress(*DENIED):
        job.start()
    assert hit == [field] and not job.sent()
    if late:
        assert job.row()["state"] == "before_send"
        assert set(job.row()["scopes"]) == {X}
    else:
        assert not events(job.root, "dispatch") and not job.rows()


@pytest.mark.parametrize("fault", [
    "revoke", "substitute", "apply_local", "operation", "stale", "live_ticket",
])
def test_desktop_confirmation(tmp_path, fault):
    req = request("one", X)
    seed(tmp_path, req)
    job = Job(tmp_path, req, desktop=True)
    ticket = job.binding["ticket"]
    options = {}
    if fault == "substitute":
        with connect(tmp_path) as db:
            options["ticket"] = intake(job.root, db, job.session, "Another project")
            desktop_continuity.active(job.root, options["ticket"])
            desktop_continuity.active(job.root, ticket)
    elif fault == "apply_local":
        job.binding["operation"] = job.current["operation"] = options["operation"] = fault
    elif fault == "operation":
        options["operation"] = "test"
    else:
        confirmed = []

        def confirm():
            confirmed.append(True)
            if fault == "revoke":
                with connect(tmp_path) as db:
                    desktop_permissions.revoke(job.root, db, session=job.session,
                                               project=ticket["project"])
            elif fault == "live_ticket":
                job.current["ticket"]["pm"] = str(uuid4())
            else:
                job.current["permitted"] = False
            return True
        options["confirm"] = confirm
    with pytest.raises(DENIED):
        job.desktop(**options)
    if "confirm" in options:
        assert confirmed == [True]
    assert not job.sent() and not job.rows()


@pytest.mark.parametrize("kind", ["file", "capability"])
def test_atomic_across_clones(tmp_path, kind, monkeypatch):
    shared = ledger.Resource(kind, "shared")
    private = [ledger.Resource("file", name) for name in ("A", "B")]
    pair = [request(r.key, r, shared) for r in private]
    # Independent admission evidence. The active reservation arbitrates overlap.
    for req in pair:
        seed(tmp_path, req)
    jobs = [Job(tmp_path, req) for req in pair]
    barrier, entered, release = Barrier(2), Event(), Event()

    def pause():
        entered.set()
        assert release.wait(30)

    def race(job):
        try:
            job.start(pause)
        except DENIED:
            return job

    with ThreadPoolExecutor(2) as pool:
        try:
            with monkeypatch.context() as patch:
                at_reserve(patch, lambda: barrier.wait(10))
                futures = [pool.submit(race, j) for j in jobs]
                assert entered.wait(12)
                finished, pending = wait(futures, timeout=10, return_when=FIRST_COMPLETED)
                assert len(pending) == 1
                loser = finished.pop().result()
            winner, = [j for j in jobs if j.sent()]
            assert not loser.sent() and not events(loser.root, "dispatch")
            assert winner.rows() == [winner.row()]
            assert set(winner.row()["scopes"]) == {shared, private[jobs.index(winner)]}
            for repo, req in [("R", request("free", private[jobs.index(loser)])),
                              ("S", winner.req)]:
                seed(tmp_path, req, repo=repo)
                independent = Job(tmp_path, req, repo=repo)
                independent.start()
                assert independent.sent() == [independent.dispatch()]
        finally:
            release.set()
        for future in futures:
            future.result()
    assert winner.sent() == [winner.dispatch()] and not loser.sent()


@pytest.mark.parametrize("effect", ["write", "remove"])
def test_draft_and_publish_order(tmp_path, effect):
    writer = request("writer", X, effect=effect)
    reader = request("reader", Y, reads=(X,))
    evidence = seed(tmp_path, writer, reader)
    first, second = (reader, writer) if effect == "remove" else (writer, reader)
    assert (evidence.draft, evidence.publish) == ("allowed", "dependent")
    assert evidence.order == ((first.id, 1), (second.id, 1))
    lead = Job(tmp_path, first, desktop=True)
    draft = Job(tmp_path, second, phase="draft", desktop=True)
    publish = Job(tmp_path, second, desktop=True)
    assert lead.desktop() == "executed"
    assert draft.desktop() == "executed"
    draft.current["rechecked"] = True
    draft.reconcile()
    with pytest.raises(DENIED):
        publish.desktop()
    lead.current["rechecked"] = True
    lead.reconcile()
    with pytest.raises(DENIED):
        publish.desktop()
    assert not publish.sent()
    publish.current["rechecked"] = True
    assert publish.desktop() == "executed"
    assert publish.sent() == [publish.dispatch()]


def test_incomplete_scope(tmp_path):
    req = request("gap", X, missing=("reads",))
    assert seed(tmp_path, req).draft == "hold"
    job = Job(tmp_path, req, phase="draft")
    with pytest.raises(DENIED):
        job.start()
    assert not job.sent() and not job.rows() and not events(job.root, "dispatch")


def test_failed_commit(tmp_path, monkeypatch):
    req = request("one", X, Y)
    seed(tmp_path, req)
    job = Job(tmp_path, req)
    refused = []
    writes = []

    def authorizer(code, op, name, schema, source):
        if code in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE) and op != "sqlite_master":
            writes.append(op)
        if writes and code == sqlite3.SQLITE_TRANSACTION and op == "COMMIT":
            refused.append(op)
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    with connect(tmp_path) as db:
        service = reservations.Service(db, "R", lambda b: deepcopy(job.current), lambda: job.now)
        with monkeypatch.context() as patch:
            at_reserve(patch, lambda: db.set_authorizer(authorizer))
            with pytest.raises((*DENIED, sqlite3.DatabaseError)):
                job.start(service=service)
    assert writes and refused and not job.sent() and not job.rows()
    assert not events(job.root, "dispatch")
    job.start()
    assert job.sent() == [job.dispatch()]


@pytest.mark.parametrize("point", ["before_send", "after_send", "before_save"])
def test_restart(tmp_path, monkeypatch, point):
    req = request("one", X, Y)
    seed(tmp_path, req)
    job = Job(tmp_path, req)

    def interrupt(*args, **kwargs):
        raise Interrupted()

    with monkeypatch.context() as patch, pytest.raises(Interrupted):
        if point == "before_send":
            patch.setattr(process_blocks, "_run", interrupt)
        elif point == "before_save":
            original = process.record

            def record(root, operation, *args, **kwargs):
                if operation == "task_result":
                    interrupt()
                return original(root, operation, *args, **kwargs)

            patch.setattr(process, "record", record)
        job.start(interrupt if point == "after_send" else None)

    expected = [] if point == "before_send" else [job.dispatch()]
    saved = job.row()
    assert saved["state"] == ("before_send" if not expected else "unknown")
    assert not events(job.root, "task_result")
    other = request("competing", Y)
    seed(tmp_path, other)
    probe = Job(tmp_path, other)
    for fault in ("restart", "expiry", "revoked", "stale"):
        if fault == "expiry":
            job.now = probe.now = 10**10
        if fault == "revoked":
            job.host.allowed.remove("s1")
        if fault == "stale":
            job.host.allowed.append("s1")
            job.current["evidence_digest"] = digest("new")
        job.client, job.issue = reopen(job.host, job.issue)
        with suppress(*DENIED):
            job.start()
        with pytest.raises(DENIED):
            probe.start()
        assert not probe.sent() and not events(probe.root, "dispatch")
        assert job.sent() == expected
        row = job.row()
        assert set(row["scopes"]) == {X, Y}
        for key in ("reservationID", "executionID", "dispatch_id", "state"):
            assert row[key] == saved[key]


@pytest.mark.parametrize("missing", [True, False])
def test_observation_and_reconciliation(tmp_path, missing):
    req = request("one", X)
    affected = request("consumer", reads=(X, Y))
    seed(tmp_path, req, affected)
    job = Job(tmp_path, req, desktop=True)
    extra = ledger.Change(Y, "write")
    actual = (*req.changes, extra)

    def execute():
        job.send(job.dispatch())
        if not missing:
            job.current["changes"] = actual
        return "executed"

    assert job.desktop(execute=execute) == "executed"
    pending = job.row()
    assert pending["state"] == "recheck_required"
    assert affected.owner in pending["notifications"]
    assert job.row() == pending
    assert X in pending["scopes"]
    with suppress(*DENIED):
        job.desktop(execute=execute)
    assert job.sent() == [job.dispatch()]
    assert job.row() == pending
    proof = dict(amendments=(extra,), notifications=tuple(pending["notifications"]))
    if missing:
        with pytest.raises(DENIED):
            job.reconcile(**proof, changes=actual)
    job.current["changes"] = actual
    with pytest.raises(DENIED):
        job.reconcile(**proof)
    job.current["rechecked"] = True
    receipt = {k: pending[k] for k in ("reservationID", "executionID", "dispatch_id")}
    for bad in (dict(receipt=None), dict(receipt=dict(receipt, dispatch_id="other")),
                dict(changes=None), dict(changes=req.changes), dict(baseline=None),
                dict(baseline=job.binding["baseline"]), dict(amendments=()),
                dict(notifications=())):
        with pytest.raises(DENIED):
            job.reconcile(**{**proof, **bad})
        assert X in job.row()["scopes"]
        assert job.row()["state"] == "recheck_required"

    probe = request("probe", X)
    seed(tmp_path, probe)
    competitor = Job(tmp_path, probe)
    with pytest.raises(DENIED):
        competitor.start()
    assert not competitor.sent() and not events(competitor.root, "dispatch")
    job.reconcile(**proof)
    completed = job.row()
    assert completed["state"] == "verified_completed" and not completed["scopes"]
    competitor.start()
    assert competitor.sent() == [competitor.dispatch()]
    job.reconcile(**proof)
    assert job.row() == completed and len(job.rows()) == 2
    assert set(competitor.row()["scopes"]) == {X}
    assert job.sent() == [job.dispatch()]
