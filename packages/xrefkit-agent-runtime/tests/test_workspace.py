"""P8-V07-03 workspace contracts, using the catalog suite's offline isolation."""

import io
import json
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_agent as base
from test_agent import isolated, profile, query, reads, source_hashes
sys.path.pop(0)

FIELDS = {
    "list_workspace_files": {"path"},
    "read_workspace_file": {"path", "start_line", "end_line"},
    "search_workspace": {"query"},
    "git_workspace": {"operation", "path"},
    "apply_workspace_edits": {"path", "sha256", "find", "replace"},
    "run_workspace_test": {"test_id"},
}
LIST = base.call("list1", "list_workspace_files", path=".")
TEST = base.call("test1", "run_workspace_test", test_id="smoke")
EDIT = base.call("edit1", "apply_workspace_edits", path="a.txt", sha256="a" * 64,
                 find="P26_PRIVATE_old", replace="new")
FILES = dict(status="ok", entries=["P26_PRIVATE.txt"])
PASS = dict(status="ok", passed=True, exitCode=0)


@pytest.fixture
def session(profile, query, monkeypatch):
    query["workspace"] = {"testIds": ["smoke"]}
    monkeypatch.setattr(base.providers, "send", lambda *a: pytest.fail("provider send"))

    def run(*rounds, callback=None, expected=("held",)):
        bodies, events = [], []

        def transport(p, body):
            bodies.append(body)
            if len(bodies) > len(rounds):
                pytest.fail("unexpected provider round")
            items = rounds[len(bodies) - 1]
            return base.raw(len(bodies), *(items if isinstance(items, tuple) else (items,)))

        terminal = base.agent.run(profile, query, workspace=callback,
                                  transport=transport, emit=events.append)
        assert terminal["requestId"] == query["requestId"]
        assert terminal["type"] in expected
        if terminal["type"] == "result":
            assert terminal["text"] == base.MESSAGE["content"][0]["text"]
        base.scrub(json.dumps([events, terminal]))
        return bodies

    return run


@pytest.mark.parametrize("missing", ["callback", "workspace", "both"])
def test_opt_in(session, query, missing):
    if missing != "callback":
        query.pop("workspace")
    callback = Mock(return_value=FILES)
    bodies = session(LIST, base.MESSAGE, callback=callback if missing == "workspace" else None)
    callback.assert_not_called()
    assert len(bodies) == 1
    assert [tool["name"] for tool in bodies[0]["tools"]] == ["get_skill"]
    if missing == "both":
        session(base.SELECT, base.MESSAGE, expected=("result",))
        session(base.SELECT, base.READ, base.MESSAGE, expected=("result",))


@pytest.mark.parametrize("ids", [[], ["smoke", "lint"]])
def test_workspace_round_trip(session, profile, query, reads, ids):
    query["workspace"]["testIds"] = ids
    callback = Mock(return_value=FILES)
    first, second = session(LIST, base.MESSAGE, callback=callback, expected=("result",))
    callback.assert_called_once_with("list_workspace_files", {"path": "."}, "list1")
    assert ("get_startup_context", None) in reads
    assert not any(name in {"get_skill", "get_document_by_xid"} for name, _ in reads)
    assert all(marker in json.dumps(first) for marker in (base.SKILL, base.PNG, base.JPEG))
    schemas = {t["name"]: t["parameters"] for t in first["tools"]}
    assert schemas.keys() == set(FIELDS) - (set() if ids else {"run_workspace_test"})
    for name, schema in schemas.items():
        assert set(schema["required"]) == schema["properties"].keys() == FIELDS[name]
        assert schema["additionalProperties"] is False
    if ids:
        assert set(schemas["run_workspace_test"]["properties"]["test_id"]["enum"]) == set(ids)
    action, output = second["input"][-2:]
    assert action["type"] == "function_call" and output["type"] == "function_call_output"
    assert action["call_id"] == output["call_id"] == "list1"
    assert FILES["entries"][0] in output["output"]
    rows = base.evidence(profile)
    for i in (1, 2):
        assert any(base.has_values(row, f"resp_{i}") and row.get("usage") == base.USAGE
                   for row in rows)


def test_workspace_text_without_operations(session, reads):
    callback = Mock(side_effect=AssertionError("unexpected local operation"))
    bodies = session(base.MESSAGE, callback=callback, expected=("result",))
    callback.assert_not_called()
    assert len(bodies) == 1
    assert {tool["name"] for tool in bodies[0]["tools"]} == set(FIELDS)
    assert not any(name in {"get_skill", "get_document_by_xid"} for name, _ in reads)


@pytest.mark.parametrize("case", ["error", "failed", "budget", "rounds"])
def test_cannot_claim_completion(session, profile, case):
    callback = Mock(return_value=FILES)
    if case == "error":
        callback.side_effect = RuntimeError("P26_PRIVATE")
    if case == "failed":
        callback.return_value = dict(status="ok", passed=False, exitCode=7)
    if case == "budget":
        profile["priorMicrousd"] = 17_000_000
    if case == "rounds":
        profile["maxRounds"] = 1
    bodies = session(TEST if case == "failed" else LIST, base.MESSAGE, callback=callback)
    callback.assert_called_once()
    if case in {"budget", "rounds"}:
        assert len(bodies) == 1


@pytest.mark.parametrize("item,result", [(EDIT, dict(status="ok", sha256="b" * 64)), (TEST, PASS)])
def test_replay(session, item, result):
    callback = Mock(return_value=result)
    session(item, dict(item, id="fc_replay"), base.MESSAGE, callback=callback)
    callback.assert_called_once_with(item["name"], json.loads(item["arguments"]), item["call_id"])


def test_batch(session):
    callback = Mock(side_effect=[FILES, PASS])
    session((LIST, TEST), base.MESSAGE, callback=callback, expected=("held", "result"))
    assert [c.args[2] for c in callback.call_args_list] in ([], ["list1", "test1"])


@pytest.mark.parametrize("fault", [None, "requestId", "callId", "result", "eof", "no_flag"])
def test_offline_cli(session, profile, query, isolated, monkeypatch, fault):
    monkeypatch.delenv("AZURE_OPENAI_API_KEY")
    config = isolated / "profile.json"
    config.write_text(json.dumps(dict(profile, enableLive=False)), encoding="utf8")
    flags = [] if fault == "no_flag" else ["--workspace"]
    monkeypatch.setattr(sys, "argv", ["agent.py", "--config", str(config), "--offline", *flags])
    stdout = io.TextIOWrapper(io.BytesIO(), encoding="utf8", write_through=True)
    monkeypatch.setattr(sys, "stdout", stdout)

    def frames():
        return [json.loads(line) for line in stdout.buffer.getvalue().splitlines()]

    def reply():
        yield (json.dumps(query) + "\n").encode()
        if fault not in {"eof", "no_flag"}:
            call, = [r for r in frames() if r["type"] == "workspace_call"]
            frame = dict(type="workspace_result", requestId=query["requestId"],
                         callId=call["callId"], result=FILES)
            if fault:
                frame[fault] = "invalid"
            yield (json.dumps(frame) + "\n").encode()

    def cli():
        stdout.buffer.seek(0)
        stdout.buffer.truncate()
        stdin, lines = Mock(), reply()
        stdin.buffer.readline.side_effect = lambda: next(lines, b"")
        monkeypatch.setattr(sys, "stdin", stdin)
        base.agent.main()
        base.scrub(stdout.buffer.getvalue())
        return frames()

    rows = cli()
    calls = [r for r in rows if r["type"] == "workspace_call"]
    if fault == "no_flag":
        assert not calls
        return
    call, = calls
    assert call["requestId"] == query["requestId"] and call["callId"]
    assert call["name"] == LIST["name"] and call["arguments"] == {"path": "."}
    assert [r["type"] for r in rows if r["type"] in {"held", "result"}] == [
        "held" if fault else "result"]
    if not fault:
        assert rows[-1]["fixture"] is True and rows[-1]["text"].strip()
        assert cli()[-1]["text"] == rows[-1]["text"]


def test_command_retry(session, query, reads):
    query["workspace"]["commands"] = True
    first = base.call("cmd1", "run_command", executable="git", args=["unknown"])
    second = base.call("cmd2", "run_command", executable="git", args=["--version"])
    result = dict(status="ok", exitCode=1, stdout="", stderr="unknown", truncated=False)
    callback = Mock(side_effect=[result, dict(result, exitCode=0, stderr="", stdout="v1")])
    bodies = session(first, second, base.MESSAGE, callback=callback, expected=("result",))
    assert callback.call_count == 2
    assert json.loads(bodies[1]["input"][-1]["output"]) == result
    assert json.loads(bodies[2]["input"][-1]["output"])["exitCode"] == 0


@pytest.mark.parametrize("executable,args,enabled", [
    ("git", [], False), ("../git", [], True), ("git", ["x\n"], True),
    ("git", "clone", True), ("git", ["x"] * 65, True)])
def test_command_rejected(session, query, reads, executable, args, enabled):
    if enabled:
        query["workspace"]["commands"] = True
    callback = Mock()
    session(base.call("deny", "run_command", executable=executable, args=args), callback=callback)
    callback.assert_not_called()
