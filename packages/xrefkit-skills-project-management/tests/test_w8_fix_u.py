"""Offline W8 retirement and protected CLI regressions."""

import hashlib
import json
from unittest.mock import Mock

import pytest

from xrefkit import skillrun
from xrefkit_skills_project_management import (
    confirmation_interpreter, criteria_learning as learning, process, process_blocks,
    reservations, task_runner,
)
from xrefkit_skills_project_management.artifact_sources import inspect_files
from .test_criteria_learning import analyzer, source
from .test_process import approve, block_plan, review
from .test_reservations import (
    DENIED, Job, X, Y, connect, digest, ledger, offline as offline, request, seed,
)
from .test_role_process import DAY, Interrupted, events
from .test_w8_fix_p import ROUTES, cli_args, no_programs as no_programs, prepare
from .test_w8_fix_r import bind


IDS = ("reservationID", "executionID", "dispatch_id")


def retirement(row):
    return dict(receipt={key: row[key] for key in IDS},
                actor="host-controller", reason="cancelled before dispatch")


def reserve(job):
    job.current["rechecked"] = True
    dispatch = digest(job.req.id)
    with job.service() as sender:
        execution = sender.reserve(job.binding, dispatch, lambda: True)
    row, = [r for r in job.rows() if r["executionID"] == execution]
    assert row["dispatch_id"] == dispatch and row["state"] == "before_send"
    return row


def interrupt_send(job):
    def interrupt():
        raise Interrupted()

    with pytest.raises(Interrupted):
        job.start(interrupt)
    assert job.sent() == [job.dispatch()]


@pytest.mark.parametrize("fault", [
    "running", "actor", "reason", "unknown", "verified_completed", "no receipt",
    *(f"{kind} {key}" for key in IDS for kind in ("missing", "wrong")),
])
def test_retirement_denied(tmp_path, fault):
    req = request("publisher", X)
    seed(tmp_path, req)
    job = bind(Job(tmp_path, req))
    if fault in ("unknown", "verified_completed"):
        if fault == "unknown":
            interrupt_send(job)
        else:
            job.current["changes"] = req.changes
            job.start()
            job.current["rechecked"] = True
            job.reconcile()
        row = job.row()
        assert row["state"] == fault
    else:
        row = reserve(job)
    args = retirement(row)
    if fault in ("actor", "reason"):
        args[fault] = "  "
    elif fault == "no receipt":
        args["receipt"] = None
    elif fault.startswith("missing "):
        del args["receipt"][fault.split()[1]]
    elif fault.startswith("wrong "):
        key = fault.split()[1]
        args["receipt"][key] = digest("other") if key == "dispatch_id" else row[
            "executionID" if key == "reservationID" else "reservationID"]
    with job.service() as controller:
        if fault != "running":
            controller.stop_new()
        before = job.rows(), job.sent()
        if fault != "running" and row["state"] == "before_send":
            with pytest.raises(PermissionError):
                controller.enter_serial()
        with pytest.raises(PermissionError):
            controller.retire_unsent(row["executionID"], **args)
    assert (job.rows(), job.sent()) == before


def test_retire_stopped_publisher(tmp_path):
    publisher, other = request("publisher", X), request("other", Y)
    seed(tmp_path, publisher, other)
    job, live = (bind(Job(tmp_path, req)) for req in (publisher, other))
    saved = reserve(job)
    execution, dispatch = saved["executionID"], saved["dispatch_id"]
    interrupt_send(live)
    outstanding = live.row()
    assert outstanding["state"] == "unknown"
    with job.service() as sender, live.service() as controller:
        controller.stop_new()
        with pytest.raises(PermissionError):
            sender.sending(execution, dispatch, lambda: True)
    with job.service() as reopened:
        with pytest.raises(PermissionError):
            reopened.sending(execution, dispatch, lambda: True)
        with pytest.raises(PermissionError):
            reopened.enter_serial()
    assert job.rows() == [saved, outstanding]
    assert set(saved["scopes"]) == {X}
    args = retirement(saved)
    job.now += 10
    with job.service() as host:
        host.retire_unsent(execution, **args)
    retired, remaining = job.rows()
    assert remaining == outstanding
    assert retired["state"] == "retired_unsent" and not retired["scopes"]
    assert retired["binding"] == saved["binding"]
    assert retirement(retired)["receipt"] == args["receipt"]
    assert retired["retirement"] == dict(**args, timestamp=job.now)
    assert not retired.get("proof")
    job.now += 10
    job.current["changes"] = publisher.changes
    with job.service() as host:
        for change in ({}, {"actor": "other"}, {"reason": "amended"},
                       {"receipt": retirement(outstanding)["receipt"]}):
            with pytest.raises(PermissionError):
                host.retire_unsent(execution, **{**args, **change})
            assert job.rows() == [retired, outstanding]
        with pytest.raises(DENIED):
            host.reconcile(execution, receipt=args["receipt"], changes=publisher.changes,
                           baseline=digest("after"), amendments=(), notifications=())
        with pytest.raises(PermissionError):
            host.enter_serial()
    assert job.rows() == [retired, outstanding]
    live.current.update(rechecked=True, changes=other.changes)
    live.reconcile()
    completed = live.row()
    assert completed["state"] == "verified_completed"
    with job.service() as sender:
        sender.enter_serial()
        with pytest.raises(PermissionError):
            sender.sending(execution, dispatch, lambda: True)
        with pytest.raises(PermissionError):
            sender.reserve(job.binding, dispatch, lambda: True)
    assert not job.sent() and not events(job.root, "dispatch")
    assert job.rows() == [retired, completed]
    independent = request("fresh", ledger.Resource("file", "independent"))
    seed(tmp_path, independent)
    fresh = bind(Job(tmp_path, independent))
    fresh.current["rechecked"] = True
    fresh.start()
    assert fresh.sent() == [fresh.dispatch()]
    assert job.rows() == [retired, completed, fresh.row()]


@pytest.mark.parametrize("effect", ["write", "remove"])
def test_retired_publish_does_not_satisfy_dependency(tmp_path, effect):
    writer = request("writer", X, effect=effect)
    reader = request("reader", Y, reads=(X,))
    evidence = seed(tmp_path, writer, reader)
    first, second = (reader, writer) if effect == "remove" else (writer, reader)
    assert evidence.order == ((first.id, 1), (second.id, 1))
    lead = Job(tmp_path, first)
    saved = reserve(lead)
    draft = Job(tmp_path, second, phase="draft", desktop=True)
    assert draft.desktop() == "executed"
    draft.current["rechecked"] = True
    draft.reconcile()
    with lead.service() as host:
        host.stop_new()
        host.retire_unsent(saved["executionID"], **retirement(saved))
        host.enter_serial()
    publish = Job(tmp_path, second, desktop=True)
    publish.current["rechecked"] = True
    before = lead.rows()
    with pytest.raises(DENIED):
        publish.desktop()
    assert not publish.sent() and lead.rows() == before
    replacement = Job(tmp_path, first, desktop=True)
    replacement.current["rechecked"] = True
    assert replacement.desktop() == "executed"
    replacement.reconcile()
    assert replacement.row()["state"] == "verified_completed"
    assert publish.desktop() == "executed"
    assert publish.sent() == [publish.dispatch()]


def evaluation_record(tmp_path):
    """Build a completed artifact with scoped feedback as in test_pm_learning_cycle."""
    ref, = learning.extract(tmp_path, source("Name the verified signal."), analyzer)
    plan = block_plan(tmp_path)
    bind = {**ref, "output": "publish", "reviewer": "owner", "location": "Completion",
            "reason": "Current release requires an observable outcome"}
    plan["work_groups"][0]["tasks"][-1]["knowledge_bindings"] = [bind]
    plan["milestones"][1]["artifacts"] = ["publish"]
    revision = process.record(tmp_path, "propose", plan)["plan_hash"]
    approve(tmp_path, revision)
    review(tmp_path, revision, "design")
    def host(req):
        key = req["task"]
        text = "Completion: green signal" if key == "publish" else key
        (tmp_path / key).write_bytes(text.encode())
        log = (f"# Skill Run Log\n- skill_id: `{req['work']['skill']}`\n"
               f"- work_item_id: `{req['dispatch_id']}`\n- executor_context: `isolated_subagent_required`\n"
               "## Skill Load Gate\n\n- status: `opened_by_xrefkit_skill_run`\n")
        for section in ("Execution Role", "Check Role", "Quality Gate", "Closure Gate", "Handoff"):
            log += f"\n## {section}\n\n- status: `done`\n"
        log += "\n## Runtime Artifacts\n" + skillrun._render_artifact_line(
            artifact_id=key, kind="output", status="done", role="executor", target=key,
            item_id="work", note="observed") + "\n"
        path = key + ".md"
        (tmp_path / path).write_bytes(log.encode())
        result = {"dispatch_id": req["dispatch_id"], "status": "done", "finished_on": req["as_of"],
                  "evidence_refs": [path], "products": {key: {"path": key, "sha256": hashlib.sha256(text.encode()).hexdigest()}},
                  "skill_run": {"path": path, "sha256": hashlib.sha256(log.encode()).hexdigest()}}
        if key == "publish":
            assert req["artifact_criteria"][0]["knowledge"]["rule"] == "Name the verified signal."
            result["criteria_applications"] = [{"binding": bind, "applied": True,
                                                 "excerpt": "green signal", "reason": "observable"}]
        return result
    outcome = process.advance(tmp_path, "2026-12-03", host)
    assert all(run["status"] == "done" for run in outcome["results"]), outcome
    sha = hashlib.sha256((tmp_path/"publish").read_bytes()).hexdigest()
    decision = {"plan_hash": revision, "milestone": "acceptance", "actor": "owner", "result": "approved",
                "date": "2026-12-03", "record_ref": "review/1", "findings": [],
                "artifacts": [{"id": "publish", "version_ref": sha, "verification_ref": "check/1"}]}
    process.record(tmp_path, "review", decision)
    quote = "I can use the green signal."
    scoped = {k: bind[k] for k in ("xid", "content_hash", "output", "location")}
    process.record(tmp_path, "review", dict(decision, record_ref="review/2", feedback=quote,
                   criterion_feedback=[dict(scoped, axes=["application"], quote=quote)]))
    return learning.evaluation_targets(process._events(tmp_path))[-1]


def snapshot(root):
    return {p.relative_to(root): p.read_bytes() if p.is_file() else None
            for p in root.rglob("*")}


def protect(tmp_path, root):
    with connect(tmp_path) as db:
        service = reservations.Service(db, "R", lambda _: None, lambda: 1)
        reservations.protect_repository(root, service)


def install_adapters(monkeypatch):
    host, codex, worker = (Mock(side_effect=AdapterReached) for _ in range(3))
    monkeypatch.setattr(process, "_command_runner", host)
    monkeypatch.setattr(confirmation_interpreter, "run_json_prompt", codex)
    monkeypatch.setattr(task_runner, "configured_worker", worker)
    return host, codex, worker


class AdapterReached(Exception):
    """Stop at the external boundary before a result can be cached."""


@pytest.mark.parametrize("command", ["extract-criteria", "evaluate-criteria", "extract-agreements"])
@pytest.mark.parametrize("option", ["--host", "--codex"])
@pytest.mark.parametrize("nested", [False, True])
def test_external_cli(tmp_path, monkeypatch, capsys, command, option, nested):
    tree = tmp_path / "repo"
    root = tree / "project" if nested else tree
    root.mkdir(parents=True)
    record = root / "record.json"
    args = [command, str(root), str(record)]
    if command == "evaluate-criteria":
        data = evaluation_record(root)
    elif command == "extract-agreements":
        policy = root / "policy.md"
        policy.write_text("Use the following month.", encoding="utf-8")
        data = inspect_files(rules=[policy])
        args.extend(["--domain", "finance"])
    else:
        data = source("Name the verified signal.")
    record.write_text(json.dumps(data), encoding="utf-8")
    args.extend([option, "offline"] if option == "--host" else [option])
    host, codex, worker = install_adapters(monkeypatch)
    expected, unused = (host, codex) if option == "--host" else (codex, host)
    with pytest.raises(AdapterReached):
        process.main(args)
    expected.assert_called_once()
    unused.assert_not_called()
    worker.assert_not_called()
    expected.reset_mock()
    capsys.readouterr()

    protect(tmp_path, tree)
    before = snapshot(tree)
    with pytest.raises(SystemExit) as denied:
        process.main(args)
    assert denied.value.code == 2
    assert "reservation" in capsys.readouterr().err.lower()
    host.assert_not_called()
    codex.assert_not_called()
    worker.assert_not_called()
    assert snapshot(tree) == before


@pytest.mark.parametrize("nested", [False, True])
def test_local_reads(tmp_path, monkeypatch, capsys, nested):
    tree = tmp_path / "repo"
    root = tree / "project" if nested else tree
    root.mkdir(parents=True)
    protect(tmp_path, tree)
    adapters = install_adapters(monkeypatch)
    for command in ("history", "list-criteria", "list-agreements"):
        args = [command, str(root)]
        if command == "list-agreements":
            args.extend(["--domain", "finance"])
        assert process.main(args) == 0
        assert json.loads(capsys.readouterr().out) == []
    for adapter in adapters:
        adapter.assert_not_called()


@pytest.mark.parametrize("schema,route,mode", [
    (schema, route, mode)
    for schema in (1, 2)
    for mode in ("python", "explicit", "configured", "codex", "responses")
    for route in ROUTES + (("record",) if mode == "python" else ("confirm",))
] + [(2, "blocks", "python")])
def test_protected_dispatch_skips_worker(tmp_path, monkeypatch, schema, route, mode):
    root = tmp_path / "repo"
    root.mkdir()
    payload = prepare(root, schema, route)
    adapters = install_adapters(monkeypatch)
    runner = Mock(side_effect=AdapterReached)
    monkeypatch.setattr(process_blocks, "_run", runner)
    def analyze(message):
        assert message["stage"] == "requirements_analysis"
        return {"status": "analyzed", "items": [
            {"kind": "decision", "subject": "review", "quote": "Design confirmed"}]}

    monkeypatch.setattr(confirmation_interpreter, "analyze_project", analyze)
    monkeypatch.delenv("XREFKIT_PM_ANALYZER", raising=False)
    if mode == "configured":
        executable = tmp_path / "offline"
        executable.touch()
        monkeypatch.setenv("XREFKIT_PM_RUNNER", json.dumps([str(executable)]))
    elif mode in ("codex", "responses"):
        monkeypatch.setenv("XREFKIT_PM_RUNNER", mode)
    protect(tmp_path, tmp_path)
    if mode == "python":
        with pytest.raises(PermissionError):
            if route == "record":
                process.record(root, "dispatch", payload)
            elif route == "blocks":
                process_blocks.advance(root, DAY, runner)
            elif route == "advance":
                process.advance(root, DAY, runner)
            elif route == "intake":
                process.intake(root, payload, DAY, analyze, runner)
            else:
                process.receive(root, route, payload, DAY, runner)
    else:
        args = cli_args(root, route, payload, mode == "explicit")
        with pytest.raises(SystemExit) as denied:
            process.main(args)
        assert denied.value.code == 2
    for adapter in adapters:
        adapter.assert_not_called()
    runner.assert_not_called()
    assert not events(root, "dispatch")
