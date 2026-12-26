"""Offline shared reviewer contract, including the real Podman command boundary."""

from contextlib import nullcontext
import hashlib
from itertools import count
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from tools import pm_review_podman as pod
from test_pm_bounded_review import READ, VIEWS, finish


FILES = {"a.py": b"flag = True\n"}
HASHES = {name: hashlib.sha256(data).hexdigest() for name, data in FILES.items()}
FAIL = ' {"mechanism":"fixture","verdict":"fail"}\n'
EXIT = dict(Status="exited", ExitCode=0)
STOP = dict(Status="stopped", ExitCode=0)
PENDING = [STOP, dict(Status="created"), dict(Status="running"), dict(Status="exited")]
ERRORS = (ValueError, RuntimeError, subprocess.TimeoutExpired)


class Adapter:
    now = 5000

    def __init__(self, args):
        self.args = args
        self.script, self.calls, self.prompts, self.timers = [], [], [], []

    def invoke(self, validate=None):
        self.args.output.mkdir()
        return pod.review_invoker(self.args, Path("src"), {"files": HASHES}, validate=validate)

    def timer(self, interval, *args, **kwargs):
        assert interval == 600
        timer = Mock()
        self.timers.append(timer)
        return timer

    def sleep(self, delay):
        assert 0 < delay <= self.deadline - self.now
        self.calls.append(("sleep", self.cid, self.now))
        self.now += delay

    def run(self, cmd, **kwargs):
        assert cmd[:2] == ["podman", "--remote=false"]
        op = cmd[2:]
        code, text = 0, ""
        if op[0] == "info":
            text = "true"
        elif op[0] == "create":
            n = len(self.prompts)
            assert n < len(self.script), "unexpected launch"
            self.plan = self.script[n]
            self.cid = text = f"{n + 1:064x}"
            self.calls.append(("create", self.cid, self.now))
            self.deadline = self.now + 1200
            self.polls = None
            self.mounts = []
            for i, arg in enumerate(op):
                if arg == "--volume":
                    src, dest, mode = op[i + 1].split(":")
                    self.mounts.append(dict(Type="bind", Source=src, Destination=dest, RW=mode == "rw"))
                    if dest == "/output":
                        self.output = Path(src)
                    if dest == "/input/request":
                        self.prompts.append(Path(src).read_bytes().decode())
            self.now += 3
        elif op == ["container", "inspect", self.cid]:
            identity, state = self.cid, {}
            if self.polls is None:
                self.now += 2
            else:
                self.calls.append(("inspect", self.cid, self.now))
                if self.plan.get("bounded"):
                    assert 0 < kwargs["timeout"] <= self.deadline - self.now
                states = self.plan.get("states", [EXIT])
                state = states[min(self.polls, len(states) - 1)]
                self.polls += 1
                assert self.polls < 10000, "poll loop did not advance"
                if self.polls == 1:
                    self.now += self.plan.get("inspect", 0)
                if state == "changed":
                    identity, state = "f" * 64, EXIT
                elif state == "error":
                    code, state = 125, {}
            text = json.dumps([dict(Id=identity, State=state, Mounts=self.mounts, Image=pod.IMAGE)])
        elif op == ["start", "-a", self.cid]:
            self.calls.append(("start", self.cid, self.now))
            self.polls = 0
            if self.plan.get("bounded"):
                assert kwargs["timeout"] == 1195
            self.now += self.plan.get("attach", 0)
            code = self.plan.get("code", 0)
            if not code and not self.args.probe:
                raw = self.plan.get("raw", READ)
                (self.output / "result.json").write_bytes(raw.encode())
                item = dict(type=self.plan.get("item", "agent_message"), text=raw)
                text = "\n".join(map(json.dumps, [
                    dict(type="thread.started"), dict(type="turn.started"),
                    dict(type="item.completed", item=item), dict(type="turn.completed"),
                ]))
        elif op == ["rm", "-f", self.cid]:
            self.calls.append(("rm", self.cid, self.now))
            self.now += self.plan.get("cleanup", 0)
            code = self.plan.get("rm", 0)
        elif op == ["container", "exists", self.cid]:
            self.calls.append(("exists", self.cid, self.now))
            code = self.plan.get("exists", 1)
        else:
            pytest.fail(f"unexpected command {op}")
        return subprocess.CompletedProcess(cmd, code, text.encode(), b"")

    def rows(self, statuses, reason=None):
        out = self.args.output
        rows = [json.loads(p.read_text()) for p in sorted(out.glob("step-*.json"))]
        assert [r["status"] for r in rows] == statuses.split()
        assert len({r["attempt_id"] for r in rows}) == len(rows) == len(self.prompts)
        assert [r["container_id"] for r in rows] == [cid for op, cid, _ in self.calls if op == "create"]
        if reason:
            assert json.loads((out / "notification.json").read_text())["reason"] == reason
        assert not (out / "candidate.json").exists()
        return rows


@pytest.fixture
def adapter(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("cli/bin").mkdir(parents=True)
    Path("cli/bin/codex").write_bytes(b"fixture")
    Path("src").mkdir()
    Path("src/a.py").write_bytes(FILES["a.py"])
    args = SimpleNamespace(output=Path("review"), auth=Path("private/auth"), cli_dir=Path("cli"),
                           probe=False, model="offline", revision="a" * 40, root="src", question="flag?")
    a = Adapter(args)
    # Relative fixture paths keep Linux mount syntax usable on Windows.
    directories = count()

    def temporary(dir):
        path = Path(f"tmp-{next(directories)}")
        path.mkdir()
        return nullcontext(path)

    monkeypatch.setattr(pod, "tempfile", SimpleNamespace(TemporaryDirectory=temporary))
    monkeypatch.setattr(pod, "sys", SimpleNamespace(platform="linux"))
    for name in ("getuid", "geteuid"):
        monkeypatch.setattr(pod.os, name, lambda: 1003, raising=False)
    monkeypatch.setattr(pod, "CLI_SHA", hashlib.sha256(b"fixture").hexdigest())
    monkeypatch.setattr(pod, "_auth", lambda path: path)
    monkeypatch.setattr(pod.socket, "gethostbyname", lambda host: "192.0.2.1")
    monkeypatch.setattr(subprocess, "run", a.run)
    monkeypatch.setattr(pod, "Timer", a.timer)
    monkeypatch.setattr(pod, "_utc", lambda: pod.datetime.fromtimestamp(
        2_000_000_000 - a.now * 100, pod.timezone.utc).isoformat())
    monkeypatch.setattr(pod, "time", SimpleNamespace(monotonic=lambda: a.now, sleep=a.sleep,
                                                    time=lambda: 10**10 - a.now * 100))
    yield a
    for timer in a.timers:
        timer.start.assert_called_once()
        timer.cancel.assert_called_once()


@pytest.mark.parametrize("view, verdict", [(None, "fail"), ("T03", "fail"), ("T03", "unknown")])
def test_runner_shares_default_invoker(adapter, monkeypatch, view, verdict):
    a = adapter
    factory = pod.review_invoker
    replies = [finish(None if view else "T03"), READ, finish(view, verdict) + "\n"]
    invocations = []

    def spy(args, sources, manifest, *, validate=None):
        assert validate is None and args.output.is_dir() and manifest["files"] == HASHES
        invoke = Mock(wraps=factory(args, sources, manifest))
        invocations.append(invoke)
        return invoke

    def step(args, sources, prompt, record, hashes):
        assert hashes == HASHES and (sources / "a.py").read_bytes() == FILES["a.py"]
        a.prompts.append(prompt)
        record.update(cleanup_confirmed=True, container_id=f"{len(a.prompts):064x}")
        return replies[len(a.prompts) - 1]

    monkeypatch.setattr(pod, "review_invoker", spy)
    monkeypatch.setattr(pod, "_step", step)
    pod.run_selected(a.args, FILES, view)
    invoke, = invocations
    assert invoke.call_args_list == [call(a.prompts[0]), call(a.prompts[2])]
    assert a.prompts[0] == a.prompts[1]
    assert json.loads(Path("review/candidate.json").read_text())["verdict"] == verdict


@pytest.mark.parametrize("pending", [[STOP, STOP], PENDING[1:]])
def test_same_cid_until_confirmed(adapter, pending):
    a = adapter
    a.args.mr02 = True
    a.script = [dict(states=pending + [EXIT], raw=FAIL)]

    def validate(raw):
        a.calls.append(("validate", a.cid, a.now))
        return raw == FAIL

    assert a.invoke(validate)("prompt") == FAIL
    assert {cid for _, cid, _ in a.calls} == {"1".zfill(64)}
    ops = [op for op, _, _ in a.calls if op != "sleep"]
    assert ops[:3 + len(pending)] == ["create", "start"] + ["inspect"] * (1 + len(pending))
    assert sorted(ops[3 + len(pending):]) == ["exists", "rm", "validate"]
    a.rows("completed")


@pytest.mark.parametrize("state", PENDING)
def test_pending_to_fractional_deadline(adapter, state):
    a = adapter
    a.script = [dict(states=[state], bounded=True, attach=1191.75, inspect=0.125), {}]
    assert a.invoke()("same") == READ
    assert a.prompts == ["same", "same"]
    first = [(op, t) for op, cid, t in a.calls if cid == "1".zfill(64)]
    assert sum(op == "inspect" for op, _ in first) >= 2
    assert any(op == "sleep" for op, _ in first)
    assert first[-2:] == [("rm", 6200), ("exists", 6200)]
    assert a.calls[:len(first)] == [(op, "1".zfill(64), t) for op, t in first]
    assert a.calls[len(first)][:2] == ("create", "2".zfill(64))
    a.rows("timeout completed")


@pytest.mark.parametrize("seconds", [599, 600, 1199, 1200, 1201])
def test_cutoff_at_inspection_before_cleanup(adapter, seconds):
    a = adapter
    a.args.mr02 = True
    check = Mock(return_value=True)
    a.script = [dict(attach=seconds - 7, inspect=2, cleanup=3, raw=FAIL)]
    expired = seconds >= 1200
    if expired:
        a.script.append(dict(raw="fresh"))
    expected = "fresh" if expired else FAIL
    assert a.invoke(check)("prompt") == expected
    check.assert_called_once_with(expected)
    rows = a.rows("timeout completed" if expired else "completed")
    assert rows[0]["soft_wait"] is (seconds >= 600)
    assert len(a.timers) == len(rows)


@pytest.mark.parametrize("view", VIEWS)
def test_read_confirmed_at_deadline_grants_no_evidence(adapter, monkeypatch, view):
    a = adapter
    a.script = [dict(attach=1194, inspect=1, bounded=True), dict(raw=finish(view))]
    original = pod._step

    def step(args, sources, prompt, record, hashes):
        # run_selected resolves the CLI directory to an absolute drive path on Windows.
        args.cli_dir = Path("cli")
        return original(args, sources, prompt, record, hashes)

    monkeypatch.setattr(pod, "_step", step)
    with pytest.raises(ValueError, match="evidence"):
        pod.run_selected(a.args, FILES, view)
    assert len(a.prompts) == 2 and a.prompts[0] == a.prompts[1]
    a.rows("timeout completed")


@pytest.mark.parametrize("mr02, limit", [(False, 16384), (True, 262144)])
def test_byte_limit_before_validation(adapter, mr02, limit):
    a = adapter
    a.args.mr02 = mr02
    base = FAIL.replace("fixture", "確認") if mr02 else READ.replace("a.py", "確認.py")
    raw = base + " " * (limit - len(base.encode()))
    check = Mock(side_effect=lambda text: text == raw)
    a.script = [dict(raw="{"), dict(raw=raw), dict(raw=raw + " ")]
    invoke = a.invoke(check if mr02 else None)
    assert invoke("format") == raw
    with pytest.raises(ERRORS):
        invoke("oversize")
    if mr02:
        assert check.call_args_list == [call("{"), call(raw)]
    a.rows("malformed completed failed")


@pytest.mark.parametrize("plan", [
    dict(states=[STOP, "changed"]), dict(states=[dict(EXIT, Error="runtime")]),
    dict(states=[dict(EXIT, ExitCode=False)]), dict(states=[dict(EXIT, ExitCode="0")]),
    dict(item="mcp_tool_call"), dict(code=1, states=[dict(Status="running", ExitCode=1)]),
    dict(code=1, states=["error"]),
    *(dict(code=n, states=[dict(EXIT, ExitCode=n)]) for n in (125, 126, 127)),
])
def test_terminal_failure_and_standalone_recovery(adapter, plan):
    a = adapter
    a.args.mr02 = True
    a.script = [plan, dict(raw=FAIL)]
    check = Mock(return_value=True)
    with pytest.raises(ERRORS):
        a.invoke(check)("failed")
    check.assert_not_called()
    a.rows("failed")
    assert a.polls == len(plan.get("states", [EXIT]))
    assert pod._step(a.args, Path("src"), "legacy", {}, HASHES) == FAIL
    assert [op for op, _, _ in a.calls][-4:] == ["create", "start", "inspect", "rm"]
    assert len(a.timers) == 1


@pytest.mark.parametrize("cleanup", [dict(rm=125), dict(exists=0), dict(exists=125)])
@pytest.mark.parametrize("attach", [0, 1195])
def test_cleanup_blocks_result_and_retry(adapter, cleanup, attach):
    a = adapter
    a.script = [dict(attach=attach, **cleanup)]
    with pytest.raises(ERRORS):
        a.invoke()("prompt")
    status = json.loads(Path("review/step-1.json").read_text())["status"]
    assert status == "failed" or (attach == 1195 and status == "timeout")
    a.rows(status, "cleanup_unconfirmed")


@pytest.mark.parametrize("view", VIEWS)
@pytest.mark.parametrize("exhaust", [False, True])
def test_budget_across_prompts(adapter, view, exhaust):
    a = adapter
    manifest = pod.write_manifest(a.args, FILES, view)
    invoke = pod.review_invoker(a.args, Path("src"), manifest)
    final = "{" if exhaust else finish(view, "fail")
    a.script = [dict(attach=1195), dict(states=[STOP, STOP, EXIT]),
                dict(code=1, states=[dict(EXIT, ExitCode=1)]), dict(raw=final)]
    assert invoke("navigate") == READ
    if exhaust:
        with pytest.raises(ERRORS):
            invoke("finish")
        a.rows("timeout completed abnormal_exit malformed", "retries_exhausted")
    else:
        assert invoke("finish") == final
        a.rows("timeout completed abnormal_exit completed")
    assert a.prompts == ["navigate"] * 2 + ["finish"] * 2
    assert len(a.timers) == 4


def test_probe_skips_validation_and_publication(adapter, monkeypatch):
    a = adapter
    a.args.probe, a.args.auth = True, None
    step = Mock(return_value="")
    monkeypatch.setattr(pod, "_step", step)
    pod.run_selected(a.args, FILES)
    step.assert_called_once()
    args, sources, prompt, record, hashes = step.call_args.args
    assert args.probe and prompt == "offline probe" and hashes == HASHES
    assert record["status"] == "completed" and not a.timers
    assert not Path("review/candidate.json").exists()
