"""Offline MXC acceptance tests for the dedicated, flat README pilot."""
import asyncio  # noqa: F401 - Windows asyncio subclasses Popen before lab patches it.
import hashlib
import importlib
import inspect
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import asdict
from functools import wraps
from pathlib import Path
from threading import Barrier
from types import ModuleType, SimpleNamespace
from urllib.parse import unquote
from uuid import UUID, uuid4

import pytest


ROOT = Path(__file__).resolve().parents[1]
HOST = ROOT / "host"
SRC = ROOT / "packages/xrefkit-skills-project-management/src"
PM = "xrefkit_skills_project_management"
ASK = "README.md の版と構造を調査してください"
SYMBOL = "README.md で Pilot の出現箇所を調査してください"
RAW = "# 動作確認\nPilot\n## 調査対象\nPilotX\n".encode()
MARKERS = {".xrefkit-reservations", ".xrefkit-reservations.managed"}


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def digest(report):
    return sha(json.dumps(report, sort_keys=True, ensure_ascii=False,
                          separators=(",", ":")).encode())


def snapshot(repo):
    return {p.relative_to(repo).as_posix(): p.read_bytes() if p.is_file() else None
            for p in repo.rglob("*")}


def forbidden(*args, **kwargs):
    pytest.fail("unexpected external operation or worker")


def scratch(s, inv, m):
    """Model only the sealed reader's queries over the scratch README."""
    repo = s.repo
    s.readme = repo / "README.md"
    s.readme.write_bytes(RAW)
    s.head = "a" * 40
    s.blob = hashlib.sha1(b"blob %d\0" % len(RAW) + RAW).hexdigest()

    commands = {
        ("rev-parse", "--verify", "HEAD"): (s.head + "\n").encode(),
        ("ls-tree", "-z", s.head, "--", "README.md"):
            f"100644 blob {s.blob}\tREADME.md\0".encode(),
        ("cat-file", "-s", s.blob): str(len(RAW)).encode() + b"\n",
        ("cat-file", "blob", s.blob): RAW,
    }

    def advance():
        commands["rev-parse", "--verify", "HEAD"] = b"b" * 40 + b"\n"

    def synthetic(root, *args):
        assert Path(root) == repo
        return commands[args]

    m.setattr(inv, "git", synthetic)
    s.advance = advance
    s.original = snapshot(repo)


def observe(s, m, obj, method, label):
    original = getattr(obj, method)

    @wraps(original)
    def forward(*args, **kwargs):
        fields = inspect.signature(original).bind(*args, **kwargs).arguments
        call = SimpleNamespace(**fields)
        s.calls[label].append(call)
        s.events.append(label)
        if label == "startup":
            start = len(s.events)
        if label == "dispatch":
            work = call.work

            def callback():
                s.events.append("callback")
                assert sql(s.queue, "SELECT state FROM jobs") == [("claimed",)]
                if s.fail == "callback":
                    raise RuntimeError(f"PRIVATE_FAILURE {s.state}")
                return work()

            fields["work"] = callback
            return original(**fields)
        if label == "enqueue":
            s.queue = Path(call.conn.execute("PRAGMA database_list").fetchone()[2])
        call.result = original(*args, **kwargs)
        if label == "expect" and s.fail == "expect":
            raise RuntimeError(f"PRIVATE_FAILURE {s.state}")
        if label == "startup":
            call.verified = "_check" in s.events[start:] and "_verify" in s.events[start:]
        if label == "provision":
            s.markers = {name: (s.repo / name).read_bytes() for name in MARKERS}
        if label == "runner" and s.drift:
            s.readme.write_bytes(RAW + b"changed")
        return call.result

    m.setattr(obj, method, forward)


def private_connect(state, connect):
    prefix = state.as_uri() + "/"

    def private(database, *args, **kwargs):
        name = os.fsdecode(database)
        if name != ":memory:":
            if name.startswith("file:"):
                uri, _, query = name.partition("?")
                assert kwargs.get("uri") is True
                assert query in {"mode=ro", "mode=rw", "mode=rwc"}
                assert uri.startswith(prefix)
                parts = unquote(uri[len(prefix):], errors="strict").split("/")
                assert all(p not in {"", ".", ".."} and not re.search(r"[:\\\x00]", p)
                           for p in parts)
                path = state.joinpath(*parts).resolve()
                assert uri == path.as_uri()
            else:
                path = Path(name).resolve()
            assert state in path.parents
        return connect(name, *args, **kwargs)

    return private


@pytest.mark.parametrize("escape", ["%2e%2e/", "%2E%2E%2F", "..%5c"])
def test_private_connect_rejects_encoded_escape(tmp_path, escape):
    state = tmp_path.resolve() / "state"
    state.mkdir()
    guard = private_connect(state, forbidden)
    with pytest.raises(AssertionError):
        guard(f"{state.as_uri()}/{escape}outside.sqlite?mode=rwc", uri=True)


@pytest.fixture
def lab(tmp_path, monkeypatch):
    m = monkeypatch
    tmp = tmp_path.resolve()
    s = SimpleNamespace(repo=tmp / "repo", state=tmp / "state", sid=str(uuid4()),
                        other=str(uuid4()), calls=defaultdict(list), events=[],
                        fail=None, drift=False)
    s.repo.mkdir()
    s.state.mkdir()
    m.chdir(tmp)
    for key in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"):
        m.setenv(key, str(tmp))
    m.setattr(sys, "dont_write_bytecode", True)
    m.setattr(sqlite3, "connect", private_connect(s.state, sqlite3.connect))
    for obj, names in [(subprocess, ("Popen",)),
                       (os, ("system", "startfile", "chmod")),
                       (socket, ("create_connection", "getaddrinfo")),
                       (socket.socket, ("connect", "connect_ex", "sendto", "bind"))]:
        for name in names:
            m.setattr(obj, name, forbidden, raising=False)

    m.syspath_prepend(str(SRC))
    m.syspath_prepend(str(HOST))
    names = {p.stem for p in HOST.glob("*.py")} | {PM, "pm_dispatch", "w0_assignment"}

    def isolated():
        return [n for n in sys.modules if n.split(".")[0] in names]

    saved = {n: sys.modules.pop(n) for n in isolated()}
    try:
        for name in ("server", "runner", "code_work", "project_plan", "settings",
                     "teams", "mcp", "routine_permission", "host.server", "host.runner"):
            if name.split(".")[0] in names:
                sys.modules[name] = None  # Restored by the fixture's finally block.
            else:
                m.setitem(sys.modules, name, None)
        sys.modules[PM + ".role_process"] = None

        def require(condition, reason):
            if not condition:
                raise ValueError(reason)

        stub = ModuleType("pm_dispatch")
        stub.require = require
        sys.modules["pm_dispatch"] = stub

        w0 = ModuleType("w0_assignment")
        w0.PROJECT = str(UUID(int=0))
        w0.investigate_w0 = forbidden
        w0.requested = lambda prompt: False
        sys.modules["w0_assignment"] = w0

        load = importlib.import_module
        inv = load("investigation")
        scratch(s, inv, m)
        managed = load(PM + ".managed")
        bridge = load("report_bridge")
        host = load("execution").Host
        assert Path(managed.__file__).resolve().parent == SRC / PM
        process = load(PM + ".process")
        for name in ("record", "main"):
            m.setattr(process, name, forbidden)
        m.setattr(bridge.w0, "investigate_w0", forbidden)
        for obj, prefix, methods in (
            (managed.Managed, "", ("provision", "_check")),
            (managed.RecoveryAnchor, "", ("_verify",)),
            (host, "", ("startup", "enroll_queue", "enqueue", "expect", "dispatch")),
            (bridge, "bridge.", ("issue", "investigate")),
            (bridge.DesktopIntake, "desktop.", ("receive", "issue", "investigate")),
            (inv, "", ("investigate",)),
        ):
            for method in methods:
                observe(s, m, obj, method, "runner" if obj is inv else prefix + method)

        def reopen(sid=s.sid):
            # reload() retains module globals. Keep only the instrumented dependencies.
            sys.modules.pop("pilot_core", None)
            core = load("pilot_core")
            assert Path(core.__file__).resolve() == HOST / "pilot_core.py"
            return core.Pilot(s.repo, s.state, sid)

        s.open = reopen
        s.pilot = s.open()
        yield s
        assert set(tmp.iterdir()) == {s.repo, s.state}
        for path in s.state.rglob("*"):
            if path.is_file() and not path.read_bytes().startswith(b"SQLite format 3"):
                assert ASK.encode() not in path.read_bytes()
                assert SYMBOL.encode() not in path.read_bytes()
    finally:
        for name in isolated():
            del sys.modules[name]
        sys.modules.update(saved)


def sql(path, statement, *args):
    assert path.is_file()
    with closing(sqlite3.connect(path)) as db, db:
        return db.execute(statement, args).fetchall()


def public(s, value, *statuses):
    assert type(value) is dict and value["status"] in statuses
    keys = {"status", "message"}
    if value["status"] == "done":
        keys.update(("project", "report", "sha256"))
    assert set(value) == keys
    assert re.search("[ぁ-んァ-ヶ一-龯]", value["message"])
    text = json.dumps(value, ensure_ascii=False).replace("\\\\", "/")
    assert not re.search(r"[A-Za-z]:/|Traceback|PRIVATE_FAILURE|RuntimeError", text)
    if value["status"] != "done":
        assert s.head not in text and "動作確認" not in text
        for issued in s.calls["bridge.issue"]:
            assert issued.project not in text
    for secret in [s.sid, s.other, s.state.parent.as_posix()] + [
            c.result.token for c in s.calls["desktop.issue"] if hasattr(c, "result")]:
        assert secret not in text
    return value


def one(s, label):
    call, = s.calls[label]
    return call


def evidence(s, value, prompt):
    public(s, value, "done")
    project = value["project"]
    assert str(UUID(project)) == project
    issued = one(s, "bridge.issue")
    a = one(s, "desktop.issue").result
    assert issued.result == a == one(s, "desktop.investigate").assignment
    assert a.repository == issued.repo == s.repo
    assert a.session == issued.sid == s.sid
    assert a.project == issued.project == project
    assert a.scope == issued.scope == "pilot-readme"
    assert issued.prompt == prompt == one(s, "runner").prompt
    identity = dict(project=project, run=issued.ref["run"], pm=issued.ref["pm"],
                    question=a.question, revision=a.revision, item="ordinary", attempt=1)
    assert (a.item, a.attempt) == ("ordinary", 1)
    file = dict(path="README.md", blob=s.blob, comparison="identical", sha256=sha(RAW),
                lines=4, outline=[[1, "# 動作確認"], [3, "## 調査対象"]], omitted=0)
    if prompt == SYMBOL:
        file.update(symbol="Pilot", matched_lines=1, line_numbers=[2], omitted_matches=0)
    expected = dict(runner="investigation", mode="read-only", revision=s.head,
                    files=[file], assignment=identity, request_sha256=sha(prompt.encode()))
    assert value["report"] == expected
    assert value["sha256"] == digest(expected)
    read = one(s, "bridge.investigate")
    assert (read.sid, read.turn, read.token) == (s.sid, issued.turn, a.token)
    assert read.base == issued.base
    s.reports = read.base / "reports.sqlite"
    (claimed, binding, stored), = sql(
        s.reports, "SELECT claimed,binding,evidence FROM desktop_reads")
    assert claimed == 1 and json.loads(binding) == dict(asdict(a), repository=str(s.repo))
    assert json.loads(stored) == dict(report=expected, sha256=value["sha256"])
    return value


def dispatch_proof(s):
    service = one(s, "provision").self
    assert service.root == s.repo
    assert type(service.witness).__name__ == "SQLiteWitness"
    assert service.witness.path.is_relative_to(s.state)
    assert service.anchor.path.is_relative_to(s.state)
    assert s.calls["_check"] and s.calls["_verify"]
    assert all(c.verified for c in s.calls["startup"])
    host = one(s, "dispatch").self
    registry = host._registry
    assert registry.is_relative_to(s.state) and not registry.is_relative_to(s.queue.parent)
    assert host._inventory.is_relative_to(s.state)
    inv = json.loads(host._inventory.read_bytes())
    package = SRC / PM
    h = hashlib.sha256()
    for name in sorted(p.relative_to(package).as_posix() for p in package.rglob("*.py")):
        for raw in (name.encode(), (package / name).read_bytes()):
            h.update(len(raw).to_bytes(8, "big"))
            h.update(raw)
    assert inv["package_dir"] == str(package) and inv["sha256"] == h.hexdigest()
    assert inv["roots"] == [str(s.repo)]
    assert Path(inv["database"]).is_relative_to(s.state)
    binding = one(s, "enroll_queue").binding
    assert binding in [c.result for c in s.calls["startup"]]
    assert binding == one(s, "enqueue").binding == one(s, "expect").binding
    (sid, turn, ticket, payload, fingerprint), = sql(s.queue, """
        SELECT sid,turn,ticket,payload,fingerprint FROM jobs JOIN job_bindings USING(turn)
    """)
    assert sid == s.sid
    for label in ("enqueue", "expect", "dispatch", "bridge.issue"):
        assert one(s, label).turn == turn
    assert fingerprint == sha(json.dumps([sid, turn, ticket, payload]).encode())
    assert one(s, "expect").fingerprint == fingerprint
    assert sql(registry, "SELECT path,turn,fingerprint FROM admissions") == [
        (str(s.queue), turn, fingerprint)]
    assert sql(registry, "SELECT path,turn,generation FROM preclaims") == [
        (str(s.queue), turn, 2)]
    assert sql(s.queue, "SELECT generation FROM host_enrollment") == [(2,)]
    assert s.events.count("callback") == 1
    for chain in [
        ["provision", "startup", "enroll_queue", "enqueue", "expect", "dispatch",
         "callback", "bridge.investigate", "desktop.investigate", "runner"],
        ["bridge.issue", "desktop.receive", "desktop.issue", "bridge.investigate"],
    ]:
        positions = [s.events.index(name) for name in chain]
        assert positions == sorted(positions)
    one(s, "desktop.receive")


def test_admission_and_real_dispatch(lab):
    s = lab
    public(s, s.pilot.status(), "idle")
    for prompt in ("", "　\n", "README.md を編集してください", "前回の続きです。" + ASK,
                   "../" + ASK, "AGENTS.md の版と構造を調査してください",
                   "AGENTS.md、" + ASK, "README.md、" + ASK,
                   "Teams に送信してください", "別の担当を追加して" + ASK):
        assert ASK in public(s, s.pilot.submit(prompt), "hold")["message"]
        assert not s.calls["bridge.issue"] and not s.calls["desktop.receive"]
        assert not s.calls["enqueue"] and not s.calls["dispatch"]
    prompt = "　 " + ASK + " \n"
    result = evidence(s, s.pilot.submit(prompt), prompt)
    dispatch_proof(s)
    after = snapshot(s.repo)
    assert set(after) - set(s.original) == MARKERS
    assert {name: after[name] for name in MARKERS} == s.markers
    assert {k: after[k] for k in s.original} == s.original
    assert s.open().status() == result
    assert snapshot(s.repo) == after


def test_symbol(lab):
    evidence(lab, lab.pilot.submit(SYMBOL), SYMBOL)


def callbacks(s):
    return [e for e in s.events if e in {
        "provision", "enqueue", "expect", "dispatch", "callback", "bridge.issue", "desktop.issue",
        "desktop.receive", "bridge.investigate", "desktop.investigate", "runner"}]


def test_race_replay_and_session_isolation(lab):
    s = lab
    gate = Barrier(2, timeout=15)

    def submit(pair):
        pilot, prompt = pair
        gate.wait()
        return pilot.submit(prompt)

    with ThreadPoolExecutor(2) as pool:
        replies = list(pool.map(submit, [(s.pilot, ASK), (s.open(), SYMBOL)]))
    owner = s.open()
    result = evidence(s, owner.status(), one(s, "bridge.issue").prompt)
    dispatch_proof(s)
    assert result in replies
    before = callbacks(s)
    for response in [*replies, owner.submit(ASK), s.open().submit(SYMBOL)]:
        public(s, response, "done", "hold", "stopped")
        if response["status"] == "done":
            assert response == result
    stranger = s.open(s.other)
    for response in (stranger.status(), stranger.submit(ASK), s.open(s.other).status()):
        public(s, response, "idle", "hold", "stopped")
        for secret in (result["project"], result["sha256"], s.head, "動作確認",
                       result["report"]["assignment"]["question"]):
            assert secret not in response["message"]
    assert s.open().status() == result
    assert callbacks(s) == before


def permanent_stop(s):
    before = callbacks(s)
    for pilot in (s.open(), s.pilot):
        public(s, pilot.status(), "stopped")
        public(s, pilot.submit(SYMBOL), "stopped")
    assert callbacks(s) == before


@pytest.mark.parametrize("stage", ["expect", "callback"])
def test_failure_after_acceptance(lab, stage):
    s = lab
    s.fail = stage
    public(s, s.pilot.submit(ASK), "stopped")
    one(s, "enqueue")
    one(s, "expect")
    assert s.events.index("enqueue") < s.events.index("expect")
    assert len(s.calls["dispatch"]) == s.events.count("callback") == int(stage == "callback")
    assert not s.calls["runner"]
    s.fail = None
    permanent_stop(s)


@pytest.mark.parametrize("change", ["head", "bytes", "during", "STOP"])
def test_pins_and_stop_before_publication(lab, change):
    s = lab
    public(s, s.pilot.status(), "idle")
    if change == "head":
        s.advance()
    elif change == "bytes":
        s.readme.write_bytes(RAW + b"changed")
    elif change == "STOP":
        (s.state / "STOP").touch()
    else:
        s.drift = True
    public(s, s.pilot.submit(ASK), "stopped")
    assert len(s.calls["runner"]) == int(s.drift)
    s.readme.write_bytes(RAW)
    permanent_stop(s)


@pytest.mark.parametrize("change", [
    "head", "bytes", "STOP", "witness", "fingerprint", "digest", "binding",
    "project", "question", "revision", "run", "pm", "item", "attempt",
])
def test_stale_or_corrupt_completed_turn(lab, change):
    s = lab
    evidence(s, s.pilot.submit(ASK), ASK)
    before = callbacks(s)
    if change == "head":
        s.advance()
    elif change == "bytes":
        s.readme.write_bytes(RAW + b"changed")
    elif change == "STOP":
        (s.state / "STOP").touch()
    elif change == "witness":
        witness = one(s, "provision").self.witness.path
        sql(witness, "UPDATE witness SET generation=generation+1")
    elif change == "fingerprint":
        sql(s.queue, "UPDATE job_bindings SET fingerprint=?", "0" * 64)
    elif change == "binding":
        query = "SELECT binding,evidence FROM desktop_reads"
        (raw, stored), = sql(s.reports, query)
        binding = json.loads(raw)
        binding["session"] = s.other
        changed = json.dumps(binding, default=str, sort_keys=True, allow_nan=False)
        sql(s.reports, "UPDATE desktop_reads SET binding=?", changed)
        assert sql(s.reports, query) == [(changed, stored)]
    else:
        (raw,), = sql(s.reports, "SELECT evidence FROM desktop_reads")
        stored = json.loads(raw)
        if change == "digest":
            stored["sha256"] = "0" * 64
        else:
            identity = stored["report"]["assignment"]
            identity[change] = {"attempt": 2, "revision": identity["revision"] + 1,
                                "item": "w0"}.get(change, str(uuid4()))
            stored["sha256"] = digest(stored["report"])
        sql(s.reports, "UPDATE desktop_reads SET evidence=?",
            json.dumps(stored, ensure_ascii=False, allow_nan=False))
    public(s, s.open().status(), "stopped")
    assert callbacks(s) == before
    permanent_stop(s)
