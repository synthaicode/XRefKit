"""Direct PM chat turns with operator-owned policy and disposable Git evidence."""

from contextlib import closing
import json
import sqlite3
from time import time
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest

from test_pm_fixed_review import MCP, commit, digest, git, load, repository
from test_pm_formal_runner import intercept, isolated, snapshot
from tools import pm_chat, pm_formal_runner as formal, pm_runner_entry as entry


A, B = str(uuid4()), str(uuid4())


def provision(home, policy):
    home.mkdir(mode=0o700, exist_ok=True)
    (home / "policy.json").write_text(json.dumps(policy), encoding="utf-8")


@pytest.fixture
def home(repository):
    repo, revision, path = repository
    provision(path, dict(repo=str(repo), revision=revision, access={}))
    return path


def allow(home, chat, select=(), run=None):
    policy = load(home / "policy.json")
    policy["access"][chat] = dict(select=list(select), run=run or {})
    provision(home, policy)


def grant(attempt="audit-1"):
    return dict(attempt=attempt, expires=time() + 600)


def new(home, scope="alpha"):
    row = pm_chat.turn(home, A, "new", scope=scope)
    assert row["status"] == "routed" and row["scope"] == scope
    assert str(UUID(row["case"])) == row["case"]
    return row["case"]


def choice(row, *cases):
    assert row["status"] == "needs_choice"
    assert sorted(row["cases"]) == sorted(cases)


def refused(row, statuses=("denied", "hold")):
    assert row["status"] in statuses and row.get("verdict") is None


def direct_turn(home, chat, action="continue"):
    return pm_chat.turn(home, chat, action)


def test_direct_turns_and_selection(home):
    p = new(home)
    row = direct_turn(home, A)
    assert (row["status"], row["case"], row["scope"]) == ("routed", p, "alpha")
    choice(pm_chat.turn(home, B, "continue", scope=p))
    refused(pm_chat.turn(home, B, "continue", p), ("denied",))
    allow(home, B, [p])
    choice(pm_chat.turn(home, B, "continue"))
    assert pm_chat.turn(home, B, "continue", p)["case"] == p
    assert direct_turn(home, B)["case"] == p
    allow(home, B)
    refused(pm_chat.turn(home, B, "continue", p), ("denied",))
    row = direct_turn(home, B)
    if row["status"] == "needs_choice":
        choice(row)
    else:
        refused(row, ("denied",))
    assert direct_turn(home, A)["case"] == p


def test_multiple_cases(home):
    p, q = new(home), new(home, "beta")
    assert p != q
    refused(pm_chat.turn(home, A, "continue", str(uuid4())))
    for case, scope in [(p, "alpha"), (q, "beta")]:
        choice(pm_chat.turn(home, A, "continue", scope=p), p, q)
        row = pm_chat.turn(home, A, "continue", case)
        assert (row["status"], row["case"], row["scope"]) == ("routed", case, scope)
    allow(home, B, [p])
    assert pm_chat.turn(home, B, "continue", p)["case"] == p
    assert direct_turn(home, B)["case"] == p


def test_preflight(home, isolated, monkeypatch):
    p, q = new(home), new(home, "beta")
    execute = Mock(wraps=entry.execute)
    dispatch = Mock(wraps=formal.dispatch)
    monkeypatch.setattr(entry, "execute", execute)
    monkeypatch.setattr(formal, "dispatch", dispatch)
    before = snapshot(home / "runner")
    refused(pm_chat.turn(home, A, "t10", p))
    for bad in [dict(grant(), expires=time() - 1), dict(grant(), attempt="")]:
        allow(home, A, run={p: bad})
        refused(pm_chat.turn(home, A, "t10", p))
    allow(home, A, run={p: grant()})
    choice(pm_chat.turn(home, A, "t10"), p, q)
    refused(pm_chat.turn(home, A, "t10", q))
    allow(home, B, [p], {p: grant()})
    refused(pm_chat.turn(home, B, "t10", p))
    choice(pm_chat.turn(home, B, "continue"))
    assert pm_chat.turn(home, B, "continue", p)["case"] == p
    allow(home, B, [p])
    refused(pm_chat.turn(home, B, "t10"))
    allow(home, B, run={p: grant()})
    refused(pm_chat.turn(home, B, "t10", p))
    execute.assert_not_called()
    dispatch.assert_not_called()
    assert snapshot(home / "runner") == before


def order_row(home, attempt):
    path = home / "runner/.orders"
    assert path.is_file()
    with closing(sqlite3.connect(path)) as db:
        frozen, mode, denied = db.execute(
            "SELECT frozen,mode,denied FROM orders WHERE id=?", (attempt,)).fetchone()
    return json.loads(frozen), mode, denied


@pytest.mark.parametrize("late", [False, True])
def test_live_revocation(home, isolated, monkeypatch, late):
    p = new(home)
    approval = grant()
    allow(home, B, [p], {p: approval})
    assert pm_chat.turn(home, B, "continue", p)["case"] == p
    execute, dispatch = entry.execute, formal.dispatch

    def before_execute(*args, **kwargs):
        allow(home, B, [p])
        return execute(*args, **kwargs)

    def after_dispatch(*args, **kwargs):
        result = dispatch(*args, **kwargs)
        allow(home, B, run={p: approval})
        return result

    with monkeypatch.context() as patch:
        spy = Mock(side_effect=after_dispatch if late else dispatch)
        patch.setattr(formal, "dispatch", spy)
        if not late:
            patch.setattr(entry, "execute", before_execute)
        refused(pm_chat.turn(home, B, "t10"), ("hold",))
        assert spy.call_count == int(late)
    assert (home / "runner/audit-1/result.json").exists() == late
    assert order_row(home, "audit-1")[2] == 1
    allow(home, B, [p], {p: approval})
    refused(pm_chat.turn(home, B, "t10"), ("hold",))
    allow(home, B, [p], {p: grant("audit-2")})
    row = pm_chat.turn(home, B, "t10")
    assert (row["status"], row["attempt_id"]) == ("completed", "audit-2")


@pytest.mark.parametrize("verdict", ["pass", "fail"])
def test_real_collection(home, repository, isolated, monkeypatch, verdict):
    repo, revision, _ = repository
    if verdict == "fail":
        (repo / "pytest.ini").write_bytes(b"[pytest]\npython_files = test_*.py\n")
        git(repo, "add", ".")
        revision = commit(repo)
        provision(home, dict(repo=str(repo), revision=revision, access={}))
    before = snapshot(repo / "tests")
    p = new(home)
    approval = grant()
    allow(home, A, run={p: approval})
    audit = intercept(monkeypatch, "run_t10")
    row = pm_chat.turn(home, A, "t10")
    assert (row["status"], row["case"], row["revision"], row["attempt_id"],
            row["provenance"], row["verdict"]) == (
        "completed", p, revision, "audit-1", "deterministic", verdict)
    assert not any(row.get(k) for k in ("accepted", "pm_accepted", "pm_acceptance"))
    out = home / "runner/audit-1"
    audit.assert_called_once_with(repo, revision, out)
    plan = dict(project=p, revision=revision, attempt_id="audit-1",
                version="9.11", view="T10", files={})
    expected = dict(plan=plan, runner="pm_fixed_review", artifacts={},
                    checklist_sha256=digest(b'{"T10":"collection"}'),
                    expires_at=approval["expires"])
    assert order_row(home, "audit-1") == (expected, "deterministic", 0)
    manifest = load(out / "manifest.json")
    assert manifest["revision"] == revision
    assert manifest["files"] == {MCP: digest((repo / MCP).read_bytes())}
    report = load(out / "result.json")
    assert report == load(out / "audit/report.json")
    assert bool(report["missing"]) == (verdict == "fail")
    assert snapshot(repo / "tests") == before
    assert git(repo, "status", "--porcelain", "--ignored") == ""
    q = new(home, "beta")
    assert not pm_chat.turn(home, A, "continue", q).get("last_attempt")
    last = pm_chat.turn(home, A, "continue", p)["last_attempt"]
    assert (last["attempt_id"], last["verdict"]) == ("audit-1", verdict)


def test_frozen_replay(home, monkeypatch):
    p = new(home)
    approval = grant()
    allow(home, A, run={p: approval})
    assert direct_turn(home, A, "t10")["status"] == "completed"
    original = order_row(home, "audit-1")
    audit = intercept(monkeypatch, "run_t10")
    row = pm_chat.turn(home, A, "t10")
    assert (row["status"], row["attempt_id"], row["verdict"]) == (
        "completed", "audit-1", "pass")
    allow(home, A)
    with monkeypatch.context() as patch:
        execute = Mock(wraps=entry.execute)
        patch.setattr(entry, "execute", execute)
        refused(pm_chat.turn(home, A, "t10"))
        execute.assert_not_called()
    allow(home, A, run={p: dict(approval, expires=approval["expires"] + 10)})
    refused(pm_chat.turn(home, A, "t10"))
    assert order_row(home, "audit-1") == original
    allow(home, A, run={p: approval})
    (home / "runner/audit-1/result.json").write_bytes(b"{}")
    refused(pm_chat.turn(home, A, "t10"), ("hold",))
    audit.assert_not_called()


@pytest.mark.parametrize("location", ["same", "inside", "parent"])
def test_overlap(repository, location):
    repo, revision, _ = repository
    home = {"same": repo, "inside": repo / "private", "parent": repo.parent}[location]
    provision(home, dict(repo=str(repo), revision=revision, access={}))
    before = snapshot(repo.parent)
    refused(pm_chat.turn(home, A, "new", scope="alpha"))
    assert snapshot(repo.parent) == before


def test_missing_policy(repository):
    repo, _, home = repository
    home.mkdir(mode=0o700)
    before = snapshot(repo.parent)
    refused(pm_chat.turn(home, A, "new", scope="alpha"))
    assert snapshot(repo.parent) == before


def test_redirected_home(home):
    alias = home.parent / "redirect"
    try:
        alias.symlink_to(home, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"directory symlink unavailable: {exc}")
    before = snapshot(home)
    refused(pm_chat.turn(alias, A, "new", scope="alpha"))
    assert snapshot(home) == before


def test_repository_binding(home, repository, isolated, monkeypatch):
    repo, revision, _ = repository
    p = new(home)
    other = repo.parent / "other"
    git(repo, "clone", "--quiet", "--no-local", str(repo), str(other))
    assert git(other, "rev-parse", "HEAD") == revision
    allow(home, A, run={p: grant()})
    provision(home, dict(load(home / "policy.json"), repo=str(other)))
    execute = Mock(wraps=entry.execute)
    monkeypatch.setattr(entry, "execute", execute)
    refused(pm_chat.turn(home, A, "continue", p))
    refused(pm_chat.turn(home, A, "t10", p))
    execute.assert_not_called()


def test_revision_binding(home, repository, isolated, monkeypatch):
    repo, _, _ = repository
    p = new(home)
    (repo / "second.txt").write_text("second\n", encoding="utf-8")
    git(repo, "add", ".")
    revision = commit(repo)
    allow(home, A, run={p: grant()})
    provision(home, dict(load(home / "policy.json"), revision=revision))
    execute = Mock(wraps=entry.execute)
    monkeypatch.setattr(entry, "execute", execute)
    refused(pm_chat.turn(home, A, "continue", p))
    refused(pm_chat.turn(home, A, "t10", p))
    execute.assert_not_called()
