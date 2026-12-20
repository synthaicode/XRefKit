"""Dedicated Windows pilot. Run with python -I -B pilot_start.py PIN [--check]."""

import csv
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import threading
from types import ModuleType
from uuid import UUID


_FILES = {"pilot_start.py", "pilot_core.py", "pilot_ui.py", "profile.json", "repo/README.md"}
_STAGE = "d485af7f8cd5ab9dfc08f3fe8350a13740e120dd1a9e54ec930125175e83f8ac"


def _require(ok):
    if not ok:
        raise ValueError


def _directory(path):
    info = path.lstat()
    _require(not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    if stat.S_ISDIR(info.st_mode):
        return True
    _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    return False


def _pinned(path, digest):
    _require(not _directory(path))
    data = path.read_bytes()
    _require(type(digest) is str and hashlib.sha256(data).hexdigest() == digest)
    return data


def _document(data):
    def unique(pairs):
        result = dict(pairs)
        _require(len(result) == len(pairs))
        return result

    result = json.loads(data.decode("utf-8"), object_pairs_hook=unique)
    _require(isinstance(result, dict))
    return result


def verify_files(base: Path, pin: str) -> bool:
    """Verify exact bytes using only fixed paths in the supplied tree."""
    try:
        _require(isinstance(base, Path) and ".." not in base.parts)
        for parent in reversed(base.parents):
            _require(_directory(parent))
        _require(_directory(base) and _directory(base / "repo"))
        files = _document(_pinned(base / "PILOT.json", pin))
        _require(files.keys() == _FILES)
        for name in _FILES:
            _pinned(base / name, files[name])
        return True
    except (OSError, ValueError, TypeError, RecursionError, OverflowError):
        raise ValueError from None


def _session(base):
    profile = _document((base / "profile.json").read_bytes())
    _require(profile.keys() == {"sid", "owner"})
    session = UUID(profile["sid"])
    _require(session.version == 4 and str(session) == profile["sid"])
    output = subprocess.check_output(
        [r"C:\Windows\System32\whoami.exe", "/user", "/fo", "csv", "/nh"],
        stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5,
    )
    # Only the ASCII SID matters, independent of the account name's code page.
    (row,) = output.splitlines()
    _, owner = next(csv.reader([row.decode("latin-1")], strict=True))
    _require(re.fullmatch(r"S-1-[0-9]+(?:-[0-9]+)+", owner, re.I))
    _require(owner.casefold() == profile["owner"].casefold())
    return str(session)


def _check_tree(directory):
    for entry in directory.iterdir():
        if _directory(entry):
            _check_tree(entry)


def _imports(base):
    bundle = base / "bundle"
    _require(_directory(bundle))
    stage = _document(_pinned(bundle / "STAGE.json", _STAGE))
    path = bundle / "preflight.py"
    source = _pinned(path, stage["files"]["preflight.py"])
    # Execute only the authenticated bytes, bypassing import lookup and cached code.
    preflight = ModuleType("preflight")
    preflight.__file__ = str(path)
    exec(compile(source, str(path), "exec"), vars(preflight))
    preflight.verify(bundle, _STAGE)

    staged = {name.split("/")[0].removesuffix(".py") for name in stage["files"]}
    local = staged | {"pilot_core", "pilot_ui"}
    _require(not any(name.partition(".")[0] in local for name in sys.modules))
    sys.modules["preflight"] = preflight
    sys.path[:0] = [str(bundle), str(base)]
    import pilot_core
    import pilot_ui

    preflight.check_origins(base, {"pilot_core": pilot_core, "pilot_ui": pilot_ui})
    loaded = {}
    for name, module in sys.modules.copy().items():
        if name.partition(".")[0] not in staged:
            continue
        if getattr(module, "__file__", None) is None:
            _require(list(module.__path__) == [str(bundle.joinpath(*name.split(".")))])
        else:
            loaded[name] = module
    preflight.check_origins(bundle, loaded)
    return pilot_core, pilot_ui


def _serve(server, smoke):
    host, port = server.server_address
    _require(host == "127.0.0.1" and 0 < port <= 65535)
    _require(re.fullmatch(r"[A-Za-z0-9_-]+", server.csrf_token))
    url = f"http://127.0.0.1:{port}/#{server.csrf_token}"
    if not smoke:
        os.startfile(url)
        print("専用画面を開きました。終了するには Ctrl+C を押してください。", flush=True)
        server.serve_forever()
        return

    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        print(url, flush=True)
        sys.stdin.readline()
    finally:
        server.shutdown()
        thread.join()


def _main():
    _require(os.name == "nt" and sys.flags.isolated and sys.flags.dont_write_bytecode)
    _require(sys.pycache_prefix is None and len(sys.argv) in (2, 3))
    mode = sys.argv[2:]
    _require(mode in ([], ["--check"], ["--test-console"]))
    smoke = mode == ["--test-console"]
    if smoke:
        _require(stat.S_ISFIFO(os.fstat(sys.stdout.fileno()).st_mode))
    for key in tuple(os.environ):
        if key.upper().startswith("GIT_"):
            del os.environ[key]
    os.environ.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="NUL",
                      GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="none")

    script = Path(__file__)
    _require(script.is_absolute() and not script.anchor.startswith("\\\\"))
    verify_files(script.parent, sys.argv[1])
    base = script.resolve(strict=True).parent
    _require(script == base / "pilot_start.py")
    _require(set(os.listdir(base)) == {name.split("/")[0] for name in _FILES}
             | {"PILOT.json", "bundle", "state"})
    repo, state = base / "repo", base / "state"
    _require(_directory(state) and _directory(repo / ".git"))
    _check_tree(repo)
    _check_tree(state)
    sid = _session(base)
    core, ui = _imports(base)
    if mode == ["--check"]:
        return
    pilot = core.Pilot(repo, state, sid)
    with ui.make_server(pilot, repo, state) as server:
        _serve(server, smoke)


if __name__ == "__main__":
    try:
        _main()
    except KeyboardInterrupt:
        pass
    except Exception:
        raise SystemExit("専用画面を起動できませんでした。管理担当者に確認してください。") from None
