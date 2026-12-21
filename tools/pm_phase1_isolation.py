"""Check offline lab evidence. This does not authenticate or authorize a process."""

import hashlib
import json
import os
from pathlib import Path
import re
import stat


_ROLES = ("manager", "candidate")
_PYTHON = "Scripts/python.exe" if os.name == "nt" else "bin/python"
_MODULE = (
    "packages/xrefkit-skills-project-management/src/"
    "xrefkit_skills_project_management/chat_intake.py"
)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key!r}")
        result[key] = value
    return result


def _read_object(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_object)
    if not isinstance(data, dict):
        raise ValueError(f"Expected a JSON object in {path}")
    return data


def _check_path(path: Path, *, directory: bool) -> os.stat_result:
    # Inspect parents first so even an intermediate junction is rejected
    # before accessing anything beneath it.
    for part in (*reversed(path.parents), path):
        info = part.lstat()
        if stat.S_ISLNK(info.st_mode) or (
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise ValueError(f"Linked path: {part}")
        expected = stat.S_ISDIR if directory or part != path else stat.S_ISREG
        if not expected(info.st_mode):
            raise ValueError(f"Wrong resource type: {part}")
    return info


def _verify_role(base: Path, role: str, revision: str, resources: set) -> dict:
    source = base / "source"
    prefix = base / "venv"
    python = prefix / _PYTHON
    ledger = base / "ledger"
    module = source / _MODULE
    binding = base / "config/binding.json"
    observed = base / "config/observed.json"

    directories = (base, base / "config", source, prefix, ledger)
    for path in (*directories, python, module, binding, observed):
        info = _check_path(path, directory=path in directories)
        identity = (info.st_dev, info.st_ino)
        if identity in resources:
            raise ValueError(f"Shared resource: {path}")
        resources.add(identity)

    common = {
        "registration": "xrefkit_pm_" + role,
        "revision": revision,
        "prefix": str(prefix),
        "ledger": str(ledger),
    }
    if _read_object(binding) != dict(common, source=str(source), python=str(python)):
        raise ValueError(f"Invalid binding for {role}")

    evidence = _read_object(observed)
    pid = evidence.get("pid")
    if type(pid) is not int or pid <= 0:
        raise ValueError(f"Invalid pid for {role}")
    digest = hashlib.sha256(module.read_bytes()).hexdigest()
    if evidence != dict(common, pid=pid, module=str(module), sha256=digest):
        raise ValueError(f"Invalid observation for {role}")
    return evidence


def verify_pair(root: Path, pins: dict[str, str]) -> dict:
    """Return both verified observations or raise ValueError for an invalid lab."""
    if not isinstance(root, Path) or not root.is_absolute() or ".." in root.parts:
        raise ValueError("Expected an absolute lab root without parent traversal")
    if not isinstance(pins, dict) or set(pins) != set(_ROLES):
        raise ValueError("Expected exactly manager and candidate pins")
    for revision in pins.values():
        if not isinstance(revision, str) or not re.fullmatch("[0-9a-f]{40}", revision):
            raise ValueError("Invalid revision pin")
    if pins["manager"] == pins["candidate"]:
        raise ValueError("Revision pins must differ")

    resources = set()
    try:
        result = {
            role: _verify_role(root / role, role, pins[role], resources)
            for role in _ROLES
        }
    except (OSError, RecursionError, OverflowError) as exc:
        raise ValueError("Cannot inspect lab evidence") from exc
    if result["manager"]["pid"] == result["candidate"]["pid"]:
        raise ValueError("Observed pids must differ")
    return result
