import sqlite3
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from test_pm_fixed_review import forbidden
from test_pm_gateway import REVIEW, offline_gateway, turn_event, waiting, worker
from tools import pm_chat_mcp, pm_gateway as gateway


CHAT = "11111111-1111-4111-8111-111111111111"
CASE = "22222222-2222-4222-8222-222222222222"
TURN = "33333333-3333-4333-8333-333333333333"
NESTED = "x-codex-turn-metadata"


@pytest.fixture(autouse=True)
def no_legacy_database(tmp_path, monkeypatch, offline_gateway):
    connect = sqlite3.connect

    def guard(path, *args, **kwargs):
        if "intake.sqlite" in str(path).lower():
            pytest.fail("legacy intake access")
        return connect(path, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", guard)
    yield
    assert not list(tmp_path.rglob("intake.sqlite*"))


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


@pytest.fixture(params=[None, "mode-probe"])
def metadata(request):
    nested = RecordingDict(thread_id=CHAT, turn_id=TURN)
    if request.param is not None:
        nested["sandbox_mode"] = request.param
    return {"threadId": CHAT, "turnId": TURN, NESTED: nested}


@pytest.fixture
def desktop(tmp_path, monkeypatch, metadata, worker):
    registered = []
    monkeypatch.setattr(pm_chat_mcp.pm_chat, "turn", forbidden)

    class FakeFastMCP:
        def tool(self):
            def register(fn):
                registered.append(fn)
                return fn
            return register

        run = staticmethod(forbidden)

    factory = Mock(return_value=FakeFastMCP())
    stub = SimpleNamespace(Context=object, FastMCP=factory)
    monkeypatch.setitem(sys.modules, "mcp.server.fastmcp", stub)
    ctx = Mock()
    ctx.request_context.meta.model_dump.return_value = metadata
    nested = metadata[NESTED]

    def submit(action):
        decision = dict(REVIEW, action=action)
        body = "収集漏れを調べて"
        if action == "continue":
            decision["case"] = CASE
            body = f"Continue {CASE}"
        elif action == "new":
            decision["scope"] = "review"
            body = "Start a review"
        elif action == "t10":
            body = "Run T10"
        event, _ = turn_event(body, CHAT, TURN)
        assert gateway.hook(tmp_path, event)
        gateway.build_server(tmp_path)
        factory.assert_called_once()
        tool, = registered
        assert tool.__name__ == "evaluate_pm"
        return lambda: tool(ctx, decision.copy())

    yield submit
    assert "sandbox_mode" not in nested.reads


def test_no_chat_server(desktop, tmp_path, monkeypatch):
    for name in ("build_server", "_observe_t10"):
        assert not hasattr(pm_chat_mcp, name)
    assert callable(pm_chat_mcp._identity) and callable(pm_chat_mcp._unique_object)
    monkeypatch.setattr(sys, "argv", [pm_chat_mcp.__file__, str(tmp_path)])
    with pytest.raises(SystemExit) as error:
        pm_chat_mcp.main()
    assert error.value.code not in (0, None)
    sys.modules["mcp.server.fastmcp"].FastMCP.assert_not_called()


@pytest.mark.parametrize("action", ["new", "continue"])
def test_delegate_once(desktop, worker, tmp_path, action):
    case, scope = ("", "review") if action == "new" else (CASE, "")
    result = dict(status="routed", case=CASE, scope="review")
    if case:
        result["last_attempt"] = None
    worker.return_value = result.copy()
    invoke = desktop(action)
    assert invoke() == invoke() == dict(result, classification="PM_REQUIRED")
    worker.assert_called_once_with(tmp_path, CHAT, action, case, scope)


@pytest.mark.parametrize("action", ["t10", "review_collection"])
def test_review_never_delegates(desktop, worker, action):
    invoke = desktop(action)
    result = invoke()
    waiting(result, "test_flow", "T10")
    assert invoke() == result
    worker.assert_not_called()


def test_wrong_opaque_turn_cannot_replay_t10(desktop, metadata, worker):
    invoke = desktop("t10")
    waiting(invoke(), "test_flow", "T10")
    metadata["turnId"] = metadata[NESTED]["turn_id"] = "bad-uuid"
    assert invoke() == {"status": "denied"}
    worker.assert_not_called()


@pytest.mark.parametrize("action", ["continue", "t10", "review_collection"])
@pytest.mark.parametrize("invalid", [
    "missing_thread", "no_thread", "missing_turn", "codex/thread-id", "codex/turn-id", "thread_id", "turn_id",
    "bad_thread", "blank_turn", "duplicate", "child", "nested_child",
])
def test_identity_before_lookup(desktop, metadata, worker, monkeypatch, action, invalid):
    invoke = desktop(action)
    nested = metadata[NESTED]
    if invalid == "missing_thread":
        del metadata["threadId"]
    elif invalid == "no_thread":
        del metadata["threadId"], nested["thread_id"]
    elif invalid == "missing_turn":
        del metadata["turnId"], nested["turn_id"]
    elif invalid == "bad_thread":
        metadata["threadId"] = nested["thread_id"] = "bad-uuid"
    elif invalid == "blank_turn":
        metadata["turnId"] = nested["turn_id"] = " "
    elif invalid == "duplicate":
        metadata[NESTED] = f'{{"turn_id":"{TURN}","turn_id":"{TURN}"}}'
    elif invalid == "child":
        metadata["is_subagent"] = True
    elif invalid == "nested_child":
        nested["agent_id"] = CASE
    elif invalid.startswith("codex/"):
        metadata[invalid] = CASE
    else:
        nested[invalid] = CASE
    monkeypatch.setattr(gateway, "_transaction", forbidden)
    assert invoke() == {"status": "denied"}
    worker.assert_not_called()
