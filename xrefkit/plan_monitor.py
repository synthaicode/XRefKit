"""Open a local, read-only Core dashboard for a running PM project.

Desktop PM projects in one repository share a loopback monitor. Set its port
in ~/.xrefkit-monitors/config.json with a JSON object such as {"port": 9000}.
The port must be an integer from 1 through 65535. A missing file or omitted
port selects 8765. Invalid settings stop startup before binding.

Each Desktop launch reads the file once. Close the old monitor tabs and let
the monitor exit before switching ports. Standalone projects still use an
OS-assigned port and ignore this file.
"""

from contextlib import contextmanager, ExitStack
import hashlib
import hmac
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import threading
from urllib.parse import urlencode
import webbrowser

from .dashboard import DashboardHandler, DashboardServer
from .mcp.audit import _process_lock

_launch_lock = threading.Lock()
_KEY_BYTES = 32
_DESKTOP_PORT = 8765


class MonitorServer(DashboardServer):
    expired = False
    monitor_key: bytes | None = None

    def server_bind(self) -> None:
        if os.name == "nt":
            self.allow_reuse_address = False
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def shutdown_request(self, request: socket.socket) -> None:
        if os.name == "nt" and self.monitor_key is not None:
            # Let the client close first so TIME_WAIT stays off the exclusive
            # listener port. Bound the wait for clients that need EOF.
            try:
                request.settimeout(0.5)
                for _ in range(16):
                    if not request.recv(4096):
                        break
            except OSError:
                pass
        super().shutdown_request(request)

    def handle_timeout(self) -> None:
        self.expired = True


class MonitorHandler(DashboardHandler):
    server: MonitorServer

    def do_HEAD(self) -> None:
        key = self.server.monitor_key
        challenge = self.headers.get("X-Monitor-Challenge", "")
        if (key is None or self.path != "/_monitor" or not self._local_host()
                or len(challenge) != 32 or not challenge.isascii()):
            self.send_error(404)
            return
        self.send_response(204)
        self.send_header("X-Monitor-Proof", _proof(key, self.server.root, challenge))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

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


def _repository_id(root: Path) -> bytes:
    return hashlib.sha256(os.fsencode(os.path.normcase(str(root)))).digest()


def _proof(key: bytes, root: Path, challenge: str) -> str:
    return hmac.digest(key, _repository_id(root) + challenge.encode("ascii"), "sha256").hex()


def _desktop_port(directory: Path) -> int:
    path = directory / "config.json"

    def reject_constant(value: str) -> None:
        raise ValueError(f"Invalid JSON constant {value}")

    try:
        config = json.loads(path.read_text(encoding="utf-8"), parse_constant=reject_constant)
    except FileNotFoundError:
        return _DESKTOP_PORT
    except ValueError as exc:
        raise ValueError(f"Invalid JSON in {path}: {exc}") from exc
    if not isinstance(config, dict):
        raise ValueError(f"{path} must contain a JSON object")
    port = config.get("port", _DESKTOP_PORT)
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError(f"{path}: port must be an integer from 1 to 65535")
    return port


def _existing_port(state: Path, root: Path, port: int) -> int | None:
    # Never disclose the key or project to an unauthenticated listener.
    try:
        record = state.read_bytes()
    except FileNotFoundError:
        return None
    if len(record) != 2 + _KEY_BYTES:
        return None
    previous = int.from_bytes(record[:2], "big")
    if not previous:
        return None
    if previous != port:
        # A crashed monitor can leave a stale record. Only a refused connection
        # confirms the old endpoint is free. Send no HTTP data to that port.
        try:
            connection = socket.create_connection(("127.0.0.1", previous), timeout=2)
        except ConnectionRefusedError:
            return None
        connection.close()
        raise OSError(
            f"Port {previous} is still listening. Wait for the Desktop monitor "
            f"to exit before switching to port {port}."
        )
    challenge = secrets.token_hex(16)
    conn = HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        conn.request("HEAD", "/_monitor", headers={"X-Monitor-Challenge": challenge})
        response = conn.getresponse()
        proof = response.getheader("X-Monitor-Proof", "")
        if response.status == 204 and proof.isascii() and hmac.compare_digest(
            proof, _proof(record[2:], root, challenge)
        ):
            return port
    except (OSError, HTTPException):
        pass
    finally:
        conn.close()
    return None


def _open(port: int, project: str) -> bool:
    query = urlencode({"area": "runtime", "panel": "plans", "pm_project": project})
    return webbrowser.open_new_tab(f"http://127.0.0.1:{port}/?{query}")


def _server(root: Path, port: int = 0) -> MonitorServer:
    return MonitorServer(
        ("127.0.0.1", port), MonitorHandler, root=root,
        sessions_dir=root / "work/sessions", mcp_audit_log=root / "work/mcp/xid_audit.jsonl",
    )


@contextmanager
def _desktop_lock(state: Path, port: int):
    # Serialize changes to one repository across ports and to one endpoint
    # across repositories. Always acquire the repository lock first.
    with _launch_lock, _process_lock(state), _process_lock(state.parent / f"desktop-pm-{port}"):
        yield


def _retire(server: MonitorServer, state: Path, record: bytes) -> None:
    with _desktop_lock(state, server.server_port):
        server.server_close()
        try:
            if state.read_bytes() == record:
                state.unlink()
        except FileNotFoundError:
            pass


def serve(root: Path, *, idle_seconds: float = 180) -> None:
    root = root.resolve()
    with ExitStack() as stack:
        if root.parent.name == "work" and root.name.startswith("desktop-pm-"):
            repo = root.parent.parent
            project = root.relative_to(repo).as_posix()
            directory = Path.home() / ".xrefkit-monitors"
            port = _desktop_port(directory)
            directory.mkdir(mode=0o700, exist_ok=True)
            state = directory / _repository_id(repo).hex()
            with _desktop_lock(state, port):
                if _existing_port(state, repo, port) is not None:
                    # The existing board polls. Repeated runner launches must not open tabs.
                    if os.environ.get("XREFKIT_PM_REOPEN_PROGRESS") == "1":
                        _open(port, project)
                    return
                # Binding is the ownership check. Propagate a busy port
                # without replacing the owner's record or opening a tab.
                key = secrets.token_bytes(_KEY_BYTES)
                record = port.to_bytes(2, "big") + key
                server = _server(repo, port)
                server.monitor_key = key
                stack.callback(_retire, server, state, record)
                state.unlink(missing_ok=True)
                with state.open("xb") as stream:
                    stream.write(record)
                if not _open(port, project):
                    return
        else:
            server = stack.enter_context(_server(root))
            if not _open(server.server_port, "."):
                return
        # The visible board polls every 15 seconds. Close after the tab
        # stops polling, allowing time for browser timer throttling.
        server.timeout = idle_seconds
        while not server.expired:
            server.handle_request()


if __name__ == "__main__":
    serve(Path(sys.argv[1]).resolve())
