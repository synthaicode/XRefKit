"""Linux crash recovery with synthetic auth and a local Podman double."""

from contextlib import contextmanager, ExitStack
from io import BytesIO
import json
import multiprocessing
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event

import pytest

if sys.platform != "linux" or not os.access("/dev/shm", os.W_OK | os.X_OK):
    pytest.skip("requires Linux and writable /dev/shm", allow_module_level=True)

from test_pm_gateway_manager import lab, manager
from tools import pm_formal_runner, pm_review_cleanup as cleanup, pm_review_podman


CID = "a" * 64
OTHER = "b" * 64
SECRET = b"synthetic-only-credential\x00\xff"


class Podman:
    """One file per container, visible on both sides of fork."""

    def __init__(self, root):
        self.root = root
        self.failure = None
        self.removals = []
        self.inspected = {}

    def publish(self, name, label, cid=CID):
        key, value = label.split("=", 1)
        row = dict(Id=cid, Name=name, Config=dict(Labels={key: value}))
        (self.root / cid).write_text(json.dumps(row))

    def __call__(self, *args):
        def reply(code, out="", err=""):
            return subprocess.CompletedProcess(args, code, out, err)

        command = next((a for a in args if a in ("inspect", "exists", "rm")), None)
        if not command or any(a in args for a in ("--all", "-a", "prune")):
            pytest.fail(f"unexpected Podman command {args}")
        target = args[-1]
        rows = [json.loads(p.read_text()) for p in self.root.iterdir()]
        row = next((r for r in rows if target in (r["Name"], r["Id"])), None)
        if command == "exists":
            return reply(int(row is None))
        if command == "rm":
            if args[:args.index("rm")] not in ((), ("container",)):
                pytest.fail(f"unexpected removal prefix {args}")
            options = args[args.index("rm") + 1:-1]
            if any(a not in ("-f", "--force", "--ignore", "--") for a in options):
                pytest.fail(f"unsafe removal arguments {args}")
            if target != CID or not row or self.inspected.get(target) != row:
                pytest.fail("removal requires the inspected full container ID")
            self.removals.append(target)
        if command == self.failure:
            return reply(125, err="storage unavailable")
        if not row:
            return reply(125, err=f"Error: no such container: {target}")
        if command == "inspect":
            self.inspected[row["Id"]] = row
            return reply(0, json.dumps([row]))
        (self.root / row["Id"]).unlink()
        return reply(0, row["Id"] + "\n")


@pytest.fixture
def engine(tmp_path, monkeypatch):
    root = tmp_path / "containers"
    root.mkdir()
    fake = Podman(root)
    monkeypatch.setattr(cleanup, "_podman", fake)
    original = subprocess.Popen

    def local(argv, *args, **kwargs):
        if kwargs.get("shell") or Path(argv[0]).name == "podman":
            pytest.fail("real Podman and shell commands forbidden")
        return original(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", local)
    return fake


@pytest.fixture
def source():
    with TemporaryDirectory(dir="/dev/shm") as folder:
        path = Path(folder) / "auth.json"
        path.write_bytes(SECRET)
        path.chmod(0o600)
        before = path.stat()
        yield path
        assert path.lstat().st_ino == before.st_ino
        assert path.stat().st_mode == before.st_mode
        assert path.read_bytes() == SECRET


@pytest.fixture
def state(tmp_path):
    path = tmp_path / "runner"
    path.mkdir(mode=0o700)
    return path


def owner(pipe, state, source, engine, phase):
    if phase == "staged":
        with cleanup.temporary_source(state, BytesIO(SECRET)) as staged:
            pipe.send((staged, cleanup.recover(state)))
            pipe.recv()
        return

    snapshots = []
    if phase == "intent":
        def before_mkdir(event, args):
            if event != "os.mkdir" or snapshots:
                return
            raw, _, fd = args
            path = Path(os.fsdecode(raw))
            if not path.is_absolute() and fd not in (None, -1):
                path = Path(os.readlink(f"/proc/self/fd/{fd}")) / path
            if Path("/dev/shm") in path.absolute().parents:
                files = []
                snapshots.append(files)
                for p in state.rglob("*"):
                    mode = p.lstat().st_mode
                    if stat.S_ISREG(mode) and not mode & 0o077:
                        files.append(p.read_bytes())

        sys.addaudithook(before_mkdir)
    with cleanup.lease(state, source) as job:
        if phase == "intent":
            pipe.send((job.auth, job.name, job.label, snapshots))
            pipe.recv()
            return
        if phase != "copied":
            engine.publish(job.name, job.label)
        if phase == "registered":
            job.created(CID)
        pipe.send((job.auth, job.name, job.label))
        pipe.recv()  # Only SIGKILL should end this lease.


@contextmanager
def running(state, source, engine, phase="registered"):
    ctx = multiprocessing.get_context("fork")
    parent, child = ctx.Pipe()
    process = ctx.Process(target=owner, args=(child, state, source, engine, phase))
    process.start()
    child.close()
    try:
        assert parent.poll(10), "lease owner did not signal readiness"
        yield parent.recv()
    finally:
        process.kill()
        process.join(10)
        parent.close()
        assert process.exitcode == -signal.SIGKILL


def assert_clear(state, engine):
    before = engine.removals.copy()
    for _ in range(2):
        assert cleanup.recover(state) is True
    assert engine.removals == before


def test_intent_precedes_first_shm_mkdir(state, source, engine):
    with running(state, source, engine, "intent") as (auth, name, label, snapshots):
        pass
    assert cleanup.recover(state) is True
    assert not auth.exists()
    files, = snapshots
    assert any(
        name.encode() in data and label.partition("=")[2].encode() in data
        and os.fsencode(auth.parent.name) in data for data in files
    )


def test_staged_source_survives_owner_recovery_until_killed(state, engine):
    with running(state, None, engine, "staged") as (staged, clear):
        assert clear is True
        assert Path("/dev/shm") in staged.parents
        assert staged.resolve(strict=True) == staged
        assert staged.read_bytes() == SECRET
    assert staged.exists()
    assert cleanup.recover(state) is True
    assert not os.path.lexists(staged)
    assert_clear(state, engine)


@pytest.mark.parametrize("phase", ["copied", "published", "registered"])
@pytest.mark.parametrize("startup", ["once", "serve", "runner"])
def test_idle_restart(lab, manager, source, engine, phase, startup):
    state = lab.home / "runner"
    state.mkdir(mode=0o700, exist_ok=True)
    with running(state, source, engine, phase) as (auth, name, label):
        engine.publish(name + "-extra", label, OTHER)
    assert auth.read_bytes() == SECRET
    assert (engine.root / CID).exists() == (phase != "copied")

    if startup == "runner":
        assert pm_formal_runner.incidents(state) == []
    elif startup == "once":
        assert manager.once(lab.home) == []
    else:
        class OneIteration(Event):
            def wait(self, timeout=None):
                self.set()
                return True

        manager.serve(lab.home, OneIteration())

    assert not auth.exists()
    assert list(engine.root.iterdir()) == [engine.root / OTHER]
    assert_clear(state, engine)


def test_busy_then_unresolved_blocks_grant(lab, manager, source, engine):
    state = lab.home / "runner"
    state.mkdir(mode=0o700, exist_ok=True)
    lab.publish(lab.grant())
    receipt = lab.submit("cleanup", "テストの収集を確認して")
    with running(state, source, engine) as (auth, _, _):
        assert cleanup.recover(state) is False
        assert manager.once(lab.home) == []
        assert auth.read_bytes() == SECRET
        assert not engine.removals
    engine.failure = "rm"
    assert manager.once(lab.home) == []
    assert not auth.exists()
    assert cleanup.recover(state) is False
    assert (engine.root / CID).exists()
    engine.failure = None
    summary, = manager.once(lab.home)
    assert (summary["run"], summary["status"]) == (receipt["run"], "completed")
    assert not (engine.root / CID).exists()
    assert_clear(state, engine)


def test_copy_and_registration(state, source, engine, capfd):
    identities = []
    for _ in range(2):
        with cleanup.lease(state, source) as job:
            identities.append((job.name, job.label))
            assert job.name and all(job.label.partition("="))
            path = job.auth
            assert path.resolve(strict=True) == path
            assert Path("/dev/shm") in path.parent.parents
            assert path.parent.stat().st_uid == os.getuid()
            assert not path.parent.stat().st_mode & 0o077
            info = path.lstat()
            assert stat.S_ISREG(info.st_mode) and info.st_nlink == 1
            assert info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o400
            assert not path.samefile(source) and path.read_bytes() == source.read_bytes()
            files = [p for p in state.rglob("*") if p.is_file()]
            intent = b"".join(p.read_bytes() for p in files)
            assert job.name.encode() in intent and job.label.split("=", 1)[1].encode() in intent
            assert b"synthetic-only-credential" not in intent
            for p in files:
                if job.name.encode() in p.read_bytes():
                    assert not p.stat().st_mode & 0o077
            engine.publish(job.name, job.label)
            job.created(CID)
            saved = b"".join(p.read_bytes() for p in state.rglob("*") if p.is_file())
            assert CID.encode() in saved and b"synthetic-only-credential" not in saved
        assert not path.exists() and not (engine.root / CID).exists()
        assert_clear(state, engine)
    assert identities[0][0] != identities[1][0]
    assert identities[0][1] != identities[1][1]
    assert "synthetic-only-credential" not in "".join(capfd.readouterr())


@pytest.mark.parametrize("fault", ["label", "id", "inspect", "rm"])
def test_uncertain_container_survives_until_retry(state, source, engine, fault):
    with running(state, source, engine) as (auth, name, label):
        pass
    if fault == "label":
        engine.publish(name, label + "-foreign")
    elif fault == "id":
        (engine.root / CID).unlink()
        engine.publish(name, label, OTHER)
    else:
        engine.failure = fault
    for _ in range(2):
        assert cleanup.recover(state) is False
        assert not auth.exists()
        assert (engine.root / (OTHER if fault == "id" else CID)).exists()
    if fault != "rm":
        assert not engine.removals
    engine.failure = None
    (engine.root / OTHER).unlink(missing_ok=True)
    engine.publish(name, label)
    assert cleanup.recover(state) is True
    assert not (engine.root / CID).exists()
    assert_clear(state, engine)


def test_failed_exit_releases_secret_but_keeps_intent(state, source, engine):
    engine.failure = "rm"
    try:
        with cleanup.lease(state, source) as job:
            engine.publish(job.name, job.label)
            job.created(CID)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        # Exit may report the failure directly. Recovery must still see it.
        if not engine.removals:
            raise
    assert engine.removals and not job.auth.exists()
    assert cleanup.recover(state) is False
    engine.failure = None
    assert cleanup.recover(state) is True
    assert not (engine.root / CID).exists()
    assert_clear(state, engine)


def test_state_alias_cannot_reclaim_another_runner(state, source, engine):
    alias = state.with_name("alias")
    alias.symlink_to(state, target_is_directory=True)
    with running(state, source, engine) as (auth, _, _):
        pass
    try:
        try:
            result = cleanup.recover(alias)
        except (ValueError, OSError, RuntimeError):
            pass  # Unsafe state is allowed to raise.
        else:
            assert result is False
        assert auth.read_bytes() == SECRET
        assert not engine.removals
    finally:
        assert cleanup.recover(state) is True
    assert not auth.exists() and not (engine.root / CID).exists()


def test_replaced_copy_cannot_redirect_cleanup(state, source, engine):
    with running(state, source, engine, "copied") as (auth, _, _):
        pass
    assert Path("/dev/shm") in auth.parent.parents
    assert auth.resolve(strict=True) == auth
    with ExitStack() as stack:
        directory = os.open(auth.parent, os.O_DIRECTORY | os.O_NOFOLLOW)
        stack.callback(os.close, directory)
        parent = os.fstat(directory)
        assert parent.st_uid == os.getuid() and not parent.st_mode & 0o077
        assert os.path.samestat(parent, auth.parent.resolve(strict=True).stat())

        def entry():
            return os.stat(auth.name, dir_fd=directory, follow_symlinks=False)

        info = entry()
        assert stat.S_ISREG(info.st_mode) and info.st_nlink == 1
        assert info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o400
        assert not os.path.samestat(info, source.stat())
        copy = os.open(auth.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        stack.callback(os.close, copy)
        assert os.path.samestat(info, os.fstat(copy))
        assert os.read(copy, len(SECRET) + 1) == SECRET
        assert os.path.samestat(info, entry())
        os.unlink(auth.name, dir_fd=directory)
        os.symlink(source, auth.name, dir_fd=directory)
        link = os.open(auth.name, os.O_PATH | os.O_NOFOLLOW, dir_fd=directory)
        stack.callback(os.close, link)
        assert stat.S_ISLNK(os.fstat(link).st_mode)
        assert os.readlink(auth.name, dir_fd=directory) == str(source)
        try:
            assert cleanup.recover(state) is False
            assert os.path.samestat(os.fstat(link), entry())
            assert source.read_bytes() == SECRET
        finally:
            try:
                if os.path.samestat(os.fstat(link), entry()):
                    os.unlink(auth.name, dir_fd=directory)
            except FileNotFoundError:
                pass
    assert cleanup.recover(state) is True


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "public", "empty", "misplaced"])
def test_provisioned_source_validation(tmp_path, kind):
    with TemporaryDirectory(dir="/dev/shm") as folder:
        path = (tmp_path if kind == "misplaced" else Path(folder)) / "auth"
        path.write_bytes(SECRET)
        path.chmod(0o600)
        if kind == "symlink":
            link = path.with_suffix(".link")
            link.symlink_to(path)
            path = link
        elif kind == "hardlink":
            os.link(path, path.with_suffix(".link"))
        elif kind == "public":
            path.chmod(0o644)
        elif kind == "empty":
            path.write_bytes(b"")
        with pytest.raises(ValueError):
            pm_review_podman._auth(path)
