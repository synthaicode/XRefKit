"""Proposed offline managed API, with one witness file per repository.

Managed(root, SQLiteWitness(path), adapter, *, checkpoint=None).provision(db, repo)
explicitly enrolls a seeded ledger once. Service(..., managed=...) only opens
an enrolled pair and validates it before use. SQLiteWitness.generation() and
audit() read the durable integer and retirement dicts independently of host.db.
All witness operations close their own connections.

Managed retire_unsent(execution, *, receipt, reason, authorization) calls
adapter.verify(authorization, scope, now) with the exact dict built in grant().
The adapter authenticates scope, expiry and single use. Service enforces roles,
distinct principals and proof, and records the authenticated result externally.
Legacy actor alone raises PermissionError. checkpoint(name) runs immediately
before each actual store commit and around audit insertion, inside the failure
boundary. A split commit must fence future opens even after process restart.
"""

from contextlib import closing, contextmanager
from copy import deepcopy
import multiprocessing
import sqlite3

import pytest

from xrefkit_skills_project_management import reservations
from xrefkit_skills_project_management.managed import Managed, SQLiteWitness
from .test_reservations import Job, X, connect, offline as offline, request, seed
from .test_w8_fix_r import bind
from .test_w8_fix_u import IDS, reserve


REASON = "cancelled before dispatch"
PRINCIPALS = dict(requester="pat", requester_role="PM", approver="lee",
                  approver_role="ops", executor="sam", no_send_proof="outbox-empty-17")


class Adapter:
    def __init__(self):
        self.pending = {}
        self.calls = []

    def verify(self, authorization, scope, now):
        self.calls.append((authorization, deepcopy(scope), now))
        record = self.pending.pop(authorization, None)
        if record is None:
            raise PermissionError("invalid or spent")
        expected, expires, identities = record
        if scope != expected or now >= expires:
            raise PermissionError("wrong scope or expired")
        return deepcopy(identities)


class ManagedJob(Job):
    checkpoint = None

    @property
    def witness(self):
        return SQLiteWitness(self.tmp / "witness.db")

    def control(self):
        return Managed(self.root, self.witness, self.adapter, checkpoint=self.checkpoint)

    @contextmanager
    def service(self):
        with connect(self.tmp) as db:
            yield reservations.Service(db, self.repo, lambda _: deepcopy(self.current),
                                       lambda: self.now, managed=self.control())


def enrolled(tmp):
    req = request("publisher", X)
    seed(tmp, req)
    job = ManagedJob(tmp, req)
    job.adapter = Adapter()
    with connect(tmp) as db:
        job.control().provision(db, job.repo)
    return bind(job)


@pytest.fixture
def job(tmp_path):
    return enrolled(tmp_path)


def token(job):
    with connect(job.tmp) as db:
        value, = db.execute("SELECT token FROM pm_reservation_identity WHERE singleton=1").fetchone()
        assert value
        return value


def backup(source, destination):
    with closing(sqlite3.connect(source)) as src, closing(sqlite3.connect(destination)) as dst:
        src.backup(dst)


def dump(path):
    assert path.is_file()
    with closing(sqlite3.connect(path)) as db:
        return tuple(db.iterdump())


def snapshot(job):
    return dump(job.tmp / "host.db"), dump(job.tmp / "witness.db"), job.sent()


def grant(job, row, reason=REASON, **claims):
    receipt = {key: row[key] for key in IDS}
    scope = dict(root=str(job.root.resolve()), repo=job.repo, token=token(job),
                 generation=job.witness.generation(), action="retire_unsent",
                 reason=reason, receipt=receipt.copy())
    authorization = object()
    job.adapter.pending[authorization] = scope, job.now + 10, dict(PRINCIPALS, **claims)
    return dict(receipt=receipt, reason=reason, authorization=authorization)


def send_gate(job, row):
    with job.service() as service:
        service.sending(row["executionID"], row["dispatch_id"], lambda: True)


def stopped(job, unknown=False):
    row = reserve(job)
    if unknown:
        send_gate(job, row)
    with job.service() as service:
        service.stop_new()
    job.now += 20
    return row


def retire(job, row, args):
    with job.service() as service:
        service.retire_unsent(row["executionID"], **args)


def probe(tmp, root, repo, now, expected):
    # Spawn receives paths and scalars only. No inherited service or open DB.
    try:
        with connect(tmp) as db:
            control = Managed(root, SQLiteWitness(tmp / "witness.db"), Adapter())
            service = reservations.Service(db, repo, lambda _: {}, lambda: now, managed=control)
            reservations.require_service(root, service)
            list(service.inspect())
    except PermissionError as exc:
        assert expected != "current", str(exc)
        if expected == "rollback":
            assert "rollback" in str(exc).lower()
    else:
        assert expected == "current", "unsafe pair accepted"


def restart(job, expected):
    child = multiprocessing.get_context("spawn").Process(
        target=probe, args=(job.tmp, job.root, job.repo, job.now, expected))
    child.start()
    try:
        child.join(30)
        assert child.exitcode == 0
    finally:
        if child.is_alive():
            child.terminate()
            child.join()
        child.close()


def prepare(job, action):
    if action in ("stop_new", "enter_serial"):
        if action == "enter_serial":
            row = stopped(job)
            retire(job, row, grant(job, row))

        def change_mode():
            with job.service() as service:
                getattr(service, action)()
        return change_mode
    if action == "reserve":
        return lambda: reserve(job)
    if action == "retire_unsent":
        row = stopped(job)
        args = grant(job, row)
        return lambda: retire(job, row, args)
    row = reserve(job)
    if action == "sending":
        return lambda: send_gate(job, row)
    send_gate(job, row)
    if action == "observe":
        assert job.current["changes"] is None

        def observe():
            with job.service() as service:
                service.observe(row["executionID"])
        return observe
    assert action == "reconcile"
    # reserve() uses a synthetic dispatch without a role-process event.
    job.dispatch = lambda: row["dispatch_id"]
    job.current.update(changes=job.req.changes, rechecked=True)
    return job.reconcile


@pytest.mark.parametrize("action,result", [
    ("stop_new", "stopped"), ("reserve", "before_send"), ("sending", "unknown"),
    ("observe", "recheck_required"), ("reconcile", "verified_completed"),
    ("retire_unsent", "retired_unsent"), ("enter_serial", "serial"),
])
def test_same_token_restore(job, action, result):
    transition = prepare(job, action)
    ledger = job.tmp / "host.db"
    saved = job.tmp / "before.db"
    identity = token(job)
    generation = job.witness.generation()
    backup(ledger, saved)
    transition()
    assert job.witness.generation() > generation
    assert token(job) == identity
    if result in ("stopped", "serial"):
        with connect(job.tmp) as db:
            assert db.execute("SELECT mode FROM pm_reservation_policy WHERE repo=?",
                              (job.repo,)).fetchone() == (result,)
    else:
        row, = job.rows()
        assert row["state"] == result
        if result in ("retired_unsent", "verified_completed"):
            assert not row["scopes"]
        else:
            assert set(row["scopes"]) == {X}
    assert job.sent() == []
    restart(job, "current")
    backup(saved, ledger)
    assert token(job) == identity
    assert dump(ledger) == dump(saved)
    before = snapshot(job)
    restart(job, "rollback")
    with pytest.raises(PermissionError, match="(?i)rollback"):
        job.start()
    assert snapshot(job) == before
    assert not job.sent()
    if action == "retire_unsent":
        audit, = job.witness.audit()
        expected = dict(PRINCIPALS, reason=REASON, time=job.now,
                        **{key: row[key] for key in IDS})
        assert {key: audit[key] for key in expected} == expected


@pytest.mark.parametrize("substitute", [False, True])
def test_witness_required(job, substitute):
    path = job.tmp / "witness.db"
    path.rename(job.tmp / "original.db")
    if substitute:
        other = job.tmp / "other"
        other.mkdir()
        enrolled(other)
        backup(other / "witness.db", path)
    before = dump(job.tmp / "host.db"), dump(path) if substitute else None
    restart(job, "denied")
    assert path.exists() == substitute
    assert before == (dump(job.tmp / "host.db"), dump(path) if substitute else None)
    assert not job.sent()


def test_no_plain_reopen(job):
    before = snapshot(job)
    with connect(job.tmp) as db, pytest.raises(PermissionError):
        reservations.Service(db, job.repo, lambda _: {}, lambda: job.now)
    assert snapshot(job) == before


def test_root_rejects_plain_replacement(job):
    child = job.root / "child"
    child.mkdir()
    with job.service() as service:
        for path in (job.root, child):
            reservations.require_service(path, service)
    identity = token(job)
    replacement = job.tmp / "plain.db"
    with closing(sqlite3.connect(replacement)) as db:
        reservations.Service(db, job.repo, lambda _: {}, lambda: job.now)
        db.execute("UPDATE pm_reservation_identity SET token=?", (identity,))
        db.commit()
    backup(replacement, job.tmp / "host.db")
    assert token(job) == identity
    with connect(job.tmp) as db:
        plain = reservations.Service(db, job.repo, lambda _: {}, lambda: job.now)
        for path in (job.root, child):
            with pytest.raises(PermissionError):
                reservations.require_service(path, plain)


@pytest.mark.parametrize("fault", [
    "actor", "forged", "expired", "replayed", "blank", "unknown",
    "root", "repo", "token", "action", "generation", "reason", *IDS,
    "requester_role", "approver_role", "shared", "requester", "approver", "no_send_proof",
])
def test_refuse_retirement(job, fault):
    row = stopped(job, unknown=fault == "unknown")
    claims = {
        "requester_role": dict(requester_role="ops"),
        "approver_role": dict(approver_role="PM"),
        "shared": dict(approver=PRINCIPALS["requester"]),
        "requester": dict(requester=PRINCIPALS["executor"]),
        "approver": dict(approver=PRINCIPALS["executor"]),
        "no_send_proof": dict(no_send_proof=None),
    }
    args = grant(job, row, "  " if fault == "blank" else REASON, **claims.get(fault, {}))
    auth = args["authorization"]
    scope, _, _ = job.adapter.pending[auth]
    if fault == "actor":
        del args["authorization"]
        args["actor"] = PRINCIPALS["approver"]
    elif fault == "forged":
        args["authorization"] = object()
    elif fault == "expired":
        job.now += 11
    elif fault == "replayed":
        job.adapter.verify(auth, scope, job.now)
    elif fault in IDS:
        scope["receipt"][fault] = "0" * 64
    elif fault == "generation":
        scope[fault] -= 1
    elif fault in scope:
        scope[fault] += "-other"
    original, = job.rows()
    assert original["state"] == ("unknown" if fault == "unknown" else "before_send")
    assert set(original["scopes"]) == {X}
    before = snapshot(job)
    with pytest.raises(PermissionError):
        retire(job, row, args)
    assert snapshot(job) == before
    assert job.rows() == [original]
    assert not job.sent()


def test_verified_once(job):
    row = stopped(job)
    args = grant(job, row)
    auth = args["authorization"]
    scope, _, _ = job.adapter.pending[auth]
    retire(job, row, args)
    assert job.adapter.calls == [(auth, scope, job.now)]
    before = snapshot(job)
    with pytest.raises(PermissionError):
        retire(job, row, args)
    assert snapshot(job) == before
    assert len(list(job.witness.audit())) == 1
    assert not job.sent()


@pytest.mark.parametrize("point", [
    "before_ledger_commit", "before_witness_commit", "before_audit_insert", "after_audit_insert",
])
def test_commit_failure(job, point):
    row = stopped(job)
    args = grant(job, row)
    before = snapshot(job)
    hits = []

    def fail(name):
        if name == point:
            hits.append(name)
            raise sqlite3.OperationalError(point)

    job.checkpoint = fail
    with pytest.raises((sqlite3.Error, PermissionError)):
        retire(job, row, args)
    job.checkpoint = None
    assert hits == [point]
    after = snapshot(job)
    if after == before:
        restart(job, "current")
        assert job.rows() == [row]
    else:
        restart(job, "denied")
        restart(job, "denied")
        with pytest.raises(PermissionError):
            job.start()
    assert snapshot(job) == after
    assert not job.sent()
