"""P8-V07-03 workspace contracts, using the catalog suite's offline isolation."""

import io
import json
import sys
from pathlib import Path
from unittest.mock import Mock, call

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

    def run(*rounds, callback=None, expected=("held",), events=None, held_reason=None, counts=None):
        bodies = []
        if events is None:
            events = []

        def transport(p, body):
            bodies.append(body)
            if len(bodies) > len(rounds):
                pytest.fail("unexpected provider round")
            items = rounds[len(bodies) - 1]
            if isinstance(items, KeyboardInterrupt):
                raise items
            return base.raw(len(bodies), *(items if isinstance(items, tuple) else (items,)))

        terminal = base.agent.run(profile, query, workspace=callback,
                                  transport=transport, emit=events.append)
        assert terminal["requestId"] == query["requestId"]
        assert terminal["type"] in expected
        if counts is not None:
            assert terminal["inspectionCounts"] == counts
        elif terminal["type"] == "held":
            assert "inspectionCounts" not in terminal
        if held_reason is not None:
            assert terminal["reason"] == held_reason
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


def assert_command_output(body, call_id, expected):
    output = body["input"][-1]
    assert output["type"] == "function_call_output"
    assert output["call_id"] == call_id
    decoded = json.loads(output["output"])
    assert decoded == expected
    assert decoded["truncated"] is False
    assert type(decoded["exitCode"]) is type(expected["exitCode"])


def test_command_retry(session, query, reads):
    query["workspace"]["commands"] = True
    first = base.call("cmd1", "run_command", executable="node", args=["-e", "process.exit(1)"])
    second = base.call("cmd2", "run_command", executable="node", args=["--version"])
    failure = dict(status="ok", exitCode=1, stdout="", stderr="unknown", truncated=False)
    success = dict(failure, exitCode=0, stderr="", stdout="v1")
    callback = Mock(side_effect=[failure.copy(), success.copy()])
    bodies = session(first, second, base.MESSAGE, callback=callback, expected=("result",))
    command, = [tool for tool in bodies[0]["tools"] if tool["name"] == "run_command"]
    schema = command["parameters"]
    assert schema["type"] == "object"
    assert schema["additionalProperties"] is False
    assert sorted(schema["required"]) == ["args", "executable"]
    properties = schema["properties"]
    assert properties.keys() == {"executable", "args"}
    assert properties["executable"]["type"] == "string"
    assert properties["args"] == {"type": "array", "items": {"type": "string"}, "maxItems": 64}
    assert callback.call_args_list == [
        call("run_command", {"executable": "node", "args": ["-e", "process.exit(1)"]}, "cmd1"),
        call("run_command", {"executable": "node", "args": ["--version"]}, "cmd2"),
    ]
    assert_command_output(bodies[1], "cmd1", failure)
    assert_command_output(bodies[2], "cmd2", success)


@pytest.mark.parametrize("executable,args,code,stderr", [
    ("missing-xrefkit-program-1382", [], None, "Executable not found on PATH"),
    ("node", ["-e", "process.exit(127)"], 127, ""),
])
def test_command_shared_result(session, query, reads, executable, args, code, stderr):
    query["workspace"]["commands"] = True
    request = base.call("cmd1", "run_command", executable=executable, args=args)
    result = dict(status="ok", exitCode=code, stdout="", stderr=stderr, truncated=False)
    callback = Mock(return_value=result.copy())
    _, following = session(request, base.MESSAGE, callback=callback, expected=("result",))
    callback.assert_called_once_with("run_command", {"executable": executable, "args": args}, "cmd1")
    assert_command_output(following, "cmd1", result)


@pytest.mark.parametrize("executable,args,enabled", [
    ("git", [], False), ("git", ["x\n"], False), ("git", ["x"] * 65, False),
    ("../git", [], True), ("../git", ["x\n"], True), ("git\n", ["x"] * 65, True),
    (None, ["x\n"], True), ("git", "clone", True), ("git", "x\n", True),
    ("git", ["x\n", False], True), ("git", ["x"] * 64 + [1], True),
    ("git", ["\0"], True), ("git", ["\u202e"], True),
    ("git", ["x"] * 64 + ["\0"], True), ("git", ["x" * 8192, "\u2066"], True),
    *[("git", ["x\n", char], True) for char in ("\0", "\x0b", "\x1b", "\x7f", "\u202a", "\u2069")],
])
def test_command_rejected(session, query, reads, executable, args, enabled):
    if enabled:
        query["workspace"]["commands"] = True
    callback = Mock()
    session(base.call("deny", "run_command", executable=executable, args=args), callback=callback)
    callback.assert_not_called()


CONTROL = "command_control_character"
LIMIT = "command_argument_limit"
BAD_COMMAND = base.call("bad", "run_command", executable="probe", args=["P26_PRIVATE\n"])
CORRECTED = base.call("fixed", "run_command", executable="probe", args=["two words", "", "--flag"])
# Two bytes per character plus the four JSON array/string delimiters.
FULL_ARG = "\u00e9" * 4094


def assert_command_feedback(body, request, reason):
    action, output = body["input"][-2:]
    assert action["type"] == "function_call" and action["name"] == "run_command"
    assert output["type"] == "function_call_output"
    assert action["call_id"] == output["call_id"] == request["call_id"]
    assert json.loads(action["arguments"]) == json.loads(request["arguments"])
    feedback = json.loads(output["output"])
    assert feedback["status"] == "rejected" and feedback["executed"] is False
    assert feedback["reason"] == reason
    guidance, = [v for k, v in feedback.items() if k not in {"status", "executed", "reason"}]
    assert isinstance(guidance, str) and guidance.strip()
    assert any(word in guidance.lower() for word in (
        "propos", "correct", "retry", "again", "resubmit", "revise", "remove", "reduce", "shorten"))
    base.scrub(output["output"])
    assert not any(value in guidance.lower() for value in (
        "probe", "invalid_workspace_data", "valueerror", "traceback", "\u00e9", "\n", "\r", "\t"))
    assert_neutral_tools([dict(name="run_command", feedback=feedback)])
    return feedback


@pytest.mark.parametrize("args,reason", [
    (["P26_PRIVATE" + char + "end"], CONTROL) for char in ("\r", "\n", "\t", "\r\n\t")
] + [(["P26_PRIVATE"] * 65, LIMIT), ([FULL_ARG + "x"], LIMIT)])
def test_command_corrected_after_feedback(session, query, reads, args, reason):
    query["workspace"]["commands"] = True
    bad = base.call("bad", "run_command", executable="probe", args=args)
    result = dict(status="ok", exitCode=0, stdout="ok", stderr="", truncated=False)
    callback = Mock(return_value=result.copy())
    events = []
    _, retry, final = session(bad, CORRECTED, base.MESSAGE, callback=callback,
                              expected=("result",), events=events)
    assert_command_feedback(retry, bad, reason)
    callback.assert_called_once_with("run_command", json.loads(CORRECTED["arguments"]), "fixed")
    assert_command_output(final, "fixed", result)
    fields = {
        "requestId", "actor", "provider", "fixture", "type", "stage", "timestamp", "status",
        "role", "promptSha256", "imageSha256", "source", "sha256", "step", "boundMicrousd",
        "reserveMicrousd", "responseId", "providerStatus", "errorCode", "incompleteReason",
        "usage", "callId", "outputSha256", "definitionXid",
    }
    assert all(event.keys() <= fields for event in events)


@pytest.mark.parametrize("args", [["x"] * 64, [FULL_ARG]])
def test_command_exact_limits_reach_host(session, query, reads, args):
    query["workspace"]["commands"] = True
    callback = Mock(return_value=dict(status="ok", exitCode=0, stdout="", stderr="", truncated=False))
    request = base.call("full", "run_command", executable="probe", args=args)
    session(request, base.MESSAGE, callback=callback, expected=("result",))
    callback.assert_called_once_with("run_command", {"executable": "probe", "args": args}, "full")


@pytest.mark.parametrize("first,second,third,reason,other", [
    (BAD_COMMAND, ["x"] * 65, ["x\t"], CONTROL, LIMIT),
    (base.call("first", "run_command", executable="probe", args=["P26_PRIVATE"] * 65),
     ["x\r"], [FULL_ARG + "x"], LIMIT, CONTROL),
])
def test_command_feedback_budget_per_run(session, profile, query, reads,
                                         first, second, third, reason, other):
    query["workspace"]["commands"] = True
    profile["maxRounds"] = 4
    second = base.call("second", "run_command", executable="probe", args=second)
    third = base.call("third", "run_command", executable="probe", args=third)
    callback = Mock()
    _, retry, last = session(first, second, third, callback=callback)
    first_feedback = assert_command_feedback(retry, first, reason)
    assert_command_feedback(last, second, other)
    assert last["input"][-4:-2] == retry["input"][-2:]
    _, retry = session(third, base.MESSAGE, callback=callback, expected=("result",))
    assert assert_command_feedback(retry, third, reason) == first_feedback
    callback.assert_not_called()


def test_command_feedback_consumes_round(session, profile, query, reads):
    query["workspace"]["commands"] = True
    profile["maxRounds"] = 1
    callback = Mock()
    session(BAD_COMMAND, callback=callback, held_reason="round_limit")
    callback.assert_not_called()


@pytest.mark.parametrize("request_item", [
    (LIST, BAD_COMMAND), (BAD_COMMAND, LIST),
    dict(BAD_COMMAND, call_id="invalid id"),
    base.call("bad", "run_command", args=["x\n"]),
    base.call("bad", "run_command", executable="probe", args=["x\n"], extra=True),
    dict(BAD_COMMAND, name="inspect_environment"),
])
def test_command_feedback_requires_single_authorized_call(session, query, reads, request_item):
    query["workspace"]["commands"] = True
    callback = Mock()
    session(request_item, callback=callback)
    callback.assert_not_called()


def test_command_feedback_requires_workspace_callback(session, query, reads):
    query["workspace"]["commands"] = True
    first, = session(BAD_COMMAND)
    assert "run_command" not in {tool["name"] for tool in first["tools"]}


def test_command_feedback_consumes_call_id(session, query, reads):
    query["workspace"]["commands"] = True
    callback = Mock()
    _, retry = session(BAD_COMMAND, dict(CORRECTED, call_id="bad"), callback=callback)
    assert_command_feedback(retry, BAD_COMMAND, CONTROL)
    callback.assert_not_called()


@pytest.mark.parametrize("denial", [
    PermissionError("P26_PRIVATE"), dict(status="denied"), KeyboardInterrupt(),
])
def test_command_correction_requires_host_approval(session, query, reads, denial):
    query["workspace"]["commands"] = True
    callback = Mock(side_effect=[denial])
    reason = "interrupted" if isinstance(denial, KeyboardInterrupt) else "workspace_failed"
    _, retry = session(BAD_COMMAND, CORRECTED, callback=callback, held_reason=reason)
    assert_command_feedback(retry, BAD_COMMAND, CONTROL)
    callback.assert_called_once_with("run_command", json.loads(CORRECTED["arguments"]), "fixed")


def test_command_feedback_cancelled_before_correction(session, query, reads):
    query["workspace"]["commands"] = True
    callback = Mock()
    _, retry = session(BAD_COMMAND, KeyboardInterrupt(), callback=callback, held_reason="interrupted")
    assert_command_feedback(retry, BAD_COMMAND, CONTROL)
    callback.assert_not_called()


@pytest.mark.parametrize("selection", ["only", "with_workspace"])
def test_pm_mcp_tools(session, query, reads, selection):
    query["workspace"] = {"testIds": [], "pm": selection}
    skill = base.call("pm1", "pm_get_skill", skill_id="work_progress_coordination")
    doc = base.call("pm2", "pm_get_document", xid="62A9D4E7B103")
    callback = Mock(side_effect=[dict(status="ok", text="skill"), dict(status="ok", text="doc")])
    bodies = session(skill, doc, base.MESSAGE, callback=callback, expected=("result",))
    names = {t["name"] for t in bodies[0]["tools"]}
    assert names == {"pm_get_skill", "pm_get_document"} | (
        set(FIELDS) - {"run_workspace_test"} if selection == "with_workspace" else set())
    assert [c.args[0] for c in callback.call_args_list] == ["pm_get_skill", "pm_get_document"]
    assert json.loads(bodies[2]["input"][-1]["output"])["text"] == "doc"


@pytest.mark.parametrize("bad", [
    base.call("pm1", "pm_get_document", xid="62A9D4E7B103"),
    base.call("pm1", "pm_get_skill", skill_id="not_allowed"), LIST])
def test_pm_mcp_rejects_unselected_or_out_of_order(session, query, reads, bad):
    query["workspace"] = {"testIds": [], "pm": "only"}
    callback = Mock()
    session(bad, callback=callback)
    callback.assert_not_called()


INSPECT = "inspect_environment"
PROGRAMS = ["probe-2", "a+b", "_test.exe", "x" * 64, *[f"tool{i}" for i in range(8)]]


def assert_neutral_tools(tools):
    import re

    for tool in tools:
        # Git metadata is a workspace operation. It must not recommend an acquisition method.
        text = json.dumps(tool, ensure_ascii=False)
        if tool["name"] == "git_workspace":
            text = text.replace("Git metadata", "metadata")
        assert not re.search(
            r"\b(git|clone|gh|github|curl|wget|powershell|pwsh|invoke-webrequest|iwr|"
            r"python\d*|node|npm|pip|tar|unzip|downloadfile|webclient|invoke-restmethod|"
            r"certutil|bitsadmin|aria2c|gitlab|codeload)\b", text, re.I
        ), tool["name"]


@pytest.mark.parametrize("names", [PROGRAMS[:1], PROGRAMS])
@pytest.mark.parametrize("permission", ["commands", "inspect"])
def test_inspection_schema_and_delivery(session, query, reads, names, permission):
    query["workspace"][permission] = True
    selected = base.agent.workspace_protocol.tools(query["workspace"])
    result = dict(status="ok", platform="linux", arch="x64",
                  programs=[dict(name=name, available=i == 0) for i, name in enumerate(names)])
    callback = Mock(return_value=result)
    first, second = session(base.call("env1", INSPECT, names=names), base.MESSAGE,
                            callback=callback, expected=("result",))
    callback.assert_called_once_with(INSPECT, {"names": names}, "env1")
    for tools in (selected, first["tools"], second["tools"]):
        assert_neutral_tools(tools)
        schema, = [t["parameters"] for t in tools if t["name"] == INSPECT]
        assert schema["type"] == "object" and schema["additionalProperties"] is False
        assert schema["required"] == ["names"] and schema["properties"].keys() == {"names"}
        field = schema["properties"]["names"]
        assert field["type"] == "array" and (field["minItems"], field["maxItems"]) == (1, 12)
        assert field["uniqueItems"] is True
        commands = [t["parameters"] for t in tools if t["name"] == "run_command"]
        assert field["items"]["type"] == "string"
        if permission == "commands":
            command, = commands
            assert field["items"]["pattern"] == command["properties"]["executable"]["pattern"]
        else:
            assert not commands
            assert field["items"]["pattern"] == base.agent.workspace_protocol._EXECUTABLE
    output = second["input"][-1]
    assert output["type"] == "function_call_output" and output["call_id"] == "env1"
    delivered = json.loads(output["output"])
    assert delivered == result
    assert all(type(row["available"]) is bool for row in delivered["programs"])


@pytest.mark.parametrize("args", [
    None, "probe", ["probe"], {}, {"names": ["probe"], "extra": True},
    *[{"names": value} for value in (
        "probe", None, 1, [], PROGRAMS + ["extra"], ["probe", "probe"], [False], [1],
        [None], [{}], [""], [" "], ["dir/tool"], [r"dir\tool"], ["tool --help"],
        ["a;b"], ["a|b"], ["$(tool)"], [".tool"], ["x" * 65], ["probe", "bad&name"],
    )],
])
def test_invalid_inspection_never_reaches_host(session, query, reads, args):
    query["workspace"]["commands"] = True
    protocol = base.agent.workspace_protocol
    selected = protocol.tools(query["workspace"])
    with pytest.raises(ValueError):
        protocol.validate_arguments(INSPECT, args, selected)
    request = dict(base.call("env1", INSPECT), arguments=json.dumps(args))
    callback = Mock()
    first, = session(request, callback=callback)
    assert INSPECT in {tool["name"] for tool in first["tools"]}
    callback.assert_not_called()


@pytest.mark.parametrize("mode", ["workspace", "only", "with_workspace", "offline", "comparison"])
def test_inspection_unavailable(profile, query, reads, monkeypatch, mode):
    if mode != "comparison":
        query["workspace"] = {"testIds": []}
        if mode in ("only", "with_workspace"):
            query["workspace"]["pm"] = mode
        selected = base.agent.workspace_protocol.tools(query["workspace"])
        assert INSPECT not in {tool["name"] for tool in selected}
        assert_neutral_tools(selected)
    transport = Mock(return_value=base.raw(1, base.call("env1", INSPECT, names=["probe"])))
    if mode == "offline":
        monkeypatch.setattr(base.agent, "fixture", transport)
    callback = Mock()
    terminal = base.agent.run(profile, query, transport=transport, emit=lambda event: None,
                              workspace=callback, comparison=mode == "comparison")
    assert terminal["type"] == "held"
    callback.assert_not_called()
    transport.assert_called_once()
    tools = transport.call_args.args[1]["tools"]
    assert INSPECT not in {tool["name"] for tool in tools}
    assert_neutral_tools(tools)
    if mode == "workspace":
        assert "availab" not in json.dumps(tools).lower()


@pytest.mark.parametrize("mode", ["offline", "comparison", "only"])
@pytest.mark.parametrize("permission", ["commands", "inspect"])
def test_forged_commands_flag(profile, query, monkeypatch, mode, permission):
    query["workspace"] = {"testIds": [], permission: True}
    if mode == "only":
        query["workspace"]["pm"] = "only"
    transport, callback = Mock(), Mock()
    if mode == "offline":
        monkeypatch.setattr(base.agent, "fixture", transport)
    terminal = base.agent.run(profile, query, transport=transport, emit=lambda event: None,
                              workspace=callback, comparison=mode == "comparison")
    assert terminal["type"] == "held"
    transport.assert_not_called()
    callback.assert_not_called()


@pytest.mark.parametrize("bad", [
    {"available": 1}, {"available": "false"}, {"path": "/P26_PRIVATE/bin/probe"},
])
def test_invalid_inspection_result_is_withheld(session, query, reads, bad):
    query["workspace"]["commands"] = True
    row = {"name": "probe", "available": True, **bad}
    callback = Mock(return_value=dict(status="ok", platform="linux", arch="x64", programs=[row]))
    first, = session(base.call("env1", INSPECT, names=["probe"]), callback=callback)
    callback.assert_called_once()
    assert "P26_PRIVATE/bin" not in json.dumps(first)


def test_inspection_without_command_execution():
    tools = base.agent.workspace_protocol.tools
    request = {"testIds": [], "inspect": True}
    names = {item["name"] for item in tools(request)}
    assert "inspect_environment" in names and "run_command" not in names
    for bad in ({"pm": "only"}, {"inspect": 1}, {"commands": True}):
        with pytest.raises(ValueError):
            tools({**request, **bad})


@pytest.mark.parametrize("platform,total,detected", [("win32", 3, 2), ("linux", 5, 3)])
def test_inspection_counts_across_rounds(session, query, platform, total, detected):
    query["workspace"]["inspect"] = True
    first = {"Probe": True, "tool": False, "x": False}
    second = {"probe.exe": False, "Tool": True, "x": True}
    # x changes to available. On Windows Tool and tool also share a key.
    def observation(rows):
        return dict(status="ok", platform=platform, arch="x64",
                    programs=[dict(name=k, available=v) for k, v in rows.items()])

    callback = Mock(side_effect=[observation(first), observation(second)])
    session(base.call("a", INSPECT, names=list(first)),
            base.call("b", INSPECT, names=list(second)), base.MESSAGE,
            callback=callback, expected=("result",),
            counts=dict(total=total, available=detected, unavailable=total-detected))


def test_inspection_counts_empty_and_all_missing():
    counts = base.agent.workspace_protocol.InspectionCounts()
    assert counts.summary() is None
    counts.observe(dict(platform="linux", programs=[dict(name="tool", available=False)]))
    assert counts.summary() == dict(total=1, available=0, unavailable=1)
    assert base.agent.workspace_protocol.InspectionCounts().summary() is None
