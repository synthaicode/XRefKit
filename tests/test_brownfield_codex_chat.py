"""Offline contract tests for the dormant Brownfield stdio adapter."""

import hashlib
import importlib
import json
import math
import os
from pathlib import Path
import socket
import subprocess
import sys
from types import ModuleType
from typing import Literal, get_args, get_origin, get_type_hints
from unittest.mock import MagicMock, Mock

import pytest


SHA = "1fc3a95a1721d0ced13ee198ddfabeb760a6f663"
MARKER = "private-prompt-71628"
PROMPT = f"  {MARKER} café 東京  "
LIMIT = "é" * 16384
PRODUCT = "product-implementation"
WRITES = {
    "test-design": ["role-result.md"],
    "test-review": ["role-result.md"],
    "test-author": ["tests/test_brownfield_codex_chat.py"],
    PRODUCT: ["src/a.py"],
}
APPROVED = {"tests/test_a.py": "a" * 64, "tests/test_b.py": "b" * 64}
LAUNCHER = "brownfield_codex_role.py"


def inputs(role=PRODUCT, **changes):
    return dict(role=role, revision=SHA, write_paths=WRITES[role].copy(), prompt=PROMPT,
                approved_test_hashes=APPROVED.copy() if role == PRODUCT else {}) | changes


def snapshot(root):
    return {p.relative_to(root): p.read_bytes() if p.is_file() else None
            for p in root.rglob("*")}


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    base = tmp_path.resolve()
    repo, codex, root = base / "reviewed repo", base / "dummy codex.exe", base / "work items"
    (repo / "tools").mkdir(parents=True)
    (repo / "tools" / LAUNCHER).write_bytes(b"decoy")
    codex.touch()
    root.mkdir()
    before = snapshot(base)
    blocked = Mock(side_effect=lambda *a, **kw: pytest.fail("Unexpected process, network or MCP start"))
    launch = Mock(side_effect=blocked)
    monkeypatch.setattr(subprocess, "Popen", launch)
    monkeypatch.setattr(os, "system", blocked)
    for method in ("connect", "connect_ex", "sendto", "bind"):
        monkeypatch.setattr(socket.socket, method, blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)
    mcp = ModuleType("mcp")
    mcp.server = ModuleType("mcp.server")
    fast = mcp.server.fastmcp = ModuleType("mcp.server.fastmcp")
    fast.FastMCP = MagicMock()
    fast.FastMCP.return_value.tool.return_value = lambda fn: fn
    fast.FastMCP.return_value.run = blocked
    for module in (mcp, mcp.server, fast):
        monkeypatch.setitem(sys.modules, module.__name__, module)
    import tools

    name = "tools.brownfield_codex_chat"
    monkeypatch.delitem(sys.modules, name, raising=False)
    monkeypatch.setattr(tools, "brownfield_codex_chat", None, raising=False)
    chat = importlib.import_module(name)
    try:
        launch.assert_not_called()
        assert snapshot(base) == before
        yield chat, (repo, codex, root), launch
        blocked.assert_not_called()
        assert {p: v for p, v in snapshot(base).items() if p.parts[0] != root.name} == {
            p: v for p, v in before.items() if p.parts[0] != root.name
        }
    finally:
        sys.modules.pop(name, None)


def test_typed_boundary(isolated):
    chat, _, _ = isolated
    hints = get_type_hints(chat.dispatch)
    assert get_origin(hints["role"]) is Literal
    assert set(get_args(hints["role"])) == set(WRITES)
    mapping = hints["approved_test_hashes"]
    if type(None) in get_args(mapping):
        mapping, = (arg for arg in get_args(mapping) if arg is not type(None))
    assert get_origin(mapping) is dict and get_args(mapping) == (str, str)


@pytest.mark.parametrize("role", WRITES)
def test_valid_request(isolated, role):
    chat, _, launch = isolated
    chat.validate_request(**inputs(role))
    chat.validate_request(**inputs(role, prompt=LIMIT))
    launch.assert_not_called()


@pytest.mark.parametrize("case", [
    *(inputs(role, write_paths=["role-result.md", "extra.md"])
      for role in ("test-design", "test-review")),
    *(inputs("test-author", write_paths=[p]) for p in ("src/a.py", "tests/conftest.py")),
    inputs(write_paths=[]),
    inputs(write_paths=["src/a.py", "tests/test_b.py"]),
    inputs(write_paths=["src/a.py", "src/A.py"]),
    *(inputs(write_paths=[p]) for p in (
        "tests/test_a.py", "pytest.ini", "tools/brownfield_codex_chat.py", "/src/a.py",
        "src/../a.py", r"src\a.py", "src//a.py", "src/AGENTS.md", ".github/a.py", ".codex/a.py",
    )),
    *(inputs(revision=r) for r in ("HEAD", SHA[:-1], SHA + "0", SHA.upper(), "g" + SHA[1:], SHA + "\n")),
    *(inputs(prompt=p) for p in ("", " \t\n", LIMIT + "x")),
    *(inputs(approved_test_hashes=value) for value in (
        {f"tests/test_{i}.py": hashlib.sha256(str(i).encode()).hexdigest() for i in range(65)},
        {}, {"src/a.py": "a" * 64}, {"tests/../test_a.py": "a" * 64},
    )),
    *(inputs(approved_test_hashes={**APPROVED, "tests/test_b.py": digest})
      for digest in ("b" * 63, "b" * 65, "B" * 64, "z" * 64)),
    inputs("test-author", approved_test_hashes={"tests/test_a.py": "bad"}),
])
def test_rejected_before_staging(isolated, case):
    chat, paths, launch = isolated
    with pytest.raises(ValueError):
        chat.validate_request(**case)
    with pytest.raises(ValueError):
        chat.dispatch(*paths, **case)
    launch.assert_not_called()
    assert not list(paths[-1].iterdir())


def run_item(isolated, monkeypatch, case, outcome, status, marker):
    chat, paths, launch = isolated
    repo, codex, root = paths
    previous = set(root.iterdir())
    process = MagicMock()
    process.__enter__.return_value = process
    process.returncode = None
    terminate = Mock()
    monkeypatch.setattr(chat, "terminate_worker", terminate)
    writes = case["write_paths"].copy()
    approvals = case["approved_test_hashes"].copy()
    prompt = case["prompt"]
    captured = []

    def start(args, **kwargs):
        argv = list(map(str, args))
        assert not kwargs.get("shell")
        assert Path(argv[0]) == Path(sys.executable)
        assert Path(argv[1]) == Path(chat.__file__).resolve().with_name(LAUNCHER)
        assert MARKER not in str(argv) and "--verify-only" not in argv

        def option(key):
            assert argv.count(key) == 1
            return argv[argv.index(key) + 1]

        assert (option("--repo"), option("--codex")) == (str(repo), str(codex))
        assert (option("--role"), option("--revision")) == (case["role"], SHA)
        assert sorted(a for a in argv if a.startswith("--write")) == sorted(
            f"--write={p}" for p in writes)
        assert sorted(a for a in argv if a.startswith("--approved-test")) == sorted(
            f"--approved-test={p}={h}" for p, h in approvals.items())
        source = Path(option("--prompt-file"))
        output = Path(option("--output"))
        item = source.parent
        assert item.parent == root and item not in previous
        assert source.name == "worker-prompt.txt" and source.read_text(encoding="utf-8") == prompt
        assert output.parent == item and not output.exists()
        captured.append((item, source, output))
        if outcome == "error":
            raise FileNotFoundError("synthetic launch failure")
        log = kwargs["stdout"]
        assert Path(log.name) == item / "worker.log"
        line = marker + (" candidate_ready" if outcome == 2 else "") + "\n"
        log.write(line.encode() if "b" in log.mode else line)
        if outcome == "timeout":
            process.wait.side_effect = subprocess.TimeoutExpired(argv, 1)
        else:
            for path in (writes if outcome == 0 else writes[:1]):
                target = output / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b"candidate bytes" if outcome == 0 else b"partial")
            process.wait.return_value = process.returncode = outcome
        return process

    launch.reset_mock()
    launch.side_effect = start
    chat.validate_request(**case)
    launch.assert_not_called()
    result = chat.dispatch(*paths, **case)
    launch.assert_called_once()
    (item, source, output), = captured
    assert set(root.iterdir()) == previous | {item}
    assert not source.exists()
    receipt = item / "receipt.json"
    log = item / "worker.log"
    assert Path(result["receipt"]) == receipt and Path(result["log"]) == log
    record = json.loads(receipt.read_text(encoding="utf-8"))
    assert result["status"] == record["status"] == status
    assert record["prompt_sha256"] == hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    assert MARKER not in str(result)
    assert all(MARKER.encode() not in (data or b"") for data in snapshot(root).values())
    contents = log.read_bytes()
    if outcome != "error":
        assert marker.encode() in contents
        args, kwargs = process.wait.call_args_list[0]
        timeout = args[0] if args else kwargs["timeout"]
        assert math.isfinite(timeout) and timeout > 0
    if outcome == "timeout":
        terminate.assert_called_once_with(process)
    if outcome in (0, 2):
        assert result["exit_code"] == record["exit_code"] == outcome
    if outcome == 0:
        assert Path(result["candidate"]) == output
        for path in writes:
            assert (output / path).read_bytes() == b"candidate bytes"
    else:
        assert not result.get("candidate")
    return item


@pytest.mark.parametrize("outcome,status", [
    (0, "candidate_ready"), (2, "worker_failed"),
    ("timeout", "worker_timeout"), ("error", "worker_error"),
])
def test_dispatch(isolated, monkeypatch, outcome, status):
    case = inputs(write_paths=["src/a.py", "src/b.py"])
    run_item(isolated, monkeypatch, case, outcome, status, f"launcher-{outcome}")


def test_independent_items(isolated, monkeypatch):
    first = run_item(isolated, monkeypatch, inputs("test-design"), 0, "candidate_ready", "first-log")
    before = snapshot(first)
    case = inputs("test-design", prompt=PROMPT.replace(MARKER, MARKER + "-second"))
    second = run_item(isolated, monkeypatch, case, 2, "worker_failed", "second-log")
    assert first != second and snapshot(first) == before
    assert b"first-log" not in (second / "worker.log").read_bytes()
