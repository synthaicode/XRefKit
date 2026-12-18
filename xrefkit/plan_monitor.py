"""Open a local, read-only Core dashboard for a running PM project."""

import os
from pathlib import Path
import subprocess
import sys
import webbrowser

from .dashboard import DashboardHandler, DashboardServer


class MonitorServer(DashboardServer):
    expired = False

    def handle_timeout(self) -> None:
        self.expired = True


class MonitorHandler(DashboardHandler):
    def do_POST(self) -> None:
        self.send_error(405, "Read-only execution monitor")


def launch(root: Path) -> None:
    # Keep the monitor alive after the runner exits. Use the Core import
    # location as cwd so project files cannot shadow the monitor module.
    subprocess.Popen(
        [sys.executable, "-m", "xrefkit.plan_monitor", str(root.resolve())],
        cwd=Path(__file__).resolve().parent.parent,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=os.name != "nt",
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )


def serve(root: Path, *, idle_seconds: float = 180) -> None:
    with MonitorServer(
        ("127.0.0.1", 0), MonitorHandler, root=root,
        sessions_dir=root / "work/sessions", mcp_audit_log=root / "work/mcp/xid_audit.jsonl",
    ) as server:
        url = f"http://127.0.0.1:{server.server_port}/?area=runtime&panel=plans&pm_project=."
        if not webbrowser.open_new_tab(url):
            return
        # The visible board polls every 15 seconds. Close after the tab
        # stops polling, allowing time for browser timer throttling.
        server.timeout = idle_seconds
        while not server.expired:
            server.handle_request()


if __name__ == "__main__":
    serve(Path(sys.argv[1]).resolve())
