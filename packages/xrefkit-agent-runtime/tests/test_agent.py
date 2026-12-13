"""P26 public runtime contract. No Azure access or real pricing assumptions."""

import base64
import hashlib
import http.client
import json
import math
import os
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

    for obj, attr in [(socket, "getaddrinfo"), (socket.socket, "connect"),
                      (socket.socket, "connect_ex"), (os, "system"), (subprocess, "Popen")]:
        monkeypatch.setattr(obj, attr, forbidden)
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
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", KEY)
    return dict(provider=PROVIDER, endpoint=ENDPOINT, deployment="trial-26",
                skills=[SKILL], root=str(ROOT), ledger=str(isolated / "ledger.sqlite"),
                priorMicrousd=0, reserveMicrousd=3_000_000, maxRounds=3, enableLive=True)


@pytest.fixture
def query():
    return dict(requestId="r26", model=PROVIDER, prompt="進捗を確認 P26_PRIVATE",
                images=deepcopy(IMAGES))


def build(profile, query, *history):
    user = dict(role="user", text=query["prompt"], images=query["images"])
    return providers.build_request(profile, [user, *history], deepcopy(TOOLS))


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


@pytest.mark.parametrize("status", [200, 307, 401, 429, 500, "malformed", "timeout"])
def test_direct_https(profile, query, monkeypatch, status):
    _, body = build(profile, query)
    expected = raw(1, SELECT)
    response = Mock(status=status if isinstance(status, int) else 200)
    response.getheader.return_value = "https://other.invalid/"
    payload = expected if status == 200 else {"error": {"code": "denied", "message": KEY}}
    response.read.return_value = b"{" if status == "malformed" else json.dumps(payload).encode()
    exchanges = []

    def request(conn, method, url, body=None, headers=None, **kwargs):
        exchanges.append(conn)
        assert conn.host == "example-test.services.ai.azure.com" and conn.port == 443
        assert conn._context.check_hostname and conn._context.verify_mode == ssl.CERT_REQUIRED
        assert math.isfinite(conn.timeout) and conn.timeout > 0
        assert (method, url) == ("POST", "/openai/v1/responses")
        headers = {k.lower(): v for k, v in headers.items()}
        assert headers["api-key"] == KEY
        assert headers["content-type"].split(";")[0] == "application/json"
        assert json.loads(body) == original

    original = deepcopy(body)
    monkeypatch.setattr(http.client.HTTPSConnection, "request", request)
    monkeypatch.setattr(http.client.HTTPSConnection, "getresponse",
                        Mock(return_value=response, side_effect=TimeoutError if status == "timeout" else None))
    if status == 200:
        assert providers.send(profile, body) == expected
    else:
        with pytest.raises(ValueError) as exc:
            providers.send(profile, body)
        scrub(str(exc.value))
    assert len(exchanges) == 1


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


def exercise(profile, query, responses=(), *, success=False):
    bodies, events = [], []

    def transport(p, body):
        assert p["provider"] == PROVIDER
        if len(bodies) >= len(responses):
            pytest.fail("unexpected send or retry")
        bodies.append(deepcopy(body))
        return deepcopy(responses[len(bodies) - 1])

    terminal = agent.run(deepcopy(profile), deepcopy(query), transport=transport, emit=events.append)
    assert len(bodies) == len(responses)
    assert terminal["type"] == ("result" if success else "held")
    if "requestId" in query:
        assert terminal["requestId"] == query["requestId"]
    if success:
        assert terminal["text"] == "確認済み"
    else:
        assert terminal["reason"] and not terminal.get("text")
    scrub(json.dumps([events, terminal]))
    return bodies, events + [terminal]


def evidence(profile, offline=False):
    path = Path(profile["ledger"] + (".offline" if offline else "") + ".events.jsonl")
    rows = [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()]
    assert rows and all(row.get("timestamp") for row in rows)
    return json.dumps(rows, ensure_ascii=False)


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


@pytest.mark.parametrize("bad,reason", bad_responses())
def test_false_success(profile, query, bad, reason):
    with pytest.raises(ValueError):
        providers.parse_response(PROVIDER, deepcopy(bad))
    # Valid lookups first, so a premature-completion guard cannot mask parser failure.
    prefix = [raw(1, SELECT), raw(2, READ)] if bad["id"] == "resp_3" else []
    _, events = exercise(profile, query, [*prefix, bad])
    recorded = evidence(profile)
    assert "r26" in recorded
    if reason:
        assert reason in (recorded + json.dumps(events)).lower()


@pytest.fixture
def reads(monkeypatch):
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
            return original(self, *args, **kwargs)

        monkeypatch.setattr(XRefCatalog, name, invoke)

    for name in ("get_startup_context", "list_skills", "get_skill", "get_document_by_xid"):
        spy(name)
    return seen


@pytest.mark.parametrize("images", [True, False])
def test_catalog_replay(profile, query, reads, images, monkeypatch):
    if not images:
        query.update(prompt="別の依頼 P26_PRIVATE", images=[])
    monkeypatch.setattr(agent, "bound_microusd", lambda body: 3_000_000)
    bodies, events = exercise(profile, query, [raw(1, SELECT), raw(2, READ), raw(3, MESSAGE)],
                              success=True)
    selected = reads.index(("get_skill", SKILL))
    assert ("build", ROOT) in reads[:selected]
    assert ("get_startup_context", None) in reads[:selected]
    assert ("list_skills", None) in reads[:selected]
    assert ("get_document_by_xid", XID) in reads[selected+1:]
    for body in bodies:
        assert {tool["name"] for tool in body["tools"]} == {tool["name"] for tool in TOOLS}
        assert body["store"] is False and "previous_response_id" not in body
    first = json.dumps(bodies[0], ensure_ascii=False)
    assert query["prompt"] in first and SKILL in first and "progress_rules_setup" not in first
    assert (PNG in first) == images and (JPEG in first) == images
    for i, (item, markers) in enumerate([(SELECT, ("A4D902C7E651", XID)), (READ, (TITLE,))]):
        before, after = bodies[i]["input"], bodies[i+1]["input"]
        assert after[:len(before)] == before
        action, result = after[len(before):]
        assert action["type"] == "function_call" and action["name"] == item["name"]
        assert json.loads(action["arguments"]) == json.loads(item["arguments"])
        assert action["call_id"] == result["call_id"] == item["call_id"]
        assert result["type"] == "function_call_output" and isinstance(result["output"], str)
        assert all(marker in result["output"] for marker in markers)
    assert any(e.get("stage") and e.get("timestamp") for e in events)
    log = evidence(profile)
    for token in ("r26", PROVIDER, SKILL, XID, "get_skill", "get_document_by_xid",
                  '"c1"', '"c2"', "usage", "status", hashlib.sha256(query["prompt"].encode()).hexdigest()):
        assert token in log
    assert "actor" in log or "role" in log


@pytest.mark.parametrize("items", [
    [MESSAGE], [SELECT, MESSAGE], [READ],
    [SELECT, call("c2", "get_document_by_xid", xid="C3A1F78D9B22")],
    [call("c1", "get_skill", skill_id="progress_rules_setup")],
    [SELECT, dict(READ, call_id="c1")], [dict(SELECT, name="apply_workspace_edits")],
])
def test_no_bypass(profile, query, reads, items):
    exercise(profile, query, [raw(i, item) for i, item in enumerate(items, 1)])
    assert not any(name == "get_document_by_xid" for name, _ in reads)
    assert all(value == SKILL for name, value in reads if name == "get_skill")


@pytest.mark.parametrize("fault", ["unlinked", "missing", "private"])
def test_catalog_boundary(profile, query, reads, monkeypatch, fault):
    name = "get_skill" if fault == "unlinked" else "get_document_by_xid"
    original = getattr(XRefCatalog, name)

    def altered(*args, **kwargs):
        data = original(*args, **kwargs)
        if fault == "missing":
            raise KeyError(XID)
        if fault == "private":
            return dict(data, source="private", path="work/private.md")
        assert XID in data["skill_content"]
        return dict(data, skill_content=data["skill_content"].replace(XID, "000000000000"))

    monkeypatch.setattr(XRefCatalog, name, altered)
    exercise(profile, query, [raw(1, SELECT), raw(2, READ)])
    assert (("get_document_by_xid", XID) in reads) == (fault != "unlinked")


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
    dict(priorMicrousd=None), dict(priorMicrousd=-1), dict(priorMicrousd=7_000_001),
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


def test_metering(profile, query):
    _, body = build(profile, dict(query, images=[]))
    _, illustrated = build(profile, query)
    base = agent.bound_microusd(body)
    assert base >= 8 * (2048 + len(query["prompt"].encode())) + 24 * 2048
    assert agent.bound_microusd(illustrated) >= base + 2 * 8192 * 8
    longer = deepcopy(illustrated)
    longer["input"][0]["content"][0]["text"] += "進" * 100
    assert agent.bound_microusd(longer) >= agent.bound_microusd(illustrated) + 300 * 8
    larger = deepcopy(illustrated)
    larger["input"][0]["content"][1]["image_url"] += "AAAA" * 1024
    assert agent.bound_microusd(larger) == agent.bound_microusd(illustrated)


@pytest.mark.parametrize("next_bound", [3_000_001, ValueError("unknown")])
def test_recheck_replay_cost(profile, query, monkeypatch, next_bound):
    bound = Mock(side_effect=[2_999_999, next_bound])
    monkeypatch.setattr(agent, "bound_microusd", bound)
    exercise(profile, query, [raw(1, SELECT)])
    assert bound.call_count == 2
    replay = json.dumps(bound.call_args.args[0])
    assert PNG in replay and XID in replay


def test_full_reservation_retained(profile, query):
    profile["priorMicrousd"] = 7_000_000
    exercise(profile, query, [raw(1, SELECT)])
    exercise(profile, dict(query, requestId="next"))


@pytest.mark.parametrize("failure", [TimeoutError, KeyboardInterrupt])
def test_shared_last_reservation(profile, query, failure):
    profile["priorMicrousd"] = 7_000_000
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
import os, sys
def guard(event, args):
    if event.startswith(('socket.', 'subprocess.', 'os.exec', 'os.spawn', 'os.system')):
        os._exit(97)
sys.addaudithook(guard)
"""


def test_offline_cli(profile, query, isolated, monkeypatch):
    monkeypatch.delenv("AZURE_OPENAI_API_KEY")
    profile["enableLive"] = False
    config = isolated / "offline profile.json"
    config.write_text(json.dumps(profile), encoding="utf8")
    (isolated / "sitecustomize.py").write_text(CHILD_GUARD, encoding="utf8")
    ledger = Path(profile["ledger"])
    with closing(sqlite3.connect(ledger)) as db:
        db.execute("CREATE TABLE untouched (id INTEGER)")
    before = ledger.read_bytes()

    def cli(payload, path=config):
        command = [sys.executable, "-B", str(RUNTIME / "agent.py"), "--config", str(path), "--offline"]
        with POPEN(command, env=dict(os.environ, PYTHONPATH=str(isolated), PYTHONUTF8="1"),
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
        return terminal["text"]

    assert cli(query) == cli(query)
    cli(dict(query, images=[], requestId="textonly"))
    cli(dict(query, requestId="bad", images=[dict(mediaType="image/png", data="%%%")]))
    cli(query, config.name)
    log = evidence(profile, offline=True)
    for token in ("r26", "textonly", "bad", "get_skill", "get_document_by_xid", SKILL, XID):
        assert token in log
    assert ledger.read_bytes() == before
    assert not Path(str(ledger) + ".events.jsonl").exists()
