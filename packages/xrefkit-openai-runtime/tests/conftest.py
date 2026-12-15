"""Offline Responses wire and deterministic Desktop time shared by the R7 tests."""

from collections import deque

import pytest

from xrefkit_openai_runtime import desktop_dispatch, desktop_launcher

CREATE = "/v1/responses"


class DesktopWire:
    def __init__(self):
        self.now = 100.0
        self._script = deque()
        self.calls = []
        self.bodies = []

    def time(self):
        return self.now

    def advance(self, seconds):
        assert seconds >= 0
        self.now += seconds

    def expect(self, method, path, reply):
        """Queue a response payload, exception, or function called during provider I/O."""
        self._script.append((method, path, reply))

    def request(self, method, path, timeout, body, *, project):
        self.calls.append((method, path))
        self.bodies.append(body)
        assert project == "proj_offline"
        assert self._script, f"Unexpected offline request {method} {path}"
        expected_method, expected_path, reply = self._script.popleft()
        assert (method, path) == (expected_method, expected_path)
        if callable(reply):
            reply = reply()
        if isinstance(reply, Exception):
            raise reply
        return 200, reply

    @property
    def sends(self):
        return self.calls.count(("POST", CREATE))


@pytest.fixture
def desktop_wire(monkeypatch):
    wire = DesktopWire()
    monkeypatch.setattr(desktop_launcher.host, "_background_request", wire.request)
    monkeypatch.setattr(desktop_launcher, "time", wire.time)
    monkeypatch.setattr(desktop_launcher, "monotonic", wire.time)
    monkeypatch.setattr(desktop_launcher, "sleep", wire.advance)
    monkeypatch.setattr(desktop_dispatch, "monotonic", wire.time)
    def deny_network(*_):
        pytest.fail("unexpected network access")

    monkeypatch.setattr("socket.socket.connect", deny_network)
    yield wire
    assert not wire._script, "Some expected wire operations did not take place"
