"""Discover PM projects inside the dashboard repository and registered workspaces."""
import hashlib
import heapq
import json
import os
import re
import stat
from pathlib import Path

from .work_management import confined_directory, load_workspaces


def pm_project_roots(root: Path) -> dict[str, Path]:
    return {key: path for key, (path, _) in pm_project_scopes(root).items()}


def pm_project_scopes(root: Path) -> dict[str, tuple[Path, str]]:
    """Keep the registered workspace with each discovered project."""
    root = root.resolve()
    workspaces = {root}
    for row in load_workspaces(root):
        if row["workspace"] and not row["issues"]:
            workspace = confined_directory(root, row["workspace"]["workspace_root"])
            if workspace is not None:
                workspaces.add(workspace)

    projects = {}
    for workspace in sorted(workspaces, key=lambda p: len(p.parts)):
        candidates = [workspace]
        work = confined_directory(workspace, "work")
        if work is not None:
            candidates.extend(work.iterdir())
        for candidate in candidates:
            if candidate.is_symlink() or candidate.resolve() != candidate:
                continue
            location = candidate.resolve()
            history = location / "process-history.json"
            if (location.is_relative_to(workspace) and history.is_file()
                    and history.resolve() == history and history.stat().st_nlink == 1):
                projects[location.relative_to(root).as_posix()] = (
                    location, workspace.relative_to(root).as_posix())
    return dict(sorted(projects.items()))


def progress_view() -> str:
    return Path(__file__).with_name("pm_progress_view.html").read_text(encoding="utf-8")


_REQUEST_FILE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\.json")
_FIELDS = {"code", "requestId", "state", "startedAt", "updatedAt", "endedAt", "stopRequestedAt", "waits"}
_TERMINAL_STATES = ("Completed", "Failed", "Cancelled", "Unknown")
_STATES = ("Pending", "Running", "Waiting", "AwaitingDecision", "Paused", *_TERMINAL_STATES)
_REASONS = ("share", "command", "edit", "test", "preview", "decision")
_MAX_BYTES = 8192


def _unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate observation key")
    return obj


def _valid_editor_run(row, code, request_id):
    if not isinstance(row, dict) or row.keys() != _FIELDS:
        return False
    if row["code"] != code or row["requestId"] != request_id or row["state"] not in _STATES:
        return False
    start, update, end, stop = (row[k] for k in ("startedAt", "updatedAt", "endedAt", "stopRequestedAt"))
    if type(start) is not int or type(update) is not int or not 0 <= start <= update <= 8640000000000000:
        return False
    if (row["state"] in _TERMINAL_STATES) != (end is not None):
        return False
    if end is not None and (type(end) is not int or not start <= end <= update):
        return False
    last = update if end is None else end
    if stop is not None and (type(stop) is not int or not start <= stop <= last):
        return False
    waits = row["waits"]
    if not isinstance(waits, list) or len(waits) > 10:
        return False
    previous = start
    for wait in waits:
        if not isinstance(wait, dict) or wait.keys() != {"at", "reason"} or wait["reason"] not in _REASONS:
            return False
        if type(wait["at"]) is not int or not previous <= wait["at"] <= last:
            return False
        previous = wait["at"]
    return True


def _plain_stat(path):
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise OSError("linked observation path")
    return info


def _observation_directory(directory):
    for part in (*reversed(directory.parents), directory):
        info = _plain_stat(part)
        if not stat.S_ISDIR(info.st_mode):
            raise NotADirectoryError
    return info


def _open_observation(path, flags):
    return os.open(path, flags | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))


def _editor_records(code):
    try:
        directory = Path.home() / ".xrefkit-vscode" / code
        original = _observation_directory(directory)
        with os.scandir(directory) as entries:
            for entry in entries:
                if not _REQUEST_FILE.fullmatch(entry.name):
                    continue
                path = directory / entry.name
                try:
                    info = _plain_stat(path)
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > _MAX_BYTES:
                        continue
                    with open(path, "rb", opener=_open_observation) as stream:
                        if not os.path.samestat(info, os.fstat(stream.fileno())):
                            continue
                        if not os.path.samestat(original, _observation_directory(directory)):
                            return
                        raw = stream.read(_MAX_BYTES + 1)
                    if len(raw) > _MAX_BYTES:
                        continue
                    row = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
                    if _valid_editor_run(row, code, path.stem):
                        yield row
                except (OSError, ValueError, RecursionError):
                    continue
    except (OSError, RuntimeError, ValueError):
        return


def attach_editor(root: Path, snapshot: dict) -> dict:
    """Add local observations to staged tasks without changing PM evidence or state."""
    plan = snapshot.get("plan_hash")
    project = None
    for stage in snapshot.get("stages") or []:
        if not isinstance(stage, list):
            continue
        for node in stage:
            if not isinstance(node, dict):
                continue
            node.pop("editor_code", None)
            node.pop("editor_runs", None)
            if snapshot.get("approved") is not True or node.get("log_available") is not True:
                continue
            ids = [plan, node.get("dispatch_id"), node.get("run_id")]
            if not all(isinstance(value, str) and value.strip() for value in ids):
                continue
            try:
                project = project or str(Path(root).resolve())
                identity = json.dumps([project, *ids], ensure_ascii=False, separators=(",", ":"))
                code = hashlib.sha256(identity.encode("utf-8")).hexdigest()
            except (OSError, RuntimeError, ValueError):
                continue
            node["editor_code"] = code
            node["editor_runs"] = heapq.nlargest(
                10, _editor_records(code), key=lambda row: (row["updatedAt"], row["requestId"])
            )
    return snapshot
