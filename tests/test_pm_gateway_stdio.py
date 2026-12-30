"""Offline Desktop submission through the SDK and one real T10 audit."""

import asyncio
from copy import deepcopy
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest

from test_pm_fixed_review import AUDIT, MCP, forbidden
from test_pm_runner_entry import prepare
from tools import pm_gateway_auto, pm_runner_entry, pm_skill_dispatch


ROOT = Path(__file__).resolve().parents[1]
BODY = "今回の変更について、\n拾えていないテストを洗い出して"
DECISION = dict(classification="PM_REQUIRED", action="review_collection")
GATEWAY = """
import os, runpy, sys
def offline(event, args):
    # Windows asyncio may create its wakeup socket pair via loopback.
    if os.name == 'nt' and event == 'socket.connect' and args[1][0] in ('127.0.0.1', '::1'):
        return
    if event.startswith(('subprocess.', 'os.system', 'os.exec', 'os.spawn',
                         'socket.connect', 'socket.getaddrinfo', 'socket.sendto')):
        os._exit(91)
sys.addaudithook(offline)
runpy.run_module('tools.pm_gateway', run_name='__main__')
"""


async def submit(home, keys):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "TEMP", "TMP") if k in os.environ}
    src = ROOT / "packages/xrefkit-skills-project-management/src"
    env.update(HOME=str(home), USERPROFILE=str(home), PYTHONUTF8="1",
               PYTHONPATH=os.pathsep.join(map(str, (ROOT, src))))
    args = ["-c", GATEWAY, str(home)]
    for sid, turn in keys:
        event = dict(hook_event_name="UserPromptSubmit", session_id=sid, turn_id=turn, prompt=BODY)
        hook = subprocess.run([sys.executable, *args, "hook"], cwd=home, env=env, check=True,
                              input=json.dumps(event).encode(), stdout=subprocess.PIPE, timeout=20)
        output = json.loads(hook.stdout)["hookSpecificOutput"]
        assert output["hookEventName"] == "UserPromptSubmit"
        assert "evaluate_pm" in output["additionalContext"]

    server = StdioServerParameters(command=sys.executable, args=args, cwd=str(home), env=env)
    async with stdio_client(server) as streams, ClientSession(*streams) as client:
        await client.initialize()
        assert [tool.name for tool in (await client.list_tools()).tools] == ["evaluate_pm"]
        receipts = {}
        for sid, turn in [*keys, keys[0]]:
            result = await client.call_tool("evaluate_pm", {"evaluation": DECISION},
                                            meta=dict(threadId=sid, turnId=turn))
            assert not result.isError, result.content
            reply = json.loads(result.content[0].text)
            assert reply == dict(status="awaiting_authorization", skill="test_flow",
                                 view="T10", run=str(UUID(reply["run"])))
            assert receipts.setdefault((sid, turn), reply) == reply
        assert len({r["run"] for r in receipts.values()}) == 3
        return receipts[keys[0]]


def test_semantic_collection_stdio(tmp_path, monkeypatch):
    pytest.importorskip("mcp.client.stdio")
    pytest.importorskip("mcp.server.fastmcp")
    from xrefkit_skills_project_management import desktop_continuity as continuity

    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    pm = home / "pm"
    pm.mkdir(mode=0o700)
    sid = str(uuid4())
    keys = [(sid, "turn-1"), (sid, "turn-2"), (str(uuid4()), "turn-1")]
    assert pm_skill_dispatch.select(BODY) is None
    receipt = asyncio.run(asyncio.wait_for(submit(home, keys), timeout=100))
    run = receipt["run"]

    prefixes = ("GIT_", "PYTEST_", "CODEX_", "OPENAI_", "SSH_", "GH_", "GITHUB_")
    for name in list(os.environ):
        if name.upper().startswith(prefixes):
            monkeypatch.delenv(name)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    real_popen = subprocess.Popen
    real_run = subprocess.run

    def local_popen(argv, *args, **kwargs):
        if kwargs.get("shell") or not isinstance(argv, list):
            forbidden()
        if argv[0] != "git" and argv[:2] != [sys.executable, str(AUDIT)]:
            forbidden()
        return real_popen(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", local_popen)
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: real_run(*a, timeout=60, **kw))
    state, order, repo = prepare(tmp_path, "T10")
    (repo / "tests").mkdir()
    (repo / MCP).write_bytes(b"def test_one():\n    assert True\n")
    (repo / "pytest.ini").write_bytes(b"[pytest]\npython_files = mcp_*.py\n")

    def git(*args):
        return subprocess.run(["git", *args], cwd=repo, check=True,
                              stdout=subprocess.PIPE, text=True).stdout.strip()

    git("init", "-q")
    git("add", MCP, "pytest.ini")
    git("-c", "user.name=Fixture", "-c", "user.email=test@example.invalid", "commit", "-qm", "fixture")
    revision = git("rev-parse", "HEAD")
    attempt = "audit-" + run
    order["plan"].update(attempt_id=attempt, revision=revision)
    order["expires_at"] = time.time() + 300
    ticket = dict(run=run, project="example", pm=str(uuid4()), dispatch=str(uuid4()))
    finish = Mock()
    monkeypatch.setattr(continuity, "active", Mock(return_value=pm))
    monkeypatch.setattr(continuity, "finish", finish)
    entry = Mock(wraps=pm_runner_entry.execute)
    monkeypatch.setattr(pm_runner_entry, "execute", entry)

    request = (*keys[0], BODY, receipt)
    config = dict(ticket=deepcopy(ticket), order=deepcopy(order), state=state, workspace=repo)
    build = Mock(return_value=config)

    def sweep():
        return pm_gateway_auto.sweep(
            home, home / "jobs.sqlite3", policy=lambda *args: args == request, prepare=build,
            permission=lambda *args: args == (*keys[0], ticket, "test_flow", "T10", order))

    assert sweep() == [dict(run=run, dispatch=ticket["dispatch"], skill="test_flow",
                            view="T10", status="completed", verdict="pass")]
    assert sweep() == []
    build.assert_called_once_with(*request)
    entry.assert_called_once()
    assert entry.call_args.args == (state, order, repo)
    report = json.loads((state / attempt / "result.json").read_bytes())
    assert report["sha"] == revision and report["files"] == [MCP]
    assert report["outcomes"] == {MCP + "::test_one": "passed"}
    finish.assert_called_once_with(pm, ticket, f"test_flow/T10/{attempt}/pass", blocked=None)
