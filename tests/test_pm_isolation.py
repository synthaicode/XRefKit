"""Formal review isolation contracts. Only synthetic local work may run."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from importlib import reload
import json
from pathlib import Path
import shutil
import socket
import subprocess
import sys
from threading import Barrier
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from test_pm_fixed_review import (
    AUDIT, digest, finish, forbidden, load, production, repository, sources,
)
from test_pm_formal_runner import CHILD, live, restart
from test_pm_gateway_manager import REVIEW, design_plan, lab, manager, save
from test_pm_runner_entry import allow, held, prepare
from tools import pm_coverage, pm_fixed_review as fixed, pm_formal_runner as formal
from tools import pm_isolation, pm_review_podman as podman, pm_runner_entry as entry


WARNING = "最低限の作業領域分離。領域外へのアクセス制限なし"
STRONG = ["source_readonly", "executor_hidden", "no_network", "guest_os"]
METHODS = ["workspace", "podman"]
HELPER = """
import sys
from pathlib import Path
mode, payload, literal = sys.argv[1:]
assert literal == 'one argument & $HOME *'
assert Path('work').is_dir() and Path('input').is_dir()
assert Path('request.json').is_file() and Path('output').is_dir()
result = Path('output/result.json')
assert not result.exists()
Path('work/scratch').write_text('private')
if mode == 'link':
    result.symlink_to(payload)
elif mode != 'missing':
    result.write_bytes(payload.encode())
"""


def policy(*requires, method="auto", role="reviewer"):
    return dict(role=role, requires=list(requires or ("workspace",)), method=method)


def host(payload="", mode="write", **changes):
    command = [sys.executable, "-I", "-c", HELPER, mode, payload, "one argument & $HOME *"]
    return dict(dict(priority=METHODS.copy(), allowed=METHODS.copy(), method="auto",
                     workspace_command=command), **changes)


def choose(plan, env, observed, expected, reason=None):
    original = deepcopy((plan, env, observed))
    result = pm_isolation.select(plan, env, observed)
    assert result == pm_isolation.select(plan, env, observed)
    assert (plan, env, observed) == original
    assert result["selected"] == expected
    assert {"warning", "reasons"} <= result.keys()
    if expected == "workspace":
        assert result["warning"] == WARNING
    if expected is None:
        assert result["reasons"]
    if reason:
        assert reason in json.dumps(result["reasons"], ensure_ascii=False)


@pytest.mark.parametrize("pin,override,priority,allowed,expected", [
    ("auto", "auto", METHODS, METHODS, "workspace"),
    ("auto", None, METHODS[::-1], METHODS, "podman"),
    ("auto", "auto", ["podman"], ["podman"], "podman"),
    ("podman", "auto", METHODS, METHODS, "podman"),
    ("workspace", "workspace", METHODS[::-1], METHODS, "workspace"),
    ("auto", "podman", METHODS, METHODS, "podman"),
    ("auto", "workspace", METHODS[::-1], METHODS, "workspace"),
    ("podman", "workspace", METHODS, METHODS, None),
    ("workspace", "podman", METHODS, METHODS, None),
    ("podman", "auto", ["workspace"], ["workspace"], None),
])
def test_precedence(pin, override, priority, allowed, expected):
    env = host(priority=priority.copy(), allowed=allowed.copy(), method=override)
    if override is None:
        del env["method"]
    choose(policy(method=pin, role="audit_2"), env,
           {m: {"workspace": True} for m in METHODS}, expected)


@pytest.mark.parametrize("method", METHODS)
def test_unavailable_pin(method):
    other = next(m for m in METHODS if m != method)
    observed = {other: {"workspace": True}}
    choose(policy(method=method), host(), observed, None, method)
    choose(policy(), host(method=method), observed, None, method)
    choose(policy(), host(), observed, other)
    choose(policy(), host(), {}, None)


def test_auto_skips_unverified_first_candidate():
    env = host()
    for value in (False, None):
        choose(policy(), env, {"workspace": {"workspace": value},
                               "podman": {"workspace": True}}, "podman")


@pytest.mark.parametrize("key", ["workspace", *STRONG])
def test_all_required_observations_must_be_true(key):
    required = ["workspace", *STRONG]
    good = dict.fromkeys(required, True)
    choose(policy(*required), host(), {"workspace": good, "podman": good}, "podman")
    for value in (False, None, "missing"):
        evidence = good.copy()
        if value == "missing":
            del evidence[key]
        else:
            evidence[key] = value
        choose(policy(*required), host(), {"podman": evidence}, None, key)
        if key == "workspace":
            choose(policy(), host(), {"workspace": evidence}, None, key)
        else:
            choose(policy(key), host(), {"workspace": good}, None, key)
            choose(policy(key), host(), {"podman": good}, "podman")


@pytest.mark.parametrize("change", [
    dict(role="../outside"), dict(role=""), dict(requires=[]),
    dict(requires=["unrecognized"]), dict(method="docker"), dict(method="hyper-v"),
])
def test_invalid_policy_cannot_select(change):
    choose(dict(policy(), **change), host(), {"workspace": {"workspace": True}}, None)


@pytest.fixture(autouse=True)
def local(monkeypatch):
    for obj, name in ((socket, "getaddrinfo"), (socket, "create_connection"),
                      (socket.socket, "connect"), (socket.socket, "connect_ex"),
                      (podman, "_podman"), (podman, "_step"), (podman, "_preflight")):
        monkeypatch.setattr(obj, name, forbidden)
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")
    popen = subprocess.Popen
    run = SimpleNamespace(cwds=[], barrier=None, unknown=False)

    def guarded(args, *a, **kw):
        if kw.get("shell") or not isinstance(args, (list, tuple)) or kw.get("executable"):
            forbidden()
        argv = list(map(str, args))
        if Path(argv[0]).stem.lower() == "git":
            return popen(args, *a, **kw)
        if Path(argv[0]) != Path(sys.executable):
            forbidden()
        if argv[1:3] == ["-c", CHILD] or argv[1] == str(AUDIT):
            return popen(args, *a, **kw)
        if argv[1:4] != ["-I", "-c", HELPER]:
            forbidden()
        cwd = Path(kw["cwd"]).resolve()
        run.cwds.append(cwd)
        if run.barrier:
            run.barrier.wait(timeout=30)
        child = popen(args, *a, **kw)
        if not run.unknown:
            return child
        # Reap a real writer, then simulate loss of its exit evidence.
        with child:
            streams = child.communicate(timeout=30)
            assert child.returncode == 0 and load(cwd / "output/result.json")["op"] == "finish"
        lost = MagicMock(returncode=None, pid=child.pid)
        lost.__enter__.return_value = lost
        lost.communicate.return_value = streams
        lost.wait.return_value = lost.poll.return_value = None
        return lost

    monkeypatch.setattr(subprocess, "Popen", guarded)
    return run


def workspace(tmp_path, view="T01", *statuses):
    state, order, root = prepare(tmp_path, view)
    order.update(isolation=policy(), expires_at=time.time() + 600)
    env = host(json.dumps(finish(order["plan"], *statuses)), method="workspace")
    return (state, order, root), env


def execute(args, env, **kw):
    return entry.execute(*args, environment=env, authorize=kw.pop("authorize", allow), **kw)


def evidence(row, method):
    record = row["isolation"]
    assert record["selected"] == method
    assert "warning" in record and "reasons" in record
    if row["status"] == "hold":
        held(row)
        assert record["reasons"]
    if method == "workspace":
        assert record["warning"] == WARNING
        for item in (row, record):
            assert not any(item.get(k) for k in (
                "independent", "independent_review", "accepted", "pm_accepted", "pm_acceptance"))
    return record


@pytest.mark.parametrize("view", ["D", *(f"T{i:02}" for i in range(1, 10))])
def test_workspace_review(tmp_path, local, monkeypatch, capsys, view):
    args, env = workspace(tmp_path, view)
    state, order, root = args
    plan = order["plan"]
    original = deepcopy(order)
    blobs, lines = fixed._inputs(plan, root)
    sentinel = state / "unrelated"
    sentinel.write_bytes(b"keep")
    seen = []

    def authorize(copy):
        seen.append((len(local.cwds), deepcopy(copy)))
        copy["isolation"]["role"] = "mutated"
        return True

    def inspect(args, *a, **kw):
        assert WARNING in capsys.readouterr().err
        if list(map(str, args)) != env["workspace_command"]:
            forbidden()
        cwd = Path(kw["cwd"]).resolve()
        assert cwd != root and root not in cwd.parents
        inputs = cwd / "input"
        assert {p.relative_to(inputs).as_posix(): p.read_bytes()
                for p in inputs.rglob("*") if p.is_file()} == blobs
        for name in blobs:
            assert not (inputs / name).samefile(root / name)
        conditions = fixed._DESIGN if view == "D" else pm_coverage.conditions(view)
        task = fixed._TASK if view == "D" else fixed._TASK + fixed._TEST_TASK
        assert load(cwd / "request.json") == dict(task=task, view=view, files=lines,
                                                  conditions=conditions)
        return guarded(args, *a, **kw)

    guarded = subprocess.Popen
    with monkeypatch.context() as patch:
        patch.setattr(subprocess, "Popen", inspect)
        row = execute(args, env, authorize=authorize)
    assert order == original and seen == [(0, original), (1, original)]
    assert (row["status"], row["verdict"], row["provenance"]) == (
        "completed", "pass", "live-workspace")
    for key in ("attempt_id", "project", "revision", "view"):
        assert row[key] == plan[key]
    record = evidence(row, "workspace")
    assert order["isolation"]["role"] == record["role"]
    assert record["requires"] == ["workspace"]
    for key in ("attempt_id", "revision", "version"):
        assert record[key] == plan[key]
    for key in ("exit", "collection", "cleanup"):
        assert record[key] is not None
    cwd, = local.cwds
    assert not cwd.exists() and sentinel.read_bytes() == b"keep"
    assert fixed._inputs(plan, root)[0] == blobs
    assert (root / "private.md").read_bytes() == b"secret"
    out = state / plan["attempt_id"]
    assert sources(out) == blobs
    assert digest((out / "result.json").read_bytes()) == row["result_sha256"]
    assert formal.recover(state, plan["attempt_id"])["isolation"] == record
    assert execute(args, env)["isolation"] == record and local.cwds == [cwd]
    (out / "result.json").write_bytes(b"{}")
    held(formal.recover(state, plan["attempt_id"]))
    held(execute(args, env))
    assert local.cwds == [cwd]


def test_auto_workspace_without_podman(tmp_path, local, monkeypatch):
    args, env = workspace(tmp_path)
    env.update(method="auto", allowed=["workspace"], priority=["workspace"])
    monkeypatch.setattr(shutil, "which", lambda *a, **kw: None)
    row = execute(args, env)
    assert row["verdict"] == "pass" and len(local.cwds) == 1
    evidence(row, "workspace")


def test_concurrent_roles_and_no_stale_collection(tmp_path, local):
    args, env = workspace(tmp_path, "T01", "unknown")
    state, order, root = args
    other = deepcopy(order)
    other["isolation"]["role"] = "executor"
    other["plan"]["attempt_id"] = "try-2"
    second = (tmp_path / "second", other, root)
    second[0].mkdir(mode=0o700)
    gap = host(json.dumps(finish(other["plan"], "gap")), method="workspace")
    local.barrier = Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(execute, args, env), pool.submit(execute, second, gap)]
        rows = [f.result() for f in futures]
    local.barrier = None
    assert [r["verdict"] for r in rows] == ["unknown", "fail"]
    assert [evidence(r, "workspace")["role"] for r in rows] == ["reviewer", "executor"]
    first, second = local.cwds
    assert first != second and not first.exists() and not second.exists()
    previous = state / "try-1/result.json"
    before = previous.read_bytes()
    order["plan"]["attempt_id"] = "try-3"
    held(execute(args, host(mode="missing", method="workspace")))
    assert previous.read_bytes() == before
    assert len(set(local.cwds)) >= 3


@pytest.mark.parametrize("condition", STRONG)
def test_insufficient_workspace_holds_before_launch(tmp_path, local, condition):
    args, env = workspace(tmp_path)
    args[1]["isolation"]["requires"].append(condition)
    row = execute(args, env)
    held(row)
    record = evidence(row, None)
    assert condition in json.dumps(record["reasons"]) and not local.cwds


def reject(args, env):
    try:
        row = execute(args, env)
    except ValueError:
        return
    held(row)


@pytest.mark.parametrize("fault", [
    "relative", "timeout", "host_claim", "order_claim", "conflict",
    "checklist", "stage", "digest", "traversal", "link",
])
def test_rejected_before_spawn(tmp_path, local, fault):
    args, env = workspace(tmp_path)
    _, order, root = args
    artifact = order["artifacts"]["tests"]
    target = root / artifact["path"]
    if fault == "relative":
        env["workspace_command"][0] = Path(sys.executable).name
    elif fault == "timeout":
        env["workspace_timeout"] = 0
    elif fault.endswith("_claim"):
        order["isolation"]["requires"].append("executor_hidden")
        destination = env if fault == "host_claim" else order["isolation"]
        destination["observations"] = {"workspace": dict(workspace=True, executor_hidden=True)}
    elif fault == "conflict":
        order["isolation"]["method"] = "podman"
    elif fault == "checklist":
        order["checklist_sha256"] = "0" * 64
    elif fault == "stage":
        artifact["stage"] = "approved"
    elif fault == "digest":
        target.write_bytes(b"changed")
    else:
        outside = tmp_path / "outside.py"
        target.replace(outside)
        if fault == "traversal":
            order["plan"]["files"]["tests"]["path"] = artifact["path"] = "../outside.py"
        else:
            link(target, outside)
    reject(args, env)
    assert not local.cwds


def link(path, target):
    try:
        path.symlink_to(target)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"file symlinks unavailable: {exc}")


@pytest.mark.parametrize("fault", ["malformed", "checklist", "claim", "link"])
def test_untrusted_result(tmp_path, local, fault):
    args, env = workspace(tmp_path)
    response = finish(args[1]["plan"])
    outside = tmp_path / "outside.json"
    original = json.dumps(response).encode()
    outside.write_bytes(original)
    if fault == "link":
        link(tmp_path / "probe", outside)
        env = host(str(outside), mode="link", method="workspace")
    elif fault == "malformed":
        env = host("{", method="workspace")
    else:
        if fault == "claim":
            response["isolation"] = dict(selected="podman", independent=True)
        else:
            response["checks"].pop()
        env = host(json.dumps(response), method="workspace")
    row = execute(args, env)
    held(row)
    evidence(row, "workspace")
    assert local.cwds and outside.read_bytes() == original


@pytest.mark.parametrize("key,value", [
    ("role", "executor"), ("requires", ["workspace", "no_network"]), ("method", "workspace"),
])
def test_frozen_isolation(tmp_path, local, key, value):
    args, env = workspace(tmp_path)
    assert execute(args, env)["verdict"] == "pass"
    args[1]["isolation"][key] = value
    reject(args, env)
    assert len(local.cwds) == 1


@pytest.mark.parametrize("publication", [False, True])
@pytest.mark.parametrize("expire", [False, True])
def test_terminal_authorization(tmp_path, local, monkeypatch, publication, expire):
    args, env = workspace(tmp_path)
    now = time.time()
    calls = []

    def authorize(order):
        calls.append(len(local.cwds))
        if publication and len(calls) == 1:
            return True
        if expire:
            monkeypatch.setattr(time, "time", lambda: order["expires_at"])
        return expire

    held(execute(args, env, authorize=authorize))
    assert calls == ([0, 1] if publication else [0])
    monkeypatch.setattr(time, "time", lambda: now)
    reload(entry)
    held(execute(args, env))
    assert len(local.cwds) == int(publication)


def test_unknown_exit_blocks_valid_output_across_restart(tmp_path, local):
    args, env = workspace(tmp_path)
    state, order, root = args
    local.unknown = True
    env["workspace_timeout"] = 30
    row = execute(args, env)
    held(row)
    record = evidence(row, "workspace")
    recovered, issues = restart("recover", state, order["plan"], root)
    held(recovered)
    assert recovered["isolation"] == record
    incident, = issues
    assert incident["attempt_id"] == order["plan"]["attempt_id"] and incident["reason"]
    local.unknown = False
    held(execute(args, env))
    assert len(local.cwds) == 1


def test_injection_stays_offline(tmp_path, local):
    args, env = workspace(tmp_path)
    del args[1]["isolation"]
    row = execute(args, env, invoke=lambda *a, **kw: json.dumps(finish(args[1]["plan"])))
    assert row["verdict"] == "pass" and row["provenance"] == "offline-injected"
    assert row.get("isolation", {}).get("selected") is None and not local.cwds


def test_collection_stays_deterministic(repository, tmp_path, local):
    repo, revision, _ = repository
    state, order, _ = prepare(tmp_path, "T10")
    order["plan"]["revision"] = revision
    order["expires_at"] = time.time() + 600
    row = execute((state, order, repo), host(method="workspace"))
    assert row["verdict"] == "pass" and row["provenance"] == "deterministic"
    assert not local.cwds


@pytest.mark.parametrize("pinned", [False, True])
@pytest.mark.parametrize("outcome", ["success", "timeout", "uncertain", "absent"])
def test_podman_never_downgrades(tmp_path, live, local, monkeypatch, pinned, outcome):
    plan, _, state, options, simulate = live
    args = prepare(tmp_path)
    order = args[1]
    assert order["plan"] == plan
    order["expires_at"] = time.time() + 600
    if pinned:
        order["isolation"] = policy(method="podman")
    env = host(json.dumps(finish(plan)), method="auto" if pinned else "workspace")
    monkeypatch.setattr(shutil, "which", lambda name, *a, **kw:
                        None if outcome == "absent" else sys.executable)
    monkeypatch.setattr(podman, "_rootless", lambda: outcome != "absent")
    if outcome == "absent":
        def missing(record):
            record.update(stage="info", cleanup_required=False, status="startup_failed",
                          error_class="info_os_error")
            return False

        monkeypatch.setattr(podman, "_preflight", missing)
        calls = simulate()
    else:
        calls = simulate("timeout", "success") if outcome == "timeout" else simulate(outcome)
    row = execute(args, env, options=options)
    assert not local.cwds
    if outcome == "absent":
        held(row)
        assert not calls
        if pinned:
            assert row["isolation"]["selected"] in (None, "podman")
            assert row["isolation"]["reasons"]
        return
    if pinned:
        evidence(row, "podman")
    assert row["provenance"] == "live-podman"
    assert [step["attempt_id"] for step in row["steps"]] == calls
    if outcome == "uncertain":
        held(row)
        held(execute(args, env, options=options))
        assert len(calls) == 1 and formal.incidents(state)
    else:
        assert row["verdict"] == "pass" and len(calls) == (2 if outcome == "timeout" else 1)
        assert all(step["cleanup_confirmed"] for step in row["steps"])


def test_podman_reinspects_until_exited(monkeypatch):
    cid = "a" * 64
    states = iter(["running", "exited"])

    def inspect(*args):
        assert args == ("container", "inspect", cid)
        return json.dumps([dict(Id=cid, State=dict(Status=next(states), ExitCode=0))])

    monkeypatch.setattr(podman, "_podman", inspect)
    monkeypatch.setattr(time, "sleep", lambda _: None)
    token = podman._deadline.set(time.monotonic() + 30)
    record = {}
    try:
        podman._inspect_exit(cid, record, poll=True)
    finally:
        podman._deadline.reset(token)
    assert record["inspection_count"] == 2 and record["exit_status"] == "exited"


@pytest.mark.parametrize("valid", [True, False])
def test_managed_design_workspace(lab, manager, local, valid):
    plan = design_plan(lab, None)
    plan["isolation"] = policy(method="workspace")
    response = finish(dict(view="D", files=plan["files"]))
    for check in response["checks"]:
        check["line"] = 1
    env = host(json.dumps(response) if valid else "{", method="workspace")
    save(lab.home / "isolation.json", env)
    grant = lab.grant(action="review_design", plan=plan)
    lab.publish(grant)
    receipt = lab.submit("design", "設計を確認して", dict(REVIEW, action="review_design"))
    summary, = manager.once(lab.home)
    assert local.cwds and summary["run"] == receipt["run"]
    for row in (summary, manager.result(lab.home, grant["id"])):
        record = row.get("isolation", row)
        assert record["selected"] == "workspace" and record["warning"] == WARNING
        for item in (row, record):
            assert not any(item.get(k) for k in ("accepted", "independent", "independent_review"))
        if valid:
            assert row["status"] == "completed" and row["verdict"] == "pass"
        else:
            held(row)
    attempt = "audit-" + receipt["run"]
    proof = formal.recover(lab.home / "runner", attempt)
    assert proof["isolation"]["role"] == plan["isolation"]["role"]
    assert proof["isolation"]["warning"] == WARNING
    if valid:
        (lab.home / "runner" / attempt / "result.json").write_bytes(b"{}")
        held(manager.result(lab.home, grant["id"]))
