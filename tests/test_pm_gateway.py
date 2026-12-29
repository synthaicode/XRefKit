"""Desktop intake and decision checks with the isolated PM worker replaced."""

from unittest.mock import Mock
from uuid import uuid4

import pytest

from tools import pm_chat_mcp, pm_gateway as pm
from xrefkit.mcp import gateway

CHAT, OTHER = str(uuid4()), str(uuid4())
META = dict(threadId=CHAT, turnId="turn-1")
EVENT = dict(hook_event_name="UserPromptSubmit", session_id=CHAT, turn_id="turn-1",
             prompt="確認してください。\nReview importer")
NEW = dict(classification="PM_REQUIRED", action="new", scope="importer")
CLASSES = ("ANSWER_ONLY", "CLARIFY", "PM_REQUIRED", "MIXED")
BLOCKED = ("denied", "hold")


@pytest.fixture
def worker(monkeypatch):
    fake = Mock(return_value=dict(status="routed", case=OTHER, scope="importer"))
    for module, name, replacement in (
        (pm_chat_mcp, "_run_worker", fake),
        (gateway, "route_gateway", Mock(side_effect=lambda *a, **kw: pytest.fail("model route"))),
    ):
        if getattr(pm, name, None) is getattr(module, name):
            monkeypatch.setattr(pm, name, replacement)
        monkeypatch.setattr(module, name, replacement)
    return fake


def test_intake(tmp_path, worker, monkeypatch):
    snapshots = []
    prepare = gateway.prepare_gateway

    def capture(request):
        result = prepare(request)  # validates UTF-8 digest, byte count and required sources
        snapshots.append(result)
        return result

    monkeypatch.setattr(gateway, "prepare_gateway", capture)
    if getattr(pm, "prepare_gateway", None) is prepare:
        monkeypatch.setattr(pm, "prepare_gateway", capture)
    output = pm.hook(tmp_path, EVENT.copy())["hookSpecificOutput"]
    assert output["hookEventName"] == "UserPromptSubmit"
    assert all(word in output["additionalContext"] for word in (*CLASSES, "evaluate_pm", "T10"))
    assert snapshots[0]["assessment"]["instruction"] == EVENT["prompt"]
    worker.assert_not_called()


@pytest.mark.parametrize("classification", CLASSES)
@pytest.mark.parametrize("action", ["none", "new", "continue", "t10"])
def test_matrix_and_replay(tmp_path, worker, classification, action):
    event = dict(EVENT, prompt="T10を実行してください") if action == "t10" else EVENT.copy()
    decision = dict(classification=classification, action=action)
    if action == "new":
        decision["scope"] = "importer"
    elif action == "continue":
        worker.return_value["last_attempt"] = None
    elif action == "t10":
        worker.return_value = dict(status="hold", verdict=None)
    pm.hook(tmp_path, event)
    result = pm.evaluate(tmp_path, META, decision)
    work = classification in ("PM_REQUIRED", "MIXED")
    if work != (action != "none"):
        assert result["status"] in BLOCKED
        worker.assert_not_called()
        return
    assert result["classification"] == classification
    if work:
        assert worker.return_value.items() <= result.items()
    else:
        assert result["status"] == ("answered" if classification == "ANSWER_ONLY" else "clarify")
    pm.hook(tmp_path, event)
    pm.evaluate(tmp_path, META, decision)
    pm.evaluate(tmp_path, META, dict(NEW, scope="changed"))
    if work:
        worker.assert_called_once_with(tmp_path, CHAT, action, "", decision.get("scope", ""))
    else:
        worker.assert_not_called()


@pytest.mark.parametrize("meta", [{}, dict(threadId=CHAT), dict(META, threadId=OTHER),
                                  dict(META, turnId="other"), dict(META, **{"codex/thread-id": OTHER})])
def test_binding(tmp_path, worker, meta):
    pm.hook(tmp_path, EVENT.copy())
    assert pm.evaluate(tmp_path, meta, NEW)["status"] in BLOCKED
    worker.assert_not_called()


@pytest.mark.parametrize("change", [dict(scope=" "), dict(scope=1), dict(case=OTHER),
                                    dict(prompt="override"), dict(action="continue"),
                                    dict(classification="UNKNOWN"), dict(action="run")])
def test_invalid(tmp_path, worker, change):
    pm.hook(tmp_path, EVENT.copy())
    assert pm.evaluate(tmp_path, META, dict(NEW, **change))["status"] in BLOCKED
    worker.assert_not_called()


@pytest.mark.parametrize("prompt", ["T10を実行しますか？", "T10を実行しないでください"])
def test_no_t10_intent(tmp_path, worker, prompt):
    pm.hook(tmp_path, dict(EVENT, prompt=prompt))
    decision = dict(classification="PM_REQUIRED", action="t10")
    assert pm.evaluate(tmp_path, META, decision)["status"] in BLOCKED
    worker.assert_not_called()


def test_collision(tmp_path, worker):
    pm.hook(tmp_path, EVENT.copy())
    pm.hook(tmp_path, dict(EVENT, prompt="different"))
    assert pm.evaluate(tmp_path, META, NEW)["status"] in BLOCKED
    worker.assert_not_called()


def test_uncertain_replay(tmp_path, worker):
    worker.side_effect = [RuntimeError("lost response"), worker.return_value]
    pm.hook(tmp_path, EVENT.copy())
    assert pm.evaluate(tmp_path, META, NEW)["status"] in BLOCKED
    pm.hook(tmp_path, EVENT.copy())
    pm.evaluate(tmp_path, META, NEW)
    worker.assert_called_once()


def test_denied_worker_replay(tmp_path, worker):
    worker.side_effect = [dict(status="denied"), worker.return_value]
    pm.hook(tmp_path, EVENT.copy())
    assert pm.evaluate(tmp_path, META, NEW)["status"] in BLOCKED
    pm.hook(tmp_path, EVENT.copy())
    pm.evaluate(tmp_path, META, NEW)
    worker.assert_called_once()
