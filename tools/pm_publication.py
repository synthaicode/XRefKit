"""Sandbox adapter. The host supplies the PM package on PYTHONPATH."""

import os
import subprocess
import sys
from pathlib import Path

from xrefkit_skills_project_management.publication import Gate, accepted

__all__ = ["Gate", "accepted", "submit_once", "worker_environment", "run_role"]


def submit_once(gate: Gate, grant_id, operation, send):
    """Submit a coordinator-authorized update for synthetic PR 1.

    The trusted PM coordinator supplies the persistent gate, an unspent grant
    for this exact operation, and a trusted single-attempt sender that checks
    the pinned base and head against the destination. The coordinator owns
    evidence verification separately. Never retry an ambiguous submission.
    """
    return gate.dispatch(grant_id, operation, send)


def worker_environment(source):
    """Copy trusted Windows launch settings, preserving key spelling and values."""
    allowed = {
        "SYSTEMDRIVE",  # Required to launch the MXC sandbox on Windows.
        "SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "TEMP", "TMP",
        "LOCALAPPDATA", "APPDATA", "USERPROFILE", "HOMEDRIVE", "HOMEPATH",
        "PROGRAMFILES", "PROGRAMDATA", "NUMBER_OF_PROCESSORS",
        "PROCESSOR_ARCHITECTURE", "OS", "USERNAME",
    }
    seen = set()
    result = {}
    for key, value in source.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise ValueError("Environment keys and values must be strings")
        name = key.upper()
        if name in seen:
            raise ValueError("Duplicate case-insensitive environment key")
        seen.add(name)
        if key.isascii() and name in allowed:
            result[key] = value
    return result


def run_role(args):
    """Launch the sibling Brownfield runner with trusted coordinator arguments.

    The coordinator must trust the interpreter, runner, and allowed settings
    (including PATH) and keep secrets out of arguments and retained values.
    Filtering leaves filesystem permissions unchanged. The role sandbox must
    separately restrict access to credential files in profile and config paths.
    """
    script = Path(__file__).resolve().with_name("brownfield_codex_role.py")
    return subprocess.run(
        [sys.executable, str(script), *args],
        check=True,
        env=worker_environment(os.environ),
    )
