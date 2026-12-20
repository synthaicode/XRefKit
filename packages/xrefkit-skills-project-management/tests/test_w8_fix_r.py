"""Offline W8 repository binding and rollback rehearsals."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from threading import Barrier

import pytest

from .test_reservations import (
    DENIED, Job, X, Y, at_reserve, digest, ledger, offline as offline, request, reservations, seed,
)
from .test_role_process import Interrupted, events, reopen


def bind(job):
    with job.service() as service:
        reservations.protect_repository(job.root, service)
    return job


def test_repository_binding(tmp_path):
    req = request("one", X)
    job = Job(tmp_path, req)
    root = tmp_path / "tree"
    root.mkdir()
    assert not reservations.protected(root)
    reservations.require_service(root)
    assert not list(root.iterdir())
    with job.service() as service:
        reservations.protect_repository(root, service)
    assert list(root.iterdir())
    child = root / "sub"
    child.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    wrong_repo = Job(tmp_path, req, repo="S")
    wrong_db = Job(other, req)
    for path in (root, child, child / ".." / "sub"):
        assert reservations.protected(path)
        with pytest.raises(PermissionError):
            reservations.require_service(path)
        for impostor in (wrong_repo, wrong_db):
            with impostor.service() as service:
                with pytest.raises(PermissionError):
                    reservations.require_service(path, service)
                with pytest.raises(DENIED):
                    reservations.protect_repository(path, service)
        with job.service() as service:
            reservations.require_service(path, service)
    assert not reservations.protected(other)


def test_malformed_marker_fails_closed(tmp_path):
    job = Job(tmp_path, request("one", X))
    root = tmp_path / "tree"
    root.mkdir()
    with job.service() as service:
        reservations.protect_repository(root, service)
    marker, = [p for p in root.rglob("*") if p.is_file()]
    marker.write_bytes(b"{")
    child = root / "sub"
    child.mkdir()
    with job.service() as service:
        for path in (root, child):
            with pytest.raises(PermissionError):
                reservations.require_service(path)
            with pytest.raises(PermissionError):
                reservations.require_service(path, service)
        with pytest.raises(DENIED):
            reservations.protect_repository(root, service)
    assert marker.read_bytes() == b"{"


def test_stop_between_reserve_and_send(tmp_path):
    req = request("one", X)
    seed(tmp_path, req)
    job = bind(Job(tmp_path, req))
    job.current["rechecked"] = True
    dispatch = digest("reserved")
    with job.service() as sender:
        execution = sender.reserve(job.binding, dispatch, lambda: True)
        saved, = job.rows()
        assert saved["state"] == "before_send" and set(saved["scopes"]) == {X}
        with job.service() as controller:
            controller.stop_new()
        with pytest.raises(PermissionError):
            sender.sending(execution, dispatch, lambda: True)
    with job.service() as restarted:
        with pytest.raises(PermissionError):
            restarted.enter_serial()
        with pytest.raises(PermissionError):
            restarted.sending(execution, dispatch, lambda: True)
        receipt = {k: saved[k] for k in ("reservationID", "executionID", "dispatch_id")}
        job.current["changes"] = req.changes
        with pytest.raises(DENIED):
            restarted.reconcile(execution, receipt=receipt, changes=req.changes,
                                baseline=digest("after"), amendments=(), notifications=())
    assert job.rows() == [saved]


def test_rollback_rehearsal(tmp_path):
    req = request("writer", X)
    consumer = request("consumer", reads=(X, Y))
    seed(tmp_path, req, consumer)
    job = bind(Job(tmp_path, req))
    free = request("free", ledger.Resource("file", "independent"))
    seed(tmp_path, free)
    probe = bind(Job(tmp_path, free))
    probe.current["rechecked"] = True

    def interrupt():
        raise Interrupted()

    with pytest.raises(Interrupted):
        job.start(interrupt)
    saved = job.row()
    assert saved["state"] == "unknown" and set(saved["scopes"]) == {X}
    assert job.sent() == [job.dispatch()]
    with job.service() as service:
        service.stop_new()
    job.client, job.issue = reopen(job.host, job.issue)
    with job.service() as restarted:
        with pytest.raises(PermissionError):
            restarted.enter_serial()
    with suppress(*DENIED):
        job.start()
    with pytest.raises(DENIED):
        probe.start()
    assert not probe.sent() and not events(probe.root, "dispatch")
    assert job.rows() == [saved] and job.sent() == [job.dispatch()]

    seed(tmp_path, free, repo="S")
    independent = bind(Job(tmp_path, free, repo="S"))
    independent.start()
    assert independent.sent() == [independent.dispatch()]

    extra = ledger.Change(Y, "write")
    actual = (*req.changes, extra)
    proof = dict(amendments=(extra,), notifications=(req.owner, consumer.owner))
    receipt = {k: saved[k] for k in ("reservationID", "executionID", "dispatch_id")}
    job.current["rechecked"] = True
    with pytest.raises(DENIED):
        job.reconcile(**proof, changes=actual)
    job.current.update(changes=actual, rechecked=False)
    with pytest.raises(DENIED):
        job.reconcile(**proof)
    job.current["rechecked"] = True
    faults = [dict(receipt={**receipt, key: "wrong"}) for key in receipt]
    faults.extend([dict(receipt=None), dict(changes=None), dict(changes=req.changes),
                   dict(baseline=None), dict(baseline=job.binding["baseline"]),
                   dict(amendments=()), dict(notifications=(req.owner,))])
    for fault in faults:
        with pytest.raises(DENIED):
            job.reconcile(**{**proof, **fault})
        assert job.rows() == [saved]
    job.reconcile(**proof)
    completed = job.row()
    assert completed["state"] == "verified_completed" and not completed["scopes"]
    job.reconcile(**proof)
    with pytest.raises(DENIED):
        probe.start()
    assert not probe.sent()
    with job.service() as service:
        service.enter_serial()
    probe.start()
    assert probe.sent() == [probe.dispatch()]
    assert job.rows() == [completed, probe.row()]
    assert job.sent() == [job.dispatch()]


def test_serial_live_recheck_and_disjoint_race(tmp_path, monkeypatch):
    pair = (request("left", X), request("right", Y))
    seed(tmp_path, *pair)
    jobs = [bind(Job(tmp_path, req)) for req in pair]
    with jobs[0].service() as service:
        service.stop_new()
    with jobs[1].service() as service:
        service.enter_serial()
    stale = bind(Job(tmp_path, pair[0]))
    with pytest.raises(DENIED):
        stale.start()
    assert not stale.sent() and not stale.rows()
    barrier = Barrier(2)

    def race(job):
        job.current["rechecked"] = True
        try:
            job.start(lambda: job.current.update(changes=job.req.changes))
        except DENIED:
            return False
        return True

    with monkeypatch.context() as patch, ThreadPoolExecutor(2) as pool:
        at_reserve(patch, lambda: barrier.wait(10))
        results = list(pool.map(race, jobs))
    assert sum(results) == 1
    winner, loser = jobs[results.index(True)], jobs[results.index(False)]
    assert winner.sent() == [winner.dispatch()]
    assert not loser.sent() and not events(loser.root, "dispatch")
    assert winner.rows() == [winner.row()]
    winner.reconcile()
    completed = winner.row()
    assert completed["state"] == "verified_completed" and not completed["scopes"]
    next_job = bind(Job(tmp_path, loser.req))
    next_job.current["rechecked"] = True
    next_job.start()
    assert next_job.sent() == [next_job.dispatch()]
    assert winner.rows() == [completed, next_job.row()]


def test_serial_recheck_lost_before_send(tmp_path):
    req = request("one", X)
    seed(tmp_path, req)
    job = bind(Job(tmp_path, req))
    dispatch = digest("serial")
    with job.service() as controller:
        controller.stop_new()
        controller.enter_serial()
    job.current["rechecked"] = True
    with job.service() as service:
        execution = service.reserve(job.binding, dispatch, lambda: True)
    job.current["rechecked"] = False
    with job.service() as service, pytest.raises(PermissionError):
        service.sending(execution, dispatch, lambda: True)
    row, = job.rows()
    assert row["state"] == "before_send" and set(row["scopes"]) == {X}
