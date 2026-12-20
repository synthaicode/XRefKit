"""Offline W8 dispatch boundaries for explicitly protected disposable trees."""

from copy import deepcopy
import json
import subprocess
from unittest.mock import Mock
from uuid import uuid4

import pytest

from xrefkit_skills_project_management import (
    confirmation_interpreter, desktop_continuity, process, process_blocks,
    request_ledger as ledger, reservations, task_runner,
)
from .test_desktop_permissions import intake
from .test_process import approve, block_plan, confirmation, plan_fixture, review
from .test_reservations import DENIED, Job, X, Y, connect, offline, request, seed
from .test_role_process import DAY, events


@pytest.fixture(autouse=True)
def no_programs(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("unexpected external program")

    monkeypatch.setattr(subprocess, "Popen", unexpected)
    monkeypatch.setenv("XREFKIT_PM_OPEN_PROGRESS", "0")


def protect(job):
    with job.service() as service:
        reservations.protect_repository(job.root, service)


def test_binding_survives_reopen(tmp_path):
    job = Job(tmp_path, request("writer", X))
    child = job.root / "nested"
    child.mkdir()
    assert not reservations.protected(child)
    reservations.require_service(child)
    protect(job)
    with job.service() as reopened:
        for root in (job.root, child, child / ".."):
            assert reservations.protected(root)
            reservations.require_service(root, reopened)
            with pytest.raises(PermissionError):
                reservations.require_service(root)
        other = reservations.Service(reopened.db, "S", lambda _: None, lambda: 1)
        with pytest.raises(DENIED):
            reservations.protect_repository(child, other)
        reservations.require_service(child, reopened)
        with pytest.raises(PermissionError):
            reservations.require_service(child, other)


def test_malformed_marker_fails_closed(tmp_path):
    root = tmp_path / "empty"
    root.mkdir()
    with connect(tmp_path) as db:
        service = reservations.Service(db, "R", lambda _: None, lambda: 1)
        reservations.protect_repository(root, service)
        files = [path for path in root.rglob("*") if path.is_file()]
        assert files
        for path in files:
            path.write_bytes(b"{")
        for supplied in (None, service):
            with pytest.raises(PermissionError):
                reservations.require_service(root, supplied)


@pytest.mark.parametrize("desktop", [False, True])
@pytest.mark.parametrize("fault", ["missing", "database", "repository"])
def test_active_requires_service(tmp_path, desktop, fault):
    req = request("writer", X)
    seed(tmp_path, req)
    job = Job(tmp_path, req, desktop=desktop)
    protect(job)
    directory, repo = tmp_path, "R"
    if fault == "database":
        directory = tmp_path / "fresh"
        directory.mkdir()
    elif fault == "repository":
        repo = "S"
    if fault != "missing":
        seed(directory, req, repo=repo)
    with connect(directory) as db:
        wrong = reservations.Service(db, repo, lambda _: deepcopy(job.current), lambda: job.now)
        missing = fault == "missing"
        with pytest.raises(PermissionError):
            reservations.require_service(job.root, None if missing else wrong)
        with pytest.raises(DENIED):
            if desktop:
                options = {} if missing else {"reservation": (wrong, deepcopy(job.binding))}
                job.desktop(legacy=True, **options)
            else:
                job.start(legacy=missing, service=None if missing else wrong)
        assert not list(wrong.inspect())
    assert not job.sent() and not job.rows()
    if not desktop:
        assert not events(job.root, "dispatch")


@pytest.mark.parametrize("desktop", [False, True])
@pytest.mark.parametrize("kind", ["file", "capability"])
def test_shared_admission(tmp_path, desktop, kind, monkeypatch):
    shared = ledger.Resource(kind, "shared")
    jobs = []
    for name, scopes in (("writer", [shared]), ("overlap", [Y, shared]), ("free", [Y])):
        req = request(name, *scopes)
        seed(tmp_path, req)
        job = Job(tmp_path, req, desktop=desktop and name != "writer")
        protect(job)
        jobs.append(job)
    writer, overlap, free = jobs
    observed = []

    def check_send(dispatch):
        # Job.row opens a separate connection and matches the durable dispatch.
        observed.append((dispatch, free.row()))

    monkeypatch.setattr(free, "send", check_send)

    def while_sending():
        active = writer.row()
        assert active["state"] == "unknown"
        assert set(active["scopes"]) == {shared}
        before = writer.rows()
        with pytest.raises(DENIED):
            (overlap.desktop if desktop else overlap.start)()
        assert not overlap.sent() and writer.rows() == before
        if not desktop:
            assert not events(overlap.root, "dispatch")
        if desktop:
            assert free.desktop() == "executed"
        else:
            free.start()

    writer.start(while_sending)
    assert writer.sent() == [writer.dispatch()]
    (dispatch, row), = observed
    assert dispatch == row["dispatch_id"] == free.dispatch()
    assert row["state"] == "unknown"
    assert set(row["scopes"]) == {Y}
    assert len(writer.rows()) == 2


def test_legacy_submit_denied_before_writes(tmp_path):
    root = tmp_path / "repo"
    (root / "work").mkdir(parents=True)
    (root / "rules.txt").write_text("Record evidence.", encoding="utf-8")
    with connect(tmp_path) as db:
        service = reservations.Service(db, "R", lambda _: None, lambda: 1)
        reservations.protect_repository(root, service)
        before = set(root.rglob("*"))
        snapshot = list(db.iterdump())
        with pytest.raises(desktop_continuity.NeedsDecision):
            intake(root, db, str(uuid4()))
        assert list(db.iterdump()) == snapshot
        assert set(root.rglob("*")) == before


def prepare(root, schema, route):
    plan = (plan_fixture if schema == 1 else block_plan)(root)
    digest = process.record(root, "propose", plan)["plan_hash"]
    approve(root, digest)
    if route not in ("review", "intake", "confirm"):
        review(root, digest, "design")
    message = confirmation(digest)
    if route == "approve":
        # Replay the recorded approval with the design review already satisfied.
        return events(root, "approve")[0]
    if route == "review":
        return message["decision"]["record"]
    if route == "record":
        group = process.current(root)["groups"]["implementation"]
        return dict(plan_hash=digest, detail_plan="delivery", task="build", as_of=DAY,
                    confirmation_inputs=group["confirmation_inputs"])
    return message


def cli_args(root, route, payload, explicit):
    def save(name, value):
        path = root / name
        path.write_text(value, encoding="utf-8")
        return str(path)

    receive = route in ("approve", "review")
    args = ["receive" if receive else route, str(root), DAY]
    if receive:
        args.append(route)
    if receive or route == "intake":
        args.append(save("input.json", json.dumps(payload)))
    if route == "confirm":
        args.extend(["--source-ref", payload["source_ref"],
                     "--text-file", save("text.txt", payload["text"]),
                     "--decision", save("decision.json", json.dumps(payload["decision"]))])
    if explicit:
        args.extend(["--host" if route == "confirm" else "--", "offline"])
    return args


ROUTES = ("advance", "approve", "review", "intake")


@pytest.mark.parametrize("schema,route,mode", [
    (schema, route, mode)
    for schema in (1, 2)
    for mode in ("python", "explicit", "configured", "codex", "responses")
    for route in ROUTES + (("record",) if mode == "python" else ("confirm",))
] + [(2, "blocks", "python")])
def test_raw_dispatch_denied(tmp_path, monkeypatch, schema, route, mode):
    root = tmp_path / "repo"
    root.mkdir()
    payload = prepare(root, schema, route)
    sends = []
    worker = Mock(wraps=process_blocks._run)
    monkeypatch.setattr(process_blocks, "_run", worker)

    def runner(message):
        sends.append(message)
        pytest.fail("protected task reached a raw runner")

    def analyze(message):
        assert message["stage"] == "requirements_analysis"
        return {"status": "analyzed", "items": [
            {"kind": "decision", "subject": "review", "quote": "Design confirmed"}]}

    def command(argv, message, **kwargs):
        if message.get("stage") == "requirements_analysis" and "dispatch_id" not in message:
            return analyze(message)
        return runner(message)

    monkeypatch.setattr(process, "_command_runner", command)
    monkeypatch.setattr(task_runner, "configured_worker", lambda root, mode: runner)
    monkeypatch.setattr(confirmation_interpreter, "analyze_project", analyze)
    monkeypatch.delenv("XREFKIT_PM_ANALYZER", raising=False)
    if mode == "configured":
        executable = tmp_path / "offline"
        executable.touch()
        monkeypatch.setenv("XREFKIT_PM_RUNNER", json.dumps([str(executable)]))
    elif mode in ("codex", "responses"):
        monkeypatch.setenv("XREFKIT_PM_RUNNER", mode)

    with connect(tmp_path) as db:
        service = reservations.Service(db, "R", lambda _: None, lambda: 1)
        reservations.protect_repository(tmp_path, service)
        if mode != "python":
            args = cli_args(root, route, payload, mode == "explicit")
            with pytest.raises(SystemExit) as denied:
                process.main(args)
            assert denied.value.code
        else:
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
        worker.assert_not_called()
        assert not sends and not events(root, "dispatch")
        assert not list(service.inspect())
