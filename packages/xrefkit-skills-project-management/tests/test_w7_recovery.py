"""W7 recovery across interpreter exit and missing host read observations."""

from contextlib import suppress
import json
import subprocess
import sys

import pytest

from . import test_reservations
from .test_reservations import DENIED, Job, X, Y, events, offline, reopen, request, seed


_CHILD = """
from copy import deepcopy
from importlib import import_module
import json
import os
from pathlib import Path
import socket
import sys

def deny(*args, **kwargs):
    raise AssertionError("unexpected network access")

socket.getaddrinfo = deny
for name in ("connect", "connect_ex", "bind", "sendto"):
    setattr(socket.socket, name, deny)

source = Path(sys.argv[1])
data = json.loads(source.read_text(encoding="utf-8"))
sys.path[:] = data["paths"]
helpers = import_module(data["module"])
job = helpers.Job.__new__(helpers.Job)
job.tmp = source.parent
job.req = helpers.request("one", helpers.X, helpers.Y)
job.repo, job.now = data["repo"], data["now"]
job.root = Path(data["root"])
job.log = job.root / "sends"
job.binding = data["binding"]
job.binding["request"] = tuple(job.binding["request"])
job.current = dict(deepcopy(job.binding), permitted=True, rechecked=False, changes=None)
job.host = helpers.Project(job.root)
job.host.records = data["records"]
job.host.allowed = data["allowed"]
job.host.eligible = data["eligible"]
job.client = job.host.connect()[0]
job.issue = job.client.load(data["issue_id"])

def interrupt(*args, **kwargs):
    os._exit(73)

point = sys.argv[2]
if point == "before_send":
    helpers.process_blocks._run = interrupt
elif point == "before_save":
    original = helpers.process.record

    def record(root, operation, *args, **kwargs):
        if operation == "task_result":
            interrupt()
        return original(root, operation, *args, **kwargs)

    helpers.process.record = record
job.start(interrupt if point == "after_send" else None)
"""


def abrupt_start(job, point):
    source = job.tmp / "approved.json"
    data = dict(paths=sys.path, module=test_reservations.__name__, root=str(job.root),
                repo=job.repo, now=job.now, binding=job.binding, issue_id=job.issue.issue_id,
                records=job.host.records, allowed=job.host.allowed, eligible=job.host.eligible)
    source.write_text(json.dumps(data), encoding="utf-8")
    child = subprocess.run([sys.executable, "-I", "-B", "-c", _CHILD, str(source), point])
    assert child.returncode == 73


def assert_completed(job):
    row = job.row()
    assert row["state"] == "verified_completed"
    assert not row["scopes"]
    assert row.get("read_status") != "unverified"
    assert job.sent() == [job.dispatch()]


@pytest.mark.parametrize("point", ["before_send", "after_send", "before_save"])
def test_abrupt_exit(tmp_path, point):
    req = request("one", X, Y)
    seed(tmp_path, req)
    job = Job(tmp_path, req)
    abrupt_start(job, point)
    job.client, job.issue = reopen(job.host, job.issue)
    saved = job.row()
    expected = [] if point == "before_send" else [job.dispatch()]
    receipt = {k: saved[k] for k in ("reservationID", "executionID", "dispatch_id")}

    def assert_held():
        row = job.row()
        assert row["state"] == ("before_send" if not expected else "unknown")
        assert all(row[k] == v for k, v in receipt.items())
        assert set(row["scopes"]) == {X, Y}
        assert job.sent() == expected
        assert not events(job.root, "task_result")

    assert_held()
    other = request("competing", Y)
    seed(tmp_path, other)
    probe = Job(tmp_path, other)
    initial = job.now
    for now in (initial, 10**10):
        job.now = probe.now = now
        job.client, job.issue = reopen(job.host, job.issue)
        with suppress(*DENIED):
            job.start()
        with pytest.raises(DENIED):
            probe.start()
        assert not probe.sent() and not events(probe.root, "dispatch")
        assert_held()

    job.now = probe.now = initial
    job.current.update(changes=req.changes, rechecked=True)
    if point == "before_send":
        with pytest.raises(DENIED):
            job.reconcile()
        assert_held()
        return

    with pytest.raises(DENIED):
        job.reconcile(receipt=dict(receipt, dispatch_id="other"))
    assert_held()
    job.reconcile()
    assert_completed(job)
    probe.start()
    assert probe.sent() == [probe.dispatch()]
    assert job.sent() == expected


@pytest.mark.parametrize("observation", ["omitted", "empty", "missing"])
def test_read_observation(tmp_path, observation):
    req = request("one", X)
    seed(tmp_path, req)
    job = Job(tmp_path, req, desktop=True)
    if observation != "omitted":
        job.current["observed_reads"] = () if observation == "empty" else None
    assert job.desktop() == "executed"
    assert job.current["changes"] == req.changes
    pending = job.row()
    proof = dict(notifications=tuple(pending["notifications"]))
    job.current["rechecked"] = True
    if observation == "missing":
        def assert_unverified(row):
            assert row["state"] == "recheck_required"
            assert row["read_status"] == "unverified"
            assert set(row["scopes"]) == {X}

        assert_unverified(pending)
        for update in (dict(observed_reads=None), {}, dict(observed_reads=(), rechecked=False)):
            job.current.pop("observed_reads", None)
            job.current.update(update)
            assert_unverified(job.row())
            with pytest.raises(DENIED):
                job.reconcile(**proof)
            assert_unverified(job.row())
        job.current.update(observed_reads=(), rechecked=True)
    else:
        assert pending["state"] == "unknown"
        assert pending.get("read_status") != "unverified"
        assert set(pending["scopes"]) == {X}
    job.reconcile(**proof)
    assert_completed(job)
