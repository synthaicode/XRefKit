"""Offline boundary tests for the frozen PM review order."""

from copy import deepcopy
from importlib import import_module
import json
import socket
import subprocess
import sys
import time
from types import ModuleType, SimpleNamespace

import pytest

import tools
from tools import pm_coverage, pm_fixed_review as fixed
from test_pm_fixed_review import digest, forbidden, stage


def prepare(tmp_path, view="T01"):
    plan, root, state = stage(tmp_path, view)
    state.mkdir(mode=0o700)
    if view == "T10":
        plan["files"] = {}
        conditions = {"T10": "collection"}
    else:
        conditions = fixed._DESIGN if view == "D" else pm_coverage.conditions(view)
    raw = json.dumps(conditions, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    artifacts = {
        role: dict(file, id=f"id-{role}", version="v1",
                   stage="submitted" if role in ("design", "tests") else "approved")
        for role, file in plan["files"].items()
    }
    return state, dict(plan=plan, runner="pm_fixed_review", checklist_sha256=digest(raw.encode()),
                       expires_at=200.5, artifacts=artifacts), root


@pytest.fixture
def runner(monkeypatch):
    for obj, name in [(socket, "getaddrinfo"), (socket, "create_connection"),
                      (socket.socket, "connect"), (socket.socket, "connect_ex"),
                      (subprocess, "Popen")]:
        monkeypatch.setattr(obj, name, forbidden)
    stub = ModuleType("tools.pm_formal_runner")
    env = SimpleNamespace(now=100, calls=[], overrides={}, omit=None)
    monkeypatch.setattr(time, "time", lambda: env.now)

    def dispatch(state, plan, root, *, options, invoke):
        env.calls.append((state, deepcopy(plan), root, options, invoke))
        provenance = "offline-injected" if invoke is not None else "live-podman"
        if plan["view"] == "T10":
            provenance = "deterministic"
        env.result = {key: plan[key] for key in ("attempt_id", "project", "revision", "view")}
        env.result.update(status="completed", provenance=provenance, verdict="pass")
        env.result.update(env.overrides)
        if env.omit is not None:
            del env.result[env.omit]
        return deepcopy(env.result)

    stub.dispatch = dispatch
    monkeypatch.setitem(sys.modules, stub.__name__, stub)
    monkeypatch.setattr(tools, "pm_formal_runner", stub, raising=False)

    def restart():
        sys.modules.pop("tools.pm_runner_entry", None)
        vars(tools).pop("pm_runner_entry", None)
        env.entry = import_module("tools.pm_runner_entry")

    # Register both import slots for restoration even if initially absent.
    monkeypatch.setitem(sys.modules, "tools.pm_runner_entry", None)
    monkeypatch.setattr(tools, "pm_runner_entry", None, raising=False)
    env.restart = restart
    restart()
    return env


def allow(order):
    return True


def held(result):
    assert result["status"] == "hold" and result["verdict"] is None


def test_usage(runner):
    doc = runner.entry.__doc__ or ""
    assert ("execute" in doc and "authorize" in doc) or ("pm_runner_entry" in doc and "--" in doc)


@pytest.mark.parametrize("view,invoke", [
    ("D", forbidden), *((f"T{i:02}", forbidden) for i in range(1, 10)),
    ("T01", None), ("T10", None),
])
def test_candidate_and_replay(tmp_path, runner, view, invoke):
    state, order, root = prepare(tmp_path, view)
    original = deepcopy(order)
    options = None if view == "T10" else object()
    seen = []
    copies = []

    def authorize(copy):
        copies.append(copy)
        seen.append((len(runner.calls), deepcopy(copy)))
        copy["plan"]["attempt_id"] = "changed"
        for artifact in copy["artifacts"].values():
            artifact["version"] = "changed"
        for file in copy["plan"]["files"].values():
            file["path"] = "changed"
        return True

    for i in range(2):
        result = runner.entry.execute(state, order, root, options=options, invoke=invoke,
                                      authorize=authorize)
        assert order == original
        assert len({id(c) for c in copies}) == 2 * (i + 1)
        assert seen == [(i, original), (i + 1, original)]
        seen.clear()
        assert runner.calls == [(state, original["plan"], root, options, invoke)] * (i + 1)
        assert runner.result.items() <= result.items()
        assert not any(result.get(k) for k in ("accepted", "pm_accepted", "pm_acceptance"))


def test_dispatch_hold(tmp_path, runner):
    args = prepare(tmp_path)
    runner.overrides.update(status="hold", verdict=None)
    held(runner.entry.execute(*args, authorize=allow))
    assert runner.calls == [(args[0], args[1]["plan"], args[2], None, None)]


@pytest.mark.parametrize("field,other", [
    ("attempt_id", "try-2"), ("project", "another"), ("revision", "cd" * 20),
    ("view", "T02"),
])
@pytest.mark.parametrize("missing", [True, False], ids=["missing", "mismatch"])
def test_unbound_identity(tmp_path, runner, field, other, missing):
    args = prepare(tmp_path)
    if missing:
        runner.omit = field
    else:
        runner.overrides[field] = other
    held(runner.entry.execute(*args, authorize=allow))
    assert len(runner.calls) == 1


@pytest.mark.parametrize("view,invoke,wrong", [
    ("T01", None, "offline-injected"),
    ("T01", forbidden, "live-podman"),
    ("T10", None, "live-podman"),
])
@pytest.mark.parametrize("case", ["missing", "mismatch", "offline"])
def test_unbound_provenance(tmp_path, runner, view, invoke, wrong, case):
    args = prepare(tmp_path, view)
    if case == "missing":
        runner.omit = "provenance"
    else:
        runner.overrides["provenance"] = wrong if case == "mismatch" else "offline"
    held(runner.entry.execute(*args, invoke=invoke, authorize=allow))
    assert len(runner.calls) == 1


@pytest.mark.parametrize("options,invoke", [(object(), None), (None, forbidden)])
def test_t10_rejects_runner_inputs(tmp_path, runner, options, invoke):
    args = prepare(tmp_path, "T10")
    with pytest.raises(ValueError):
        runner.entry.execute(*args, options=options, invoke=invoke, authorize=allow)
    assert not runner.calls


@pytest.mark.parametrize("path,value", [
    *((key, None) for key in "plan runner checklist_sha256 expires_at artifacts".split()),
    *((f"plan.{key}", None) for key in "project revision attempt_id version view files".split()),
    *((f"plan.files.tests.{key}", None) for key in ("path", "sha256")),
    *((f"artifacts.tests.{key}", None) for key in "id version sha256 path stage".split()),
    ("extra", 1), ("plan.extra", 1), ("plan.files.tests.extra", 1),
    ("artifacts.tests.extra", 1), ("runner", "other"), ("checklist_sha256", "0" * 64),
    ("plan.project", " "), ("plan.revision", "A" * 40), ("plan.attempt_id", "../try"),
    ("plan.version", "9.10"), ("plan.view", "T1"), ("artifacts.tests", None),
    ("artifacts.extra", {}), ("artifacts.tests.id", "id-requirement"),
    ("artifacts.tests.id", " "), ("artifacts.tests.version", "\t"),
    ("artifacts.tests.path", "other.py"), ("artifacts.tests.sha256", "0" * 64),
    ("artifacts.tests.stage", "approved"), ("artifacts.requirement.stage", "submitted"),
    *(("expires_at", v) for v in (True, False, 0, -1, float("nan"), float("inf"), -float("inf"))),
])
def test_invalid_order(tmp_path, runner, path, value):
    state, order, root = prepare(tmp_path)
    *parents, key = path.split(".")
    target = order
    for parent in parents:
        target = target[parent]
    if value is None:
        del target[key]
    else:
        target[key] = value
    with pytest.raises(ValueError):
        runner.entry.execute(state, order, root, authorize=allow)
    assert not runner.calls


@pytest.mark.parametrize("view,case", [
    ("D", "stage"), ("D", "missing"), ("T01", "missing"), ("T10", "extra"),
    ("T01", "sha256"), ("T01", "path"), ("T10", "missing_files"),
])
def test_invalid_selections(tmp_path, runner, view, case):
    state, order, root = prepare(tmp_path, view)
    files, artifacts = order["plan"]["files"], order["artifacts"]
    role = "design" if view == "D" else "tests"
    if case == "extra":
        path = "nested/tests.py"
        files[role] = dict(path=path, sha256=digest((root / path).read_bytes()))
        artifacts[role] = dict(files[role], id="t", version="v1", stage="submitted")
    elif case == "missing_files":
        del order["plan"]["files"]
    elif case == "stage":
        artifacts[role]["stage"] = "approved"
    elif case == "missing":
        del files[role], artifacts[role]
    else:
        files[role][case] = artifacts[role][case] = "../invalid.py" if case == "path" else "bad"
    with pytest.raises(ValueError):
        runner.entry.execute(state, order, root, authorize=allow)
    assert not runner.calls


@pytest.mark.parametrize("replay", [False, True])
@pytest.mark.parametrize("phase", [0, 1], ids=["entry", "publication"])
@pytest.mark.parametrize("failure", [False, 1, "error", "equal", "past"])
def test_denial_survives_restart(tmp_path, runner, replay, phase, failure):
    args = prepare(tmp_path)
    original = deepcopy(args[1])
    if replay:
        assert runner.entry.execute(*args, authorize=allow)["status"] == "completed"
        runner.restart()
        runner.calls.clear()
    checks = []

    def authorize(order):
        checks.append((len(runner.calls), deepcopy(order)))
        if len(checks) == 1 and phase:
            return True
        if failure == "error":
            raise RuntimeError("authorization unavailable")
        if failure in ("equal", "past"):
            runner.now = original["expires_at"] + (failure == "past")
            return True
        return failure

    held(runner.entry.execute(*args, authorize=authorize))
    assert checks == [(i, original) for i in range(phase + 1)]
    assert len(runner.calls) == phase
    runner.now = 100
    runner.restart()
    held(runner.entry.execute(args[0], original, args[2], authorize=allow))


@pytest.mark.parametrize("key", ["id", "version", "expires_at"])
def test_frozen_metadata(tmp_path, runner, key):
    state, order, root = prepare(tmp_path)
    changed = deepcopy(order)
    if key == "expires_at":
        changed[key] += 1
    else:
        changed["artifacts"]["tests"][key] += "-new"
    assert runner.entry.execute(state, order, root, authorize=allow)["status"] == "completed"
    runner.restart()
    with pytest.raises(ValueError):
        runner.entry.execute(state, changed, root, authorize=allow)
    assert len(runner.calls) == 1
