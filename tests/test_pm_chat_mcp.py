import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tools import pm_chat_mcp


CHAT = "11111111-1111-4111-8111-111111111111"
CASE = "22222222-2222-4222-8222-222222222222"
TURN = "33333333-3333-4333-8333-333333333333"
NESTED = "x-codex-turn-metadata"


class RecordingDict(dict):
    def __init__(self, **values):
        super().__init__(values)
        self.reads = []

    def get(self, key, default=None):
        self.reads.append(key)
        return super().get(key, default)

    def __getitem__(self, key):
        self.reads.append(key)
        return super().__getitem__(key)


@pytest.fixture
def turn(monkeypatch, tmp_path):
    class FakeFastMCP:
        def tool(self):
            def register(fn):
                self.turn = fn
                return fn

            return register

        def run(self, transport):
            pass

    server = FakeFastMCP()
    stub = SimpleNamespace(Context=object, FastMCP=lambda name: server)
    monkeypatch.setitem(sys.modules, "mcp.server.fastmcp", stub)
    monkeypatch.setattr(sys, "argv", ["pm_chat_mcp.py", str(tmp_path)])
    pm_chat_mcp.main()
    return server.turn


@pytest.fixture
def worker(monkeypatch):
    mock = Mock(return_value={"status": "denied"})
    monkeypatch.setattr(pm_chat_mcp, "_run_worker", mock)
    return mock


@pytest.fixture(params=[None, "mode-probe"])
def metadata(request):
    nested = RecordingDict(thread_id=CHAT, turn_id=TURN)
    if request.param is not None:
        nested["sandbox_mode"] = request.param
    return {"threadId": CHAT, "turnId": TURN, NESTED: nested}


def invoke(turn, metadata, action):
    ctx = Mock()
    ctx.request_context.meta.model_dump.return_value = metadata
    response = turn(ctx, action, case=CASE)
    assert "sandbox_mode" not in metadata[NESTED].reads
    return response


@pytest.mark.parametrize(("action", "result"), [
    ("continue", {"status": "routed", "case": CASE, "scope": "review", "last_attempt": None}),
    ("t10", {"status": "denied"}),
])
def test_turn_delegates_without_sandbox_mode(turn, metadata, worker, tmp_path, action, result):
    worker.return_value = result.copy()
    response = invoke(turn, metadata, action)
    worker.assert_called_once_with(tmp_path, CHAT, action, CASE, "")
    assert response == {**result, "chat": CHAT, "turn_id": TURN, "action": action}


@pytest.mark.parametrize("action", ["continue", "t10"])
@pytest.mark.parametrize("invalid", [
    "missing_thread", "missing_turn", "codex/thread-id", "codex/turn-id", "thread_id", "turn_id",
])
def test_turn_denies_invalid_identity(turn, metadata, worker, action, invalid):
    if invalid == "missing_thread":
        del metadata["threadId"]
    elif invalid == "missing_turn":
        del metadata["turnId"]
        del metadata[NESTED]["turn_id"]
    elif invalid.startswith("codex/"):
        metadata[invalid] = CASE
    else:
        metadata[NESTED][invalid] = CASE

    assert invoke(turn, metadata, action) == {"action": action, "status": "denied"}
    worker.assert_not_called()
