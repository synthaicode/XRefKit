"""Offline HTTP contract for the dedicated pilot. No listener or browser.

Coordinator browser check: start idle with a token fragment, confirm the
fragment disappears, then return done() from the first submit. Verify the
heading and message appear literally, no injected SVG nodes exist, and
window.headingRan and window.messageRan remain undefined. Confirm submit
stays disabled and a second attempt sends no further /submit request.
"""

import hashlib
import importlib
import io
import json
import logging
import re
import socket
import sys
from http.client import HTTPResponse
from pathlib import Path
from unittest.mock import Mock, call
from uuid import uuid4

import pytest

from xrefkit import dashboard


HOST = "127.0.0.1:49179"
PROMPT = "調査"
PRIVATE = "private-state-marker"


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def done():
    project = str(uuid4())
    heading = '# 日本語 <svg id="heading-probe" onload="window.headingRan=1"></svg>'
    message = '調査が完了しました。<svg id="message-probe" onload="window.messageRan=1"></svg>'
    report = {
        "runner": "investigation",
        "mode": "read-only",
        "revision": "a" * 40,
        "assignment": {"project": project, "run": str(uuid4())},
        "request_sha256": hashlib.sha256(PROMPT.encode()).hexdigest(),
        "files": [{
            "path": "README.md", "blob": "b" * 40, "comparison": "identical",
            "lines": 1, "outline": [[1, heading]], "omitted": 0,
            "sha256": hashlib.sha256((heading + "\n").encode()).hexdigest(),
        }],
    }
    return dict(status="done", message=message, project=project,
                report=report, sha256=hashlib.sha256(encoded(report)).hexdigest())


class Stream:
    def __init__(self, data):
        self.input = io.BytesIO(data)
        self.output = io.BytesIO()

    def makefile(self, mode, *args, **kwargs):
        assert mode == "rb"
        return self.input

    def sendall(self, data):
        self.output.write(data)


@pytest.fixture
def factory(tmp_path, monkeypatch, capsys, caplog):
    caplog.set_level(logging.DEBUG)
    host = Path(__file__).resolve().parents[1] / "host"
    (adapter,) = host.rglob("pilot_ui.py")
    repo = tmp_path / "repo"
    state = tmp_path / PRIVATE
    repo.mkdir()
    state.mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(host))
    monkeypatch.syspath_prepend(str(adapter.parent))
    monkeypatch.delitem(sys.modules, "pilot_ui", raising=False)
    listener = Mock()
    listener.getsockname.return_value = ("127.0.0.1", 49179)
    constructor = Mock(return_value=listener)
    monkeypatch.setattr(socket, "socket", constructor)
    monkeypatch.setattr(socket, "getfqdn", lambda name: name)
    monkeypatch.setattr(socket, "create_connection", lambda *a, **kw: pytest.fail("network"))

    def forbidden_console(*args, **kwargs):
        pytest.fail("request reached the normal dashboard")

    for method in ("do_GET", "do_POST"):
        monkeypatch.setattr(dashboard.DashboardHandler, method, forbidden_console)
    servers = []

    def make(pilot):
        constructor.reset_mock()
        listener.reset_mock()
        ui = importlib.import_module("pilot_ui")
        assert Path(ui.__file__).resolve() == adapter
        server = ui.make_server(pilot, repo, state)
        assert isinstance(server, dashboard.DashboardServer)
        servers.append(server)
        constructor.assert_called_once()
        listener.bind.assert_called_once_with(("127.0.0.1", 0))
        assert server.server_address == ("127.0.0.1", 49179)
        assert isinstance(server.csrf_token, str) and server.csrf_token
        return server

    try:
        yield make
    finally:
        for server in servers:
            server.server_close()
        sys.modules.pop("pilot_ui", None)
        out, err = capsys.readouterr()
        formatter = logging.Formatter()
        logs = "\n".join(
            formatter.format(record)
            for phase in ("setup", "call", "teardown")
            for record in caplog.get_records(phase)
        )
        for server in servers:
            assert server.csrf_token not in out + err + logs


def test_fresh_server_token(factory):
    first = factory(Mock()).csrf_token
    assert factory(Mock()).csrf_token != first


@pytest.fixture
def client(factory):
    pilot = Mock(spec=["submit", "status"])
    server = factory(pilot)
    token = server.csrf_token

    def request(method, path, body=b"", headers=None, extra=()):
        fields = {"Host": HOST, "Connection": "close"}
        if method != "GET":
            fields.update({
                "Origin": "http://" + HOST, "X-Pilot-Token": token,
                "Content-Type": "application/json", "Content-Length": str(len(body)),
            })
        fields.update(headers or {})
        lines = [f"{method} {path} HTTP/1.1"]
        lines.extend(f"{k}: {v}" for k, v in [*fields.items(), *extra] if v is not None)
        stream = Stream(("\r\n".join(lines) + "\r\n\r\n").encode("ascii") + body)
        server.finish_request(stream, ("127.0.0.1", 53000))
        raw = stream.output.getvalue()
        response = HTTPResponse(Stream(raw), method=method)
        response.begin()
        data = response.read()
        cache = response.getheader("Cache-Control", "").lower()
        assert "no-store" in {directive.strip() for directive in cache.split(",")}
        assert not any(k.lower().startswith("access-control-") for k in response.headers)
        for secret in (token, PRIVATE, "exception-marker", "Traceback"):
            assert secret.encode() not in raw
            assert secret.encode() not in data
        return response.status, response.headers.get_content_type(), data.decode("utf-8")

    return pilot, request, token


def test_static_console(client):
    pilot, request, _ = client
    status, media, page = request("GET", "/")
    assert (status, media) == (200, "text/html")
    for text in ("試験用・読取専用", "README.md", "sessionStorage", "location.hash",
                 "/submit", "/status", "X-Pilot-Token"):
        assert text in page
    assert not re.search(r"<script\b[^>]*\bsrc\s*=", page, re.I)
    assert not pilot.mock_calls


@pytest.mark.parametrize("path", ["/status", "/submit"])
@pytest.mark.parametrize("state", ["idle", "hold", "done", "stopped"])
def test_public_json(client, path, state):
    pilot, request, _ = client
    result = done() if state == "done" else {"status": state, "message": "状態を確認してください。"}
    expected = json.loads(encoded(result))
    pilot.status.return_value = pilot.submit.return_value = result
    submit = path == "/submit"
    status, media, text = request("POST", path, encoded({"prompt": PROMPT} if submit else {}))
    assert (status, media) == (200, "application/json")
    assert json.loads(text) == expected
    assert pilot.mock_calls == [call.submit(PROMPT) if submit else call.status()]


@pytest.mark.parametrize("host", [None, "localhost:49179", "127.0.0.1", "127.0.0.1:49180"])
def test_exact_get_host(client, host):
    pilot, request, _ = client
    assert 400 <= request("GET", "/", headers={"Host": host})[0] < 500
    assert not pilot.mock_calls


@pytest.mark.parametrize("path", ["/status", "/submit"])
@pytest.mark.parametrize("name,value", [
    ("Host", None), ("Host", "localhost:49179"), ("Host", "127.0.0.1:49180"),
    ("Origin", None), ("Origin", "null"), ("Origin", "http://127.0.0.1:49180"),
    ("Origin", "https://" + HOST), ("X-Pilot-Token", None), ("X-Pilot-Token", "wrong"),
    ("Content-Type", None), ("Content-Type", "text/plain"),
    ("Content-Type", "application/jsonp"), ("Content-Length", None),
    ("Content-Length", "-1"), ("Content-Length", "invalid"),
    ("Transfer-Encoding", "chunked"),
])
def test_post_boundary(client, path, name, value):
    pilot, request, _ = client
    body = encoded({} if path == "/status" else {"prompt": PROMPT})
    assert 400 <= request("POST", path, body, {name: value})[0] < 500
    assert not pilot.mock_calls


def test_conflicting_get_host(client):
    pilot, request, _ = client
    assert 400 <= request("GET", "/", extra=[("Host", "127.0.0.1:49180")])[0] < 500
    assert not pilot.mock_calls


@pytest.mark.parametrize("path", ["/status", "/submit"])
@pytest.mark.parametrize("name,value", [
    ("Host", "127.0.0.1:49180"),
    ("Origin", "http://127.0.0.1:49180"),
    ("X-Pilot-Token", "wrong"),
])
def test_conflicting_post_headers(client, path, name, value):
    pilot, request, _ = client
    body = encoded({} if path == "/status" else {"prompt": PROMPT})
    assert 400 <= request("POST", path, body, extra=[(name, value)])[0] < 500
    assert not pilot.mock_calls


@pytest.mark.parametrize("path", ["/status", "/submit"])
def test_conflicting_and_excessive_lengths(client, path):
    pilot, request, _ = client
    body = encoded({} if path == "/status" else {"prompt": PROMPT})
    assert 400 <= request("POST", path, body, extra=[("Content-Length", "1")])[0] < 500
    assert 400 <= request("POST", path, body + b" " * (2 ** 21))[0] < 500
    assert not pilot.mock_calls


@pytest.mark.parametrize("path,body", [
    ("/status", b'{"prompt":"x"}'), ("/status", b"[]"), ("/status", b"{"),
    ("/submit", b"{}"), ("/submit", b"null"), ("/submit", b'{"prompt":true}'),
    ("/submit", b'{"prompt":"x","role":"admin"}'), ("/submit", b'{"prompt":"\xff"}'),
    ("/submit", b'{"prompt":"x"}{}'),
])
def test_invalid_json_or_schema(client, path, body):
    pilot, request, _ = client
    assert 400 <= request("POST", path, body)[0] < 500
    assert not pilot.mock_calls


@pytest.mark.parametrize("method,path", [
    ("GET", "/api/runs"), ("POST", "/api/management/resume"),
    ("GET", "/status"), ("GET", "/submit"), ("POST", "/"),
    ("OPTIONS", "/submit"), ("PUT", "/submit"), ("HEAD", "/"),
])
def test_no_other_routes(client, method, path):
    pilot, request, _ = client
    status, _, _ = request(method, path, encoded({"prompt": PROMPT}) if method != "GET" else b"")
    assert 400 <= status < 500 or status == 501
    assert not pilot.mock_calls


def test_token_in_request_target_is_never_logged(client):
    pilot, request, token = client
    request("GET", "/missing?token=" + token)
    assert not pilot.mock_calls


@pytest.mark.parametrize("path", ["/status", "/submit"])
def test_sanitized_failure(client, path):
    pilot, request, token = client
    error = RuntimeError(r"C:\private-state-marker\exception-marker " + token)
    pilot.status.side_effect = pilot.submit.side_effect = error
    submit = path == "/submit"
    status, media, text = request("POST", path, encoded({"prompt": PROMPT} if submit else {}))
    assert pilot.mock_calls == [call.submit(PROMPT) if submit else call.status()]
    assert status == 200 or 500 <= status < 600
    assert media == "application/json"
    result = json.loads(text)
    assert set(result) == {"status", "message"}
    assert result["status"] == "stopped"
    assert re.search("[ぁ-んァ-ン一-龯]", result["message"])
