"""Stdio adapter for the dedicated Windows Pilot."""

import hashlib
import os
from pathlib import Path
import sys
from types import ModuleType
from typing import Literal


def register(service, pilot):
    @service.tool()
    def start_work(action: Literal["status", "handoff"] = "status", text: str = "") -> dict:
        """Dedicated one-person read-only README.md investigation only. For handoff pass the user's full original request verbatim. Never paraphrase. No other action. Use status with empty text for status or saved report."""
        hold = {"status": "hold", "message": "依頼内容を確認してください。"}
        if not isinstance(text, str):
            return hold
        if action == "handoff":
            try:
                if not text.strip() or len(text.encode("utf-8")) > 8192:
                    return hold
            except UnicodeEncodeError:
                return hold
        elif action != "status" or text != "":
            return hold

        try:
            current = pilot.status()
            if action == "handoff" and current["status"] == "idle":
                return pilot.submit(text)
            return current
        except Exception:
            return {"status": "stopped", "message": "調査を停止しました。"}


def main():
    script = Path(__file__)
    if not (os.name == "nt" and sys.flags.isolated and sys.flags.dont_write_bytecode
            and sys.flags.utf8_mode and sys.pycache_prefix is None and len(sys.argv) == 3
            and script.is_absolute() and not script.anchor.startswith("\\\\")
            and script.name == "pilot_mcp.py" and script == script.resolve(strict=True)):
        raise ValueError

    base = script.parent / "app"
    path = base / "pilot_start.py"
    source = path.read_bytes()
    if hashlib.sha256(source).hexdigest() != sys.argv[1]:
        raise ValueError
    start = ModuleType("pilot_start")
    start.__file__ = str(path)
    exec(compile(source, str(path), "exec"), vars(start))

    # Mirror pilot_start._main through authenticated imports, without serving HTTP.
    for key in tuple(os.environ):
        if key.upper().startswith("GIT_"):
            del os.environ[key]
    os.environ.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="NUL",
                      GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="none")
    start.verify_files(base, sys.argv[2])
    base = path.resolve(strict=True).parent
    start._require(path == base / "pilot_start.py")
    start._require(set(os.listdir(base)) == {name.split("/")[0] for name in start._FILES}
                   | {"PILOT.json", "bundle", "state"})
    repo, state = base / "repo", base / "state"
    start._require(start._directory(state) and start._directory(repo / ".git"))
    start._check_tree(repo)
    start._check_tree(state)
    sid = start._session(base)

    # Load installed FastMCP before Pilot adds its bundle to sys.path.
    from mcp.server.fastmcp import FastMCP

    core, _ = start._imports(base)
    service = FastMCP("xrefkit_pm")
    register(service, core.Pilot(repo, state, sid))
    service.run(transport="stdio")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception:
        raise SystemExit("起動できませんでした。管理担当者に確認してください。") from None
