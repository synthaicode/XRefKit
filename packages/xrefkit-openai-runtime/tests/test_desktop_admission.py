from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3
from contextlib import closing
from time import monotonic
from uuid import uuid4

import pytest

from xrefkit_openai_runtime import desktop_launcher
from xrefkit_openai_runtime.desktop_admission import Request, WorkflowReference, effective_model
from xrefkit_openai_runtime.desktop_dispatch import BudgetQuote, DesktopDispatch, ProviderReceipt
from xrefkit_openai_runtime.distribution import STARTUP_SHA256


@pytest.mark.parametrize(("models", "expected"), [
    (["m", "m", "m"], "m"), ([], None), (["m", "n", "m"], None),
    ([None, "m"], None), (["m", None], None), (["m", " "], None),
    (["m", 1], None), (["m", "m "], None),
])
def test_same_turn_model_records(tmp_path, models, expected):
    path = tmp_path / "rollout.jsonl"
    payloads = [{"turn_id": "other", "model": "other-model"}]
    payloads.extend({"turn_id": "current", **({"model": m} if m is not None else {})} for m in models)
    path.write_text("".join(json.dumps({"type": "turn_context", "payload": p}) + "\n" for p in payloads))
    if expected is None:
        with pytest.raises(ValueError, match="effective Desktop model unavailable"):
            effective_model(path, "current")
    else:
        assert effective_model(path, "current") == expected


@pytest.mark.parametrize("enabled", [None, False, "true", True])
@pytest.mark.parametrize("observed_model", ["model-from-desktop", "different", None])
@pytest.mark.parametrize("task_text", ["Please use OpenAI", "Summarize the report"])
def test_configuration_and_model(tmp_path, monkeypatch, capsys, enabled, observed_model, task_text):
    thread, turn, request_id = (str(uuid4()) for _ in range(3))
    monkeypatch.setenv("CODEX_THREAD_ID", thread)
    origin = dict(hostId="local", threadId=thread, turnId=turn, status="inProgress")
    payload = dict(origin, schema_version=1, request_id=request_id, model="model-from-desktop",
                   input=task_text, startup_xid="C3A1F78D9B22",
                   startup_sha256=STARTUP_SHA256)
    rollout = tmp_path / "rollout.jsonl"
    rollout.write_text(json.dumps({
        "type": "turn_context", "payload": {
            "turn_id": turn, **({"model": observed_model} if observed_model is not None else {}),
        }
    }) + "\n", encoding="utf-8")
    monkeypatch.setattr(desktop_launcher.host, "_local_rollout", lambda _: rollout)
    monkeypatch.setattr(desktop_launcher, "_core_startup", lambda *_, **__: {"status": "core_runtime_ready"})
    responses = iter([json.dumps(payload), json.dumps(origin)])
    monkeypatch.setattr("builtins.input", lambda: next(responses))

    def no_dispatch(*args, **kwargs):
        pytest.fail("admission check must not dispatch a worker")

    monkeypatch.setattr(desktop_launcher.host, "_background_request", no_dispatch)
    journal = tmp_path / "journal.sqlite"
    args = ["--check-admission", "--journal", str(journal), "--turn-id", turn]
    if enabled is not None:
        config = tmp_path / "api.json"
        config.write_text(json.dumps({"enabled": enabled}), encoding="utf-8")
        args += ["--api-config", str(config)]
    expected = enabled is True and observed_model == payload["model"]
    assert desktop_launcher.main(args) == (0 if expected else 2)
    assert journal.exists() == expected
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert events[-1]["status"] == ("admission_checked" if expected else "hold")


def test_parallel_replay_conflict_and_independent_requests(tmp_path):
    journal = tmp_path / "journal.sqlite"
    request = Request(str(uuid4()), "desktop-model", "original input")
    with ThreadPoolExecutor(max_workers=4) as workers:
        results = list(workers.map(lambda _: request.acquire(journal, "thread", "turn"), range(12)))
    assert len({execution for execution, _ in results}) == 1
    assert sum(created for _, created in results) == 1
    conflict = Request(request.request_id, request.model, "changed input")
    with pytest.raises(ValueError, match="conflicting"):
        conflict.acquire(journal, "thread", "turn")
    with pytest.raises(ValueError, match="conflicting"):
        request.acquire(journal, "thread", "another-turn")
    other = Request(str(uuid4()), request.model, request.text)
    assert other.acquire(journal, "thread", "turn")[1] is True
    with closing(sqlite3.connect(journal)) as db:
        assert db.execute("SELECT count(*) FROM desktop_request_v1").fetchone() == (2,)
    assert b"original input" not in journal.read_bytes()


@pytest.mark.parametrize("appended", ["effective-model", "different", None])
def test_file_launch_builds_request_from_exact_turn(tmp_path, monkeypatch, capsys, appended):
    thread, turn, request_id = (str(uuid4()) for _ in range(3))
    monkeypatch.setenv("CODEX_THREAD_ID", thread)
    origin = dict(hostId="local", threadId=thread, turnId=turn, status="inProgress")
    rollout = tmp_path / "rollout.jsonl"
    rollout.write_text("\n".join(json.dumps({
        "type": "turn_context", "payload": {"turn_id": item, "model": model},
    }) for item, model in [(str(uuid4()), "other-model"), (turn, "effective-model")]) + "\n")
    config = tmp_path / "api.json"
    config.write_text('{"enabled":true}')
    task = tmp_path / "task.txt"
    task.write_text("Offline fixture")
    monkeypatch.setattr(desktop_launcher.host, "_local_rollout", lambda _: rollout)
    def core_startup(*args, **kwargs):
        with rollout.open("a") as stream:
            payload = {"turn_id": turn}
            if appended is not None:
                payload["model"] = appended
            stream.write(json.dumps({"type": "turn_context", "payload": payload}) + "\n")
        return {"status": "core_runtime_ready"}

    monkeypatch.setattr(desktop_launcher, "_core_startup", core_startup)
    monkeypatch.setattr("builtins.input", lambda: json.dumps(origin))
    monkeypatch.setattr(Request, "acquire", lambda request, *_: (request.model, True))
    argv = ["--check-admission", "--journal", str(tmp_path / "journal.sqlite"), "--turn-id", turn,
            "--api-config", str(config), "--request-input", str(task), "--request-id", request_id]
    if appended != "effective-model":
        monkeypatch.setattr(Request, "acquire", lambda *a, **kw: pytest.fail("unexpected admission"))
        assert desktop_launcher.main(argv) == 2
        assert json.loads(capsys.readouterr().out.splitlines()[-1])["status"] == "hold"
        return
    assert desktop_launcher.main(argv) == 0
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert events[-1]["execution_id"] == "effective-model"
    monkeypatch.setattr("builtins.input", lambda: json.dumps(origin | {"status": "completed"}))
    assert desktop_launcher.main(argv) == 2
    monkeypatch.setattr("builtins.input", lambda: json.dumps(origin | {"threadId": str(uuid4())}))
    assert desktop_launcher.main(argv) == 2
    monkeypatch.setattr("builtins.input", lambda: json.dumps(origin | {"turnId": str(uuid4())}))
    assert desktop_launcher.main(argv) == 2


@pytest.mark.parametrize("scenario", ["normal", "stop", "handoff_unconfirmed"])
def test_admission_to_simulated_submission(tmp_path, monkeypatch, capsys, scenario):
    thread, turn, request_id = (str(uuid4()) for _ in range(3))
    monkeypatch.setenv("CODEX_THREAD_ID", thread)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    origin = dict(hostId="local", threadId=thread, turnId=turn, status="inProgress")
    rollout = tmp_path / "rollout.jsonl"
    rollout.write_text(json.dumps({
        "type": "turn_context", "payload": {"turn_id": turn, "model": "effective-model"},
    }) + "\n")
    config = tmp_path / "api.json"
    config.write_text('{"enabled":true}')
    task = tmp_path / "task.txt"
    task.write_text("Offline fixture")
    monkeypatch.setattr(desktop_launcher.host, "_local_rollout", lambda _: rollout)
    monkeypatch.setattr(desktop_launcher, "_core_startup", lambda *_, **__: {"status": "core_runtime_ready"})
    monkeypatch.setattr("builtins.input", lambda: json.dumps(origin))
    calls = []
    cancelled = []
    watched = []
    monkeypatch.setattr(desktop_launcher, "launch_stop_watch", lambda *args: watched.append(args))

    def submit(execution, request):
        calls.append((execution, request.model, request.text))
        if scenario == "stop":
            with rollout.open("a") as stream:
                stream.write(json.dumps({"type": "event_msg", "payload": {
                    "type": "turn_aborted", "turn_id": turn,
                }}) + "\n")
            return ProviderReceipt("resp_fixture", "in_progress", None, background=True)
        return ProviderReceipt("resp_fixture", "completed", 5, "fixture result")

    def cancel(response_id):
        cancelled.append(response_id)
        return ProviderReceipt(response_id, "cancelled", None)

    dispatch = DesktopDispatch(
        lambda _: BudgetQuote("fixture", 10, 10), submit,
        deliver=(lambda *_: False) if scenario == "handoff_unconfirmed" else None,
        cancel=cancel, cancel_before=monotonic() + 30,
    )
    argv = ["--check-admission", "--journal", str(tmp_path / "journal.sqlite"), "--turn-id", turn,
            "--api-config", str(config), "--request-input", str(task), "--request-id", request_id]
    desktop_launcher.host._set_admission(False)
    assert desktop_launcher.main(argv, dispatch=dispatch) == 2
    assert calls == []
    desktop_launcher.host._set_admission(True)
    if scenario == "stop":
        assert desktop_launcher.main(argv, dispatch=dispatch) == 2
        outcome = json.loads(capsys.readouterr().out.splitlines()[-1])
        assert outcome["status"] == "stopped"
        assert outcome["provider_status"] == "cancelled"
        assert outcome["cost_microusd"] is None
        assert cancelled == ["resp_fixture"]
        assert desktop_launcher.main(argv, dispatch=dispatch) == 2
        assert len(calls) == 1
        return
    if scenario == "handoff_unconfirmed":
        assert desktop_launcher.main(argv, dispatch=dispatch) == 2
        outcome = json.loads(capsys.readouterr().out.splitlines()[-1])
        assert outcome["handoff"] == "handoff_unconfirmed"
        assert [entry[2:5] for entry in watched] == [(outcome["execution_id"], thread, turn)]
        return
    for _ in range(2):
        assert desktop_launcher.main(argv, dispatch=dispatch) == 0
        outcome = json.loads(capsys.readouterr().out.splitlines()[-1])
        assert outcome["response_id"] == "resp_fixture"
        assert outcome["cost_microusd"] == 5
    assert calls == [(outcome["execution_id"], "effective-model", "Offline fixture")]


@pytest.mark.parametrize(("change", "reason"), [
    ({}, None),
    ({"work_item_id": "WI-other"}, "Workflow Binding changed"),
    ({"schema_version": True}, "Workflow Binding changed"),
    ({"scope_out": ["report"]}, "Workflow Binding changed"),
])
def test_workflow_reference_requires_current_core_binding(tmp_path, monkeypatch, change, reason):
    from types import SimpleNamespace

    binding = dict(binding_origin="workflow_builder", schema_version=1, run_id="run",
                   work_item_id="WI-1", scope_in=["report"], scope_out=["publish"])
    log = tmp_path / "run.md"

    def rebuild(command, **kwargs):
        assert command[:6] == ["core", "-I", "-B", "-m", "xrefkit", "workflow"]
        assert command[6:9] == ["bind-execution", "--log", str(log)]
        assert kwargs["check"]
        return SimpleNamespace(stdout=json.dumps(binding | change).encode())

    monkeypatch.setattr("xrefkit_openai_runtime.desktop_admission.subprocess.run", rebuild)
    workflow = WorkflowReference.read(dict(log=str(log), scope="report", binding=binding))
    if reason is None:
        workflow.verify("core")
        with pytest.raises(ValueError, match="outside the Workflow Binding"):
            WorkflowReference(log, "publish", binding).verify("core")
    else:
        with pytest.raises(ValueError, match=reason):
            workflow.verify("core")


def test_recover_saved_result_requires_stopped_origin_and_original_owner(tmp_path, monkeypatch, capsys):
    from contextlib import closing
    import sqlite3

    thread, turn = (str(uuid4()) for _ in range(2))
    monkeypatch.setenv("CODEX_THREAD_ID", thread)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    owner = "S-1-5-21-100"
    monkeypatch.setattr(desktop_launcher.host, "authenticated_owner", lambda: owner)
    journal = desktop_launcher._desktop_journal()
    journal.parent.mkdir(parents=True)
    request = Request(str(uuid4()), "fixture-model", "fixture")
    execution, _ = request.acquire(journal, thread, turn, owner=owner)
    backend = DesktopDispatch(
        lambda _: BudgetQuote("fixture", 10, 10),
        lambda *_: ProviderReceipt("resp_original", "completed", 5, "saved text"),
    )
    backend.execute(journal, execution, request, lambda: True)
    args = ["--turn-id", turn, "--recover-saved-result", execution]

    def recover(code, arguments=args):
        assert desktop_launcher.main(arguments) == code
        return json.loads(capsys.readouterr().out)

    assert "result" not in recover(2)
    backend.record_verified_stop(journal, execution, thread, turn)
    owner = "S-1-5-21-200"
    assert request.acquire(journal, thread, turn, owner=owner) == (execution, False)
    assert "result" not in recover(2)
    owner = None
    assert "result" not in recover(2)
    owner = "S-1-5-21-100"
    assert "result" not in recover(2, ["--turn-id", str(uuid4()), *args[2:]])
    for _ in range(2):
        assert recover(0) == {
            "status": "result_recovered", "execution_id": execution, "result": "saved text",
        }
    with closing(sqlite3.connect(journal)) as db, db:
        assert db.execute(
            "SELECT execution, owner, accessed_at IS NOT NULL FROM desktop_recovery_audit_v1",
        ).fetchall() == [(execution, owner, 1)] * 2
        assert db.execute("SELECT count(*) FROM desktop_result_v1").fetchone() == (1,)
        db.execute("""
            CREATE TRIGGER reject_audit BEFORE INSERT ON desktop_recovery_audit_v1
            BEGIN SELECT RAISE(ABORT, 'audit unavailable'); END
        """)
    assert "result" not in recover(2)


def test_recovery_does_not_assign_owner_to_legacy_execution(tmp_path):
    from xrefkit_openai_runtime.desktop_handoff import recover_saved_result

    journal = tmp_path / "legacy.sqlite"
    request = Request(str(uuid4()), "fixture-model", "fixture")
    execution, _ = request.acquire(journal, "chat", "turn")
    backend = DesktopDispatch(
        lambda _: BudgetQuote("fixture", 10, 10),
        lambda *_: ProviderReceipt("resp_legacy", "completed", 5, "saved text"),
    )
    backend.execute(journal, execution, request, lambda: True)
    backend.record_verified_stop(journal, execution, "chat", "turn")
    assert request.acquire(journal, "chat", "turn", owner="S-1-5-21-100") == (execution, False)
    assert "result" not in recover_saved_result(journal, execution, "chat", "turn", "S-1-5-21-100")


def test_owner_usage_reconciliation_cli_retains_reservation_until_confirmed(tmp_path, monkeypatch, capsys):
    from contextlib import closing
    import sqlite3

    thread, turn = (str(uuid4()) for _ in range(2))
    monkeypatch.setenv("CODEX_THREAD_ID", thread)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    owner = "S-1-5-21-100"
    monkeypatch.setattr(desktop_launcher.host, "authenticated_owner", lambda: owner)
    journal = desktop_launcher._desktop_journal()
    journal.parent.mkdir(parents=True)
    request = Request(str(uuid4()), "fixture-model", "fixture")
    execution, _ = request.acquire(journal, thread, turn, owner=owner)
    returned = iter([
        ProviderReceipt("resp_wrong", "completed", 3, "wrong"),
        ProviderReceipt("resp_original", "completed", None, "saved"),
        ProviderReceipt("resp_original", "completed", 7, "saved"),
    ])
    calls = []

    def retrieve(response_id):
        calls.append(response_id)
        with closing(sqlite3.connect(journal)) as db:
            assert db.execute(
                "SELECT outcome FROM desktop_usage_audit_v1 ORDER BY attempt DESC LIMIT 1",
            ).fetchone() == ("lookup_requested",)
        return next(returned)

    backend = DesktopDispatch(
        lambda _: BudgetQuote("fixture", 20, 20),
        lambda *_: ProviderReceipt("resp_original", "in_progress", None, background=True),
        retrieve=retrieve,
    )
    backend.execute(journal, execution, request, lambda: True)
    backend.record_verified_stop(journal, execution, thread, turn)
    desktop_launcher.host._set_admission(False)
    args = ["--turn-id", turn, "--reconcile-desktop-usage", execution]

    def reconcile(code, arguments=args, dispatch=backend):
        assert desktop_launcher.main(arguments, dispatch=dispatch) == code
        return json.loads(capsys.readouterr().out)

    owner = "S-1-5-21-200"
    assert reconcile(2)["reason"] == "owner_or_binding_unverified"
    owner = "S-1-5-21-100"
    assert reconcile(2, ["--turn-id", str(uuid4()), *args[2:]])["reason"] == "owner_or_binding_unverified"
    assert reconcile(2, dispatch=None)["reason"] == "retrieval_unavailable"
    assert calls == []
    assert reconcile(2)["reason"] == "response_unconfirmed"
    assert reconcile(2)["cost_microusd"] is None
    assert reconcile(0)["cost_microusd"] == 7
    assert reconcile(0)["cost_microusd"] == 7
    assert calls == ["resp_original"] * 3
    with closing(sqlite3.connect(journal)) as db:
        assert db.execute("SELECT outcome FROM desktop_usage_audit_v1 ORDER BY attempt").fetchall() == [
            ("response_unconfirmed",), ("hold_reconciliation",), ("settled",),
        ]
        assert db.execute("SELECT result_text FROM desktop_result_v1").fetchall() == [("saved",)]
    with desktop_launcher.host._admission() as db:
        assert db.execute("SELECT enabled FROM desktop_admission_v1 WHERE id = 1").fetchone() == (0,)

@pytest.mark.parametrize("accept,count", [(True, 10), (False, 10), (False, 501)])
def test_packaged_assignment_submission_and_origin_receipt(tmp_path, monkeypatch, capsys, accept, count, desktop_wire):
    thread, turn = (str(uuid4()) for _ in range(2))
    monkeypatch.setenv("CODEX_THREAD_ID", thread)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("OPENAI_API_KEY", "offline")
    monkeypatch.setattr(desktop_launcher.host, "authenticated_owner", lambda: "owner")
    monkeypatch.setattr(desktop_launcher, "_core_startup", lambda *a, **kw: {"status": "core_runtime_ready"})
    armed = {}
    def remember_watch(*args, watch_attempt, **kwargs):
        with closing(sqlite3.connect(args[1])) as db:
            assert db.execute("SELECT execution FROM desktop_attempt_v1 WHERE attempt_id=?",
                              (watch_attempt,)).fetchone() == (args[2],)
        armed.setdefault(watch_attempt, list(desktop_wire.calls))
    monkeypatch.setattr(desktop_launcher, "launch_stop_watch", remember_watch)
    rollout = tmp_path / "rollout"
    rollout.write_text(json.dumps({"type": "turn_context", "payload": {"turn_id": turn, "model": "m"}}) + "\n")
    monkeypatch.setattr(desktop_launcher.host, "_local_rollout", lambda _: rollout)
    ledger = desktop_launcher._desktop_journal()
    ledger.parent.mkdir(parents=True)
    ledger.with_name("api.json").write_text('{"enabled":true}')
    policy = dict(project="proj_offline", purpose="testing", budget_microusd=5000, model="m",
                  max_input_tokens=500, standard_input_threshold=500, input_ceiling_nanousd_per_token=1000,
                  output_ceiling_nanousd_per_token=2000, max_output_tokens=30, max_lookups=3, cancel_seconds=30,
                  input_nanousd_per_token=1000, output_nanousd_per_token=2000)
    ledger.with_name("desktop-purpose.json").write_text(json.dumps(policy))
    task = tmp_path / "input"
    task.write_text("assigned task")
    argv = ["--run-assignment", "work-1", "--turn-id", turn, "--request-input", str(task),
            "--wait-seconds", "0.1", "--reconcile-seconds", "0.5"]
    events, operations = [], desktop_wire.calls
    monkeypatch.setattr(desktop_launcher, "_emit", events.append)

    def host_reply():
        if events[-1]["status"] == "result_offer":
            return json.dumps({"status": "result_accepted", "execution_id": events[-1]["execution_id"],
                               "thread_id": thread, "turn_id": turn if accept else "wrong"})
        return json.dumps(dict(hostId="local", threadId=thread, turnId=turn, status="inProgress"))

    def script_success():
        desktop_wire.expect("POST", "/v1/responses", dict(id="resp_original", model="m", status="queued", background=True))
        desktop_wire.expect("GET", "/v1/responses/resp_original", dict(id="resp_original", model="m", status="in_progress", background=True))
        desktop_wire.expect("GET", "/v1/responses/resp_original", dict(
            id="resp_original", status="completed", model="m", service_tier="default",
            usage=dict(input_tokens=10, output_tokens=2, input_tokens_details=dict(
                cached_tokens=0, cache_write_tokens=0,
                cache_write_tokens_details=dict(ttl_12h_tokens=0, ttl_30m_tokens=0))),
            output=[dict(type="message", role="assistant", content=[dict(type="output_text", text="answer")])],
        ))

    monkeypatch.setattr("builtins.input", host_reply)
    desktop_wire.expect("POST", "/v1/responses/input_tokens", dict(object="response.input_tokens", input_tokens=count))
    if count <= 500:
        script_success()
    for _ in range(2):
        assert desktop_launcher.main(argv) == (0 if accept else 2)
        if count > 500:
            assert events[-1]["reason"] == "generation_preflight_failed"
            assert events[-1]["cost_microusd"] == 0
        else:
            assert events[-1]["cost_microusd"] == 14
    assert list(armed.values()) == [[]]
    if count > 500:
        assert operations == [("POST", "/v1/responses/input_tokens")]
        failed = events[-1]
        retry = [*argv, "--approve-retry", failed["attempt_id"]]
        wrong_assignment = retry.copy()
        wrong_assignment[1] = "other-assignment"
        assert desktop_launcher.main(wrong_assignment) == 2
        with closing(sqlite3.connect(ledger)) as db:
            assert db.execute("SELECT count(*) FROM desktop_request_v1").fetchone() == (1,)
        monkeypatch.setattr(desktop_launcher.host, "authenticated_owner", lambda: "other-owner")
        assert desktop_launcher.main(retry) == 2
        assert operations == [("POST", "/v1/responses/input_tokens")]
        monkeypatch.setattr(desktop_launcher.host, "authenticated_owner", lambda: "owner")
        accept = True
        desktop_wire.expect("POST", "/v1/responses/input_tokens", dict(object="response.input_tokens", input_tokens=10))
        script_success()
        assert desktop_launcher.main(retry) == 0
        assert list(armed.values()) == [[], [("POST", "/v1/responses/input_tokens")]]
        assert events[-1]["execution_id"] == failed["execution_id"]
        assert events[-1]["response_id"] == "resp_original"
        assert events[-1]["cost_microusd"] == 14
        assert operations == [
            ("POST", "/v1/responses/input_tokens"), ("POST", "/v1/responses/input_tokens"),
            ("POST", "/v1/responses"), ("GET", "/v1/responses/resp_original"), ("GET", "/v1/responses/resp_original"),
        ]
        return
    assert desktop_wire.sends == 1
    assert desktop_wire.bodies[1]["input"] == "assigned task" and desktop_wire.bodies[1]["model"] == "m"
    assert sum(event["status"] == "wait_expired" for event in events) == 1
    assert [method for method, _ in operations] == ["POST", "POST", "GET", "GET"]
    assert sum(event.get("result") == "answer" for event in events) == 1
    assert sum(event["status"] == "in_progress" for event in events) == 1
    task.write_text("conflict")
    assert desktop_launcher.main(argv) == 2
    assert len(operations) == 4
