"""Read-only checks for a stable, offline stage. Run with python -I -B preflight.py SHA256."""

import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import sys
from types import ModuleType


_REQUIRED = {
    "server.py", "runner.py", "bootstrap.py", "execution.py", "migration.py",
    "preflight.py", "pm_dispatch.py", "pm_gate.py", "intake.py", "code_work.py",
    "xrefkit/dashboard.py", "xrefkit/management_resume.py",
    "xrefkit_skills_project_management/managed.py",
    "xrefkit_skills_project_management/identity.py",
    "xrefkit_skills_project_management/recovery.py",
    "xrefkit_skills_brownfield/__init__.py",
}

_IMPORTS = (
    "bootstrap", "runner", "server", "execution", "migration", "pm_dispatch",
    "pm_gate", "intake", "engine", "project_route", "project_plan", "report_bridge",
    "investigation", "w0_assignment", "code_work", "routine_permission",
    "brownfield_codex_role", "brownfield_codex_chat", "brownfield_test_integrity",
    "pm_registry", "work_guard", "integration", "xrefkit_openai_runtime.direct",
    "xrefkit.dashboard", "xrefkit.management_resume",
    "xrefkit_skills_project_management.managed",
    "xrefkit_skills_project_management.identity",
    "xrefkit_skills_project_management.recovery",
    "xrefkit_skills_project_management.role_process",
    "xrefkit_skills_brownfield",
)


def _require(condition, message):
    if not condition:
        raise PermissionError(message)


def _mode(path):
    info = path.lstat()
    attributes = getattr(info, "st_file_attributes", 0)
    _require(not stat.S_ISLNK(info.st_mode)
             and not attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT,
             f"redirected entry: {path}")
    return info.st_mode


def _safe_component(part):
    return (part and not part.endswith((" ", "."))
            and not re.search(r'[<>:"/\\|?*\x00-\x1f\ud800-\udfff]', part)
            and not PureWindowsPath(part).is_reserved())


def _root(value):
    path = Path(value)
    _require(path.is_absolute() and not path.anchor.startswith(("\\\\", "//"))
             and str(path) == os.fspath(value)
             and all(_safe_component(part) for part in path.parts[1:]),
             "expected an absolute local stage directory")
    _require(stat.S_ISDIR(_mode(path)), "stage is not a directory")
    _require(str(path.resolve(strict=True)) == str(path), "noncanonical stage")
    return path


def _unique_object(pairs):
    result = dict(pairs)
    _require(len(result) == len(pairs), "duplicate JSON key")
    return result


def _manifest(root, pin):
    path = root / "STAGE.json"
    _require(stat.S_ISREG(_mode(path)), "invalid manifest file")
    raw = path.read_bytes()
    _require(type(pin) is str and hashlib.sha256(raw).hexdigest() == pin,
             "manifest pin mismatch")
    doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    _require(isinstance(doc, dict) and doc.keys() == {"format", "enabled", "files"}
             and type(doc["format"]) is int and doc["format"] == 1
             and doc["enabled"] is False and isinstance(doc["files"], dict),
             "invalid stage manifest")
    files = doc["files"]
    _require(_REQUIRED <= files.keys(), "incomplete stage")
    for name, digest in files.items():
        _require(all(_safe_component(part) for part in name.split("/")),
                 "unsafe manifest name")
        _require(isinstance(digest, str) and re.fullmatch("[0-9a-f]{64}", digest),
                 "invalid file digest")
    return files


def _inventory(root, directory):
    # Walk actual names so even on Windows the comparison preserves spelling.
    seen = set()
    for path in directory.iterdir():
        key = path.name.casefold()
        _require(_safe_component(path.name) and key not in seen, "unsafe or ambiguous entry")
        seen.add(key)
        mode = _mode(path)
        if stat.S_ISDIR(mode):
            yield from _inventory(root, path)
        else:
            _require(stat.S_ISREG(mode), "unexpected file type")
            yield path.relative_to(root).as_posix(), path


def verify(root, expected_sha256) -> int:
    """Check the external pin and every file without importing staged code."""
    try:
        root = _root(root)
        files = _manifest(root, expected_sha256)
        inventory = dict(_inventory(root, root))
        _require("STAGE.json" not in files and inventory.keys() == files.keys() | {"STAGE.json"},
                 "stage inventory mismatch")
        for name, digest in files.items():
            path = inventory[name]
            _require(stat.S_ISREG(_mode(path)), f"invalid file: {name}")
            data = path.read_bytes()
            _require(hashlib.sha256(data).hexdigest() == digest, f"changed file: {name}")
        return len(files)
    except PermissionError:
        raise
    except (OSError, ValueError, TypeError, RuntimeError, OverflowError) as exc:
        raise PermissionError("cannot verify stage") from exc


def _origin(root, name, filename):
    parts = name.split(".")
    _require(all(part.isidentifier() and _safe_component(part) for part in parts),
             "invalid module name")
    base = root.joinpath(*parts)
    path = os.fspath(filename)
    _require(path in (str(base.with_suffix(".py")), str(base / "__init__.py")),
             f"unexpected origin: {name}")
    target = Path(path)
    current = root
    for part in target.relative_to(root).parts:
        _require(part in os.listdir(current), f"incorrect origin spelling: {name}")
        current = current / part
        mode = _mode(current)
        _require(stat.S_ISREG(mode) if current == target else stat.S_ISDIR(mode),
                 f"invalid origin: {name}")
    _require(str(target.resolve(strict=True)) == path, f"redirected origin: {name}")


def check_origins(root, modules: dict[str, ModuleType]) -> bool:
    """Validate supplied module identities and exact source paths without importing."""
    try:
        root = _root(root)
        _require(isinstance(modules, dict) and modules, "expected loaded modules")
        for name, module in modules.items():
            _require(isinstance(name, str) and isinstance(module, ModuleType)
                     and vars(module).get("__name__") == name, "module identity mismatch")
            _origin(root, name, vars(module).get("__file__"))
        return True
    except PermissionError:
        raise
    except (OSError, ValueError, TypeError, RuntimeError, OverflowError) as exc:
        raise PermissionError("cannot verify module origins") from exc


def _main():
    if len(sys.argv) != 2 or not sys.flags.isolated or not sys.flags.dont_write_bytecode:
        raise SystemExit("usage: python -I -B preflight.py SHA256")
    root = Path(__file__).parent
    count = verify(root, sys.argv[1])

    from importlib import import_module
    from importlib.machinery import PathFinder

    local = {name.partition(".")[0] for name in _IMPORTS}

    class StageFinder:
        # Resolve local imports only from the verified tree.
        @staticmethod
        def find_spec(fullname, path=None, target=None):
            parts = fullname.split(".")
            if parts[0] not in local:
                return None
            parent = root.joinpath(*parts[:-1])
            spec = PathFinder.find_spec(fullname, [str(parent)])
            _require(spec is not None, f"missing local module: {fullname}")
            if spec.origin is not None:
                _origin(root, fullname, spec.origin)
            else:
                _require(fullname not in _IMPORTS, f"missing source: {fullname}")
            return spec

    # Cached modules bypass meta path finders.
    for name in tuple(sys.modules):
        _require(name.partition(".")[0] not in local, f"preloaded local module: {name}")
    sys.path.insert(0, str(root))
    sys.meta_path.insert(0, StageFinder)
    bootstrap = import_module("bootstrap")
    check_origins(root, {"bootstrap": bootstrap})
    _require(bootstrap.fixed_provider() is None, "provider enabled")
    modules = {name: import_module(name) for name in _IMPORTS}
    check_origins(root, modules)
    _require(sys.path and sys.path[0] == str(root), "stage lost import precedence")
    runner = modules["runner"]
    _require(runner._staged is True and runner._managed_startup is False,
             "runner is not sealed")
    _require(modules["xrefkit.dashboard"].startup_provider is None, "provider enabled")
    print(f"Verified {count} files and {len(modules)} module origins. Provider disabled.")


if __name__ == "__main__":
    _main()
