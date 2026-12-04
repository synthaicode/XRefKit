"""Discover PM projects inside the dashboard repository and registered workspaces."""
from pathlib import Path

from .work_management import confined_directory, load_workspaces


def pm_project_roots(root: Path) -> dict[str, Path]:
    root = root.resolve()
    workspaces = {root}
    for row in load_workspaces(root):
        if row["workspace"] and not row["issues"]:
            workspace = confined_directory(root, row["workspace"]["workspace_root"])
            if workspace is not None:
                workspaces.add(workspace)

    projects = {}
    for workspace in workspaces:
        candidates = [workspace]
        work = confined_directory(workspace, "work")
        if work is not None:
            candidates.extend(work.iterdir())
        for candidate in candidates:
            location = candidate.resolve()
            history = location / "process-history.json"
            if (location.is_relative_to(workspace) and history.is_file()
                    and history.resolve().is_relative_to(location)):
                projects[location.relative_to(root).as_posix()] = location
    return dict(sorted(projects.items()))


def progress_view() -> str:
    return Path(__file__).with_name("pm_progress_view.html").read_text(encoding="utf-8")
