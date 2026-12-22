"""P3 G18 / F12. Synthetic job cleanup and cooperative admission only.

Production authority revocation remains unverified.
"""

from contextlib import ExitStack
import os
from pathlib import Path
import runpy
import subprocess
import sys
from time import monotonic, sleep


STOPPED, MISMATCH = 73, 74
PERIOD = 0.12
SYNCHRONIZE = 0x00100000
WAIT_OBJECT_0, WAIT_TIMEOUT = 0, 258


def _reviewed():
    sibling = Path(__file__).with_name("test_pm_phase1_stdio.py")
    return runpy.run_path(str(sibling), run_name="_reviewed_stdio")


def _spawn(exe, role, attempt, generation, deadline):
    return subprocess.Popen(
        [str(exe), "-I", "-B", "-c",
         "import runpy,sys; sys.exit(runpy.run_path(sys.argv[1])[sys.argv[2]](*sys.argv[3:]))",
         str(Path(__file__).absolute()), role, str(attempt), generation, str(deadline)],
        cwd=attempt, stdin=subprocess.DEVNULL, close_fds=True,
    )


def _supervisor(directory, generation, deadline):
    helpers = _reviewed()
    exe = helpers["_base_python"]()
    if sys.prefix != sys.base_prefix or Path(sys.executable) != exe:
        raise RuntimeError("expected isolated base Python")
    helpers["_join_private_job"]()
    attempt = Path(directory)
    if monotonic() >= float(deadline):
        raise TimeoutError("supervisor startup")
    child = _spawn(exe, "_writer", attempt, generation, deadline)
    (attempt / "pid.tmp").write_text(str(child.pid), encoding="ascii")
    (attempt / "pid.tmp").rename(attempt / "pid")
    # Intentionally ignore requests while waiting for the child.
    return child.wait(timeout=max(0, float(deadline) - monotonic() + 1))


def _writer(directory, generation, deadline):
    attempt = Path(directory)
    root = attempt.parent
    ledger = root / "ledger"
    end = float(deadline)
    while not (attempt / "observe").exists():
        if monotonic() >= end:
            return 75
        sleep(0.02)

    with (attempt / "opens").open("xb", buffering=0) as audit:
        def record(event, args):
            if event == "open" and args[0] == str(ledger):
                audit.write(b"A" if args[2] & os.O_APPEND else b"X")

        sys.addaudithook(record)
        if (root / "stop").exists():
            return STOPPED
        if (root / "generation").read_bytes() != generation.encode():
            return MISMATCH

        with ledger.open("ab") as stream, (attempt / "ack").open("xb") as ack:
            seq = 0
            while monotonic() < end:
                seq += 1
                line = f"{attempt.name} {os.getpid()} {generation} {seq}\n".encode()
                stream.write(line)
                stream.flush()
                ack.write(line)
                ack.flush()
                sleep(min(PERIOD, max(0, end - monotonic())))
    return 75


class _Attempt:
    def __init__(self, stack, exe, root, generation):
        import _winapi

        self.run = os.urandom(8).hex()
        self.path = root / self.run
        self.path.mkdir()
        self.ledger = root / "ledger"
        self.generation = generation
        self.handle = None
        # Start the budget before either interpreter starts, with teardown margin.
        self.started = monotonic()
        self.proc = _spawn(exe, "_supervisor", self.path, generation, self.started + 27)
        stack.callback(self.cleanup)
        pid = self.path / "pid"
        while not pid.exists():
            assert self.proc.poll() is None, "supervisor startup failed"
            assert monotonic() < self.started + 5, "missing writer PID"
            sleep(0.02)
        self.pid = int(pid.read_bytes())
        self.handle = _winapi.OpenProcess(SYNCHRONIZE, False, self.pid)
        self.live()
        (self.path / "observe").touch(exist_ok=False)

    def live(self):
        import _winapi

        assert self.proc.poll() is None
        assert _winapi.WaitForSingleObject(self.handle, 0) == WAIT_TIMEOUT

    def exited(self, seconds):
        import _winapi

        result = _winapi.WaitForSingleObject(self.handle, int(1000 * max(0, seconds)))
        assert result == WAIT_OBJECT_0, f"writer {self.pid} wait returned {result}"

    def stop(self):
        assert monotonic() < self.started + 20
        self.live()
        self.proc.terminate()
        status = self.proc.wait(timeout=3)
        assert status != 0
        self.exited(3)
        assert monotonic() < self.started + 23, "too close to natural expiry"

    def cleanup(self):
        import _winapi

        try:
            if self.proc.poll() is None:
                self.proc.terminate()
            self.proc.wait(timeout=3)
        finally:
            remaining = max(0, self.started + 30 - monotonic())
            if self.handle is None:
                # Startup failed before identification. No admission was released.
                sleep(remaining)
            else:
                try:
                    self.exited(remaining)
                finally:
                    _winapi.CloseHandle(self.handle)

    def progress(self, prefix=b"", count=3):
        self.live()
        before = self.ledger.read_bytes()
        assert before.startswith(prefix)
        # Exclude even a partially visible record at the observation boundary.
        first = len(before[len(prefix):].splitlines())
        expected = b"".join(
            f"{self.run} {self.pid} {self.generation} {n}\n".encode()
            for n in range(1, first + count + 1)
        )
        ack = self.path / "ack"
        limit = monotonic() + 4
        while not ack.exists() or ack.stat().st_size < len(expected):
            self.live()
            assert monotonic() < limit, "heartbeat stalled"
            sleep(0.02)
        assert ack.read_bytes().startswith(expected)
        assert self.ledger.read_bytes().startswith(prefix + expected)
        assert (self.path / "opens").read_bytes() == b"A"
        self.live()


def test_pm_phase1_writer_stop(request):
    import pytest

    if (sys.platform != "win32" or sys.version_info[:2] != (3, 12)
            or not os.environ.get("XREFKIT_PM_LAB_ROOT", "").strip()):
        pytest.skip("requires Windows Python 3.12 and explicit PM lab opt-in")

    helpers = _reviewed()
    exe = helpers["_base_python"]()
    tmp = helpers["_local"](request.getfixturevalue("tmp_path"), directory=True)
    target, other = tmp / "target", tmp / "peer"
    for root in (target, other):
        root.mkdir()
        (root / "generation").write_bytes(b"A")
        (root / "ledger").touch(exist_ok=False)

    with ExitStack() as stack:
        old = _Attempt(stack, exe, target, "A")
        peer = _Attempt(stack, exe, other, "A")
        old.progress()
        peer.progress()
        (old.path / "request-stop").touch(exist_ok=False)
        marker = target / "stop"
        marker.touch(exist_ok=False)
        old.progress()
        old.stop()
        frozen = old.ledger.read_bytes()
        peer.progress(count=5)
        assert old.ledger.read_bytes() == frozen

        def refused(generation, code):
            attempt = _Attempt(stack, exe, target, generation)
            assert attempt.proc.wait(timeout=5) == code
            attempt.exited(1)
            assert (attempt.path / "opens").read_bytes() == b""
            assert old.ledger.read_bytes() == frozen

        refused("A", STOPPED)
        (target / "generation").write_bytes(b"B")
        marker.unlink()
        refused("A", MISMATCH)
        refused("unrelated", MISMATCH)
        peer.progress()
        fresh = _Attempt(stack, exe, target, "B")
        fresh.progress(prefix=frozen)
        peer.progress()
        fresh.stop()
        peer.stop()
