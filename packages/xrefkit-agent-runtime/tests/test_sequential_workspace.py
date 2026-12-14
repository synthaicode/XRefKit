"""Offline request contract for sequential workspace tool execution."""

from pathlib import Path

import pytest


PROFILE = dict(provider="azure-openai", deployment="trial",
               endpoint="https://example-test.services.ai.azure.com/openai/v1")


@pytest.fixture
def adapter(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    import providers

    return providers


@pytest.mark.parametrize("test_ids", [[], ["smoke"]])
def test_workspace_disables_parallel_calls_on_initial_and_replay(adapter, test_ids):
    tools = adapter.workspace_protocol.tools({"testIds": test_ids})
    messages = [dict(role="user", text="List files")]
    _, body = adapter.build_request(PROFILE, messages, tools)
    assert body["parallel_tool_calls"] is False

    messages.extend([
        dict(role="assistant", calls=[
            dict(id="list1", name="list_workspace_files", arguments={"path": "."})
        ]),
        dict(role="tool", id="list1", output='{"status":"ok","entries":[]}'),
    ])
    _, replay = adapter.build_request(PROFILE, messages, tools)
    assert replay["parallel_tool_calls"] is False


@pytest.mark.parametrize("missing", [True, False])
def test_workspace_validator_requires_explicit_false(adapter, missing):
    tools = adapter.workspace_protocol.tools({"testIds": []})
    _, body = adapter.build_request(PROFILE, [dict(role="user", text="List files")], tools)
    if missing:
        body.pop("parallel_tool_calls", None)
    else:
        body["parallel_tool_calls"] = True
    with pytest.raises(adapter._Failure):
        adapter._validate_body(body, PROFILE["deployment"])


def test_catalog_requires_sequential_calls(adapter):
    tools = [dict(name=name, description="Read", parameters={"type": "object"})
             for name in ("get_skill", "get_document_by_xid")]
    _, body = adapter.build_request(PROFILE, [dict(role="user", text="Read")], tools)
    assert body == {
        "model": "trial", "store": False, "max_output_tokens": 2048,
        "parallel_tool_calls": False,
        "tools": [dict(tool, type="function") for tool in tools],
        "input": [{"role": "user", "content": [{"type": "input_text", "text": "Read"}]}],
    }
    with pytest.raises(adapter._Failure):
        adapter._validate_body(dict(body, parallel_tool_calls=True), "trial")
    del body["parallel_tool_calls"]
    with pytest.raises(adapter._Failure):
        adapter._validate_body(body, "trial")
