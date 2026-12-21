"""Offline consistency only. No authentication or live authorization.

The guard covers calls, not import-time effects. Link coverage depends on
filesystem capabilities and privileges. Junctions require Windows.
"""

import builtins
import errno
import getpass
import hashlib
import io
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
from contextlib import ExitStack
from functools import partial
from pathlib import Path
from unittest.mock import patch

import pytest

from tools.pm_phase1_isolation import verify_pair


ROLES = ("manager", "candidate")
PINS = {"manager": "a" * 40, "candidate": "b" * 40}
WINDOWS = os.name == "nt"
INTERPRETERS = ("venv/bin/python", "venv/Scripts/python.exe")
PACKAGE = "source/packages/xrefkit-skills-project-management"
MODULE = PACKAGE + "/src/xrefkit_skills_project_management/chat_intake.py"
BIND, OBS = "config/binding.json", "config/observed.json"
FILES = (BIND, OBS, INTERPRETERS[WINDOWS], MODULE)
DIRS = ("ledger",) + tuple(sorted({p.as_posix() for f in FILES for p in Path(f).parents}))
FIELDS = {
    BIND: ("registration", "revision", "source", "python", "ledger", "prefix"),
    OBS: ("registration", "revision", "prefix", "ledger", "pid", "module", "sha256"),
}
each_role = pytest.mark.parametrize("role", ROLES)


def peer(role):
    return "candidate" if role == "manager" else "manager"


def write(path, obj):
    path.write_bytes(json.dumps(obj).encode())


def read(path):
    return json.loads(path.read_bytes())


def change(base, docs, **values):
    for doc in docs:
        write(base / doc, {**read(base / doc), **values})


def lab(tmp_path):
    root = tmp_path / "lab"
    expected = {}
    for role, pid in zip(ROLES, (1, 202)):
        base = root / role
        python = base / INTERPRETERS[WINDOWS]
        module = base / MODULE
        for directory in (base / "config", base / "ledger", python.parent, module.parent):
            directory.mkdir(parents=True)
        python.write_bytes(b"inert")
        (base / "ledger/entry").write_bytes(b"private entry")
        (base / "config/credentials.json").write_bytes(b'{"token":"synthetic"}')
        write(base / BIND, {
            "registration": "xrefkit_pm_" + role, "revision": PINS[role],
            "source": str(base / "source"), "python": str(python),
            "ledger": str(base / "ledger"), "prefix": str(base / "venv"),
        })
        data = f"# {role}\r\n".encode()
        module.write_bytes(data)
        expected[role] = {
            "registration": f"xrefkit_pm_{role}", "revision": PINS[role],
            "prefix": str(base / "venv"), "ledger": str(base / "ledger"),
            "pid": pid, "module": str(module), "sha256": hashlib.sha256(data).hexdigest(),
        }
        write(base / OBS, expected[role])
    return root, expected


def snapshot(path):
    info = path.lstat()
    link = stat.S_ISLNK(info.st_mode) or getattr(info, "st_reparse_tag", 0)
    content = None
    if link:
        content = os.readlink(path)
    elif stat.S_ISREG(info.st_mode):
        content = path.read_bytes()
    yield path, (info.st_mode, info.st_mtime_ns, content)
    if not link and stat.S_ISDIR(info.st_mode):
        for child in path.iterdir():
            yield from snapshot(child)


def checked(tmp_path, root, pins=None, denied=None, *, probe=None):
    before = dict(snapshot(tmp_path))
    allowed = {tmp_path / "lab" / role / name for role in ROLES for name in (BIND, OBS, MODULE)}
    links = {path for path, (_, _, content) in before.items() if isinstance(content, str)}
    attempts = []
    descriptors = {}

    def forbid(name, *args, **kwargs):
        attempts.append(name)
        raise AssertionError(name)

    def guard(original, *args, **kwargs):
        file = args[0] if args else kwargs.get("file", kwargs.get("path"))
        mode = args[1] if len(args) > 1 else kwargs.get("flags", kwargs.get("mode", "r"))
        if isinstance(mode, int):
            if mode & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC):
                forbid("write flags")
        elif set(mode) - set("rbt"):
            forbid("write mode")
        if isinstance(file, int):
            if file not in descriptors:
                forbid("unknown descriptor")
            try:
                current = os.fstat(file)
            except OSError:
                forbid("closed descriptor")
            if not os.path.samestat(current, descriptors[file]):
                forbid("reused descriptor")
            return original(*args, **kwargs)
        path = Path(os.fsdecode(file))
        if path not in allowed or path in links or links.intersection(path.parents):
            forbid(str(path))
        if path == denied:
            raise PermissionError(path)
        result = original(*args, **kwargs)
        if isinstance(result, int):
            descriptors[result] = os.fstat(result)
        return result

    blocked = {
        os: "system popen startfile kill killpg fork execv execve posix_spawn posix_spawnp "
            "spawnv spawnve spawnvp spawnvpe mkdir remove unlink rmdir rename replace link "
            "symlink truncate chmod chown utime chdir putenv unsetenv getenv getpid getppid",
        subprocess: "Popen run call check_call check_output",
        socket: "socket create_connection getaddrinfo gethostbyname",
        getpass: "getpass getuser",
        type(os.environ): "__getitem__",
    }
    try:
        with ExitStack() as stack:
            # Cover direct imports of the same functions as well as module lookups.
            replacements = {}
            for owner, names in blocked.items():
                for name in names.split():
                    if hasattr(owner, name):
                        replacement = partial(forbid, name)
                        replacements[id(getattr(owner, name))] = replacement
                        stack.enter_context(patch.object(owner, name, replacement))
            for owner in (builtins, io, os):
                replacement = partial(guard, owner.open)
                replacements[id(owner.open)] = replacement
                stack.enter_context(patch.object(owner, "open", replacement))
            verifier = sys.modules[verify_pair.__module__]
            for name, value in list(vars(verifier).items()):
                if id(value) in replacements:
                    stack.enter_context(patch.object(verifier, name, replacements[id(value)]))
            if probe is not None:
                return probe()
            return verify_pair(root, dict(PINS) if pins is None else pins)
    finally:
        assert dict(snapshot(tmp_path)) == before
        assert not attempts


def test_guard_readonly_fdopen(tmp_path):
    root, _ = lab(tmp_path)
    path = root / "manager" / MODULE
    expected = path.read_bytes()

    def probe():
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0))
        try:
            with os.fdopen(fd, "rb", closefd=False) as stream:
                return stream.read()
        finally:
            os.close(fd)

    assert checked(tmp_path, root, probe=probe) == expected


def reject(tmp_path, root, **kwargs):
    with pytest.raises(ValueError):
        checked(tmp_path, root, **kwargs)


@pytest.mark.parametrize("order", [ROLES, ROLES[::-1]])
def test_valid(tmp_path, order):
    root, expected = lab(tmp_path)
    result = checked(tmp_path, root, {role: PINS[role] for role in order})
    assert isinstance(result, dict) and result == expected
    for observation in result.values():
        assert isinstance(observation, dict) and type(observation["pid"]) is int


@pytest.mark.parametrize("case", ["relative", "missing", "file"])
def test_root(tmp_path, monkeypatch, case):
    root, _ = lab(tmp_path)
    if case == "relative":
        monkeypatch.chdir(tmp_path)
        root = Path("lab")
    else:
        root = tmp_path / case
        if case == "file":
            root.touch()
    reject(tmp_path, root)


@each_role
@pytest.mark.parametrize("case", ["missing", "renamed", "extra", "swapped", "equal"])
def test_roles(tmp_path, role, case):
    root, _ = lab(tmp_path)
    pins = dict(PINS)
    if case == "missing":
        del pins[role]
    elif case == "renamed":
        pins["other"] = pins.pop(role)
    elif case == "extra":
        pins["other"] = "c" * 40
    elif case == "swapped":
        pins = {key: PINS[peer(key)] for key in ROLES}
    else:
        pins[role] = pins[peer(role)]
        change(root / role, FIELDS, revision=pins[role])
    reject(tmp_path, root, pins=pins)


@each_role
@pytest.mark.parametrize("pin", ["c"*39, "c"*41, "C"*40, "g"*40, "c"*40 + "\n", 123])
def test_pin_format(tmp_path, role, pin):
    root, _ = lab(tmp_path)
    change(root / role, FIELDS, revision=pin)
    reject(tmp_path, root, pins={**PINS, role: pin})


@each_role
@pytest.mark.parametrize("doc", FIELDS)
@pytest.mark.parametrize("raw", [b"{", b'{"bad":"\xff"}', b"[]", b"null", b""])
def test_invalid_json(tmp_path, role, doc, raw):
    root, _ = lab(tmp_path)
    (root / role / doc).write_bytes(raw)
    reject(tmp_path, root)


@each_role
@pytest.mark.parametrize("doc,key", [(d, k) for d in FIELDS for k in FIELDS[d]])
@pytest.mark.parametrize("case", ["omit", "null", "duplicate", "escaped"])
def test_keys(tmp_path, role, doc, key, case):
    root, _ = lab(tmp_path)
    path = root / role / doc
    obj = read(path)
    if case == "omit":
        del obj[key]
        write(path, obj)
    elif case == "null":
        write(path, {**obj, key: None})
    else:
        first = f'"{key}":{json.dumps(obj[key])}'
        if case == "escaped":
            first = f'"\\u{ord(key[0]):04x}{key[1:]}":"wrong"'
        path.write_bytes(("{" + first + "," + json.dumps(obj)[1:]).encode())
    reject(tmp_path, root)


@each_role
@pytest.mark.parametrize("doc", FIELDS)
def test_extra_key(tmp_path, role, doc):
    root, _ = lab(tmp_path)
    change(root / role, [doc], extra=True)
    reject(tmp_path, root)


@each_role
@pytest.mark.parametrize("docs", [(BIND,), (OBS,), (BIND, OBS)])
@pytest.mark.parametrize("field", ["registration", "revision"])
@pytest.mark.parametrize("other", ["peer", "unrelated"])
def test_identity(tmp_path, role, docs, field, other):
    root, expected = lab(tmp_path)
    value = {"registration": "xrefkit_pm_other", "revision": "c"*40}[field]
    if other == "peer":
        value = expected[peer(role)][field]
    change(root / role, docs, **{field: value})
    reject(tmp_path, root)


@each_role
@pytest.mark.parametrize("name", DIRS + FILES)
@pytest.mark.parametrize("replace", [False, True])
def test_required_entry(tmp_path, role, name, replace):
    root, _ = lab(tmp_path)
    path = root / role / name
    if path.is_dir():
        shutil.rmtree(path)
        if replace:
            path.touch()
    else:
        path.unlink()
        if replace:
            path.mkdir()
    reject(tmp_path, root)


@each_role
@pytest.mark.parametrize("name", [BIND, OBS, MODULE])
def test_unreadable(tmp_path, role, name):
    root, _ = lab(tmp_path)
    reject(tmp_path, root, denied=root / role / name)


PATHS = ("source", "python", "prefix", "ledger", "module")
PATH_CASES = [
    (key, docs)
    for key in PATHS
    for docs in ((BIND,), (OBS,), (BIND, OBS))
    if all(key in FIELDS[doc] for doc in docs)
]


@each_role
@pytest.mark.parametrize("key,docs", PATH_CASES)
@pytest.mark.parametrize("case", ["relative", "inside", "outside", "escape"])
def test_declared_path(tmp_path, role, key, docs, case):
    root, _ = lab(tmp_path)
    base = root / role
    original = Path(read(base / docs[0])[key])
    if case == "relative":
        wrong = original.relative_to(base)
    else:
        parent = base if case == "inside" else tmp_path
        wrong = parent / "decoy" / original.relative_to(base)
        wrong.parent.mkdir(parents=True, exist_ok=True)
        if original.is_dir():
            shutil.copytree(original, wrong)
        else:
            shutil.copyfile(original, wrong)
        if case == "escape":
            wrong = base / ".." / ".." / wrong.relative_to(tmp_path)
    change(base, docs, **{key: str(wrong)})
    reject(tmp_path, root)


@each_role
def test_wrong_platform(tmp_path, role):
    root, _ = lab(tmp_path)
    base = root / role
    wrong = base / INTERPRETERS[not WINDOWS]
    wrong.parent.mkdir()
    wrong.write_bytes(b"inert")
    change(base, [BIND], python=str(wrong))
    reject(tmp_path, root)


@each_role
@pytest.mark.parametrize("key", PATHS)
@pytest.mark.parametrize("swap", [False, True])
def test_shared_or_swapped(tmp_path, role, key, swap):
    root, observed = lab(tmp_path)
    bindings = {r: read(root / r / BIND) for r in ROLES}
    keys = {
        "source": ("source", "module", "sha256"), "prefix": ("prefix", "python"),
        "module": ("module", "sha256"),
    }.get(key, (key,))
    for target in ROLES if swap else (role,):
        for doc, records in ((BIND, bindings), (OBS, observed)):
            other = records[peer(target)]
            change(root / target, [doc], **{k: other[k] for k in keys if k in other})
    reject(tmp_path, root)


def make_link(kind, target, path):
    if kind == "hardlink":
        os.link(target, path)
    elif kind == "junction":
        import _winapi

        _winapi.CreateJunction(str(target), str(path))
    else:
        path.symlink_to(target, target_is_directory=target.is_dir())


def require_link(tmp_path, kind, directory=False):
    target, path = tmp_path / "probe-target", tmp_path / "probe-link"
    if directory:
        target.mkdir()
    else:
        target.touch()
    try:
        make_link(kind, target, path)
    except NotImplementedError as exc:
        pytest.skip(f"{kind} unsupported: {exc}")
    except OSError as exc:
        # Windows invalid function, not supported, or privilege not held.
        code = getattr(exc, "winerror", None)
        if code is None:
            unavailable = errno.errorcode.get(exc.errno) in (
                "ENOSYS", "ENOTSUP", "EOPNOTSUPP", "EPERM",
            )
        else:
            unavailable = code in (1, 50, 1314)
        if not unavailable:
            raise
        pytest.skip(f"{kind} unavailable: {exc}")
    if kind == "junction":
        path.rmdir()
    else:
        path.unlink()
    if directory:
        target.rmdir()
    else:
        target.unlink()


def test_hardlinked_interpreters(tmp_path):
    require_link(tmp_path, "hardlink")
    root, _ = lab(tmp_path)
    path = root / "candidate" / INTERPRETERS[WINDOWS]
    path.unlink()
    target = root / "manager" / INTERPRETERS[WINDOWS]
    make_link("hardlink", target, path)
    assert path.samefile(target)
    reject(tmp_path, root)


@each_role
@pytest.mark.parametrize("outside", [False, True])
@pytest.mark.parametrize("kind,name", [
    (kind, name)
    for kind in ("symlink", "junction")
    for name in ("root",) + DIRS + (FILES if kind == "symlink" else ())
])
def test_links(tmp_path, role, outside, kind, name):
    if kind == "junction" and not WINDOWS:
        pytest.skip("junctions require Windows")
    root, _ = lab(tmp_path)
    path = root if name == "root" else root / role / name
    # A root link necessarily points outside its own lexical tree.
    parent = tmp_path if outside or path == root else root
    target = parent / ("external" if outside else "internal")
    require_link(tmp_path, kind, path.is_dir())
    path.rename(target)
    make_link(kind, target, path)
    try:
        assert path.samefile(target)
        reject(tmp_path, root)
    finally:
        if kind == "junction":
            path.rmdir()
        else:
            path.unlink()


@each_role
@pytest.mark.parametrize("pid", [0, -1, True, 3.0, "3", "peer"])
def test_pid(tmp_path, role, pid):
    root, expected = lab(tmp_path)
    if pid == "peer":
        pid = expected[peer(role)]["pid"]
    change(root / role, [OBS], pid=pid)
    reject(tmp_path, root)


@each_role
@pytest.mark.parametrize("case", ["uppercase", "short", "nonhex", "peer", "altered"])
def test_digest(tmp_path, role, case):
    root, expected = lab(tmp_path)
    digest = expected[role]["sha256"]
    wrong = {
        "uppercase": digest.upper(), "short": digest[:-1], "nonhex": "g" + digest[1:],
        "peer": expected[peer(role)]["sha256"],
        "altered": ("1" if digest[0] == "0" else "0") + digest[1:],
    }[case]
    change(root / role, [OBS], sha256=wrong)
    reject(tmp_path, root)


@each_role
def test_recheck_module_bytes(tmp_path, role):
    root, expected = lab(tmp_path)
    assert checked(tmp_path, root) == expected
    module = root / role / MODULE
    previous = module.stat()
    module.write_bytes(b"!" + module.read_bytes()[1:])
    os.utime(module, ns=(previous.st_atime_ns, previous.st_mtime_ns))
    reject(tmp_path, root)
