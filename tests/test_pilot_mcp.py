"""Offline register contract for the dedicated Pilot stdio adapter."""

import inspect
import logging
import re
from copy import deepcopy
from typing import Literal, get_type_hints
from unittest.mock import Mock, call

import pytest

from host import pilot_mcp


REQUEST = "  README.md を\r\n調査してください。\t "
LIMIT = "😀" * 2048
DONE = dict(status="done", message="完了しました。", report={"files": [{"path": "README.md"}]})
SECRET = "private-request-marker"
ERROR = "private-exception-marker"


class Service:
    def __init__(self):
        self.tools = []

    def tool(self):
        def register(function):
            self.tools.append(function)
            return function

        return register


@pytest.fixture
def registered():
    service = Service()
    pilot = Mock(spec_set=["status", "submit"])
    pilot_mcp.register(service, pilot)
    assert pilot.mock_calls == []
    (start_work,) = service.tools
    return start_work, pilot


def test_tool_contract(registered):
    start_work, _ = registered
    assert start_work.__name__ == "start_work"
    params = inspect.signature(start_work).parameters
    assert list(params) == ["action", "text"]
    assert [p.default for p in params.values()] == ["status", ""]
    assert get_type_hints(start_work) == {
        "action": Literal["status", "handoff"], "text": str, "return": dict,
    }
    doc = " ".join(inspect.getdoc(start_work).lower().split())
    for pattern in (
        r"dedicated", r"(one|single)[ -](person|user)", r"readme\.md",
        r"read[ -]only", r"investigat", r"only", r"handoff", r"user",
        r"full|entire|complete", r"original", r"request", r"verbatim|exactly",
        r"(no|never|not|without|don't) .{0,30}paraphras",
        r"(no|never|not|don't) .{0,35}other action",
    ):
        assert re.search(pattern, doc), pattern


@pytest.mark.parametrize("kwargs", [{}, {"action": "status", "text": ""}])
@pytest.mark.parametrize("current", [
    {"status": "idle", "message": "ご依頼内容を入力してください。"}, DONE,
])
def test_status_preserves_response(registered, kwargs, current):
    start_work, pilot = registered
    pilot.status.return_value = deepcopy(current)
    assert start_work(**kwargs) == current
    assert pilot.mock_calls == [call.status()]


@pytest.mark.parametrize("text, result", [
    (REQUEST, DONE),
    (LIMIT, {"status": "hold", "message": "依頼内容を確認してください。"}),
])
def test_idle_handoff(registered, text, result):
    start_work, pilot = registered
    pilot.status.return_value = {"status": "idle"}
    pilot.submit.return_value = deepcopy(result)
    assert start_work(action="handoff", text=text) == result
    assert pilot.mock_calls == [call.status(), call.submit(text)]


def test_repeat_handoff_checks_current_report(registered):
    start_work, pilot = registered
    stopped = {"status": "stopped", "message": "調査を停止しました。"}
    pilot.status.side_effect = [{"status": "idle"}, stopped.copy()]
    pilot.submit.return_value = deepcopy(DONE)
    assert start_work(action="handoff", text=REQUEST) == DONE
    assert start_work(action="handoff", text="別の依頼") == stopped
    assert pilot.mock_calls == [call.status(), call.submit(REQUEST), call.status()]


@pytest.mark.parametrize("current", [
    DONE,
    {"status": "stopped", "message": "現在の状態"},
    {"status": "hold", "message": "現在の状態"},
    {"status": "unknown-state", "message": "現在の状態"},
])
def test_non_idle_handoff(registered, current):
    start_work, pilot = registered
    pilot.status.return_value = deepcopy(current)
    assert start_work(action="handoff", text=REQUEST) == current
    assert pilot.mock_calls == [call.status()]


@pytest.fixture
def check_safe(capsys, caplog):
    caplog.set_level(logging.DEBUG)

    def check(result, status):
        assert isinstance(result, dict)
        assert result["status"] == status
        if status == "hold":
            assert re.search(r"[ぁ-んァ-ン一-龯]", result["message"])
        out, err = capsys.readouterr()
        visible = repr(result) + out + err + caplog.text
        for marker in (SECRET, ERROR, "Traceback", "RuntimeError", "UnicodeEncodeError", "😀"):
            assert marker not in visible

    return check


@pytest.mark.parametrize("action, text", [
    (SECRET, ""), ("status", SECRET), ("status", " "),
    ("handoff", ""), ("handoff", "\u3000\u00a0\t"),
    ("handoff", None), ("handoff", 123), ("handoff", SECRET.encode()),
    ("handoff", SECRET + "\ud800"), ("handoff", LIMIT + "a"),
    ("handoff", SECRET * 500),
])
def test_invalid_input_never_reaches_pilot(registered, check_safe, action, text):
    start_work, pilot = registered
    check_safe(start_work(action=action, text=text), "hold")
    assert pilot.mock_calls == []


@pytest.mark.parametrize("action, failing_method", [
    ("status", "status"), ("handoff", "status"), ("handoff", "submit"),
])
def test_failure_stops_without_retry(registered, check_safe, action, failing_method):
    start_work, pilot = registered
    pilot.status.return_value = {"status": "idle"}
    getattr(pilot, failing_method).side_effect = RuntimeError(ERROR)
    text = SECRET if action == "handoff" else ""
    check_safe(start_work(action=action, text=text), "stopped")
    expected = [call.status()]
    if failing_method == "submit":
        expected.append(call.submit(SECRET))
    assert pilot.mock_calls == expected
