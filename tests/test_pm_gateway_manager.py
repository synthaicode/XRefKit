"""Operator acceptance through the existing Gateway and native PM histories."""

import asyncio
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest

from tools import pm_formal_runner, pm_gateway, pm_gateway_runner


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "packages/xrefkit-skills-project-management/src"
MANAGER = ROOT / "tools/pm_gateway_manager.py"
MCP = "tests/mcp_sample.py"
NODE = MCP + "::test_one"
REVIEW = dict(classification="PM_REQUIRED", action="review_collection")


def digest(data):
    return sha256(data).hexdigest()


def save(path, value):
    temp = path.with_suffix(".tmp")
    temp.write_bytes(json.dumps(value, ensure_ascii=False).encode())
    temp.chmod(0o600)
    temp.replace(path)


class Lab:
    def __init__(self, root):
        self.home = root / "private"
        self.home.mkdir(mode=0o700)
        (self.home / "pm").mkdir(mode=0o700)
        self.rules = self.home / "pm/rules.txt"
        self.rules.write_bytes(b"Use synthetic materials only. Human acceptance required.\n")
        self.session = str(uuid4())
        self.repo = root / "trusted"
        (self.repo / "tests").mkdir(parents=True)
        self.git("init", "-q")
        self.git("config", "core.autocrlf", "false")
        (self.repo / MCP).write_bytes(b"def test_one():\n    assert True\n")
        (self.repo / "pytest.ini").write_bytes(b"[pytest]\npython_files = mcp_*.py\n")
        app = self.repo / "projects/slides-app/app"
        for route in ("[deck]/page.tsx", "api/decks/[deck]/assets/[...assetPath]/route.ts"):
            path = app / route
            path.parent.mkdir(parents=True)
            path.write_bytes(b"export {};\n")
        self.commit()

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, text=True, timeout=15).strip()

    def commit(self):
        self.git("add", ".")
        self.git("-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                 "commit", "-qm", "fixture")
        self.revision = self.git("rev-parse", "HEAD")
        self.policy({})

    def policy(self, access):
        save(self.home / "policy.json",
             dict(repo=str(self.repo), revision=self.revision, access=access))

    def grant(self, **changes):
        with pm_gateway._transaction(self.home) as db:
            after, = db.execute("SELECT coalesce(max(rowid),0) FROM turns").fetchone()
        grant = dict(id=str(uuid4()), session=self.session, after=after,
                     action="review_collection", case="", project="example",
                     repo=str(self.repo), revision=self.revision,
                     rules_sha256=digest(self.rules.read_bytes()),
                     expires=int(time.time()) + 600, enabled=True, plan={})
        grant.update(changes)
        return grant

    def publish(self, *grants):
        save(self.home / "management.json", dict(grants=grants))

    def event(self, turn, prompt):
        return dict(hook_event_name="UserPromptSubmit", session_id=self.session,
                    turn_id=turn, prompt=prompt)

    def evaluate(self, turn, decision):
        meta = dict(threadId=self.session, turnId=turn)
        return pm_gateway.evaluate(self.home, meta, decision)

    def submit(self, turn, prompt, decision=REVIEW):
        hook = pm_gateway.hook(self.home, self.event(turn, prompt))
        assert "evaluate_pm" in hook["hookSpecificOutput"]["additionalContext"]
        reply = self.evaluate(turn, decision)
        assert self.evaluate(turn, decision) == reply
        return reply


@pytest.fixture
def lab(tmp_path, monkeypatch):
    def offline(*args, **kwargs):
        pytest.fail("unexpected network access")

    for name in list(os.environ):
        if name.upper().startswith(("GIT_", "PYTEST_", "CODEX_", "OPENAI_", "SSH_", "GH_", "GITHUB_")):
            monkeypatch.delenv(name)
    profile = tmp_path / "profile"
    profile.mkdir(mode=0o700)
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(name, str(profile))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    monkeypatch.syspath_prepend(str(ROOT))
    monkeypatch.syspath_prepend(str(SRC))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(socket, "getaddrinfo", offline)
    if os.name != "nt":  # Windows asyncio uses a loopback wakeup socket.
        monkeypatch.setattr(socket.socket, "connect", offline)
    return Lab(tmp_path.resolve())


@pytest.fixture
def manager(lab):
    from tools import pm_gateway_manager
    return pm_gateway_manager


def child_env():
    names = ("PATH", "SYSTEMROOT", "TEMP", "TMP", "HOME", "USERPROFILE", "APPDATA",
             "LOCALAPPDATA", "GIT_CONFIG_NOSYSTEM", "GIT_CONFIG_GLOBAL", "GIT_ALLOW_PROTOCOL")
    return dict({k: os.environ[k] for k in names if k in os.environ},
                PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
                PYTHONPATH=os.pathsep.join(map(str, (ROOT, SRC))))


async def sdk_review(lab, turn, prompt):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from test_pm_gateway_stdio import GATEWAY

    args = ["-c", GATEWAY, str(lab.home)]
    hook = subprocess.run([sys.executable, *args, "hook"], cwd=lab.home, env=child_env(),
                          input=json.dumps(lab.event(turn, prompt)).encode(), timeout=30,
                          check=True, stdout=subprocess.PIPE)
    output = json.loads(hook.stdout)["hookSpecificOutput"]
    assert output["hookEventName"] == "UserPromptSubmit"
    assert "evaluate_pm" in output["additionalContext"]
    server = StdioServerParameters(command=sys.executable, args=args, cwd=str(lab.home),
                                   env=child_env())
    async with stdio_client(server) as streams, ClientSession(*streams) as client:
        await client.initialize()
        assert [t.name for t in (await client.list_tools()).tools] == ["evaluate_pm"]
        replies = []
        for _ in range(2):
            result = await client.call_tool("evaluate_pm", {"evaluation": REVIEW},
                                            meta=dict(threadId=lab.session, turnId=turn))
            assert not result.isError, result.content
            replies.append(json.loads(result.content[0].text))
        assert replies[0] == replies[1]
        return replies[0]


def no_verdict(summary):
    if summary is not None:
        assert summary["status"] == "hold" and summary["verdict"] is None


def check_review(lab, grant, turn, prompt, receipt, summary, verdict):
    from xrefkit_skills_project_management import process

    run = str(UUID(receipt["run"]))
    assert receipt == dict(run=run, skill="test_flow", view="T10", status="awaiting_authorization")
    assert (summary["run"], summary["status"], summary["verdict"]) == (run, "completed", verdict)
    assert not any(summary.get(k) for k in ("accepted", "pm_accepted", "pm_acceptance"))
    with pm_gateway._transaction(lab.home) as db:
        reply, state, raw, _, body, semantic = pm_gateway._receipt(db, (lab.session, turn))
    assert (reply, state, body, semantic) == (receipt, "done", prompt, True)
    ticket = json.loads(raw)
    assert ticket["project"] == ticket["run"] == run
    assert ticket["rules_sha256"] == grant["rules_sha256"]
    history = process.current(lab.home / "pm/work" / ("desktop-pm-" + run))
    claim = history["executions"][ticket["dispatch"]]
    assert claim["status"] == ("done" if verdict == "pass" else "blocked")
    attempt = "audit-" + run
    assert claim["evidence_refs"] == [f"test_flow/T10/{attempt}/{verdict}"]

    # Locate the existing runner's public evidence without prescribing a manager layout.
    out, = [p.parent for p in lab.home.rglob("result.json") if p.parent.name == attempt]
    with closing(sqlite3.connect(out.parent / ".orders")) as db:
        frozen, mode, denied = db.execute(
            "SELECT frozen,mode,denied FROM orders WHERE id=?", (attempt,)).fetchone()
    assert (mode, denied) == ("deterministic", 0)
    order = json.loads(frozen)
    assert order["plan"] == dict(attempt_id=attempt, revision=lab.revision, project=run,
                                 version="9.11", view="T10", files={})
    assert order["artifacts"] == {}
    assert order["expires_at"] <= grant["expires"]
    assert order["checklist_sha256"] == digest(b'{"T10":"collection"}')
    assert json.loads((out / "manifest.json").read_bytes()) == dict(
        revision=lab.revision, files={MCP: digest((lab.repo / MCP).read_bytes())})
    raw = (out / "result.json").read_bytes()
    report = json.loads(raw)
    assert report["sha"] == lab.revision and report["files"] == [MCP]
    assert report["commands"]["explicit"]["nodeids"] == [NODE]
    assert report["commands"]["default"]["nodeids"] == ([NODE] if verdict == "pass" else [])
    assert report["missing"] == ([] if verdict == "pass" else [NODE])
    assert report["execution_success"] is True and report["outcomes"] == {NODE: "passed"}
    assert report["commands"]["run"]["phases"][NODE] == dict(
        setup="passed", call="passed", teardown="passed")
    recovered = pm_formal_runner.recover(out.parent, attempt)
    assert recovered["result_sha256"] == digest(raw)
    assert (recovered["provenance"], recovered["verdict"]) == ("deterministic", verdict)
    return out


@pytest.mark.parametrize("plan,prompt", [
    (dict(kind="create", path="[deck]/memo.md", text="approved"),
     "Create [deck]/memo.md with approved"),
    (dict(kind="test", tests=[NODE + "[deck]"]), f"Run {NODE}[deck]"),
])
def test_brackets_remain_restricted_in_operator_selections(lab, plan, prompt):
    from tools import pm_gateway_work

    grant = lab.grant(action="new", plan=plan)
    with pytest.raises(ValueError):
        pm_gateway_work.validate(lab.home, grant, prompt, preflight=True)


@pytest.mark.skipif(os.name != "nt", reason="Windows 8.3 paths")
def test_collection_with_short_temp_root(lab, manager, monkeypatch):
    import ctypes
    import tempfile
    from ctypes import wintypes

    root = lab.home.parent / "collection temporary directory"
    root.mkdir()
    short_path = ctypes.WinDLL("kernel32", use_last_error=True).GetShortPathNameW
    short_path.argtypes = (wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD)
    short_path.restype = wintypes.DWORD
    buffer = ctypes.create_unicode_buffer(32768)
    size = short_path(str(root), buffer, len(buffer))
    if not size:
        raise ctypes.WinError(ctypes.get_last_error())
    assert size < len(buffer)
    alias = Path(buffer.value)
    if alias == root:
        pytest.skip("No distinct 8.3 alias for the temporary directory")
    assert alias.samefile(root)
    for name in ("TMPDIR", "TEMP", "TMP"):
        monkeypatch.setenv(name, str(alias))
    monkeypatch.setattr(tempfile, "tempdir", None)
    assert Path(tempfile.gettempdir()) == alias

    grant = lab.grant()
    lab.publish(grant)
    prompt = "テストの収集を確認して"
    receipt = lab.submit("short-temp", prompt)
    summary, = manager.once(lab.home)
    check_review(lab, grant, "short-temp", prompt, receipt, summary, "pass")


def test_executable_serves_one_fresh_sdk_review(lab, manager):
    pytest.importorskip("mcp.client.stdio")
    pytest.importorskip("mcp.server.fastmcp")
    grant = lab.grant()
    lab.publish(grant)
    argv = [sys.executable, str(MANAGER), str(lab.home)]
    opts = dict(cwd=lab.home.parent, env=child_env())

    def cli(*args):
        return subprocess.check_output([*argv, *args], timeout=30, **opts)

    host = subprocess.Popen([*argv, "serve"], **opts)
    try:
        turn = "opaque-" + uuid4().hex
        prompt = f"  今回の収集漏れを確認して  {uuid4().hex}\r\n  空白も保持  "
        receipt = asyncio.run(asyncio.wait_for(sdk_review(lab, turn, prompt), 90))
        run = receipt["run"]
        deadline = time.monotonic() + 90
        while True:
            assert host.poll() is None
            summary = manager.status(lab.home, run)
            if summary and summary["status"] == "completed":
                break
            assert time.monotonic() < deadline, summary
            time.sleep(0.2)
        cli("stop")
        assert host.wait(timeout=15) == 0
    finally:
        if host.poll() is None:
            host.kill()
            host.wait()
    check_review(lab, grant, turn, prompt, receipt, summary, "pass")
    assert json.loads(cli("status", run)) == summary
    assert lab.evaluate(turn, REVIEW) == receipt
    later = lab.submit("next", "別の収集確認をお願いします")
    assert later["status"] == "awaiting_authorization"
    for row in json.loads(cli("once")):
        assert row["run"] == later["run"]
        no_verdict(row)
    no_verdict(manager.status(lab.home, later["run"]))
    assert not list(lab.home.rglob("audit-" + later["run"]))
    lab.publish(dict(grant, enabled=False))
    no_verdict(manager.status(lab.home, run))


def test_waterline_and_failed_discovery_then_damaged_evidence(lab, manager):
    (lab.repo / "pytest.ini").write_bytes(b"[pytest]\npython_files = test_*.py\n")
    lab.commit()
    stale = lab.submit("earlier", "以前の確認依頼")
    grant = lab.grant()
    lab.publish(grant)
    prompt = "新しいテストの収集を調べて"
    receipt = lab.submit("current", prompt)
    unrelated = lab.submit("design", "設計を確認して", dict(REVIEW, action="review_design"))
    later = lab.submit("later", "次の収集を確認して")
    results = manager.once(lab.home)
    summary, = [r for r in results if r["status"] == "completed"]
    out = check_review(lab, grant, "current", prompt, receipt, summary, "fail")

    def check_single_use():
        with pm_gateway._transaction(lab.home) as db:
            assigned = db.execute("SELECT run FROM events WHERE ticket IS NOT NULL").fetchall()
        assert assigned == [(receipt["run"],)]
        assert list(lab.home.rglob("audit-" + receipt["run"])) == [out]
        for skipped in (stale, unrelated, later):
            assert not list(lab.home.rglob("audit-" + skipped["run"]))
            no_verdict(manager.status(lab.home, skipped["run"]))
        assert manager.status(lab.home, receipt["run"]) == summary

    check_single_use()
    restarted = subprocess.check_output(
        [sys.executable, str(MANAGER), str(lab.home), "once"],
        cwd=lab.home.parent, env=child_env(), timeout=30)
    for row in json.loads(restarted):
        no_verdict(row)
    check_single_use()
    (out / "result.json").write_bytes(b"{}")
    no_verdict(manager.status(lab.home, receipt["run"]))
    for row in manager.once(lab.home):
        no_verdict(row)
    assert (out / "result.json").read_bytes() == b"{}"


def design_plan(lab, options):
    files = {}
    for role in ("requirements", "plan", "policy", "structure", "design", "xddp"):
        data = f"# Synthetic {role}\n".encode()
        path = role + ".md"
        (lab.repo / path).write_bytes(data)
        files[role] = dict(path=path, sha256=digest(data))
    lab.commit()
    return dict(files=files, options=options)


def test_design_dispatch_preserves_pins_and_operator_options(lab, manager, monkeypatch):
    from tools import pm_runner_entry as entry

    auth = lab.home / "auth.json"
    save(auth, {})
    cli = lab.home / "cli/bin/codex"
    cli.parent.mkdir(parents=True)
    cli.write_bytes(b"offline fixture")
    options = dict(model="fixture-design", root="tests", probe=False,
                   auth=str(auth), cli_dir=str(cli.parent.parent))
    plan = design_plan(lab, options)
    lab.publish(lab.grant(action="review_design", plan=plan))
    receipt = lab.submit("design", "設計を確認して", dict(REVIEW, action="review_design"))
    execute = Mock(return_value=dict(status="hold", verdict=None))
    monkeypatch.setattr(entry, "execute", execute)
    for row in manager.once(lab.home):
        no_verdict(row)
    execute.assert_called_once()
    state, order, _ = execute.call_args.args
    dispatched = order["plan"]
    assert dispatched["attempt_id"] == "audit-" + receipt["run"]
    assert dispatched["project"] == receipt["run"]
    assert dispatched["revision"] == lab.revision
    assert dispatched["view"] == "D" and dispatched["files"] == plan["files"]
    actual = execute.call_args.kwargs["options"]
    assert actual.test_id == "D"
    assert actual.project == dispatched["project"]
    assert actual.revision == dispatched["revision"]
    assert actual.output.absolute() == state / dispatched["attempt_id"]
    assert isinstance(actual.auth, Path) and actual.auth == auth
    assert isinstance(actual.cli_dir, Path) and actual.cli_dir == cli.parent.parent
    assert actual.model == options["model"]
    assert actual.root == options["root"]
    assert actual.probe is False


@pytest.mark.parametrize("fault", ["expired", "session", "ambiguous", "rules", "commit",
                                   "collision", "event", "alternates", "design"])
def test_no_assignment_without_authority(lab, manager, fault, monkeypatch):
    popen = subprocess.Popen

    def git_only(argv, *args, **kwargs):
        if kwargs.get("shell") or Path(argv[0]).stem.lower() != "git":
            pytest.fail("execution before authorization")
        return popen(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", git_only)
    grant = lab.grant()
    if fault == "expired":
        grant["expires"] = int(time.time()) - 1
    elif fault == "session":
        grant["session"] = str(uuid4())
    elif fault == "commit":
        grant["revision"] = "0" * 40
    elif fault == "design":
        plan = design_plan(lab, {})
        grant.update(action="review_design", revision=lab.revision, plan=plan)
    if fault == "ambiguous":
        lab.publish(grant, dict(grant, id=str(uuid4())))
    else:
        lab.publish(grant)
    receipt = lab.submit("one", "依頼の内容を審査して", dict(REVIEW, action=grant["action"]))
    assert receipt["status"] == "awaiting_authorization"
    if fault == "design":
        assert (receipt["skill"], receipt["view"]) == ("design_flow", "D")
    if fault == "rules":
        lab.rules.write_bytes(b"changed")
    elif fault == "collision":
        pm_gateway.hook(lab.home, lab.event("one", "changed"))
    elif fault == "event":
        with pm_gateway._transaction(lab.home) as db:
            db.execute("UPDATE events SET body='changed'")
    elif fault == "alternates":
        (lab.repo / ".git/objects/info/alternates").write_bytes(b"\n")
    for row in manager.once(lab.home):
        no_verdict(row)
    no_verdict(manager.status(lab.home, receipt["run"]))
    with pm_gateway._transaction(lab.home) as db:
        assert db.execute("SELECT ticket FROM events").fetchall() == [(None,)]
    assert not list(lab.home.rglob("process-history.json"))
    assert not list(lab.home.rglob("audit-*"))


def test_revocation_after_formal_pass_cannot_be_recovered(lab, manager, monkeypatch):
    grant = lab.grant()
    lab.publish(grant)
    receipt = lab.submit("review", "テスト収集を点検して")
    real = pm_formal_runner.dispatch
    observed = []

    def revoke(*args, **kwargs):
        result = real(*args, **kwargs)
        observed.append(result["verdict"])
        lab.publish(dict(grant, enabled=False))
        return result

    monkeypatch.setattr(pm_formal_runner, "dispatch", revoke)
    for row in manager.once(lab.home):
        no_verdict(row)
    assert observed == ["pass"]
    lab.publish(grant)
    for row in manager.once(lab.home):
        no_verdict(row)
    no_verdict(manager.status(lab.home, receipt["run"]))
    assert observed == ["pass"]


def test_interruption_after_real_issue_never_reissues(lab, manager, monkeypatch):
    class Interrupted(BaseException):
        pass

    lab.publish(lab.grant())
    receipt = lab.submit("interrupted", "収集対象を点検して")
    issue = pm_gateway_runner.issue

    def interrupt(*args, **kwargs):
        assert issue(*args, **kwargs) is True
        raise Interrupted()

    with monkeypatch.context() as patch:
        patch.setattr(pm_gateway_runner, "issue", interrupt)
        with pytest.raises(Interrupted):
            manager.once(lab.home)
    with pm_gateway._transaction(lab.home) as db:
        _, state, ticket, *_ = pm_gateway._receipt(db, (lab.session, "interrupted"))
    assert state == "assigned"
    for row in manager.once(lab.home):
        no_verdict(row)
    no_verdict(manager.status(lab.home, receipt["run"]))
    with pm_gateway._transaction(lab.home) as db:
        assert pm_gateway._receipt(db, (lab.session, "interrupted"))[2] == ticket
    assert not list(lab.home.rglob("audit-" + receipt["run"]))


def test_idle_service_stops_without_work(lab, manager):
    lab.publish(lab.grant())
    for kind in ("ANSWER_ONLY", "CLARIFY"):
        lab.submit(kind, "進捗は？", dict(classification=kind, action="none"))
        assert lab.evaluate(kind, REVIEW)["status"] == "denied"
    assert manager.once(lab.home) == []
    stop = threading.Event()
    thread = threading.Thread(target=manager.serve, args=(lab.home, stop), daemon=True)
    thread.start()
    try:
        thread.join(timeout=0.25)
        assert thread.is_alive()
    finally:
        stop.set()
        thread.join(timeout=10)
    assert not thread.is_alive()
    assert not list(lab.home.rglob("process-history.json"))
