"""Desktop intake and decision checks with the isolated PM worker replaced."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
import json
import socket
import sqlite3
import subprocess
import threading
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest

from test_pm_fixed_review import forbidden
from test_pm_skill_dispatch import COLLECT, DESIGN, SUFFIX
from tools import pm_chat_mcp, pm_gateway as pm, pm_skill_dispatch as routes
from xrefkit.mcp import gateway

CHAT, OTHER = str(uuid4()), str(uuid4())
META = dict(threadId=CHAT, turnId="turn-1")
EVENT = dict(hook_event_name="UserPromptSubmit", session_id=CHAT, turn_id="turn-1",
             prompt="確認してください。\nReview importer")
NEW = dict(classification="PM_REQUIRED", action="new", scope="importer")
CLASSES = ("ANSWER_ONLY", "CLARIFY", "PM_REQUIRED", "MIXED")
BLOCKED = ("denied", "hold")
REVIEW = dict(classification="PM_REQUIRED", action="review")
LITERAL = "T10を実行してください。"


def race(*tasks):
    barrier = threading.Barrier(len(tasks), timeout=5)

    def start(task):
        barrier.wait()
        return task()

    with ThreadPoolExecutor(len(tasks)) as pool:
        return list(pool.map(start, tasks))


def turn_event(body, sid=None, turn=None):
    meta = dict(threadId=sid or str(uuid4()), turnId=turn or str(uuid4()))
    return dict(EVENT, session_id=meta["threadId"], turn_id=meta["turnId"], prompt=body), meta


@pytest.fixture
def offline_gateway(monkeypatch):
    for obj, name in ((socket, "getaddrinfo"), (socket, "create_connection"),
                      (socket.socket, "connect"), (socket.socket, "connect_ex"),
                      (subprocess, "Popen")):
        monkeypatch.setattr(obj, name, forbidden)


@pytest.fixture
def worker(monkeypatch, offline_gateway):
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
@pytest.mark.parametrize("action", ["none", "new", "continue"])
def test_matrix_and_replay(tmp_path, worker, classification, action):
    event = EVENT.copy()
    decision = dict(classification=classification, action=action)
    if action == "new":
        decision["scope"] = "importer"
    elif action == "continue":
        worker.return_value["last_attempt"] = None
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


@pytest.fixture
def intake(worker, monkeypatch):
    from importlib.util import find_spec
    from pathlib import Path

    src = Path(pm.__file__).resolve().parents[1] / "packages/xrefkit-skills-project-management/src"
    monkeypatch.syspath_prepend(str(src))
    from xrefkit_skills_project_management import desktop_continuity

    guards = [(routes, "dispatch"), (desktop_continuity, "submit")]
    if find_spec("tools.pm_gateway_runner"):
        from tools import pm_gateway_runner
        guards.append((pm_gateway_runner, "issue"))
    for module, name in guards:
        if getattr(pm, name, None) is getattr(module, name):
            monkeypatch.setattr(pm, name, forbidden)
        monkeypatch.setattr(module, name, forbidden)
    yield
    worker.assert_not_called()


def test_mcp_surface(tmp_path):
    tools = asyncio.run(pm.build_server(tmp_path).list_tools())
    assert [tool.name for tool in tools] == ["evaluate_pm"]


def waiting(reply, skill, view):
    assert (reply["status"], reply["skill"], reply["view"]) == (
        "awaiting_authorization", skill, view)
    assert not {"ticket", "permission", "order", "workspace"} & reply.keys()
    UUID(reply["run"])
    return reply["run"]


def receipts(home, meta):
    with closing(sqlite3.connect(home / ".pm_gateway.sqlite3")) as db:
        db.row_factory = sqlite3.Row
        return db.execute("SELECT * FROM turns WHERE session_id=? AND turn_id=?",
                          (meta["threadId"], meta["turnId"])).fetchall()


def assert_receipt(home, meta, body, decision, run):
    rows = receipts(home, meta)
    assert len(rows) == 1
    row = rows[0]
    assert row["collision"] == 0
    assert row["prompt"] == body
    assessment = json.loads(row["snapshot"])["assessment"]
    assert assessment["instruction"] == body
    assert [s["sha256"] for s in assessment["sources"] if s["kind"] == "instruction"] == [
        sha256(body.encode("utf-8")).hexdigest()]
    assert json.loads(row["decision"]) == decision
    result = json.loads(row["result"])
    assert result["status"] == "awaiting_authorization"
    assert result["run"] == run


@pytest.mark.parametrize("body,skill,view,action,kind", [
    (body, skill, view, action, kind)
    for body, skill, view in [
        (DESIGN, "design_flow", "D"), (DESIGN + SUFFIX, "design_flow", "D"),
        (DESIGN.replace("審査", "レビュー") + SUFFIX[:-1] + "\n", "design_flow", "D"),
        (COLLECT, "test_flow", "T10"), (COLLECT + SUFFIX[:-1], "test_flow", "T10"),
        (COLLECT.replace("確認", "点検") + SUFFIX + "\r\n", "test_flow", "T10"),
        (LITERAL, "test_flow", "T10"), ("Run T10", "test_flow", "T10"),
    ]
    for action in (["review"] if view == "D" else ["review", "t10"])
    for kind in (["PM_REQUIRED", "MIXED"] if body == LITERAL else ["PM_REQUIRED"])
])
def test_review_intake(tmp_path, intake, monkeypatch, body, skill, view, action, kind):
    assert routes.select(body) == (skill, view)
    prepare = Mock(wraps=gateway.prepare_gateway)
    if getattr(pm, "prepare_gateway", None) is gateway.prepare_gateway:
        monkeypatch.setattr(pm, "prepare_gateway", prepare)
    monkeypatch.setattr(gateway, "prepare_gateway", prepare)
    event, meta = turn_event(body)
    decision = dict(classification=kind, action=action)
    pm.hook(tmp_path, event)
    assert prepare.call_args.args[0]["instruction"] == body
    original = waiting(pm.evaluate(tmp_path, meta, decision.copy()), skill, view)
    pm.hook(tmp_path, event.copy())
    assert waiting(pm.evaluate(tmp_path, meta, decision.copy()), skill, view) == original
    assert_receipt(tmp_path, meta, body, decision, original)


def denied(reply):
    assert reply["status"] in BLOCKED
    assert not reply.get("run") and not reply.get("ticket")


def assert_rejected(home, body, decision):
    event, meta = turn_event(body)
    pm.hook(home, event)
    denied(pm.evaluate(home, meta, decision))
    for row in receipts(home, meta):
        if row["result"] is not None:
            denied(json.loads(row["result"]))


@pytest.mark.parametrize("body", [DESIGN, COLLECT, LITERAL])
@pytest.mark.parametrize("decision", [
    NEW, dict(REVIEW, action="continue"), dict(REVIEW, classification="ANSWER_ONLY"),
    dict(REVIEW, classification="CLARIFY"), dict(REVIEW, classification="UNKNOWN"),
])
def test_no_model_authority(tmp_path, intake, body, decision):
    assert_rejected(tmp_path, body, decision)


@pytest.mark.parametrize("body,action,kind", [
    (DESIGN, "review", "PM_REQUIRED"),
    *((body, action, kind) for action in ("review", "t10")
      for body, kind in [(COLLECT, "PM_REQUIRED"), (LITERAL, "PM_REQUIRED"), (LITERAL, "MIXED")]),
])
@pytest.mark.parametrize("extra", [
    dict(scope=""), dict(case=""), dict(scope="importer"), dict(case=OTHER),
    dict(prompt=DESIGN), dict(run=OTHER), dict(ticket=OTHER), dict(order="order"),
    dict(permission="yes"), dict(workspace="home"), dict(transport="wsl"),
])
def test_reject_injected_fields(tmp_path, intake, body, action, kind, extra):
    assert_rejected(tmp_path, body, dict(classification=kind, action=action, **extra))


@pytest.mark.parametrize("body", [DESIGN, COLLECT])
@pytest.mark.parametrize("action", ["review", "t10"])
def test_reject_mixed_selector(tmp_path, intake, body, action):
    assert_rejected(tmp_path, body, dict(classification="MIXED", action=action))


@pytest.mark.parametrize("body,kind", [
    (DESIGN, "PM_REQUIRED"), (COLLECT, "ANSWER_ONLY"), (COLLECT, "CLARIFY"),
    (LITERAL, "ANSWER_ONLY"), (LITERAL, "CLARIFY"),
])
def test_wrong_t10_decision(tmp_path, intake, body, kind):
    assert_rejected(tmp_path, body, dict(classification=kind, action="t10"))


@pytest.mark.parametrize("action", ["review", "t10"])
@pytest.mark.parametrize("body", [
    f"「{COLLECT}」", "例：" + DESIGN, "T10を実行しますか？", "T10を実行しないでください",
    DESIGN + COLLECT, COLLECT + "公開してください。", DESIGN[:-1], COLLECT + "。",
    LITERAL + "。", f"「{LITERAL}」", "Run  T10", "T10 を 実行してください。",
])
def test_not_literal(tmp_path, intake, body, action):
    assert routes.select(body) is None
    assert_rejected(tmp_path, body, dict(REVIEW, action=action))


def test_review_binding(tmp_path, intake):
    event, meta = turn_event(DESIGN)
    pm.hook(tmp_path, event)
    for invalid in ({}, dict(threadId=meta["threadId"]), dict(meta, threadId=OTHER),
                    dict(meta, turnId=OTHER), dict(meta, **{"codex/thread-id": OTHER}),
                    dict(meta, is_subagent=True), dict(meta, agentId=OTHER),
                    dict(meta, **{"x-codex-turn-metadata": {"turn_id": OTHER}})):
        denied(pm.evaluate(tmp_path, invalid, REVIEW))
    child, binding = turn_event(COLLECT)
    pm.hook(tmp_path, dict(child, is_subagent=True))
    denied(pm.evaluate(tmp_path, binding, REVIEW))


def test_review_race_and_keys(tmp_path, intake):
    event, meta = turn_event(COLLECT)

    def submit():
        pm.hook(tmp_path, event.copy())
        return waiting(pm.evaluate(tmp_path, meta.copy(), REVIEW.copy()), "test_flow", "T10")

    first, second = race(submit, submit)
    assert first == second == submit()
    assert_receipt(tmp_path, meta, COLLECT, REVIEW, first)
    denied(pm.evaluate(tmp_path, meta, dict(REVIEW, action="t10")))
    assert submit() == first
    runs = {first}
    for other, key in (turn_event(COLLECT, sid=event["session_id"]),
                       turn_event(COLLECT, turn=event["turn_id"])):
        pm.hook(tmp_path, other)
        run = waiting(pm.evaluate(tmp_path, key, REVIEW.copy()), "test_flow", "T10")
        assert_receipt(tmp_path, key, COLLECT, REVIEW, run)
        runs.add(run)
    assert len(runs) == 3
    assert_receipt(tmp_path, meta, COLLECT, REVIEW, first)


@pytest.mark.parametrize("evaluated", [False, True])
def test_review_collision(tmp_path, intake, evaluated):
    event, meta = turn_event(COLLECT)
    pm.hook(tmp_path, event)
    if evaluated:
        waiting(pm.evaluate(tmp_path, meta, REVIEW), "test_flow", "T10")
    pm.hook(tmp_path, dict(event, prompt=COLLECT + "\n"))
    pm.hook(tmp_path, event)
    denied(pm.evaluate(tmp_path, meta, REVIEW))
