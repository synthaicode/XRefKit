"""Offline W8 recovery after a committed dispatch, before the runner starts."""

import errno
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from xrefkit_skills_project_management import process, schedule
from . import test_reservations
from .test_reservations import (
    DENIED, Job, X, Y, digest, events, offline as offline, reopen, request, seed,
)
from .test_w8_fix_r import bind


def identity(path):
    stat = path.stat()
    return stat.st_dev, stat.st_ino


def assert_refused(root):
    with pytest.raises(schedule.ScheduleError):
        with schedule._lock(root):
            pytest.fail(f"entered locked directory {root}")


@pytest.mark.parametrize("directory", [".", ".process-runner"])
@pytest.mark.parametrize("contents", [b"", b"legacy owner\n"])
@pytest.mark.parametrize("after_release", [False, True])
def test_legacy_lock_is_never_reclaimed(tmp_path, directory, contents, after_release):
    root = tmp_path / directory
    root.mkdir(exist_ok=True)
    sentinel = root / ".schedule.lock"
    guard = root / ".schedule.guard"
    if after_release:
        with schedule._lock(root):
            original = identity(guard)
            assert not sentinel.exists()
        assert identity(guard) == original

    with sentinel.open("xb") as stream:
        stream.write(contents)
    owner = identity(sentinel)
    assert_refused(root)
    assert identity(sentinel) == owner
    assert sentinel.read_bytes() == contents
    if after_release:
        assert identity(guard) == original


def assert_native_contention(guard):
    # Open independently so only the kernel lock can reject this attempt.
    with guard.open("r+b") as stream:
        if os.name == "nt":
            import msvcrt

            stream.seek(0)
            with pytest.raises(OSError) as error:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            assert error.value.errno in (errno.EACCES, errno.EDEADLK)
        else:
            import fcntl

            with pytest.raises(OSError) as error:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            assert error.value.errno in (errno.EACCES, errno.EAGAIN)


_CHILD = """
from copy import deepcopy
from importlib import import_module
import json
import os
from pathlib import Path
import socket
import sys
import time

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

original = helpers.reservations.Service.sending

def committed(*args, **kwargs):
    original(*args, **kwargs)
    source.with_suffix(".ready").touch()
    deadline = time.monotonic() + 30
    while not source.with_suffix(".ack").exists():
        if time.monotonic() >= deadline:
            os._exit(74)
        time.sleep(0.01)
    os._exit(73)

helpers.reservations.Service.sending = committed
job.start()
"""


def guard_ids(roots):
    for root in roots:
        assert not (root / ".schedule.lock").exists()
    return tuple(identity(root / ".schedule.guard") for root in roots)


def crash_after_commit(job):
    source = job.tmp / "approved.json"
    data = dict(paths=sys.path, module=test_reservations.__name__, root=str(job.root),
                repo=job.repo, now=job.now, binding=job.binding, issue_id=job.issue.issue_id,
                records=job.host.records, allowed=job.host.allowed, eligible=job.host.eligible)
    source.write_text(json.dumps(data), encoding="utf-8")
    roots = job.root, job.root / ".process-runner"
    command = [sys.executable, "-I", "-B", "-c", _CHILD, str(source)]
    child = subprocess.Popen(command)
    try:
        deadline = time.monotonic() + 30
        while not source.with_suffix(".ready").exists():
            assert child.poll() is None, f"child exited early with {child.returncode}"
            if time.monotonic() >= deadline:
                pytest.fail("child did not reach the sending commit")
            time.sleep(0.01)

        held = guard_ids(roots)
        for root in roots:
            assert_native_contention(root / ".schedule.guard")
            assert_refused(root)
        assert guard_ids(roots) == held
        assert child.poll() is None
        source.with_suffix(".ack").touch()
        assert child.wait(timeout=10) == 73
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=10)

    assert guard_ids(roots) == held
    with schedule._lock(roots[1]), schedule._lock(roots[0]):
        assert guard_ids(roots) == held
    assert guard_ids(roots) == held


def test_committed_crash_requires_proof_before_serial(tmp_path):
    req = request("one", X, Y)
    seed(tmp_path, req)
    job = bind(Job(tmp_path, req))
    crash_after_commit(job)
    job.client, job.issue = reopen(job.host, job.issue)
    saved = job.row()
    assert saved["state"] == "unknown"
    assert set(saved["scopes"]) == {X, Y}
    receipt = {k: saved[k] for k in ("reservationID", "executionID", "dispatch_id")}
    journal = Path(job.client.journal_path)
    before = journal.read_bytes()
    history = process._events(job.root)

    def assert_no_replay():
        assert len(events(job.root, "dispatch")) == 1
        assert job.dispatch() == receipt["dispatch_id"]
        assert not job.sent()
        assert not events(job.root, "task_result")
        assert process._events(job.root) == history
        assert journal.read_bytes() == before

    def assert_held():
        assert job.rows() == [job.row()] == [saved]
        assert_no_replay()

    assert_held()
    try:
        outcome = job.start()
    except DENIED:
        pass
    else:
        assert outcome["stop"] == "reconciliation_required"
        assert outcome["dispatch_ids"] == [receipt["dispatch_id"]]
    assert_held()

    with job.service() as controller:
        controller.stop_new()
    with job.service() as restarted:
        with pytest.raises(PermissionError):
            restarted.enter_serial()
    job.current.update(changes=req.changes, rechecked=True)
    baseline = digest("after")
    with pytest.raises(DENIED):
        job.reconcile(receipt=dict(receipt, dispatch_id="other"), baseline=baseline)
    assert_held()

    job.reconcile(receipt=receipt, baseline=baseline)
    completed = job.row()
    assert completed["state"] == "verified_completed"
    assert not completed["scopes"]
    assert all(completed[key] == value for key, value in receipt.items())
    assert job.rows() == [completed]
    assert_no_replay()
    job.reconcile(receipt=receipt, baseline=baseline)
    assert job.rows() == [completed]
    assert_no_replay()
    with job.service() as restarted:
        restarted.enter_serial()
