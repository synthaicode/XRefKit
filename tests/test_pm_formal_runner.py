"""P3 dispatch and restart contracts using local, disposable evidence."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from threading import Event
from unittest.mock import Mock

import pytest

from test_pm_fixed_review import (
    AUDIT, MCP, commit, digest, finish, forbidden, git, load, production, repository, stage,
)
from tools import pm_fixed_review as fixed, pm_formal_runner as runner
from tools import pm_review_podman as podman


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    for key in list(os.environ):
        if key.upper().startswith(("CODEX_", "OPENAI_", "GH_", "GITHUB_", "SSH_")):
            monkeypatch.delenv(key)
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(podman, "_podman", forbidden)
    monkeypatch.setattr(podman, "_step", forbidden)
    popen = subprocess.Popen

    def local(argv, *args, **kwargs):
        assert not kwargs.get("shell")
        if Path(argv[0]).stem.lower() != "git":
            assert argv[0] == sys.executable
            assert argv[1:3] == ["-c", CHILD] or Path(argv[1]).resolve() == AUDIT
        return popen(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", local)


def intercept(monkeypatch, name="execute", effect=None):
    original = getattr(fixed, name)
    spy = Mock(side_effect=effect or original)
    monkeypatch.setattr(fixed, name, spy)
    if getattr(runner, name, None) is original:
        monkeypatch.setattr(runner, name, spy)
    return spy


def snapshot(out):
    return {p.relative_to(out): (p.read_bytes(), p.stat().st_mtime_ns)
            for p in out.rglob("*") if p.is_file()}


def completed(row, state, plan, verdict, provenance, count=0):
    out = state / plan["attempt_id"]
    expected = {k: plan[k] for k in ("attempt_id", "project", "revision", "view")}
    expected.update(status="completed", verdict=verdict, provenance=provenance,
                    result_sha256=digest((out / "result.json").read_bytes()),
                    steps=[load(out / f"step-{i+1}.json") for i in range(count)])
    assert {k: row[k] for k in expected} == expected
    assert not any(row.get(k) for k in ("accepted", "pm_accepted", "final_acceptance"))
    before = snapshot(out)
    assert runner.recover(state, plan["attempt_id"]) == row
    assert snapshot(out) == before
    assert runner.incidents(state) == []


def held(row):
    assert row["status"] == "hold" and row.get("verdict") is None


def durable_hold(state, plan):
    key = plan["attempt_id"]
    before = snapshot(state / key)
    for _ in range(2):
        held(runner.recover(state, key))
        issue, = runner.incidents(state)
        assert issue["attempt_id"] == key and issue["reason"].strip()
    assert snapshot(state / key) == before
    return issue


@pytest.mark.parametrize("view", ["D"] + [f"T{i:02}" for i in range(1, 10)])
@pytest.mark.parametrize("statuses,verdict", [
    ((), "pass"), (("unknown",), "unknown"), (("gap", "unknown"), "fail"),
])
def test_fixed_dispatch(tmp_path, monkeypatch, view, statuses, verdict):
    plan, root, state = stage(tmp_path, view)
    original = deepcopy(plan)
    invoke = Mock(return_value=json.dumps(finish(plan, *statuses)))
    options = object()
    execute = intercept(monkeypatch)
    row = runner.dispatch(state, plan, root, options=options, invoke=invoke)
    assert plan == original
    completed(row, state, plan, verdict, "offline-injected")
    execute.assert_called_once_with(original, root, state / plan["attempt_id"],
                                    options=options, invoke=invoke)
    invoke.assert_called_once()


@pytest.fixture
def audit(repository):
    repo, sha, state = repository
    return dict(project="example", revision=sha, view="T10", version="9.11",
                files={}, attempt_id="audit-1"), repo, state


@pytest.mark.parametrize("case", ["pass", "missing", "skipped"])
def test_audit(audit, monkeypatch, case):
    plan, repo, state = audit
    if case == "missing":
        (repo / "pytest.ini").write_bytes(b"[pytest]\npython_files = test_*.py\n")
    if case == "skipped":
        (repo / MCP).write_bytes(b"import pytest\ndef test_one(): pytest.skip('fixture')\n")
    if case != "pass":
        git(repo, "add", ".")
        plan["revision"] = commit(repo)
    run = intercept(monkeypatch, "run_t10")
    row = runner.dispatch(state, plan, repo)
    out = state / plan["attempt_id"]
    report = load(out / "result.json")
    assert bool(report["missing"]) == (case == "missing")
    assert report["execution_success"] is (case != "skipped")
    completed(row, state, plan, "pass" if case == "pass" else "fail", "deterministic")
    run.assert_called_once_with(repo, plan["revision"], out)


@pytest.mark.parametrize("bad", ["files", "options", "invoke"])
def test_audit_envelope(audit, monkeypatch, bad):
    plan, repo, state = audit
    intercept(monkeypatch, "run_t10", forbidden)
    if bad == "files":
        plan["files"] = stage(state.parent)[0]["files"]
    with pytest.raises(ValueError):
        runner.dispatch(state, plan, repo, **{"files": {}, "options": {"options": {}},
                                             "invoke": {"invoke": forbidden}}[bad])


@pytest.fixture
def live(production, monkeypatch):
    plan, root, state, opts = production
    opts.output = state / plan["attempt_id"]
    def simulate(*outcomes):
        calls = []

        def step(args, sources, prompt, record, hashes):
            calls.append(record["attempt_id"])
            if len(calls) > len(outcomes):
                pytest.fail("unexpected physical retry")
            outcome = outcomes[len(calls)-1]
            record.update(stage="start", container_id=f"{len(calls):064x}",
                          cleanup_confirmed=outcome != "uncertain")
            if outcome == "uncertain":
                record.update(cleanup_failed=True, cleanup_stage="exists", cleanup_code=0)
            if outcome != "success":
                raise subprocess.TimeoutExpired(["podman", "start"], 60)
            record.update(exit_code=0, exit_status="exited")
            return json.dumps(finish(dict(plan, view=args.test_id)))

        monkeypatch.setattr(podman, "_step", step)
        return calls

    monkeypatch.setattr(podman, "_preflight", lambda record: True)
    monkeypatch.setattr(podman, "_retry_wait", lambda: None)
    return plan, root, state, opts, simulate


# Exit at the executor boundary, after the runner must have committed its reservation.
CHILD = """
import json, os, socket, subprocess, sys
from pathlib import Path
from tools import pm_fixed_review as fixed
mode, state, plan, root = sys.argv[1:]
state, plan, root = Path(state), json.loads(plan), Path(root)
def forbidden(*a, **kw):
    os._exit(93)
def launch(*a, **kw):
    os._exit(81 if mode == 'interrupt' else 92)
socket.socket.connect = subprocess.Popen = forbidden
fixed.execute = launch
from tools import pm_formal_runner as runner
if mode in ('interrupt', 'replay'):
    row = runner.dispatch(state, plan, root, invoke=forbidden)
else:
    row = runner.recover(state, plan['attempt_id'])
print(json.dumps([row, runner.incidents(state)]))
"""


def restart(mode, state, plan, root):
    proc = subprocess.run([sys.executable, "-c", CHILD, mode, str(state), json.dumps(plan),
                           str(root)], cwd=Path(fixed.__file__).resolve().parents[1],
                          capture_output=True, timeout=30)
    assert proc.returncode == (81 if mode == "interrupt" else 0), proc.stderr
    if mode != "interrupt":
        return json.loads(proc.stdout)


def test_live_retry(live, monkeypatch):
    plan, root, state, opts, simulate = live
    calls = simulate("timeout", "success")
    execute = intercept(monkeypatch)
    row = runner.dispatch(state, plan, root, options=opts)
    completed(row, state, plan, "pass", "live-podman", 2)
    execute.assert_called_once_with(plan, root, opts.output, options=opts, invoke=None)
    assert len(set(calls)) == 2
    assert [s["attempt_id"] for s in row["steps"]] == calls
    assert [s["status"] for s in row["steps"]] == ["timeout", "completed"]
    assert all(s["cleanup_confirmed"] and s["container_id"] for s in row["steps"])
    before = snapshot(opts.output)
    assert restart("recover", state, plan, root) == [row, []]
    assert snapshot(opts.output) == before
    assert any(p.is_file() and p.read_bytes().startswith(b"SQLite format 3\0")
               for p in state.rglob("*") if opts.output not in p.parents)


def blocked(state, plan, root):
    with pytest.raises(ValueError):
        runner.dispatch(state, dict(plan, attempt_id="competing"), root, invoke=forbidden)


@pytest.mark.parametrize("uncertain", [False, True])
def test_technical_stop(live, monkeypatch, uncertain):
    plan, root, state, opts, simulate = live
    calls = simulate("uncertain") if uncertain else simulate(*["timeout"] * 3)
    execute = intercept(monkeypatch)
    row = runner.dispatch(state, plan, root, options=opts)
    held(row)
    assert len(calls) == (1 if uncertain else 3)
    assert row["steps"] == [load(opts.output / f"step-{i+1}.json") for i in range(len(calls))]
    assert len(runner.incidents(state)) == 1
    issue = durable_hold(state, plan)
    replay, issues = restart("replay", state, plan, root)
    held(replay)
    assert issues == [issue]
    if uncertain:
        blocked(state, plan, root)
    execute.assert_called_once()


def test_interrupted(tmp_path):
    plan, root, state = stage(tmp_path)
    restart("interrupt", state, plan, root)
    issue = durable_hold(state, plan)
    recovered, issues = restart("recover", state, plan, root)
    held(recovered)
    assert issues == [issue]
    assert restart("replay", state, plan, root) == [recovered, issues]
    blocked(state, plan, root)


def test_exclusive_reservation_and_replay(tmp_path, monkeypatch):
    plan, root, state = stage(tmp_path)
    entered, release = Event(), Event()
    execute = intercept(monkeypatch)

    def wait(prompt):
        entered.set()
        assert release.wait(15)
        return json.dumps(finish(plan))

    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(runner.dispatch, state, plan, root, invoke=wait)
        try:
            assert entered.wait(10)
            try:
                duplicate = runner.dispatch(state, plan, root, invoke=forbidden)
            except ValueError:
                pass
            else:
                assert duplicate["attempt_id"] == plan["attempt_id"]
            blocked(state, plan, root)
        finally:
            release.set()
        row = first.result()
    completed(row, state, plan, "pass", "offline-injected")
    assert restart("replay", state, plan, root) == [row, []]
    with pytest.raises(ValueError):
        runner.dispatch(state, dict(plan, project="elsewhere"), root, invoke=forbidden)
    changed = deepcopy(plan)
    changed["files"]["tests"]["sha256"] = digest(b"changed")
    with pytest.raises(ValueError):
        runner.dispatch(state, changed, root, invoke=forbidden)
    execute.assert_called_once()


@pytest.mark.parametrize("token", ["", ".", "..", "../escape", r"..\escape", "a/b",
                                   "bad token", "absolute", "existing"])
def test_exclusive_path(tmp_path, monkeypatch, token):
    plan, root, state = stage(tmp_path)
    marker = state / "existing" / "manifest.json"
    marker.parent.mkdir(parents=True)
    marker.write_bytes(b"prior")
    plan["attempt_id"] = str(tmp_path / "escape") if token == "absolute" else token
    intercept(monkeypatch, effect=forbidden)
    with pytest.raises(ValueError):
        runner.dispatch(state, plan, root, invoke=forbidden)
    assert marker.read_bytes() == b"prior" and not (tmp_path / "escape").exists()


@pytest.mark.parametrize("name", ["result.json", "manifest.json", "step-1.json", "step-2.json"])
@pytest.mark.parametrize("when,damage", [
    (when, damage) for when in ("dispatch", "recover")
    for damage in ("delete", "corrupt", "swap")
] + [("recover", "whitespace")])
def test_evidence_integrity(live, monkeypatch, name, when, damage):
    plan, root, state, opts, simulate = live
    execute = fixed.execute
    target = opts.output / name
    if damage == "swap":
        other = dict(plan, attempt_id="other", view="T02")
        other_opts = deepcopy(opts)
        other_opts.output = state.parent / "other"
        other_opts.test_id = other["view"]
        simulate("timeout", "success")
        execute(other, root, other_opts.output, options=other_opts)
        donor = (other_opts.output / name).read_bytes()

    def damage_file():
        data = target.read_bytes()
        if damage == "delete":
            target.unlink()
        elif damage == "corrupt":
            target.write_bytes(b"{")
        elif damage == "swap":
            target.write_bytes(donor)
        else:
            target.write_bytes(data + b" ")

    def run(*args, **kwargs):
        result = execute(*args, **kwargs)
        if when == "dispatch":
            damage_file()
        return result

    simulate("timeout", "success")
    spy = intercept(monkeypatch, effect=run)
    row = runner.dispatch(state, plan, root, options=opts)
    if when == "dispatch":
        held(row)
    else:
        assert row["status"] == "completed"
        damage_file()
    durable_hold(state, plan)
    spy.assert_called_once()


@pytest.mark.parametrize("name", ["result.json", "manifest.json"])
@pytest.mark.parametrize("field", ["plan", "provenance"])
def test_injected_binding(tmp_path, monkeypatch, name, field):
    plan, root, state = stage(tmp_path)
    execute = fixed.execute

    def forged(*args, **kwargs):
        result = execute(*args, **kwargs)
        path = state / plan["attempt_id"] / name
        record = load(path)
        if field == "plan":
            record["plan"]["project"] = "elsewhere"
        else:
            record["provenance"] = "live-podman"
        path.write_text(json.dumps(record), encoding="utf-8")
        return record if name == "result.json" else result

    intercept(monkeypatch, effect=forged)
    held(runner.dispatch(state, plan, root, invoke=lambda prompt: json.dumps(finish(plan))))
    durable_hold(state, plan)


@pytest.mark.parametrize("when", ["dispatch", "recover"])
@pytest.mark.parametrize("field", ["sha", "files", "commands", "revision"])
def test_invalid_audit_evidence(audit, monkeypatch, when, field):
    plan, repo, state = audit
    out = state / plan["attempt_id"]
    run = fixed.run_t10

    def alter():
        if field == "revision":
            path = out / "manifest.json"
            record = load(path)
            record[field] = "0" * 40
            path.write_text(json.dumps(record), encoding="utf-8")
        else:
            record = load(out / "result.json")
            if field == "commands":
                record[field]["run"]["exit_code"] = 1
            else:
                record[field] = "0" * 40 if field == "sha" else ["tests/mcp_other.py"]
            for path in (out / "result.json", out / "audit/report.json"):
                path.write_text(json.dumps(record), encoding="utf-8")

    def audited(*args, **kwargs):
        run(*args, **kwargs)
        if when == "dispatch":
            alter()
        return load(out / "result.json")

    spy = intercept(monkeypatch, "run_t10", audited)
    row = runner.dispatch(state, plan, repo)
    if when == "dispatch":
        held(row)
    else:
        assert row["status"] == "completed"
        alter()
    durable_hold(state, plan)
    spy.assert_called_once()


@pytest.mark.parametrize("same_id", [True, False])
def test_simultaneous_reservations(tmp_path, monkeypatch, same_id):
    from threading import Barrier

    plan, root, state = stage(tmp_path)
    plans = [plan, deepcopy(plan) if same_id else dict(plan, attempt_id="competing")]
    start, finished = Barrier(2), Event()
    execute = intercept(monkeypatch)
    launches = []

    def race(i):
        def invoke(prompt):
            launches.append(i)
            assert finished.wait(15)
            return json.dumps(finish(plans[i]))

        start.wait(timeout=10)
        try:
            return runner.dispatch(state, plans[i], root, invoke=invoke)
        except ValueError:
            return None
        finally:
            finished.set()

    with ThreadPoolExecutor(2) as pool:
        rows = list(pool.map(race, range(2)))
    execute.assert_called_once()
    winner, = launches
    completed(rows[winner], state, plans[winner], "pass", "offline-injected")
    other = rows[1 - winner]
    if other is not None:
        assert same_id and other["attempt_id"] == plan["attempt_id"]


def test_exhausted_retries_release_slot_and_preserve_incidents(live):
    plan, root, state, opts, simulate = live
    plans = [plan, dict(plan, attempt_id="try-2")]

    def reasons(issues):
        return sorted((issue["attempt_id"], issue["reason"]) for issue in issues)

    for job in plans:
        opts.output = state / job["attempt_id"]
        calls = simulate("timeout", "timeout", "timeout")
        row = runner.dispatch(state, job, root, options=opts)
        held(row)
        assert len(calls) == len(row["steps"]) == 3
        assert all(step["cleanup_confirmed"] for step in row["steps"])

    expected = reasons(runner.incidents(state))
    assert [key for key, _ in expected] == sorted(job["attempt_id"] for job in plans)
    assert all(reason.strip() for _, reason in expected)
    for _ in range(2):
        for job in plans:
            held(runner.recover(state, job["attempt_id"]))
            assert reasons(runner.incidents(state)) == expected
    for job in plans:
        recovered, issues = restart("recover", state, job, root)
        held(recovered)
        assert reasons(issues) == expected
