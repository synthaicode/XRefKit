"""Offline Windows Desktop response identity, settlement and delivery contracts."""

from contextlib import closing
import hashlib
import json
import sqlite3
from uuid import UUID, uuid4, uuid5

import pytest

from desktop_delivery_fixture import DeliveryRecorder
from xrefkit_openai_runtime import desktop_launcher as launcher, desktop_stop_watch as watch
from xrefkit_openai_runtime.desktop_admission import Request
from xrefkit_openai_runtime.desktop_handoff import handoff_result, recover_saved_result
from xrefkit_openai_runtime.desktop_policy import PurposePolicy
from xrefkit_openai_runtime.desktop_reconcile import reconcile_usage
from xrefkit_openai_runtime.desktop_responses import ResponsesTransport


CREATE = "/v1/responses"
RID = "resp_original"
READ = CREATE + "/" + RID
CANCEL = READ + "/cancel"
A, B = "model-a", "model-b"
OMIT = object()
INVALID = [pytest.param(OMIT, id="omitted"), None, 1, {"name": A}, "", "  ", f" {A} ",
           A.upper(), A + "-2026-01-01", B]
POLICY = PurposePolicy(
    project="proj_offline", purpose="testing", budget_microusd=5000, model=A,
    max_input_tokens=500, standard_input_threshold=500, input_ceiling_nanousd_per_token=1000,
    output_ceiling_nanousd_per_token=2000, max_output_tokens=30, max_lookups=1, cancel_seconds=30,
    input_nanousd_per_token=1000, output_nanousd_per_token=2000,
)
TASK = Request(str(uuid5(UUID("3cf86d0c-333e-476c-ad5b-76ce15c74006"), "work")), A, "assigned task")


def reply(status="completed", model=A, text=None, tokens=10):
    data = dict(id=RID, status=status, model=A, background=True, service_tier="default")
    if model is OMIT:
        del data["model"]
    else:
        data["model"] = model
    if tokens is not None:
        data["usage"] = dict(input_tokens=tokens, output_tokens=2, input_tokens_details=dict(cached_tokens=0))
    if text is not None:
        data["output"] = [dict(type="message", role="assistant",
                               content=[dict(type="output_text", text=text)])]
    return data


def rows(journal, table, columns):
    with closing(sqlite3.connect(journal)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            return []
        return db.execute(f"SELECT {columns} FROM {table}").fetchall()


def check_journal(journal, cost, text=None, *, settlements=0, accesses=0):
    assert rows(journal, "desktop_submission_v1", "response_id,reservation,cost") == [(RID, 560, cost)]
    assert rows(journal, "desktop_result_v1", "result_text") == ([] if text is None else [(text,)])
    assert rows(journal, "desktop_usage_audit_v1", "outcome").count(("settled",)) == settlements
    assert rows(journal, "desktop_recovery_audit_v1", "owner") == [("owner",)] * accesses


def forbid_resettlement(journal):
    with closing(sqlite3.connect(journal)) as db, db:
        db.execute("""CREATE TRIGGER forbid_second_settlement BEFORE UPDATE OF cost ON desktop_submission_v1
                      BEGIN SELECT RAISE(ABORT, 'second settlement'); END""")


def backend():
    return POLICY.dispatch(deadline=130)


def execute(origin, **kwargs):
    return backend().execute(*origin[:2], TASK, lambda: True, **kwargs)


def lookup(origin, wire, payload):
    wire.expect("GET", READ, payload)
    return reconcile_usage(*origin, "owner", backend().retrieve)


def assert_blocked(origin, recorder):
    assert handoff_result(*origin, lambda: True, recorder.accept) != "handed_off"
    assert recorder.offers == []
    assert recover_saved_result(*origin, "owner")["status"] == "hold"
    assert not rows(origin[0], "desktop_recovery_audit_v1", "owner")


@pytest.fixture
def recorder(tmp_path):
    return DeliveryRecorder(tmp_path)


@pytest.fixture
def origin(tmp_path, monkeypatch, desktop_wire):
    monkeypatch.setenv("OPENAI_API_KEY", "offline")
    journal = tmp_path / "ledger.sqlite"
    execution, _ = TASK.acquire(journal, "chat", "turn", owner="owner")
    return journal, execution, "chat", "turn"


@pytest.mark.parametrize("model", INVALID)
@pytest.mark.parametrize("path", ["submit", "retrieve", "late", "cancelled", "completed"])
@pytest.mark.parametrize("tokens", [None, 16])
def test_invalid_model_never_releases_result_or_budget(
    origin, recorder, desktop_wire, monkeypatch, model, path, tokens,
):
    wire = desktop_wire
    journal = origin[0]
    bad = reply("cancelled" if path == "cancelled" else "completed", model, "rejected", tokens)
    wire.expect("POST", CREATE, bad if path == "submit" else reply("in_progress", tokens=None))
    if path != "late":
        monkeypatch.setattr(PurposePolicy, "cost", lambda *_: 7)
    first = execute(origin)
    cost = None
    stopped = path in ("late", "cancelled", "completed")
    if path == "late":
        assert lookup(origin, wire, reply())["cost_microusd"] == 14
        cost = 14
        forbid_resettlement(journal)
        assert backend().record_verified_stop(*origin)["status"] == "stopped"
        monkeypatch.setattr(PurposePolicy, "cost", lambda *_: 7)
    if path in ("retrieve", "late"):
        assert lookup(origin, wire, bad)["status"] == "hold_reconciliation"
    elif stopped:
        wire.expect("POST", CANCEL, bad)
        for _ in range(2):
            result = backend().record_verified_stop(*origin)
            assert result["status"] == "stopped" and result["cost_microusd"] is None
        assert wire.calls.count(("POST", CANCEL)) == 1
    else:
        assert first["status"] == "hold_reconciliation" and first["cost_microusd"] is None
    replay = execute(origin)
    assert replay["status"] == ("stopped" if stopped else "hold_reconciliation")
    assert replay["response_id"] == RID and replay["cost_microusd"] == cost
    retry = execute(origin, retry_of=first["attempt_id"])
    if stopped:
        assert retry["status"] == "stopped"
    else:
        assert retry["reason"] == "retry_not_eligible"
    assert_blocked(origin, recorder)
    check_journal(journal, cost, settlements=int(path == "late"))

    valid = lookup(origin, wire, reply(text="fresh", tokens=15))
    assert valid["status"] == "settled" and valid["cost_microusd"] == (cost or 7)
    if stopped:
        assert recover_saved_result(*origin, "owner")["result"] == "fresh"
    else:
        assert handoff_result(*origin, lambda: True, recorder.accept) == "handed_off"
        assert recorder.offers == [["chat", "turn", "fresh"]]
    check_journal(journal, cost or 7, "fresh", settlements=1, accesses=int(stopped))
    assert wire.sends == 1


def detached_stop(origin, wire, monkeypatch):
    monkeypatch.setattr(watch, "monotonic", wire.time)
    monkeypatch.setattr(watch, "sleep", wire.advance)
    rollout = origin[0].with_name("rollout")
    rollout.write_text(json.dumps(dict(type="event_msg", payload=dict(type="turn_aborted", turn_id="turn"))) + "\n")
    watch.watch_local_stop(rollout, *origin, 130, cancel_project=POLICY.project,
                           cancel_before=130, cancel_timeout=2)


@pytest.mark.parametrize("route,cost", [("direct", 14), ("direct", None), ("detached", None)])
def test_stop_racing_verified_wire_completion(origin, recorder, desktop_wire, monkeypatch, route, cost):
    wire = desktop_wire
    wire.expect("POST", CREATE, reply("queued", tokens=None))
    first = execute(origin)
    if route == "direct" and cost is None:
        monkeypatch.setattr(PurposePolicy, "cost", lambda *_: None)
    wire.expect("POST", CANCEL, reply("completed", A, "completed during Stop"))
    for _ in range(2):
        if route == "detached":
            detached_stop(origin, wire, monkeypatch)
        else:
            assert backend().record_verified_stop(*origin)["status"] == "stopped"
        result = execute(origin)
        assert result["status"] == "stopped" and result["response_id"] == RID
        assert result["provider_status"] == "completed" and result["cost_microusd"] == cost
    assert execute(origin, retry_of=first["attempt_id"])["status"] == "stopped"
    assert handoff_result(*origin, lambda: True, recorder.accept) == "origin_stopped"
    assert recorder.offers == []
    assert recover_saved_result(*origin, "other")["status"] == "hold"
    check_journal(origin[0], cost, "completed during Stop")
    assert recover_saved_result(*origin, "owner")["result"] == "completed during Stop"
    check_journal(origin[0], cost, "completed during Stop", accesses=1)
    assert wire.calls == [("POST", CREATE), ("POST", CANCEL)]


@pytest.mark.parametrize("model", [OMIT, B])
@pytest.mark.parametrize("status", ["cancelled", "completed"])
def test_detached_stop_rejects_unpriced_wrong_model(
    origin, recorder, desktop_wire, monkeypatch, model, status,
):
    wire = desktop_wire
    wire.expect("POST", CREATE, reply("queued", tokens=None))
    first = execute(origin)
    wire.expect("POST", CANCEL, reply(status, model, "bad cancellation"))
    for _ in range(2):
        detached_stop(origin, wire, monkeypatch)
        result = execute(origin)
        assert result["status"] == "stopped" and result["response_id"] == RID
        assert result["provider_status"] != status
    assert execute(origin, retry_of=first["attempt_id"])["status"] == "stopped"
    assert wire.calls == [("POST", CREATE), ("POST", CANCEL)]
    assert_blocked(origin, recorder)
    check_journal(origin[0], None)
    assert lookup(origin, wire, reply(text="confirmed"))["cost_microusd"] == 14
    assert recover_saved_result(*origin, "owner")["result"] == "confirmed"
    check_journal(origin[0], 14, "confirmed", settlements=1, accesses=1)


@pytest.mark.parametrize("eligible_initially", [True, False])
def test_stop_cannot_gain_cancel_authority(origin, desktop_wire, eligible_initially):
    desktop_wire.expect("POST", CREATE, reply("queued", tokens=None))
    execute(origin)
    if eligible_initially:
        desktop_wire.advance(30)
    first = POLICY.dispatch(deadline=130 if eligible_initially else 99)
    assert first.record_verified_stop(*origin)["status"] == "stopped"
    assert POLICY.dispatch(deadline=200).record_verified_stop(*origin)["status"] == "stopped"
    assert desktop_wire.calls == [("POST", CREATE)]


@pytest.mark.parametrize("pricing", ["absent", "cached", "error"])
@pytest.mark.parametrize("stopped", [True, False])
def test_verified_output_survives_unpriced_usage(origin, desktop_wire, recorder, monkeypatch, pricing, stopped):
    data = reply(text="original", tokens=None if pricing == "absent" else 10)
    if pricing == "cached":
        data["usage"]["input_tokens_details"]["cached_tokens"] = 1

    def unavailable(*_):
        raise ValueError("no tariff")

    with monkeypatch.context() as patch:
        if pricing == "error":
            patch.setattr(PurposePolicy, "cost", unavailable)
        desktop_wire.expect("POST", CREATE, data)
        assert execute(origin)["status"] == "hold_reconciliation"
    check_journal(origin[0], None, "original")
    if stopped:
        assert backend().record_verified_stop(*origin)["status"] == "stopped"
        assert handoff_result(*origin, lambda: True, recorder.accept) == "origin_stopped"
        assert recorder.offers == []
        assert recover_saved_result(*origin, "owner")["result"] == "original"
    else:
        for _ in range(2):
            assert handoff_result(*origin, lambda: True, recorder.accept) == "handed_off"
        assert recorder.offers == [["chat", "turn", "original"]]
    assert lookup(origin, desktop_wire, reply(text="replacement"))["cost_microusd"] == 14
    assert reconcile_usage(*origin, "owner", backend().retrieve)["status"] == "settled"
    check_journal(origin[0], 14, "original", settlements=1, accesses=int(stopped))
    assert desktop_wire.sends == 1


def test_verified_text_still_requires_origin_and_owner(origin, recorder, desktop_wire):
    desktop_wire.expect("POST", CREATE, reply(text="verified", tokens=None))
    execute(origin)
    assert recover_saved_result(*origin, "owner")["status"] == "hold"
    for binding in [(*origin[:2], "other", "turn"), (*origin[:3], "other")]:
        assert handoff_result(*binding, lambda: True, recorder.accept) == "origin_unconfirmed"
    active = iter([True, False])
    assert handoff_result(*origin, lambda: next(active), recorder.accept) == "origin_unconfirmed"
    assert not recorder.offers

    def uncertain(*args):
        recorder.accept(*args)
        return False

    for _ in range(2):
        assert handoff_result(*origin, lambda: True, uncertain) == "handoff_unconfirmed"
    assert recorder.offers == [["chat", "turn", "verified"]]
    backend().record_verified_stop(*origin)
    for thread, turn, owner in [("other", "turn", "owner"), ("chat", "other", "owner"),
                                ("chat", "turn", None), ("chat", "turn", "other")]:
        args = (*origin[:2], thread, turn, owner)
        assert recover_saved_result(*args)["status"] == "hold"
        assert reconcile_usage(*args, backend().retrieve)["reason"] == "owner_or_binding_unverified"
    check_journal(origin[0], None, "verified")
    assert not rows(origin[0], "desktop_usage_audit_v1", "owner")
    assert recover_saved_result(*origin, "owner")["result"] == "verified"
    check_journal(origin[0], None, "verified", accesses=1)


@pytest.mark.parametrize("model", [A, B, OMIT])
def test_submit_uses_request_model_without_retrieval_configuration(origin, desktop_wire, model):
    transport = ResponsesTransport(POLICY.project, lambda _: 7, 2)
    desktop_wire.expect("POST", CREATE, reply(model=model, text="direct"))
    result = transport.dispatch(POLICY.quote).execute(*origin[:2], TASK, lambda: True)
    assert result["response_id"] == RID
    if model == A:
        assert result["status"] == "settled"
        check_journal(origin[0], 7, "direct")
    else:
        assert result["status"] == "hold_reconciliation"
        check_journal(origin[0], None)


@pytest.fixture
def desktop(tmp_path, monkeypatch, desktop_wire, recorder):
    thread, turn = str(uuid4()), str(uuid4())
    monkeypatch.setenv("CODEX_THREAD_ID", thread)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("OPENAI_API_KEY", "offline")
    monkeypatch.setattr(launcher.host, "authenticated_owner", lambda: "owner")
    monkeypatch.setattr(launcher.host, "_rollback_stop", lambda *a, **kw: None)
    monkeypatch.setattr(launcher, "_core_startup", lambda *a, **kw: {"status": "core_runtime_ready"})
    monkeypatch.setattr(launcher, "launch_stop_watch", lambda *a, **kw: None)
    rollout = tmp_path / "rollout"
    rollout.write_text(json.dumps(dict(type="turn_context", payload=dict(turn_id=turn, model=A))) + "\n")
    monkeypatch.setattr(launcher.host, "_local_rollout", lambda _: rollout)
    journal = launcher._desktop_journal()
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.with_name("api.json").write_text('{"enabled":true}')
    journal.with_name("desktop-purpose.json").write_text(json.dumps(vars(POLICY)))
    task = tmp_path / "input"
    task.write_text(TASK.text)
    events = []
    monkeypatch.setattr(launcher, "_emit", events.append)

    def host_reply():
        event = events[-1]
        if event["status"] == "result_offer":
            recorder.accept(event["thread_id"], event["turn_id"], event["result"])
            return json.dumps(dict(status="result_accepted", execution_id=event["execution_id"],
                                   thread_id=thread, turn_id=turn))
        assert event["status"] == "verify_origin"
        return json.dumps(dict(hostId="local", threadId=thread, turnId=turn, status="inProgress"))

    monkeypatch.setattr("builtins.input", host_reply)

    def run(*args, code=2):
        if not args:
            args = ("--run-assignment", "work", "--request-input", str(task),
                    "--wait-seconds", "0.1", "--reconcile-seconds", "0.5")
        events.clear()
        assert launcher.main([*args, "--turn-id", turn]) == code
        assert "rejected" not in repr(events) and "stale" not in repr(events)
        return events[-1]

    return journal, thread, turn, run, rollout


@pytest.mark.parametrize("model", INVALID)
@pytest.mark.parametrize("stage", ["queued", "in_progress", "completed", "poll"])
def test_launcher_holds_before_delivery_and_restarts_from_original_policy(
    desktop, desktop_wire, recorder, stage, model,
):
    journal, thread, turn, run, _ = desktop
    wire = desktop_wire
    wire.expect("POST", CREATE + "/input_tokens", dict(object="response.input_tokens", input_tokens=10))
    if stage == "poll":
        wire.expect("POST", CREATE, reply("queued", tokens=None))
        wire.expect("GET", READ, reply(model=model, text="rejected poll"))
    else:
        wire.expect("POST", CREATE, reply(stage, model, "rejected submit") if stage == "completed"
                    else reply(stage, model, tokens=None))
    held = run()
    assert held["status"] == "hold_reconciliation"
    execution = held["execution_id"]
    origin = journal, execution, thread, turn
    replay = execute(origin)
    assert replay["response_id"] == RID and replay["status"] == "hold_reconciliation"
    assert execute(origin, retry_of=replay["attempt_id"])["reason"] == "retry_not_eligible"
    check_journal(journal, None)
    assert_blocked(origin, recorder)

    journal.with_name("desktop-purpose.json").write_text(json.dumps(dict(vars(POLICY), model=B)))
    for wrong in (model, B) if model != B else (B,):
        wire.expect("GET", READ, reply(model=wrong, text="rejected restart"))
        assert run("--reconcile-desktop-usage", execution)["status"] == "hold_reconciliation"
        assert_blocked(origin, recorder)
        check_journal(journal, None)
    wire.expect("GET", READ, reply(text="verified restart"))
    assert run("--reconcile-desktop-usage", execution, code=0)["cost_microusd"] == 14
    assert run("--deliver-saved-result", execution, code=0)["status"] == "handed_off"
    assert recorder.offers == [[thread, turn, "verified restart"]]
    check_journal(journal, 14, "verified restart", settlements=1)
    assert wire.sends == 1


def seed_legacy(journal, thread, turn, cost):
    execution = uuid4().hex
    digest = hashlib.sha256(json.dumps([A, TASK.text]).encode("ascii")).hexdigest()
    with closing(sqlite3.connect(journal)) as db, db:
        db.executescript("""
            CREATE TABLE desktop_request_v1 (
                request TEXT PRIMARY KEY, thread TEXT NOT NULL, turn TEXT NOT NULL,
                digest TEXT NOT NULL, execution TEXT NOT NULL);
            CREATE TABLE desktop_owner_v1 (execution TEXT PRIMARY KEY, owner TEXT NOT NULL);
            CREATE TABLE desktop_authority_v1 (
                execution TEXT PRIMARY KEY, policy TEXT NOT NULL, expires REAL NOT NULL,
                lookups INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE desktop_submission_v1 (
                execution TEXT PRIMARY KEY, purpose TEXT NOT NULL, reservation INTEGER NOT NULL,
                response_id TEXT UNIQUE, provider_status TEXT, cost INTEGER);
            CREATE TABLE desktop_result_v1 (
                execution TEXT PRIMARY KEY REFERENCES desktop_submission_v1(execution),
                result_text TEXT NOT NULL);
        """)
        db.execute("INSERT INTO desktop_request_v1 VALUES (?,?,?,?,?)",
                   (TASK.request_id, thread, turn, digest, execution))
        db.execute("INSERT INTO desktop_owner_v1 VALUES (?, 'owner')", (execution,))
        db.execute("INSERT INTO desktop_authority_v1 VALUES (?,?,130,0)",
                   (execution, json.dumps(vars(POLICY), sort_keys=True)))
        db.execute("INSERT INTO desktop_submission_v1 VALUES (?,?,560,?,'completed',?)",
                   (execution, POLICY.purpose, RID, cost))
        db.execute("INSERT INTO desktop_result_v1 VALUES (?, 'stale')", (execution,))
    return execution


@pytest.mark.parametrize("cost", [None, 7])
@pytest.mark.parametrize("first", ["replay", "automatic", "no_retrieval", "deliver", "recover"])
def test_first_access_to_legacy_result(desktop, desktop_wire, recorder, cost, first):
    journal, thread, turn, run, _ = desktop
    execution = seed_legacy(journal, thread, turn, cost)
    origin = journal, execution, thread, turn
    if cost is not None:
        forbid_resettlement(journal)

    if first in ("replay", "automatic", "no_retrieval"):
        if first == "replay":
            held = execute(origin)
        elif first == "automatic":
            held = run()
        else:
            held = reconcile_usage(*origin, "owner", None)
        assert held["status"] == "hold_reconciliation"
        assert desktop_wire.calls == []
        assert_blocked(origin, recorder)
        assert rows(journal, "desktop_submission_v1", "response_id,reservation,cost") == [(RID, 560, cost)]
        return

    fresh = lookup(origin, desktop_wire, reply(text="first verified output", tokens=18))
    assert fresh["status"] == "settled" and fresh["cost_microusd"] == (cost or 22)
    if first == "deliver":
        assert run("--deliver-saved-result", execution, code=0)["status"] == "handed_off"
        assert recorder.offers == [[thread, turn, "first verified output"]]
    else:
        assert backend().record_verified_stop(*origin)["status"] == "stopped"
        assert recover_saved_result(*origin, "owner")["result"] == "first verified output"
        assert recorder.offers == []
    assert desktop_wire.calls == [("GET", READ)]
    assert rows(journal, "desktop_recovery_audit_v1", "owner") == ([("owner",)] if first == "recover" else [])


@pytest.mark.parametrize("cost", [None, 7])
@pytest.mark.parametrize("route", ["active", "stop", "abort"])
def test_legacy_text_never_inherits_verification(desktop, desktop_wire, recorder, cost, route):
    journal, thread, turn, run, rollout = desktop
    execution = seed_legacy(journal, thread, turn, cost)
    origin = journal, execution, thread, turn
    if cost is not None:
        forbid_resettlement(journal)
    if route == "active":
        assert run("--deliver-saved-result", execution)["status"] != "handed_off"
        assert run()["status"] == "hold_reconciliation"
    elif route == "abort":
        with rollout.open("a") as stream:
            stream.write(json.dumps(dict(type="event_msg", payload=dict(type="turn_aborted", turn_id=turn))) + "\n")
        assert run("--recover-saved-result", execution)["status"] == "hold"
    if route != "active":
        assert backend().record_verified_stop(*origin)["status"] == "stopped"
        assert execute(origin)["status"] == "stopped"
    assert_blocked(origin, recorder)
    assert reconcile_usage(*origin, "owner", None)["status"] == "hold_reconciliation"
    assert lookup(origin, desktop_wire, reply(model=B, text="rejected legacy"))["status"] == "hold_reconciliation"
    assert_blocked(origin, recorder)
    assert rows(journal, "desktop_submission_v1", "response_id,reservation,cost") == [(RID, 560, cost)]
    assert ("settled",) not in rows(journal, "desktop_usage_audit_v1", "outcome")

    empty = lookup(origin, desktop_wire, reply())
    assert empty["status"] == "hold_reconciliation" and empty["cost_microusd"] == (cost or 14)
    assert_blocked(origin, recorder)
    if route == "active":
        assert run("--deliver-saved-result", execution)["status"] != "handed_off"
    if cost is None:
        forbid_resettlement(journal)
    fresh = lookup(origin, desktop_wire, reply(text="new evidence", tokens=18))
    assert fresh["status"] == "settled" and fresh["cost_microusd"] == (cost or 14)
    if route == "active":
        assert run("--deliver-saved-result", execution, code=0)["status"] == "handed_off"
        assert recorder.offers == [[thread, turn, "new evidence"]]
    else:
        assert recover_saved_result(*origin, "owner")["result"] == "new evidence"
        assert not recorder.offers
    assert desktop_wire.sends == 0
