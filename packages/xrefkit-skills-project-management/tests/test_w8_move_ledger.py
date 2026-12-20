"""Offline recovery contract. Separate administrator trust remains unverified.

managed.Managed(root, witness, adapter, *, checkpoint=None, anchor=None)
accepts recovery.RecoveryAnchor(path). Only provision(db, repo) creates it.
Unanchored pairs stay unanchored. Anchored opens and operations require all
three stores to agree or raise PermissionError without repair.
Both host and witness persist one pm_recovery(anchor_id TEXT, path TEXT) row.
The nonempty ID and resolved absolute path match in both stores. The protected
root independently pins enrollment even if both binding tables disappear.
RecoveryAnchor.generation() returns int and audit() returns ordered JSON dicts,
closing connections like SQLiteWitness. Both use audit(generation INTEGER PRIMARY
KEY, record TEXT) keyed by pre-retirement generation. Anchor edits and deletes
raise sqlite3.IntegrityError. checkpoint(name) runs just before each commit
in anchor, witness, ledger order, initially holding all three writer locks.
The anchor covers exact witness keys and records, pm_reservations.record and
pm_reservation_policy.mode for the repo, and the committed generation.
"""

from contextlib import closing, nullcontext
from copy import deepcopy
import json
import sqlite3

import pytest

from xrefkit_skills_project_management import reservations
from xrefkit_skills_project_management.managed import Managed
from xrefkit_skills_project_management.recovery import RecoveryAnchor
from . import test_w8_ready_ops as ops
from .test_reservations import digest
from .test_w8_ready_ops import offline as offline


ACTIONS = ("reserve", "sending", "observe", "reconcile", "stop_new",
           "retire_unsent", "enter_serial")


class Job(ops.ManagedJob):
    @property
    def anchor(self):
        return RecoveryAnchor(self.path)

    def control(self):
        return Managed(self.root, self.witness, self.adapter,
                       checkpoint=self.checkpoint, anchor=self.anchor)

    def provision(self):
        with ops.connect(self.tmp) as db:
            self.control().provision(db, self.repo)


def seeded(tmp):
    req = ops.request("publisher", ops.X)
    ops.seed(tmp, req)
    job = Job(tmp, req)
    job.adapter = ops.Adapter()
    job.path = tmp / "recovery.db"
    return job


def enrolled(tmp):
    job = seeded(tmp)
    job.provision()
    return ops.bind(job)


@pytest.fixture
def job(tmp_path):
    return enrolled(tmp_path)


def stores(job):
    return job.tmp / "host.db", job.witness.path


def dump(path):
    if not path.exists():
        return None
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        return tuple(db.iterdump())


def state(job):
    paths = (*stores(job), job.tmp / "recovery.db", job.path)
    markers = tuple(sorted((p.name, p.read_bytes())
                           for p in job.root.glob(".xrefkit-reservations*")))
    return (*map(dump, dict.fromkeys(p.resolve() for p in paths)), markers)


def denied(job, attempt):
    before = state(job)
    with pytest.raises(PermissionError):
        attempt()
    assert state(job) == before
    assert job.sent() == []


def reopen(job):
    with job.service():
        pass


def test_explicit_only(tmp_path):
    job = seeded(tmp_path)
    job.control()
    assert not job.path.exists()
    denied(job, lambda: reopen(job))
    job.provision()
    assert job.path.is_file()
    reopen(job)
    bindings = []
    for path in stores(job):
        with closing(sqlite3.connect(path)) as db:
            binding, = db.execute("SELECT anchor_id, path FROM pm_recovery")
            bindings.append(binding)
    assert bindings[0] == bindings[1]
    identity, path = bindings[0]
    assert identity and path == str(job.path.resolve())
    denied(job, job.provision)


def test_unanchored_control(tmp_path):
    plain = ops.enrolled(tmp_path)
    ops.prepare(plain, "reserve")()
    plain.path = tmp_path / "recovery.db"
    control = Managed(plain.root, plain.witness, plain.adapter, anchor=RecoveryAnchor(plain.path))
    with ops.connect(tmp_path) as db:
        denied(plain, lambda: control.provision(db, plain.repo))
    reopen(plain)
    assert not plain.path.exists()
    assert not plain.sent()


@pytest.mark.parametrize("location", ["host.db", "witness.db", "checkout"])
def test_independent_location(tmp_path, location):
    job = seeded(tmp_path)
    target = job.root / "recovery.db" if location == "checkout" else tmp_path / location
    alias = job.root / ".." / target.relative_to(tmp_path)
    assert alias.resolve() == target.resolve()
    for path in (alias.resolve(), alias):
        job.path = path
        denied(job, job.provision)


@pytest.mark.parametrize("fault", ["omit", "copy", "foreign", "lost",
                                   "ledger", "witness", "both", "all_lost"])
def test_no_downgrade(job, fault, monkeypatch):
    if fault == "copy":
        alternate = job.tmp / "alternate.db"
        ops.backup(job.path, alternate)
        job.path = alternate
    elif fault == "foreign":
        other = job.tmp / "other"
        other.mkdir()
        ops.backup(enrolled(other).path, job.path)
    elif fault == "lost":
        job.path.unlink()
    elif fault != "omit":
        for name, path in zip(("ledger", "witness"), stores(job)):
            if fault in (name, "both", "all_lost"):
                with closing(sqlite3.connect(path)) as db, db:
                    db.execute("DROP TABLE pm_recovery")
        if fault == "all_lost":
            job.path.unlink()
    if fault != "omit":
        denied(job, lambda: reopen(job))
        denied(job, job.provision)
    monkeypatch.setattr(job, "control", lambda: ops.ManagedJob.control(job))
    denied(job, lambda: reopen(job))
    denied(job, job.provision)


def retirement(job):
    row = ops.stopped(job)
    args = ops.grant(job, row, reason=ops.REASON)
    scope = deepcopy(job.adapter.pending[args["authorization"]][0])
    expected = dict(ops.PRINCIPALS, **scope["receipt"], scope=scope, reason=ops.REASON,
                    time=job.now, timestamp=job.now, before="before_send", after="retired_unsent")
    return lambda: ops.retire(job, row, args), [expected]


def test_independent_history(job):
    write, expected = retirement(job)
    write()
    assert job.anchor.audit() == job.witness.audit() == expected
    key = expected[0]["scope"]["generation"]
    assert job.anchor.generation() == job.witness.generation() == key + 1
    with closing(sqlite3.connect(job.path)) as db:
        assert db.execute("SELECT generation FROM audit").fetchall() == [(key,)]
        for statement in ("UPDATE audit SET record='{}'", "DELETE FROM audit",
                          "INSERT OR REPLACE INTO audit(generation, record) "
                          "SELECT generation, '{}' FROM audit"):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(statement)
            db.rollback()
    with job.service() as service:
        service.enter_serial()
    assert job.anchor.audit() == job.witness.audit() == expected
    generation = job.witness.generation()
    assert job.anchor.generation() == generation
    for path in stores(job):
        path.unlink()
    assert job.anchor.audit() == expected
    assert job.anchor.generation() == generation
    assert not any(p.exists() for p in stores(job))
    assert not job.sent()


def prepared(job, action, monkeypatch):
    write = ops.prepare(job, action)
    if action == "reconcile":
        row = job.row()  # Resolve the receipt before corruption, outside the denial check.
        monkeypatch.setattr(job, "row", lambda: row)
    return write


def check_fault(job, service, action, write, monkeypatch):
    denied(job, lambda: reopen(job))
    monkeypatch.setattr(job, "service", lambda: nullcontext(service))
    denied(job, lambda: list(service.inspect()))
    denied(job, lambda: reservations.require_service(job.root, service))
    if action == "reserve":
        # ops.reserve also inspects after reserve. Only the write may satisfy raises.
        job.current["rechecked"] = True
        denied(job, lambda: service.reserve(job.binding, digest(job.req.id), lambda: True))
    else:
        denied(job, write)
    clone = job.tmp / "clone"
    clone.mkdir()
    denied(job, lambda: service.managed.enroll_root(service.db, job.repo, clone))
    assert not list(clone.iterdir())


@pytest.mark.parametrize("action", ACTIONS)
def test_pair_restore(job, action, monkeypatch):
    write = prepared(job, action, monkeypatch)
    retry = write
    if action == "retire_unsent":
        # The first write consumes its grant. Mint another for the saved generation.
        row, = job.rows()
        args = ops.grant(job, row, reason=ops.REASON)
        retry = lambda: ops.retire(job, row, args)
    generation = job.witness.generation()
    assert job.anchor.generation() == generation
    copies = [(p, p.with_suffix(".saved")) for p in stores(job)]
    for path, saved in copies:
        ops.backup(path, saved)
    write()
    assert job.anchor.generation() == job.witness.generation() > generation
    with job.service() as service:
        for path, saved in copies:
            ops.backup(saved, path)
            assert dump(path) == dump(saved) is not None
        check_fault(job, service, action, retry, monkeypatch)


def corrupt(job, fault):
    if fault == "lost":
        job.path.unlink()
        return
    if fault in ("state", "mode"):
        with ops.connect(job.tmp) as db, db:
            if fault == "mode":
                assert db.execute("UPDATE pm_reservation_policy SET mode='serial' "
                                  "WHERE mode='stopped'").rowcount == 1
            else:
                (raw,), = db.execute("SELECT record FROM pm_reservations")
                row = json.loads(raw)
                assert row["state"] == "retired_unsent"
                row["state"] = "verified_completed"
                db.execute("UPDATE pm_reservations SET record=?", (json.dumps(row),))
        return
    record, = job.witness.audit()
    with closing(sqlite3.connect(job.witness.path)) as db, db:
        if fault == "delete":
            db.execute("DELETE FROM audit")
        elif fault in ("duplicate", "key"):
            (key,), = db.execute("SELECT generation FROM audit")
            earlier = key - 1
            assert 0 < earlier < key < job.witness.generation()
            if fault == "duplicate":
                db.execute("INSERT INTO audit SELECT ?, record FROM audit", (earlier,))
            else:
                db.execute("UPDATE audit SET generation=?", (earlier,))
        else:
            if fault == "scope":
                assert record["dispatch_id"] != "0" * 64
                record["dispatch_id"] = record["scope"]["receipt"]["dispatch_id"] = "0" * 64
            else:
                record["reason"] = "changed"
            db.execute("UPDATE audit SET record=?", (json.dumps(record),))


@pytest.mark.parametrize("action,fault", [
    *((action, "lost") for action in ACTIONS),
    *(("enter_serial", fault) for fault in
      ("reason", "scope", "key", "delete", "duplicate", "state", "mode")),
])
def test_revalidate(job, action, fault, monkeypatch):
    write = prepared(job, action, monkeypatch)
    with job.service() as service:
        generation = job.witness.generation()
        corrupt(job, fault)
        assert job.witness.generation() == generation
        check_fault(job, service, action, write, monkeypatch)


@pytest.mark.parametrize("point", ["before_anchor_commit", "before_witness_commit",
                                   "before_ledger_commit"])
def test_commit_order(job, point):
    write, expected = retirement(job)
    generation = job.witness.generation()
    before = state(job)
    hits = []

    def fail(name):
        if name != point:
            return
        if name == "before_anchor_commit":
            for path in (*stores(job), job.path):
                uri = path.resolve().as_uri() + "?mode=rw"
                with closing(sqlite3.connect(uri, uri=True, timeout=0)) as probe:
                    with pytest.raises(sqlite3.OperationalError, match="locked"):
                        probe.execute("BEGIN IMMEDIATE")
        hits.append(name)
        raise sqlite3.OperationalError(name)

    job.checkpoint = fail
    with pytest.raises((sqlite3.OperationalError, PermissionError)):
        write()
    job.checkpoint = None
    assert hits == [point]
    after = state(job)
    assert after[0] == before[0]
    assert after[-1] == before[-1]
    if point == "before_anchor_commit":
        assert after == before
        reopen(job)
    else:
        assert job.anchor.generation() == generation + 1
        assert job.anchor.audit() == expected
        if point == "before_witness_commit":
            assert after[1] == before[1]
        else:
            assert job.witness.generation() == generation + 1
            assert job.witness.audit() == expected
        for _ in range(2):
            denied(job, lambda: reopen(job))
    assert state(job) == after
    assert job.sent() == []
