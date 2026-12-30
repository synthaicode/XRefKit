"""Private, single-slot Linux Podman cleanup for formal review."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import threading

_SHM = Path("/dev/shm")
_LIMIT = 1024 * 1024
_owner = threading.local()


class CleanupError(RuntimeError):
    """The slot cannot be released for dispatch."""


def _podman(*args):
    return subprocess.run(["podman", "--remote=false", *args], text=True,
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, timeout=300)


def _require(ok):
    if not ok:
        raise ValueError("unsafe review resource")


def _directory(path):
    info = path.lstat()
    _require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
             and not info.st_mode & 0o077)
    return info


def _private(info):
    _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
             and info.st_uid == os.geteuid() and not info.st_mode & 0o077)


@contextmanager
def _locked(state, *, create=False):
    """Borrow only the calling thread's active staging lock, once at a time."""
    state = state.absolute()
    _require(".." not in state.parts and state.resolve() == state)
    root = state / ".review-cleanup"
    if not create:
        try:
            root.lstat()
        except FileNotFoundError:
            yield None
            return
    _require(sys.platform == "linux")
    import fcntl

    if create:
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
    _directory(state)
    if create:
        root.mkdir(mode=0o700, exist_ok=True)
    info = _directory(root)
    active = getattr(_owner, "stage", None)
    if active and active[:2] == (os.getpid(), root):
        _require(os.path.samestat(info, os.fstat(active[2])))
        _owner.stage = None
        try:
            yield root, active[2], True
        finally:
            _owner.stage = active
        return

    fd = os.open(root, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _require(os.path.samestat(info, os.fstat(fd)))
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if create:
            parent = os.open(state, os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(parent)
            finally:
                os.close(parent)
        yield root, fd, False
    finally:
        # Never LOCK_UN. An outstanding create inherits this open description.
        os.close(fd)


def _unique(pairs):
    result = dict(pairs)
    _require(len(result) == len(pairs))
    return result


def _full(cid):
    _require(isinstance(cid, str) and re.fullmatch("[0-9a-f]{64}", cid))
    return cid


class _Intent:
    def __init__(self, root, fd, kind, token, owner):
        _require(isinstance(token, str) and re.fullmatch("[0-9a-f]{32}", token))
        _require(isinstance(owner, str) and re.fullmatch("[0-9a-f]{32}", owner))
        self.fd = fd
        self.path = root / kind
        self.kind = kind
        info = os.fstat(fd)
        self.name = f"xrefkit-{kind}-{info.st_dev:x}-{info.st_ino:x}-{token}"
        self.label = "io.xrefkit.review=" + owner
        self.auth = _SHM / self.name / "auth.json"
        self.token = token
        self.cid = None
        self.identity = None
        self.journal = None
        self.confirmed = False
        self.cleanup_stage = "secret"
        self.cleanup_code = None

    def _record(self):
        return dict(token=self.token, name=self.name, label=self.label,
                    cid=self.cid, identity=self.identity)

    def _check_journal(self):
        _require(os.path.samestat(os.fstat(self.fd), self.path.parent.lstat()))
        if self.journal is None:
            _require(not os.path.lexists(self.path))
        else:
            info = self.path.lstat()
            _private(info)
            _require(os.path.samestat(info, self.journal))

    def save(self):
        self._check_journal()
        tmp = self.path.with_suffix(".next")
        fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as stream:
            json.dump(self._record(), stream)
            stream.flush()
            os.fsync(fd)
            info = os.fstat(fd)
        _private(info)
        _require(os.path.samestat(info, tmp.lstat()))
        tmp.replace(self.path)
        self.journal = info
        os.fsync(self.fd)

    def created(self, cid):
        _require(self.kind == "lease" and self.cid is None)
        self.cid = _full(cid)
        self.save()

    def copy(self, stream):
        _require(_SHM.resolve(strict=True) == _SHM)
        self.auth.parent.mkdir(mode=0o700)
        fd = os.open(self.auth, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o400)
        with os.fdopen(fd, "wb") as dest:
            info = os.fstat(fd)
            self.identity = [self.auth.parent.stat().st_ino, info.st_dev, info.st_ino]
            self.save()
            size = 0
            while True:
                chunk = stream.read(min(65536, _LIMIT + 1 - size))
                _require(isinstance(chunk, bytes))
                if not chunk:
                    break
                size += len(chunk)
                _require(size <= _LIMIT)
                dest.write(chunk)
            _require(size)
            os.fchmod(fd, 0o400)

    def unlink(self):
        _require(_SHM.resolve(strict=True) == _SHM)
        folder = self.auth.parent
        try:
            parent = _directory(folder)
        except FileNotFoundError:
            return
        if self.identity:
            _require(parent.st_ino == self.identity[0])
        fd = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            _require(os.path.samestat(parent, os.fstat(fd)))
            try:
                info = os.stat(self.auth.name, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                _private(info)
                _require(stat.S_IMODE(info.st_mode) == 0o400)
                if self.identity is None:
                    _require(info.st_size == 0)
                else:
                    _require(self.identity == [parent.st_ino, info.st_dev, info.st_ino])
                os.unlink(self.auth.name, dir_fd=fd)
            _require(os.path.samestat(parent, folder.lstat()))
            folder.rmdir()
        finally:
            os.close(fd)

    def verify(self, row):
        cid = _full(row["Id"])
        key, value = self.label.split("=", 1)
        _require(row["Name"] == self.name and row["Config"]["Labels"][key] == value
                 and self.cid in (None, cid))
        return cid

    def remove(self):
        self.cleanup_stage = "ownership"
        exists = _podman("container", "exists", self.name).returncode
        if exists == 0:
            result = _podman("container", "inspect", self.name)
            _require(result.returncode == 0)
            rows = json.loads(result.stdout, object_pairs_hook=_unique)
            _require(isinstance(rows, list) and len(rows) == 1)
            cid = self.verify(rows[0])
            if self.cid is None:
                self.created(cid)
            self.cleanup_stage = "rm"
            self.cleanup_code = _podman("rm", "-f", cid).returncode
            _require(self.cleanup_code == 0)
            self.cleanup_stage = "exists"
            self.cleanup_code = None
            _require(_podman("container", "exists", self.name).returncode == 1)
        else:
            _require(exists == 1)
        if self.cid:
            self.cleanup_stage = "exists"
            self.cleanup_code = _podman("container", "exists", self.cid).returncode
            _require(self.cleanup_code == 1)

    def finish(self):
        try:
            self.unlink()
            self._check_journal()
            if self.kind == "lease":
                self.remove()
            self._check_journal()
            self.path.unlink()
            os.fsync(self.fd)
            self.confirmed = True
        except Exception:
            raise CleanupError("review cleanup unconfirmed") from None


def _retry(root, fd, kind):
    path = root / kind
    tmp = path.with_suffix(".next")
    try:
        _private(tmp.lstat())
        tmp.unlink()
    except FileNotFoundError:
        pass
    try:
        _private(path.lstat())
        handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return
    with os.fdopen(handle, "rb") as stream:
        info = os.fstat(handle)
        _private(info)
        _require(info.st_size <= 2048)
        data = json.loads(stream.read(2049), object_pairs_hook=_unique)
    job = _Intent(root, fd, kind, data["token"], data["label"].partition("=")[2])
    job.journal = info
    if data["cid"] is not None:
        _require(kind == "lease")
        job.cid = _full(data["cid"])
    identity = data["identity"]
    if identity is not None:
        _require(isinstance(identity, list) and len(identity) == 3
                 and all(type(i) is int and i >= 0 for i in identity))
        job.identity = identity
    _require(data == job._record())
    job.finish()


def _clear(root, fd, staged):
    clear = True
    for kind in (("lease",) if staged else ("source", "lease")):
        try:
            _retry(root, fd, kind)
        except Exception:
            clear = False
    return clear


def recover(state: Path) -> bool:
    """No resources are created on an idle startup."""
    try:
        with _locked(state) as slot:
            return slot is None or _clear(*slot)
    except (OSError, RuntimeError, ValueError):
        return False


@contextmanager
def _reserve(state, kind, stream):
    with _locked(state, create=True) as slot:
        root, fd, staged = slot
        if (staged and kind == "source") or not _clear(*slot):
            raise CleanupError("review slot unavailable")
        job = _Intent(root, fd, kind, secrets.token_hex(16), secrets.token_hex(16))
        _require(not os.path.lexists(job.auth.parent))
        job.save()
        try:
            job.copy(stream)
            yield job
        finally:
            job.finish()


@contextmanager
def temporary_source(state: Path, stream):
    """Stage bounded binary stdin for use within this synchronous context."""
    with _reserve(state, "source", stream) as job:
        previous = getattr(_owner, "stage", None)
        _owner.stage = os.getpid(), job.path.parent, job.fd
        try:
            yield job.auth
        finally:
            _owner.stage = previous


@contextmanager
def lease(state: Path, source: Path):
    """The formal adapter validates provisioning before entering this scope."""
    info = source.lstat()
    _private(info)
    fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        opened = os.fstat(fd)
        _private(opened)
        _require(os.path.samestat(info, opened))
        with _reserve(state, "lease", stream) as job:
            stream.close()
            yield job
