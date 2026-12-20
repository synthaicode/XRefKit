"""Prospective tests for the offline five-file check only."""

import builtins
import getpass
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import webbrowser

import pytest

from host import pilot_start


README = "repo/README.md"
FILES = {
    "pilot_start.py": b"# launcher\r\n",
    "pilot_core.py": b"# core\r\n",
    "pilot_ui.py": b"# ui\r\n",
    "profile.json": b'{"sid":"00000000-0000-4000-8000-000000000001","owner":"S-1-5-21-1-2-3-1001"}',
    README: "調査用の資料\r\n".encode("utf-8"),
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def publish(base, raw):
    (base / "PILOT.json").write_bytes(raw)
    return digest(raw)


@pytest.fixture
def pilot(tmp_path):
    base = tmp_path.resolve() / "専用試験"
    (base / "repo").mkdir(parents=True)
    for name, data in FILES.items():
        (base / name).write_bytes(data)
    manifest = {name: digest(data) for name, data in FILES.items()}
    return base, manifest, publish(base, json.dumps(manifest).encode())


def snapshot(root):
    return {
        path.name: ("link", os.readlink(path)) if path.is_symlink()
        else snapshot(path) if path.is_dir() else path.read_bytes()
        for path in root.iterdir()
    }


class ReparseStat:
    def __init__(self, info):
        self.info = info
        self.st_file_attributes = getattr(info, "st_file_attributes", 0) | stat.FILE_ATTRIBUTE_REPARSE_POINT

    def __getattr__(self, name):
        return getattr(self.info, name)


@pytest.fixture
def check(monkeypatch, capfd):
    def invoke(base, pin, *, valid=False, blocked=(), reparse=None):
        before = snapshot(base.parent)
        violations = []

        def forbidden(*args, **kwargs):
            violations.append(args)
            pytest.fail(f"unexpected external operation {args!r}")

        def guard(original):
            def checked(*positional, **kwargs):
                path = positional[0] if positional else kwargs.get("file", kwargs.get("path", "."))
                args = positional[1:]
                target = Path(os.path.abspath(os.fsdecode(path)))
                metadata = original in (real_stat, real_lstat)
                if not target.is_relative_to(base.parent) and not (metadata and target in base.parents):
                    forbidden("outside fixture", target)
                if original in (builtin_open, io_open, os_open) and any(
                    target.is_relative_to(root) for root in blocked
                ):
                    forbidden("content access through link or target", target)
                if original is os_open:
                    flags = args[0] if args else kwargs["flags"]
                    if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
                        forbidden("write", target)
                elif original in (builtin_open, io_open):
                    mode = args[0] if args else kwargs.get("mode", "r")
                    if set(mode) & set("wax+"):
                        forbidden("write", target)
                return original(*positional, **kwargs)
            return checked

        real_stat, real_lstat, os_open = os.stat, os.lstat, os.open
        builtin_open, io_open = builtins.open, io.open
        with monkeypatch.context() as patch:
            def install(module, name, replacement):
                original = getattr(module, name)
                for alias, value in list(vars(pilot_start).items()):
                    if value is original:
                        patch.setattr(pilot_start, alias, replacement)
                patch.setattr(module, name, replacement)

            for module, name in (
                (subprocess, "Popen"), (subprocess, "run"), (os, "system"), (os, "getlogin"),
                (getpass, "getuser"), (socket, "socket"), (socket, "getaddrinfo"),
                (webbrowser, "open"),
            ):
                install(module, name, forbidden)
            if hasattr(os, "startfile"):
                install(os, "startfile", forbidden)
            for module, name in (
                (builtins, "open"), (io, "open"), (os, "open"), (os, "stat"),
                (os, "lstat"), (os, "scandir"), (os, "listdir"),
            ):
                install(module, name, guard(getattr(module, name)))
            if reparse is not None:
                real_path_lstat = Path.lstat

                def simulated_lstat(path):
                    info = real_path_lstat(path)
                    return ReparseStat(info) if path == reparse else info

                patch.setattr(Path, "lstat", simulated_lstat)
            if valid:
                assert pilot_start.verify_files(base, pin) is True
            else:
                with pytest.raises(ValueError) as error:
                    pilot_start.verify_files(base, pin)
                assert error.type is ValueError

        assert not violations
        assert capfd.readouterr() == ("", "")
        assert snapshot(base.parent) == before

    return invoke


def test_exact_manifest_bytes(pilot, check):
    base, manifest, pin = pilot
    check(base, pin, valid=True)
    reordered = dict(reversed(list(manifest.items())))
    new_pin = publish(base, json.dumps(reordered, indent=2).encode())
    check(base, pin)
    check(base, new_pin, valid=True)


@pytest.mark.parametrize("mutation", ["changed", "short", "nonhex"])
def test_external_pin(pilot, check, mutation):
    base, _, pin = pilot
    changed = ("1" if pin[0] == "0" else "0") + pin[1:]
    check(base, {"changed": changed, "short": pin[:-1], "nonhex": "g" + pin[1:]}[mutation])


@pytest.mark.parametrize("name", FILES)
@pytest.mark.parametrize("mutation", ["changed", "missing", "directory"])
def test_payload(pilot, check, name, mutation):
    base, _, pin = pilot
    path = base / name
    if mutation == "changed":
        path.write_bytes(b"!" + FILES[name][1:])
    else:
        path.unlink()
        if mutation == "directory":
            path.mkdir()
    check(base, pin)


def test_readme_line_endings(pilot, check):
    base, _, pin = pilot
    (base / README).write_bytes(FILES[README].replace(b"\r\n", b"\n"))
    check(base, pin)


def test_missing_manifest(pilot, check):
    base, _, pin = pilot
    (base / "PILOT.json").unlink()
    check(base, pin)


@pytest.mark.parametrize("mutation", [
    "malformed", "array", "missing", "duplicate", "extra", "alias",
    "uppercase", "short", "nonhex", "nonstring",
])
def test_repinned_manifest(pilot, check, mutation):
    base, manifest, _ = pilot
    value = manifest[README]
    if mutation == "missing":
        del manifest[README]
    elif mutation == "alias":
        manifest["repo/./README.md"] = manifest.pop(README)
    elif mutation == "extra":
        (base / "extra").write_bytes(b"extra")
        manifest["extra"] = digest(b"extra")
    elif mutation in ("uppercase", "short", "nonhex", "nonstring"):
        manifest[README] = {
            "uppercase": value.upper(), "short": value[:-1],
            "nonhex": "z" + value[1:], "nonstring": 42,
        }[mutation]
    raw = json.dumps(manifest)
    if mutation == "duplicate":
        raw = raw[:-1] + f', "{README}": "{value}"}}'
    elif mutation == "malformed":
        raw = raw[:-1]
    elif mutation == "array":
        raw = json.dumps(list(manifest.items()))
    check(base, publish(base, raw.encode()))


@pytest.mark.parametrize("name", ["PILOT.json", "pilot_core.py", "repo"])
def test_matching_link(pilot, check, name):
    base, _, pin = pilot
    path = base / name
    target = base.parent / "target"
    path.rename(target)
    try:
        path.symlink_to(target, target_is_directory=target.is_dir())
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314:
            raise
        pytest.skip("Windows symlink privilege unavailable (1314)")
    check(base, pin, blocked=(path, target))


@pytest.mark.parametrize("name", ["PILOT.json", "pilot_core.py", "repo"])
def test_simulated_reparse_point(pilot, check, name):
    base, _, pin = pilot
    path = base / name
    check(base, pin, blocked=(path,), reparse=path)
