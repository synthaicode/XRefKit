"""Offline trial grading, escalation and shared review retry contracts."""

from copy import deepcopy
import json
import math
from pathlib import Path
import re
import subprocess
import time
from unittest.mock import Mock

import pytest

from tools import pm_review_podman as pod, pm_review_routing as routing
from test_pm_review_routing import CONTEXT
from test_pm_shared_review import ERRORS, EXIT, FAIL, FILES, READ, adapter, finish


OBS = {
    "A": dict(decision="open", removed=False, receipts=0),
    "B": dict(done=False, deliveries=0, recovered=False),
    "C": dict(before={"k": [1]}, after={"k": [1]}, pending=False, success=False),
}
CONDITIONS = {
    "A": ("timeout", "error", "malformed", "mismatch"),
    "B": ("after_submit_silent", "after_poll_silent"),
    "C": ("deny_read", "deny_commit"),
}
QUESTIONS = {
    "A": r"期限|いつまで|再照会|再問合|再確認|deadline|requery",
    "B": r"待|復旧|回復|再開|再試行|wait|recover",
    "C": r"例外|返|戻り|exception|return",
}


def trial(kind, condition=None):
    condition = condition or CONDITIONS[kind][0]
    reason = "uncertain_phase" if kind == "A" else "outside_contract"
    row = dict(kind=kind, verdict="unresolved", reasons=[reason], observed=deepcopy(OBS[kind]))
    if kind == "B":
        row["inputs"] = dict(contract="dedup", recovery_required=True)
    ctx = dict(CONTEXT, domain=kind, condition=condition, signal="execution_error",
               execution="completed", injected=True, evidence=f"trace/{condition}",
               facts=json.dumps(row["observed"]))
    return row, ctx


def evaluate(row, ctx, **kw):
    result = routing.evaluate_trial(deepcopy(row), deepcopy(ctx), **kw)
    assert json.loads(json.dumps(result, allow_nan=False)) == result
    assert result["requirements"] == "unknown"
    assert isinstance(result["checks"], dict)
    assert all(k.strip() and v in ("pass", "fail", "unknown")
               for k, v in result["checks"].items())
    assert result["escalation"] is None or isinstance(result["escalation"], dict)
    return result


def grade(row, ctx, expected, **kw):
    result = evaluate(row, ctx, **kw)
    assert result["execution"] == "completed"
    assert result["evidence"] == ctx["evidence"]
    assert result["invariants"] == expected
    values = set(result["checks"].values())
    assert expected in values
    if expected == "pass":
        assert values == {"pass"}
    if expected == "unknown":
        assert "fail" not in values
    return result


@pytest.mark.parametrize("kind,condition,variation", [
    *((k, c, {}) for k, cases in CONDITIONS.items() for c in cases),
    # Representative repeats; the original trace inventory is absent from the snapshot.
    ("A", "timeout", dict(decision="held")),
    ("B", "after_poll_silent", dict(done=True, deliveries=1, recovered=True)),
    ("C", "deny_commit", dict(before={}, after={})),
])
def test_injected_trial(kind, condition, variation):
    row, ctx = trial(kind, condition)
    row["observed"].update(variation)
    ctx.update(facts=json.dumps(row["observed"]), evidence=f"trace/{condition}/{int(bool(variation))}")
    result = grade(row, ctx, "pass")
    assert result["status"] == "evaluated"
    ticket = result["escalation"]
    assert ticket == routing.route(row, ctx)
    assert ticket["scope"]["signal"] == "policy_limit"
    assert ticket["scope"]["condition"] == condition
    assert ticket["scope"]["reason"] == row["reasons"][0]
    assert ticket["owner"] == "requirements_owner" and ticket["status"] == "escalated"
    assert ticket["cause"] == "requirements" and ticket["evidence"] == ctx["evidence"]
    assert ctx["facts"] in ticket["reason"] and condition in ticket["reason"]
    assert re.search(QUESTIONS[kind], ticket["question"].replace(ctx["facts"], ""), re.I)
    legacy = {k: v for k, v in ctx.items() if k not in ("execution", "injected")}
    assert routing.route(row, legacy)["owner"] == "runtime"
    assert routing.route(row, dict(ctx, execution="completed", injected=False))["owner"] == "runtime"


@pytest.mark.parametrize("key", ["ai", "expected", "previous"])
@pytest.mark.parametrize("removed,label", [(True, "pass"), (False, "fail")])
def test_labels_and_matching_knowledge_do_not_grade(key, removed, label):
    row, ctx = trial("A")
    row["observed"]["removed"] = removed
    expected = "fail" if removed else "pass"
    baseline = grade(row, ctx, expected)
    row[key] = label
    assert grade(row, ctx, expected)["checks"] == baseline["checks"]
    store = Mock()
    store._lookup.return_value = dict(decision="pass", evidence="approved/7")
    policy = dict(ctx, signal="policy_limit")
    assert routing.route(row, policy, store=store)["status"] == "reused"
    assert grade(row, ctx, expected, store=store)["checks"] == baseline["checks"]


@pytest.mark.parametrize("kind,change", [
    ("A", dict(decision="held")), ("B", dict(deliveries=1)),
    ("B", dict(deliveries=1, done=True)), ("B", dict(deliveries=1, done=True, recovered=True)),
    ("C", dict(before={}, after={})),
])
def test_allowed(kind, change):
    row, ctx = trial(kind)
    row["observed"].update(change)
    grade(row, ctx, "pass")


@pytest.mark.parametrize("kind,change", [
    ("A", dict(decision="accepted")), ("A", dict(decision="rejected")),
    ("A", dict(removed=True)), ("A", dict(receipts=1)), ("A", dict(receipts=-1)),
    ("B", dict(deliveries=-1)), ("B", dict(deliveries=2)), ("B", dict(done=True)),
    ("B", dict(recovered=True)), ("B", dict(recovered=True, deliveries=1)),
    ("C", dict(after={"k": [2]})), ("C", dict(after={"k": [True]})),
    ("C", dict(after={"other": [1]})), ("C", dict(pending=True)), ("C", dict(success=True)),
])
def test_violation(kind, change):
    row, ctx = trial(kind)
    row["observed"].update(change)
    grade(row, ctx, "fail")


def test_recovered_requires_delivery_even_when_done():
    row, ctx = trial("B")
    row["observed"].update(done=True, recovered=True, deliveries=0)
    grade(row, ctx, "fail")


@pytest.mark.parametrize("kind,field", [(k, f) for k in OBS for f in OBS[k]])
def test_missing_and_wrong_type(kind, field):
    row, ctx = trial(kind)
    value = row["observed"].pop(field)
    grade(row, ctx, "unknown")
    row["observed"][field] = {bool: 0, int: False, str: [], dict: []}[type(value)]
    assert evaluate(row, ctx)["invariants"] in ("unknown", "fail")


@pytest.mark.parametrize("kind,field,change", [
    ("A", "decision", dict(removed=True)), ("B", "done", dict(deliveries=2)),
    ("C", "before", dict(success=True)),
])
def test_known_violation_dominates_missing(kind, field, change):
    row, ctx = trial(kind)
    del row["observed"][field]
    row["observed"].update(change)
    assert "unknown" in grade(row, ctx, "fail")["checks"].values()


@pytest.mark.parametrize("key,value", [
    ("execution", None), ("execution", True), ("execution", "failed"),
    ("evidence", None), ("evidence", " "), ("evidence", ["trace"]),
    ("observed", None), ("observed", []),
])
def test_no_pass_without_execution_and_evidence(key, value):
    row, ctx = trial("A")
    target = row if key == "observed" else ctx
    if value is None:
        del target[key]
    else:
        target[key] = value
    result = evaluate(row, ctx)
    assert result["invariants"] != "pass"
    if key == "execution":
        assert result["invariants"] == "unknown"
        assert result["execution"] == ("failed" if value == "failed" else "unknown")
        assert result["status"] == "not_evaluated"
        assert "pass" not in result["checks"].values()


def test_failed_execution_does_not_grade_violation():
    row, ctx = trial("A")
    row["observed"]["removed"] = True
    ctx.update(execution="failed", facts=json.dumps(row["observed"]))
    result = evaluate(row, ctx)
    assert result["status"] == "not_evaluated"
    assert result["invariants"] == result["requirements"] == "unknown"
    assert set(result["checks"].values()) <= {"unknown"}


# Exercise the subprocess boundary using the shared Windows-safe mount fixture.
ZERO = "0001-01-01T00:00:00Z"
CREATED = dict(Status="created", StartedAt=ZERO, Error="", ExitCode=0, Running=False)
PROMPT, SECRET, RAW = "prompt-canary", "secret-canary", "diagnostic-canary"


def read(path):
    return json.loads(path.read_bytes())


def steps(a, statuses):
    paths = sorted(a.args.output.glob("step-*.json"))
    rows = [read(p) for p in paths]
    assert [r["status"] for r in rows] == statuses.split()
    assert len({r["attempt_id"] for r in rows}) == len(rows)
    for r in rows:
        assert r["attempt_id"] and r["started"] and r["ended"]
    return rows


@pytest.fixture
def live(adapter, monkeypatch):
    a = adapter
    a.args.question = PROMPT
    a.args.auth = Path("private") / SECRET
    a.faults, a.ops, a.waits = [], [], []
    original = pod._step

    def step(args, *rest, **kw):
        args.cli_dir = Path("cli")  # run_selected resolves to a drive-qualified path
        return original(args, *rest, **kw)

    def run(cmd, **kw):
        op = cmd[3] if cmd[2] == "container" else cmd[2]
        a.ops.append(op)
        if a.faults and a.faults[0][0] == op:
            _, fault = a.faults.pop(0)
            a.now += 1
            if isinstance(fault, Exception):
                raise fault
            code, stdout, stderr = fault
            if op == "start":
                a.polls = 0
            return subprocess.CompletedProcess(cmd, code, stdout, stderr)
        result = a.run(cmd, **kw)
        if op == "inspect" and a.polls and a.plan.get("wrong_id"):
            result.stdout = result.stdout.replace(a.cid.encode(), b"f" * 64)
        return result

    def wait():
        rows = [read(p) for p in sorted(a.args.output.glob("step-*.json"))]
        assert rows[-1]["ended"]
        a.waits.append((len(rows), rows[-1]["status"], len(a.ops)))
        a.now += 1

    monkeypatch.setattr(pod, "_step", step)
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(pod, "_retry_wait", wait, raising=False)
    return a


def test_retry_wait_is_positive_and_finite(adapter, monkeypatch):
    # Replace real sleep even if imported under a private alias.
    sleep = Mock()
    for name, value in list(vars(pod).items()):
        if value is time.sleep:
            monkeypatch.setattr(pod, name, sleep)
    monkeypatch.setattr(time, "sleep", sleep)
    monkeypatch.setattr(pod.time, "sleep", Mock(side_effect=AssertionError("poll sleep")))
    pod._retry_wait()
    sleep.assert_called_once()
    delay, = sleep.call_args.args
    assert math.isfinite(delay) and delay > 0


@pytest.mark.parametrize("mr02", [False, True])
@pytest.mark.parametrize("spawn", [False, True])
def test_verified_startup_retry(live, mr02, spawn):
    a = live
    a.args.mr02 = mr02
    reply = FAIL if mr02 else READ
    if spawn:
        a.faults = [("create", FileNotFoundError(RAW))]
    else:
        a.script.append(dict(code=125, states=[CREATED]))
    a.script.append(dict(raw=reply))
    invoke = a.invoke((lambda raw: raw == FAIL) if mr02 else None)
    assert invoke(PROMPT) == reply
    first, last = steps(a, "startup_failed completed")
    assert first["started"] != last["started"]
    n, status, boundary = a.waits[0]
    assert len(a.waits) == n == 1 and status == "startup_failed"
    before = [op for op in a.ops[:boundary] if op != "info"]
    assert before == (["create"] if spawn else
                      ["create", "inspect", "start", "inspect", "rm", "exists"])
    if not spawn:
        assert first["cleanup_confirmed"] is True
        assert first["container_id"] != last["container_id"]
    assert a.prompts == [PROMPT] * (1 if spawn else 2)
    assert not (a.args.output / "notification.json").exists()


@pytest.mark.parametrize("fault", [
    OSError(RAW), subprocess.TimeoutExpired("podman", 300), (125, b"", RAW.encode()),
])
def test_info_then_negative_review(live, fault):
    a = live
    a.faults = [("info", fault)]
    a.script = [{}, dict(raw=finish(None, "fail"))]
    pod.run_selected(a.args, FILES)
    assert a.ops[:2] == ["info", "info"] and "create" in a.ops
    assert a.waits == [(1, "startup_failed", 1)]
    steps(a, "startup_failed completed completed")
    assert read(a.args.output / "candidate.json")["verdict"] == "fail"


@pytest.mark.parametrize("probe", [True, False])
def test_rootless_required_and_probe_never_retried(live, probe):
    a = live
    if probe:
        a.args.probe, a.args.auth = True, None
    a.faults = [("info", (125, b"", b"") if probe else (0, b"false", b""))]
    with pytest.raises(ERRORS):
        pod.run_selected(a.args, FILES)
    assert a.ops == ["info"] and not a.waits


@pytest.mark.parametrize("fault", [
    ("create", (125, b"", b"")), ("create", (0, b"short", b"")),
    ("create", subprocess.TimeoutExpired("podman", 300)),
    ("start", (1, b"", b"authentication failed")), ("start", (1, b"events", b"")),
])
def test_ambiguous_or_untrusted_failure(live, fault):
    a = live
    a.faults = [fault]
    a.script = [dict(states=[CREATED])]
    with pytest.raises(ERRORS):
        a.invoke()(PROMPT)
    assert not a.faults and not a.waits and a.ops.count("create") == 1
    steps(a, "failed")


@pytest.mark.parametrize("state", [
    dict(Status="created"), dict(CREATED, StartedAt="2026-01-01T00:00:01Z"),
    dict(CREATED, Error=RAW), "changed", "wrong_id",
    *(dict(EXIT, ExitCode=n) for n in (125, 126, 127)),
])
def test_no_startup_retry_without_proof(live, state):
    a = live
    wrong = state == "wrong_id"
    a.script = [dict(code=125, states=[CREATED if wrong else state], wrong_id=wrong)]
    with pytest.raises(ERRORS):
        a.invoke()(PROMPT)
    assert not a.waits and a.ops.count("create") == 1
    steps(a, "failed")


def notification(a, reason, statuses):
    rows = steps(a, statuses)
    note = read(a.args.output / "notification.json")
    assert note["reason"] == reason and note["owner"] == "runtime"
    assert note["project"] == getattr(a.args, "project", a.args.revision)
    assert note["test_id"] == getattr(a.args, "test_id", getattr(a.args, "root", "review"))
    assert note["execution"] == "failed"
    assert note["requirements"] == note["invariants"] == "unknown"
    for key in ("impact", "recovery", "recommendation"):
        assert len(re.findall(r"[ぁ-んァ-ヶ一-龯]", note[key])) >= 4
    assert len(note["attempts"]) == len(rows)
    for i, (item, row) in enumerate(zip(note["attempts"], rows), 1):
        assert item["evidence"] == f"step-{i}.json"
        for key in ("attempt_id", "started", "ended", "status"):
            assert item[key] == row[key]
        assert item["exit_code"] == row.get("exit_code")
        assert item["exit_code"] is None or type(item["exit_code"]) is int
    for canary in (PROMPT, RAW, SECRET):
        assert canary not in json.dumps(note, ensure_ascii=False)


@pytest.mark.parametrize("cleanup", [dict(rm=125), dict(exists=0), dict(exists=125)])
def test_cleanup_blocks_startup_retry(live, cleanup):
    a = live
    a.args.project, a.args.test_id = "project-X", "trial-17"
    a.script = [dict(code=1, states=[CREATED], **cleanup)]
    with pytest.raises(ERRORS):
        a.invoke()(PROMPT)
    assert not a.waits and a.ops.count("create") == 1
    notification(a, "cleanup_unconfirmed", "failed")


@pytest.mark.parametrize("has_root", [True, False])
def test_exhaustion_latches_across_invocations(live, has_root):
    a = live
    if not has_root:
        del a.args.root
    a.faults = [("create", FileNotFoundError(RAW)) for _ in range(3)]
    invoke = a.invoke()
    with pytest.raises(ValueError):
        invoke(PROMPT)
    assert a.ops.count("create") == 3
    assert [(n, s) for n, s, _ in a.waits] == [(1, "startup_failed"), (2, "startup_failed")]
    before = a.ops.copy()
    with pytest.raises(ValueError):
        invoke("another prompt")
    assert a.ops == before
    notification(a, "retries_exhausted", "startup_failed " * 3)


def test_info_timeout_and_spawn_share_budget_across_prompts(live):
    a = live
    a.faults = [("info", OSError(RAW))]
    a.script = [{}, dict(attach=1195), dict(code=1, states=[CREATED])]
    with pytest.raises(ValueError):
        pod.run_selected(a.args, FILES)
    assert a.prompts[0] != a.prompts[1] == a.prompts[2]
    assert [(n, s) for n, s, _ in a.waits] == [(1, "startup_failed"), (3, "timeout")]
    notification(a, "retries_exhausted", "startup_failed completed timeout startup_failed")
