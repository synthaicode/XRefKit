"""Stateless Azure OpenAI Responses adapter for catalog and workspace requests."""

import base64
import http.client
import json
import os
import re
from contextlib import closing
from functools import wraps

import workspace_protocol


_ENDPOINT = re.compile(
    r"https://([a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?"
    r"\.(?:services\.ai|openai)\.azure\.com)/openai/v1/?"
)
_PATH = "/openai/v1/responses"
_TOOLS = {"get_skill", "get_document_by_xid"}
_SIGNATURES = {"image/png": b"\x89PNG\r\n\x1a\n", "image/jpeg": b"\xff\xd8\xff"}


class _Failure(Exception):
    """Only locally controlled error labels may cross the adapter boundary."""


def _scrub(function):
    @wraps(function)
    def guarded(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except _Failure as exc:
            reason = str(exc)
        except Exception:
            reason = "azure_openai_" + function.__name__ + "_failed"
        # Raise outside the handler to discard the original exception context.
        raise ValueError(reason)

    return guarded


def _require(condition):
    if not condition:
        raise _Failure("invalid_azure_openai_data")


def _target(profile):
    _require(profile["provider"] == "azure-openai")
    match = _ENDPOINT.fullmatch(profile["endpoint"])
    _require(match and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", profile["deployment"]))
    return match.group(1)


def _encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _unique_object(pairs):
    result = dict(pairs)
    _require(len(result) == len(pairs))
    return result


def _decode_object(value):
    _require(isinstance(value, str))
    result = json.loads(value, object_pairs_hook=_unique_object)
    _require(isinstance(result, dict))
    _encode(result).encode("utf-8")  # Reject non-finite numbers and lone surrogates.
    return result


def _nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def _items(messages):
    for message in messages:
        role = message["role"]
        if role == "user":
            content = [{"type": "input_text", "text": message["text"]}]
            for image in message.get("images", []):
                url = f"data:{image['mediaType']};base64,{image['data']}"
                content.append({"type": "input_image", "image_url": url})
            yield {"role": "user", "content": content}
        elif role == "assistant":
            text = message.get("text", "")
            calls = message.get("calls", [])
            _require(isinstance(text, str) and isinstance(calls, list) and (text or calls))
            if text:
                yield {"role": "assistant", "content": text}
            for call in calls:
                yield {"type": "function_call", "call_id": call["id"],
                       "name": call["name"], "arguments": _encode(call["arguments"])}
        elif role == "tool":
            yield {"type": "function_call_output", "call_id": message["id"],
                   "output": message["output"]}
        else:
            raise _Failure("unsupported_role")


def _validate_body(body, deployment):
    fields = {"model", "store", "max_output_tokens", "tools", "input"}
    _require(body["model"] == deployment and body["store"] is False)
    _require(body["max_output_tokens"] == 2048)
    names = set()
    _require(isinstance(body["tools"], list))
    allowed = _TOOLS
    fields.add("parallel_tool_calls")
    _require(body.get("parallel_tool_calls") is False)
    if any(tool["name"] in workspace_protocol.NAMES for tool in body["tools"]):
        allowed = workspace_protocol.NAMES
        ids = next((tool["parameters"]["properties"]["test_id"]["enum"]
                    for tool in body["tools"] if tool["name"] == workspace_protocol.TEST), [])
        options = {"testIds": ids}
        offered = {tool["name"] for tool in body["tools"]}
        if workspace_protocol.COMMAND in offered:
            options["commands"] = True
        elif workspace_protocol.INSPECT in offered:
            options["inspect"] = True
        if workspace_protocol.PM in offered:
            options["pm"] = "with_workspace" if workspace_protocol.LIST in offered else "only"
        expected = workspace_protocol.tools(options)
        _require(body["tools"] == [dict(tool, type="function") for tool in expected])
    _require(set(body) == fields)
    for tool in body["tools"]:
        _require(set(tool) == {"type", "name", "description", "parameters"})
        _require(tool["type"] == "function" and tool["name"] in allowed - names)
        _require(_nonempty(tool["description"]) and tool["parameters"]["type"] == "object")
        names.add(tool["name"])

    _validate_input_history(body["input"], names, allowed)


def _validate_input_history(items, names, allowed):
    _require(isinstance(items, list) and items and items[0].get("role") == "user")
    seen, pending = set(), set()
    for item in items:
        if item.get("role") == "user":
            _require(not pending and set(item) == {"role", "content"})
            content = item["content"]
            _require(isinstance(content, list) and content)
            first = content[0]
            _require(first["type"] == "input_text" and _nonempty(first["text"]))
            for part in content[1:]:
                _require(part["type"] == "input_image")
                prefix, data = part["image_url"].split(";base64,", 1)
                _require(prefix.startswith("data:"))
                signature = _SIGNATURES[prefix[5:]]
                _require(base64.b64decode(data, validate=True).startswith(signature))
        elif item.get("role") == "assistant":
            _require(not pending and set(item) == {"role", "content"} and _nonempty(item["content"]))
        elif item["type"] == "function_call":
            _require(set(item) == {"type", "call_id", "name", "arguments"})
            cid = item["call_id"]
            history = ("get_skill", "get_document_by_xid")
            prior = (allowed == _TOOLS and len(seen) < len(history)
                     and item["name"] == history[len(seen)])
            _require(_nonempty(cid) and cid not in seen and (item["name"] in names or prior))
            _decode_object(item["arguments"])
            seen.add(cid)
            pending.add(cid)
        elif item["type"] == "function_call_output":
            _require(set(item) == {"type", "call_id", "output"} and isinstance(item["output"], str))
            pending.remove(item["call_id"])
        else:
            raise _Failure("unsupported_input")
    _require(not pending)


@_scrub
def build_request(profile, messages, tools):
    host = _target(profile)
    body = {
        "model": profile["deployment"],
        "store": False,
        "max_output_tokens": 2048,
        "input": list(_items(messages)),
        "tools": [{"type": "function", "name": tool["name"],
                   "description": tool["description"], "parameters": tool["parameters"]}
                  for tool in tools],
    }
    # Both routes process a single tool call per response.
    body["parallel_tool_calls"] = False
    _validate_body(body, profile["deployment"])
    return "https://" + host + _PATH, body


def _completed(obj):
    status = obj.get("status")
    if status != "completed" or obj.get("incomplete_details") is not None:
        if status not in {"failed", "cancelled", "queued", "in_progress", "incomplete"}:
            status = "incomplete" if status == "completed" else "unknown"
        reason = (obj.get("incomplete_details") or {}).get("reason")
        if reason in {"max_output_tokens", "content_filter"}:
            status += "_" + reason
        raise _Failure("azure_" + status)
    if obj.get("error") is not None:
        raise _Failure("azure_bad_response")


@_scrub
def parse_response(provider, raw, *, workspace=False):
    _require(provider == "azure-openai")
    allowed = workspace_protocol.NAMES if workspace else _TOOLS
    _completed(raw)
    _require(isinstance(raw["output"], list))
    texts, calls, seen = [], [], set()
    for item in raw["output"]:
        kind = item["type"]
        if kind == "reasoning":
            if "status" in item:
                _completed(item)
            _require(item.get("error") is None and item.get("incomplete_details") is None)
            continue
        _completed(item)
        if kind == "message":
            _require(item["role"] == "assistant")
            _require(isinstance(item["content"], list) and item["content"])
            for part in item["content"]:
                if part["type"] == "refusal":
                    raise _Failure("azure_refusal")
                _require(part["type"] == "output_text" and isinstance(part["text"], str))
                texts.append(part["text"])
        elif kind == "function_call":
            cid = item["call_id"]
            _require(_nonempty(cid) and cid not in seen and item["name"] in allowed)
            seen.add(cid)
            calls.append({"id": cid, "name": item["name"],
                          "arguments": _decode_object(item["arguments"])})
        else:
            raise _Failure("unsupported_azure_output")
    text = "".join(texts)
    usage = raw.get("usage", {})
    _require((calls or text.strip()) and isinstance(usage, dict))
    return {"text": text, "calls": calls, "usage": usage}


@_scrub
def send(profile, body):
    host = _target(profile)
    _require(profile["enableLive"] is True)
    _validate_body(body, profile["deployment"])
    payload = _encode(body).encode("utf-8")
    key = os.environ["AZURE_OPENAI_API_KEY"]
    _require(re.fullmatch(r"[!-~]+", key))
    headers = {"Content-Type": "application/json", "api-key": key}
    with closing(http.client.HTTPSConnection(host, timeout=60)) as connection:
        connection.set_debuglevel(0)
        connection.request("POST", _PATH, body=payload, headers=headers)
        response = connection.getresponse()
        if response.status != 200:
            if type(response.status) is int and 100 <= response.status <= 599:
                raise _Failure(f"azure_http_{response.status}")
            raise _Failure("azure_http_error")
        return _decode_object(response.read().decode("utf-8"))
