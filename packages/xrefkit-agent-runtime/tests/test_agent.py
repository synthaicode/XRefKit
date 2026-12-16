"""P26 public runtime contract. No Azure access or real pricing assumptions."""

import base64
import hashlib
import http.client
import json
import math
import os
import shutil
import socket
import sqlite3
import ssl
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from threading import Barrier, Event
from unittest.mock import Mock

import pytest

RUNTIME = Path(__file__).resolve().parents[1]
ROOT = RUNTIME.parents[1]
PROVIDER = "azure-openai"
ENDPOINT = "https://example-test.services.ai.azure.com/openai/v1"
KEY = "KEY_CANARY_26"
SKILL = "work_progress_coordination"
XID = "62A9D4E7B103"
TITLE = "Persistence and receiving-route handoff"
PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
JPEG = base64.b64encode(bytes.fromhex(
    "ffd8ffdb004300" + "01"*64 + "ffc0000b080001000101011100"
    + "ffc40026" + "0001" + "00"*16 + "1001" + "00"*16 + "ffda0008010100003f003fffd9"
)).decode()
IMAGES = [dict(mediaType="image/png", data=PNG), dict(mediaType="image/jpeg", data=JPEG)]
USAGE = dict(input_tokens=11, output_tokens=3, total_tokens=14)
TOOLS = [
    dict(name=name, description="Read", parameters=dict(
        type="object", properties={key: {"type": "string"}}, required=[key],
        additionalProperties=False))
    for name, key in [("get_skill", "skill_id"), ("get_document_by_xid", "xid")]
]


def call(cid, name, **args):
    return dict(type="function_call", id="fc_" + cid, call_id=cid,
                status="completed", name=name, arguments=json.dumps(args))


SELECT = call("c1", "get_skill", skill_id=SKILL)
READ = call("c2", "get_document_by_xid", xid=XID)
MESSAGE = dict(type="message", id="msg_3", role="assistant", status="completed",
               content=[dict(type="output_text", text="確認済み", annotations=[])])


def raw(i, *items):
    return dict(id=f"resp_{i}", status="completed", error=None,
                output=deepcopy(list(items)), usage=USAGE.copy())


def scrub(data):
    if isinstance(data, str):
        data = data.encode()
    for secret in (KEY, "P26_PRIVATE", TITLE, "coordinate multiple contributors",
                   PNG, JPEG, "data:image/", ";base64,"):
        assert secret.encode() not in data
    for encoded in (PNG, JPEG):
        assert base64.b64decode(encoded) not in data


@pytest.fixture(scope="module", autouse=True)
def unchanged_checkout():
    def snapshot():
        files = {}
        for directory, dirs, names in os.walk(ROOT):
            dirs[:] = [d for d in dirs if d not in {".git", ".pytest_cache", "__pycache__", ".venv"}]
            for name in names:
                path = Path(directory, name)
                files[path] = path.lstat().st_mtime_ns
        return files

    before = snapshot()
    yield
    assert snapshot() == before


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch, caplog, capsys):
    home = tmp_path / "test home"
    home.mkdir()
    monkeypatch.chdir(home)
    for name in list(os.environ):
        if name.upper() not in {"SYSTEMROOT", "WINDIR", "PATH", "SYSTEMDRIVE", "COMSPEC"}:
            monkeypatch.delenv(name)
    for name in ("HOME", "USERPROFILE", "TMPDIR", "TMP", "TEMP"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    monkeypatch.setattr(sys, "dont_write_bytecode", True)

    def forbidden(*args, **kwargs):
        pytest.fail("unexpected network or process access")

    for attr in ("getaddrinfo", "getnameinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr"):
        monkeypatch.setattr(socket, attr, forbidden)
    for attr in ("connect", "connect_ex", "sendto", "sendmsg"):
        if hasattr(socket.socket, attr):
            monkeypatch.setattr(socket.socket, attr, forbidden)
    def guarded_popen(args=None, *extra, **kwargs):
        if args in (["git", "rev-parse", "--is-shallow-repository"],
                    ["git", "rev-list", "--max-parents=0", "HEAD"]):
            raise FileNotFoundError("git")
        forbidden()

    monkeypatch.setattr(os, "system", forbidden)
    monkeypatch.setattr(subprocess, "Popen", guarded_popen)
    monkeypatch.syspath_prepend(str(RUNTIME))
    global agent, providers, XRefCatalog
    import agent
    import providers
    from xrefkit.mcp.catalog import XRefCatalog

    yield home
    out, err = capsys.readouterr()
    scrub(out + err + caplog.text)
    for path in home.glob("ledger*"):
        if path.is_file():
            scrub(path.read_bytes())


@pytest.fixture
def profile(isolated, monkeypatch):
    public_root = isolated / "public root"
    for relative in (
        "docs/core/contracts/079_startup_contract_pack.md",
        "skills/packs/project-management/progress_rules_setup/references/persistence_handoff.md",
    ):
        target = public_root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / relative, target)
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", KEY)
    return dict(provider=PROVIDER, endpoint=ENDPOINT, deployment="trial-26",
                skills=[SKILL], root=str(public_root), ledger=str(isolated / "ledger.sqlite"),
                priorMicrousd=0, reserveMicrousd=3_000_000, maxRounds=3, enableLive=True)


@pytest.fixture
def query():
    return dict(requestId="r26", model=PROVIDER, prompt="進捗を確認 P26_PRIVATE",
                images=deepcopy(IMAGES))


def build(profile, query, *history, tools=TOOLS):
    user = dict(role="user", text=query["prompt"], images=query["images"])
    return providers.build_request(profile, [user, *history], deepcopy(tools))


@pytest.mark.parametrize("images", [True, False])
def test_wire(profile, query, images):
    if not images:
        query["images"] = []
        profile.update(endpoint="https://example-test.openai.azure.com/openai/v1/",
                       deployment="other.deployment-2")
    calls = []
    for i, item in enumerate([SELECT, READ], 1):
        parsed = providers.parse_response(PROVIDER, raw(i, item))
        expected = dict(id=item["call_id"], name=item["name"],
                        arguments=json.loads(item["arguments"]))
        assert parsed["calls"] == [expected]
        assert parsed["text"] == "" and parsed["usage"] == USAGE
        calls.append(expected)
    final = providers.parse_response(PROVIDER, raw(3, MESSAGE))
    assert final["text"] == "確認済み" and final["calls"] == [] and final["usage"] == USAGE
    url, body = build(profile, query, dict(role="assistant", text="", calls=calls[:1]),
                      dict(role="tool", id="c1", output="SKILL_26"))
    assert url == profile["endpoint"].rstrip("/") + "/responses"
    assert body["model"] == profile["deployment"] and body["store"] is False
    assert body["max_output_tokens"] == 2048
    assert body["parallel_tool_calls"] is False
    assert not {"instructions", "previous_response_id", "api-key"}.intersection(body)
    assert KEY not in json.dumps(body)
    assert body["tools"] == [dict(tool, type="function") for tool in TOOLS]
    user, selected, output = body["input"]
    assert user["role"] == "user"
    assert user["content"] == [
        dict(type="input_text", text=query["prompt"]),
        *(dict(type="input_image", image_url=f"data:{i['mediaType']};base64,{i['data']}")
          for i in query["images"]),
    ]
    assert selected["type"] == "function_call" and selected["call_id"] == "c1"
    assert selected["name"] == "get_skill" and json.loads(selected["arguments"]) == {"skill_id": SKILL}
    assert output == dict(type="function_call_output", call_id="c1", output="SKILL_26")


@pytest.fixture
def direct_https(monkeypatch):
    request_mock = Mock()
    response = Mock(status=200)
    getresponse = Mock(return_value=response)

    def request(conn, *args, **kwargs):
        return request_mock(conn, *args, **kwargs)

    monkeypatch.setattr(http.client.HTTPSConnection, "request", request)
    monkeypatch.setattr(http.client.HTTPSConnection, "getresponse", getresponse)
    return request_mock, getresponse, response


@pytest.mark.parametrize("status", [200, 307, 401, 429, 500, "malformed", "timeout"])
def test_direct_https(profile, query, direct_https, status):
    _, body = build(profile, query)
    expected = raw(1, SELECT)
    request_mock, getresponse, response = direct_https
    response.status = status if isinstance(status, int) else 200
    response.getheader.return_value = "https://other.invalid/"
    payload = expected if status == 200 else {"error": {"code": "denied", "message": KEY}}
    response.read.return_value = b"{" if status == "malformed" else json.dumps(payload).encode()

    def request(conn, method, url, body=None, headers=None, **kwargs):
        assert conn.host == "example-test.services.ai.azure.com" and conn.port == 443
        assert conn._context.check_hostname and conn._context.verify_mode == ssl.CERT_REQUIRED
        assert math.isfinite(conn.timeout) and conn.timeout > 0
        assert (method, url) == ("POST", "/openai/v1/responses")
        headers = {k.lower(): v for k, v in headers.items()}
        assert headers["api-key"] == KEY
        assert headers["content-type"].split(";")[0] == "application/json"
        assert json.loads(body) == original

    original = deepcopy(body)
    request_mock.side_effect = request
    if status == "timeout":
        getresponse.side_effect = TimeoutError
    if status == 200:
        assert providers.send(profile, body) == expected
    else:
        with pytest.raises(ValueError) as exc:
            providers.send(profile, body)
        scrub(str(exc.value))
    request_mock.assert_called_once()


@pytest.fixture
def catalog_history():
    select, read = (providers.parse_response(PROVIDER, raw(1, item))["calls"]
                    for item in (SELECT, READ))
    return dict(
        select=dict(role="assistant", calls=select),
        read=dict(role="assistant", calls=read),
        selected=dict(role="tool", id="c1", output="SKILL_26"),
        document=dict(role="tool", id="c2", output="DOC_26"),
        user=dict(role="user", text="Continue"),
        assistant=dict(role="assistant", text="Continuing"),
    )


@pytest.mark.parametrize("order, unmatched_output", [
    pytest.param("select selected reused_read reused_output", False, id="reused-id"),
    pytest.param("select read selected", False, id="missing-output"),
    pytest.param("select unknown", True, id="unknown-output"),
    pytest.param("selected select", True, id="output-before-call"),
    pytest.param("select user selected", False, id="pending-user-text"),
    pytest.param("select assistant selected", False, id="pending-assistant-text"),
])
def test_invalid_history(profile, query, catalog_history, direct_https, order, unmatched_output):
    request, _, _ = direct_https
    _, body = build(profile, query, *catalog_history.values())
    user, *items = body["input"]
    wire = dict(zip(catalog_history, items))
    history = dict(catalog_history)
    history["reused_read"] = dict(history["read"], calls=[dict(history["read"]["calls"][0], id="c1")])
    history["reused_output"] = dict(history["document"], id="c1")
    history["unknown"] = dict(history["selected"], id="unknown")
    wire["reused_read"] = dict(wire["read"], call_id="c1")
    wire["reused_output"] = dict(wire["document"], call_id="c1")
    wire["unknown"] = dict(wire["selected"], call_id="unknown")
    order = order.split()
    body["input"] = [user, *(wire[item] for item in order)]

    invalid = "invalid_azure_openai_data"
    with pytest.raises(ValueError) as exc:
        build(profile, query, *(history[item] for item in order))
    assert str(exc.value) == ("azure_openai_build_request_failed" if unmatched_output else invalid)
    with pytest.raises(ValueError) as exc:
        providers.send(profile, body)
    assert str(exc.value) == ("azure_openai_send_failed" if unmatched_output else invalid)
    request.assert_not_called()


def test_history_outputs_in_reverse_order(profile, query, catalog_history, direct_https):
    history = [catalog_history[item] for item in ("select", "read", "document", "selected")]
    _, body = build(profile, query, *history, tools=[])
    _, initial = build(profile, query, tools=[])
    assert body["input"] == [
        *initial["input"],
        dict(type="function_call", call_id="c1", name="get_skill",
             arguments=json.dumps(dict(skill_id=SKILL), separators=(",", ":"))),
        dict(type="function_call", call_id="c2", name="get_document_by_xid",
             arguments=json.dumps(dict(xid=XID), separators=(",", ":"))),
        dict(type="function_call_output", call_id="c2", output="DOC_26"),
        dict(type="function_call_output", call_id="c1", output="SKILL_26"),
    ]
    assert body["tools"] == [] and body["parallel_tool_calls"] is False
    request, _, response = direct_https
    expected = raw(3, MESSAGE)
    response.read.return_value = json.dumps(expected).encode()
    assert providers.send(profile, body) == expected
    request.assert_called_once()
    assert json.loads(request.call_args.kwargs["body"]) == body


@pytest.mark.parametrize("change", [
    dict(provider="openai"), dict(deployment=""), dict(deployment="../other"),
    *(dict(endpoint=e) for e in [
        ENDPOINT.replace("https:", "http:"), ENDPOINT.replace(".com", ".com.invalid"),
        ENDPOINT.replace("//", "//user@"), ENDPOINT.replace(".com", ".com:444"),
        ENDPOINT + "/extra", ENDPOINT + "?x=1", ENDPOINT + "#fragment",
    ]),
])
def test_invalid_target(profile, query, change, monkeypatch):
    _, body = build(profile, query)
    profile.update(change)
    monkeypatch.setattr(http.client.HTTPSConnection, "request", lambda *a, **kw: pytest.fail("sent"))
    with pytest.raises(ValueError):
        build(profile, query)
    with pytest.raises(ValueError):
        providers.send(profile, body)


def exercise(profile, query, responses=(), *, success=False, optional_last=False):
    bodies, events = [], []

    def transport(p, body):
        assert p["provider"] == PROVIDER
        if len(bodies) >= len(responses):
            pytest.fail("unexpected send or retry")
        bodies.append(deepcopy(body))
        return deepcopy(responses[len(bodies) - 1])

    terminal = agent.run(deepcopy(profile), deepcopy(query), transport=transport, emit=events.append)
    assert len(bodies) == len(responses) or (optional_last and len(bodies) == len(responses) - 1)
    assert terminal["type"] == ("result" if success else "held")
    if "requestId" in query:
        assert terminal["requestId"] == query["requestId"]
    if success:
        assert terminal["text"] == "確認済み"
    else:
        assert terminal["reason"] and not terminal.get("text")
    scrub(json.dumps([events, terminal]))
    return bodies, events + [terminal]


@pytest.mark.parametrize("with_images", [False, True])
def test_comparison_only_sends_prompt_and_attachments(profile, query, monkeypatch, with_images):
    if not with_images:
        query["images"] = []
    monkeypatch.setattr(agent, "context", lambda *a: pytest.fail("unexpected startup"))
    monkeypatch.setattr(agent, "lookup", lambda *a: pytest.fail("unexpected catalog access"))
    transport = Mock(return_value=raw(1, MESSAGE))
    workspace = Mock(side_effect=AssertionError("unexpected host operation"))
    terminal = agent.run(profile, query, transport=transport, emit=lambda e: None,
                         comparison=True, workspace=workspace)
    transport.assert_called_once()
    body = transport.call_args.args[1]
    assert body["model"] == profile["deployment"]
    assert body["tools"] == []
    assert body["input"] == [dict(role="user", content=[
        dict(type="input_text", text=query["prompt"]),
        *(dict(type="input_image", image_url=f"data:{i['mediaType']};base64,{i['data']}")
          for i in query["images"]),
    ])]
    assert not {"instructions", "previous_response_id"}.intersection(body)
    workspace.assert_not_called()
    assert terminal["type"] == "result" and terminal["text"] == MESSAGE["content"][0]["text"]


@pytest.mark.parametrize("item", [SELECT, call("wc1", "list_workspace_files", path=".")])
def test_comparison_rejects_unrequested_tool_calls(profile, query, monkeypatch, item):
    monkeypatch.setattr(agent, "context", lambda *a: pytest.fail("unexpected startup"))
    monkeypatch.setattr(agent, "lookup", lambda *a: pytest.fail("unexpected catalog access"))
    transport = Mock(return_value=raw(1, item))
    workspace = Mock(side_effect=AssertionError("unexpected host operation"))
    terminal = agent.run(profile, query, transport=transport, emit=lambda e: None,
                         comparison=True, workspace=workspace)
    transport.assert_called_once()
    workspace.assert_not_called()
    assert terminal["type"] == "held" and not terminal.get("text")


def evidence(profile, offline=False):
    path = Path(profile["ledger"] + (".offline" if offline else "") + ".events.jsonl")
    rows = [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()]
    assert rows and all(row.get("timestamp") for row in rows)
    return rows


def has_values(row, *values):
    encoded = json.dumps(row)
    return all(json.dumps(value) in encoded for value in values)


def check_lookups(rows, request_id):
    for item, source in ((SELECT, SKILL), (READ, XID)):
        assert any(row.get("requestId") == request_id and has_values(row, item["name"], source)
                   for row in rows), (request_id, item["name"])


def bad_responses():
    for status in ("failed", "cancelled", "queued", "unknown"):
        yield dict(raw(3, MESSAGE), status=status), status
    yield dict(raw(3, MESSAGE), status="incomplete",
               incomplete_details={"reason": "max_output_tokens"}), "incomplete"
    yield dict(raw(3, MESSAGE), error={"code": "bad", "message": "private"}), "bad"
    yield raw(3, dict(MESSAGE, status="incomplete")), None
    yield raw(3, dict(MESSAGE, content=MESSAGE["content"] + [dict(type="refusal", refusal="no")])), None
    yield raw(3, MESSAGE, dict(type="computer_call", id="bad")), None
    yield raw(3), None
    yield raw(1, {k: v for k, v in SELECT.items() if k != "call_id"}), None
    for malformed in ("{", "[]"):
        yield raw(1, dict(SELECT, arguments=malformed)), None


@pytest.mark.parametrize("bad,reason", list(bad_responses()))
def test_false_success(profile, query, bad, reason):
    with pytest.raises(ValueError):
        providers.parse_response(PROVIDER, deepcopy(bad))
    # Valid lookups first, so a premature-completion guard cannot mask parser failure.
    prefix = [raw(1, SELECT), raw(2, READ)] if bad["id"] == "resp_3" else []
    _, events = exercise(profile, query, [*prefix, bad])
    recorded = [row for row in evidence(profile) if row.get("requestId") == query["requestId"]]
    assert recorded
    if reason:
        assert reason in json.dumps([recorded, events]).lower()


@pytest.fixture
def source_hashes():
    return {}


@pytest.fixture
def reads(monkeypatch, source_hashes):
    seen = []
    build_catalog = XRefCatalog.build

    def record_build(repo_root, *args, **kwargs):
        seen.append(("build", Path(repo_root).resolve()))
        return build_catalog(repo_root, *args, **kwargs)

    monkeypatch.setattr(XRefCatalog, "build", staticmethod(record_build))

    def spy(name):
        original = getattr(XRefCatalog, name)

        def invoke(self, *args, **kwargs):
            key = {"get_skill": "skill_id", "get_document_by_xid": "xid"}.get(name)
            value = (args[0] if args else kwargs[key]) if key else None
            seen.append((name, value))
            result = original(self, *args, **kwargs)
            if key:
                content = result.get("skill_content" if name == "get_skill" else "content")
                if isinstance(content, str):
                    source_hashes[name] = hashlib.sha256(content.encode()).hexdigest()
            return result

        monkeypatch.setattr(XRefCatalog, name, invoke)

    for name in ("get_startup_context", "list_skills", "get_skill", "get_document_by_xid"):
        spy(name)
    return seen


@pytest.mark.parametrize("images", [True, False])
def test_catalog_replay(profile, query, reads, source_hashes, images, monkeypatch):
    if not images:
        query.update(prompt="別の依頼 P26_PRIVATE", images=[])
    monkeypatch.setattr(agent, "bound_microusd", lambda body: 3_000_000)
    responses = [raw(1, SELECT), raw(2, READ), raw(3, MESSAGE)]
    for i, response in enumerate(responses):
        response["usage"].update(input_tokens=11 + i, total_tokens=14 + i)
    bodies, events = exercise(profile, query, responses, success=True)
    selected = reads.index(("get_skill", SKILL))
    assert ("build", Path(profile["root"]).resolve()) in reads[:selected]
    assert ("get_startup_context", None) in reads[:selected]
    assert ("list_skills", None) in reads[:selected]
    assert ("get_document_by_xid", XID) in reads[selected+1:]
    assert [[tool["name"] for tool in body["tools"]] for body in bodies] == [
        ["get_skill"], ["get_document_by_xid"], [],
    ]
    for body in bodies:
        assert body["store"] is False and "previous_response_id" not in body
    first = json.dumps(bodies[0], ensure_ascii=False)
    assert query["prompt"] in first and SKILL in first and "progress_rules_setup" not in first
    assert (PNG in first) == images and (JPEG in first) == images
    rows = [row for row in evidence(profile) if row.get("requestId") == query["requestId"]]
    check_lookups(rows, query["requestId"])
    assert any(has_values(row, hashlib.sha256(query["prompt"].encode()).hexdigest()) for row in rows)
    for response in responses:
        assert any(has_values(row, response["id"]) and row.get("usage") == response["usage"]
                   for row in rows)
    for i, (item, markers) in enumerate([(SELECT, ("A4D902C7E651", XID)), (READ, (TITLE,))]):
        before, after = bodies[i]["input"], bodies[i+1]["input"]
        assert after[:len(before)] == before
        action, result = after[len(before):]
        assert action["type"] == "function_call" and action["name"] == item["name"]
        assert json.loads(action["arguments"]) == json.loads(item["arguments"])
        assert action["call_id"] == result["call_id"] == item["call_id"]
        assert result["type"] == "function_call_output" and isinstance(result["output"], str)
        assert all(marker in result["output"] for marker in markers)
        digests = {hashlib.sha256(result["output"].encode()).hexdigest()}
        if item["name"] in source_hashes:
            digests.add(source_hashes[item["name"]])
        source = SKILL if item == SELECT else XID
        assert any(has_values(row, item["name"], item["call_id"], source, digest)
                   for row in rows for digest in digests)
    assert any(e.get("stage") and e.get("timestamp") for e in events)
    assert any(has_values(row, PROVIDER) for row in rows)
    assert any("status" in row and ("actor" in row or "role" in row) for row in rows)


@pytest.mark.parametrize("skill_only", [False, True])
def test_completed_catalog_text_needs_no_additional_reads(profile, query, reads, skill_only):
    items = [SELECT, MESSAGE] if skill_only else [MESSAGE]
    bodies, _ = exercise(profile, query, [raw(i, item) for i, item in enumerate(items, 1)],
                         success=True)
    assert all(body["parallel_tool_calls"] is False for body in bodies)
    assert ("get_startup_context", None) in reads
    lookups = [entry for entry in reads if entry[0] in ("get_skill", "get_document_by_xid")]
    assert lookups == ([("get_skill", SKILL)] if skill_only else [])
    if skill_only:
        output = bodies[-1]["input"][-1]
        assert output["type"] == "function_call_output" and output["call_id"] == SELECT["call_id"]


@pytest.mark.parametrize("items", [
    [READ],
    [SELECT, call("c2", "get_document_by_xid", xid="C3A1F78D9B22")],
    [call("c1", "get_skill", skill_id="progress_rules_setup")],
    [dict(SELECT, name="apply_workspace_edits")],
])
def test_no_bypass(profile, query, reads, items):
    exercise(profile, query, [raw(i, item) for i, item in enumerate(items, 1)])
    assert not any(name == "get_document_by_xid" for name, _ in reads)
    assert all(value == SKILL for name, value in reads if name == "get_skill")


def test_catalog_call_id_reuse(profile, query, reads):
    bodies, events = exercise(profile, query, [raw(1, SELECT), raw(2, dict(READ, call_id="c1"))])
    assert len(bodies) == 2
    assert events[-1]["reason"] == "unauthorized_call"
    assert [entry for entry in reads if entry[0] in ("get_skill", "get_document_by_xid")] == [
        ("get_skill", SKILL),
    ]


@pytest.mark.parametrize("fault", ["unlinked", "missing", "private"])
def test_catalog_boundary(profile, query, reads, monkeypatch, fault):
    name = "get_skill" if fault == "unlinked" else "get_document_by_xid"
    original = getattr(XRefCatalog, name)
    mutations = []

    def altered(*args, **kwargs):
        data = original(*args, **kwargs)
        if fault == "missing":
            raise KeyError(XID)
        if fault == "private":
            return dict(data, source="private", path="work/private.md")
        content = data["skill_content"]
        changed = dict(data, skill_content=content.replace(XID, "000000000000"))
        mutations.append((content, changed["skill_content"]))
        return changed

    monkeypatch.setattr(XRefCatalog, name, altered)
    exercise(profile, query, [raw(1, SELECT), raw(2, READ)], optional_last=fault == "unlinked")
    if fault == "unlinked":
        assert ("get_skill", SKILL) in reads
        assert mutations and all(XID in before and XID not in after for before, after in mutations)
        assert not any(method == "get_document_by_xid" for method, _ in reads)
    else:
        assert ("get_document_by_xid", XID) in reads


def test_round_limit(profile, query):
    exercise(dict(profile, maxRounds=2), query, [raw(1, SELECT), raw(2, READ)])


@pytest.mark.parametrize("change", [
    dict(prompt="  "), dict(model="trial-26"), dict(model="openai"), {},
    *(dict(images=[dict(mediaType=m, data=d)]) for m, d in [
        ("image/png", "%%%"), ("image/jpeg", PNG), ("image/svg+xml", PNG),
        ("image/png", "https://other.invalid/image.png"),
    ]),
])
def test_invalid_input(profile, query, change):
    if not change:
        del query["requestId"]
    exercise(profile, dict(query, **change))


@pytest.mark.parametrize("change", [
    dict(root="."), dict(ledger="relative.db"), dict(enableLive=False),
    dict(priorMicrousd=None), dict(priorMicrousd=-1), dict(priorMicrousd=17_000_001),
    dict(reserveMicrousd=True), dict(reserveMicrousd=0), "no prior", "no key", "directory",
])
def test_preflight(profile, query, change, monkeypatch, isolated):
    if change == "no prior":
        del profile["priorMicrousd"]
    elif change == "no key":
        monkeypatch.delenv("AZURE_OPENAI_API_KEY")
    elif change == "directory":
        profile["ledger"] = str(isolated)
    else:
        profile.update(change)
    exercise(profile, query)


def seed_profile_ledger(profile):
    ledger = Path(profile["ledger"])
    with closing(sqlite3.connect(ledger)) as db:
        db.execute("CREATE TABLE untouched (id INTEGER)")
    return ledger, ledger.read_bytes()


def check_profile_hold(terminal, query, *, offline, reason):
    assert terminal["requestId"] == query["requestId"]
    assert terminal["actor"] == "runtime"
    assert terminal["provider"] == PROVIDER
    assert terminal["fixture"] is offline
    assert terminal["type"] == terminal["status"] == "held"
    assert terminal["timestamp"]
    assert terminal["reason"] == reason


def offline_profile_hold(profile, query, monkeypatch, *, reason):
    transport, emit = Mock(), Mock()
    monkeypatch.setattr(agent, "fixture", transport)
    terminal = agent.run(profile, query, transport=transport, emit=emit)
    transport.assert_not_called()
    emit.assert_not_called()
    check_profile_hold(terminal, query, offline=True, reason=reason)
    return terminal


@pytest.mark.parametrize("key,value", [
    ("root", "."), ("root", "file"), ("maxRounds", True), ("maxRounds", 0),
    ("provider", "openai"), ("skills", [SKILL, "extra"]), ("deployment", "../other"),
    *((key, None) for key in ("root", "maxRounds", "provider", "skills", "deployment")),
])
def test_invalid_profile_offline(profile, query, isolated, monkeypatch, key, value):
    ledger, before = seed_profile_ledger(profile)
    if value is None:
        del profile[key]
    elif key == "root" and value == "file":
        root_file = isolated / "root.txt"
        root_file.touch()
        profile[key] = str(root_file)
    else:
        profile[key] = value

    terminal = offline_profile_hold(profile, query, monkeypatch, reason="invalid_profile")
    assert evidence(profile, offline=True) == [terminal]
    assert not Path(str(ledger) + ".events.jsonl").exists()
    assert ledger.read_bytes() == before


@pytest.mark.parametrize("ledger_kind,reason", [
    ("relative", "invalid_ledger"), ("directory", "invalid_ledger"),
    ("missing", "invalid_profile"),
])
def test_ledger_precedes_profile_validation(profile, query, isolated, monkeypatch, ledger_kind, reason):
    ledger, before = seed_profile_ledger(profile)
    profile["deployment"] = "../other"
    if ledger_kind == "missing":
        del profile["ledger"]
    elif ledger_kind == "directory":
        directory = isolated / "ledger directory"
        directory.mkdir()
        profile["ledger"] = str(directory)
    else:
        profile["ledger"] = "relative.db"

    offline_profile_hold(profile, query, monkeypatch, reason=reason)
    assert not list(isolated.glob("*.events.jsonl"))
    assert ledger.read_bytes() == before


def test_profile_validation_precedes_prompt_validation(profile, query, monkeypatch):
    ledger, before = seed_profile_ledger(profile)
    profile["deployment"] = "../other"
    query["prompt"] = "  "

    terminal = offline_profile_hold(profile, query, monkeypatch, reason="invalid_profile")
    assert evidence(profile, offline=True) == [terminal]
    assert not Path(str(ledger) + ".events.jsonl").exists()
    assert ledger.read_bytes() == before


def test_profile_validation_precedes_live_and_budget_gates(profile, query):
    ledger, before = seed_profile_ledger(profile)
    profile.update(deployment="../other", enableLive=False, reserveMicrousd=0)

    bodies, events = exercise(profile, query, responses=())
    assert bodies == []
    terminal, = events
    check_profile_hold(terminal, query, offline=False, reason="invalid_profile")
    assert evidence(profile) == [terminal]
    assert ledger.read_bytes() == before


def test_metering(profile, query):
    _, body = build(profile, dict(query, images=[]))
    _, illustrated = build(profile, query)
    base = agent.bound_microusd(body)
    encoded = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
    assert base >= 8 * (2048 + len(encoded)) + 24 * 2048
    assert agent.bound_microusd(illustrated) >= base + 2 * 8192 * 8
    longer = deepcopy(illustrated)
    longer["input"][0]["content"][0]["text"] += "進" * 100
    assert agent.bound_microusd(longer) >= agent.bound_microusd(illustrated) + 300 * 8
    larger = deepcopy(illustrated)
    larger["input"][0]["content"][1]["image_url"] += "AAAA" * 1024
    assert agent.bound_microusd(larger) == agent.bound_microusd(illustrated)
    selected = providers.parse_response(PROVIDER, raw(1, SELECT))
    _, replay = build(profile, query, dict(role="assistant", text="", calls=selected["calls"]),
                      dict(role="tool", id="c1", output="SKILL_26"))
    cost = agent.bound_microusd(replay)
    replay["input"][-1]["output"] += "進" * 100
    assert agent.bound_microusd(replay) >= cost + 300 * 8


@pytest.mark.parametrize("next_bound", [3_000_001, ValueError("unknown")])
def test_recheck_replay_cost(profile, query, monkeypatch, next_bound):
    bound = Mock(side_effect=[2_999_999, next_bound])
    monkeypatch.setattr(agent, "bound_microusd", bound)
    exercise(profile, query, [raw(1, SELECT)])
    assert bound.call_count == 2
    replay = json.dumps(bound.call_args.args[0])
    assert PNG in replay and XID in replay


def test_full_reservation_retained(profile, query):
    profile["priorMicrousd"] = 17_000_000
    exercise(profile, query, [raw(1, SELECT)])
    exercise(profile, dict(query, requestId="next"))


@pytest.mark.parametrize("failure", [TimeoutError, KeyboardInterrupt])
def test_shared_last_reservation(profile, query, failure):
    profile["priorMicrousd"] = 17_000_000
    start, entered, release = Barrier(2), Event(), Event()
    sent = []

    def transport(p, body):
        sent.append(body)
        entered.set()
        assert release.wait(60)
        raise failure()

    def worker(i):
        start.wait(timeout=30)
        try:
            return agent.run(profile.copy(), dict(deepcopy(query), requestId=f"race{i}"),
                             transport=transport, emit=lambda event: None)["type"]
        except KeyboardInterrupt:
            assert failure is KeyboardInterrupt
            return "interrupted"

    with ThreadPoolExecutor(2) as pool:
        tasks = [pool.submit(worker, i) for i in range(2)]
        try:
            assert entered.wait(60)
            done, _ = wait(tasks, timeout=45, return_when=FIRST_COMPLETED)
            assert len(done) == 1 and done.pop().result() == "held"
            with closing(sqlite3.connect(profile["ledger"])) as db:
                assert "3000000" in "\n".join(db.iterdump())
        finally:
            release.set()
        assert all(task.result() in {"held", "interrupted"} for task in tasks)
    assert len(sent) == 1
    exercise(profile, dict(query, requestId="reopened"))


# The offline CLI is the only allowed child. Its startup hook runs before agent.py.
POPEN = subprocess.Popen
CHILD_GUARD = """
import os, runpy, subprocess, sys
active = False
def guard(event, args):
    global active
    if event == 'p26.guard':
        active = True
    if event.startswith(('socket.gethostby', 'subprocess.')) or event in {
        'socket.getaddrinfo', 'socket.getnameinfo', 'socket.connect', 'socket.sendto',
        'socket.sendmsg', 'os.exec', 'os.spawn', 'os.posix_spawn', 'os.system', 'os.startfile'
    }:
        os._exit(97)
sys.addaudithook(guard)
sys.audit('p26.guard')
if not active:
    os._exit(97)
class GuardedPopen(subprocess.Popen):
    def __new__(cls, args=None, *extra, **kwargs):
        if args in (["git", "rev-parse", "--is-shallow-repository"],
                    ["git", "rev-list", "--max-parents=0", "HEAD"]):
            raise FileNotFoundError("git")
        os._exit(97)
subprocess.Popen = GuardedPopen
del sys.argv[0]
sys.path[0] = os.path.dirname(sys.argv[0])
runpy.run_path(sys.argv[0], run_name='__main__')
"""


def test_offline_cli(profile, query, isolated, monkeypatch):
    monkeypatch.delenv("AZURE_OPENAI_API_KEY")
    profile["enableLive"] = False
    config = isolated / "offline profile.json"
    config.write_text(json.dumps(profile), encoding="utf8")
    ledger = Path(profile["ledger"])
    with closing(sqlite3.connect(ledger)) as db:
        db.execute("CREATE TABLE untouched (id INTEGER)")
    before = ledger.read_bytes()
    previous = []

    def cli(payload, path=config):
        nonlocal previous
        command = [sys.executable, "-B", "-c", CHILD_GUARD, str(RUNTIME / "agent.py"),
                   "--config", str(path), "--offline"]
        with POPEN(command, env=dict(os.environ, PYTHONUTF8="1"),
                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
            try:
                out, err = child.communicate((json.dumps(payload, ensure_ascii=False) + "\n").encode(),
                                             timeout=60)
            except subprocess.TimeoutExpired:
                child.kill()
                raise
        scrub(out + err)
        assert child.returncode != 97
        rows = [json.loads(line) for line in out.decode().splitlines()]
        if path != config and not rows:
            assert child.returncode != 0
            return
        *progress, terminal = rows
        assert all(row["requestId"] == payload["requestId"] for row in rows)
        assert all(row["type"] == "progress" and row["stage"] and row["timestamp"]
                   for row in progress)
        if path != config or payload["requestId"] == "bad":
            assert terminal["type"] == "held" and terminal["reason"]
            assert any(row.get("actor") and row.get("timestamp") for row in rows)
            return
        assert child.returncode == 0 and progress
        assert terminal["type"] == "result" and terminal["fixture"] is True
        assert terminal["text"].strip()
        current = evidence(profile, offline=True)
        assert current[:len(previous)] == previous
        check_lookups(current[len(previous):], payload["requestId"])
        previous = current
        return terminal["text"]

    assert cli(query) == cli(query)
    cli(dict(query, images=[], requestId="textonly"))
    cli(dict(query, requestId="bad", images=[dict(mediaType="image/png", data="%%%")]))
    cli(query, config.name)
    assert any(row.get("requestId") == "bad" for row in evidence(profile, offline=True))
    assert ledger.read_bytes() == before
    assert not Path(str(ledger) + ".events.jsonl").exists()
