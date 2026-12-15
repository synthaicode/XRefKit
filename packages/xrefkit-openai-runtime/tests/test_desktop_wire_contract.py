"""Offline transport contract consumed by #235, #256, #258 and #260."""

from contextlib import closing
import sqlite3

import pytest

from xrefkit_openai_runtime.desktop_admission import Request
from xrefkit_openai_runtime.desktop_dispatch import BudgetQuote
from xrefkit_openai_runtime.desktop_reconcile import reconcile_usage
from xrefkit_openai_runtime.desktop_responses import ResponsesTransport


CREATE = "/v1/responses"
ORIGINAL = CREATE + "/resp_original"
REQUEST = Request("request", "m", "assigned task")


def dispatch(wire):
    return ResponsesTransport("proj_offline", lambda p: p["usage"]["input_tokens"], 2, expected_model="m").dispatch(
        lambda _: BudgetQuote("purpose", 20, 20), cancel_before=wire.time() + 4,
    )


def payload(status, **kw):
    return dict(id="resp_original", status=status, model="m", background=True) | kw


def test_unknown_send_holds_budget_and_never_resends(tmp_path, desktop_wire):
    journal = tmp_path / "ledger"
    backend = dispatch(desktop_wire)
    args = (journal, "original", REQUEST)
    assert backend.execute(*args, lambda: False)["reason"] == "desktop_send_disabled"
    assert desktop_wire.sends == 0
    desktop_wire.expect("POST", CREATE, OSError("provider acknowledgement lost"))
    unknown = backend.execute(*args, lambda: True)
    assert unknown["response_id"] is None and unknown["cost_microusd"] is None
    restarted = dispatch(desktop_wire)
    assert restarted.execute(*args, lambda: True) == unknown
    assert restarted.execute(*args, lambda: True, retry_of=unknown["attempt_id"])["reason"] == "retry_not_eligible"
    assert restarted.execute(journal, "another", REQUEST, lambda: True)["reason"] == "budget_exceeded"
    assert desktop_wire.sends == 1


@pytest.mark.parametrize("stage", ["reserved", "accepted_before_id"])
def test_stop_before_persisted_id_never_cancels(tmp_path, desktop_wire, stage):
    journal = tmp_path / "ledger"
    execution, _ = REQUEST.acquire(journal, "chat", "turn")
    backend = dispatch(desktop_wire)

    def stop():
        result = backend.record_verified_stop(journal, execution, "chat", "turn")
        assert result["status"] == "stopped"
        assert result["response_id"] is None

    def can_send():
        # The first two policy checks are inside the claim transaction. A
        # separate reader sees the new row only after the reservation commits.
        with closing(sqlite3.connect(journal)) as db:
            table = db.execute("SELECT 1 FROM sqlite_master WHERE name='desktop_submission_v1'").fetchone()
            if stage == "reserved" and table and db.execute("SELECT 1 FROM desktop_submission_v1").fetchone():
                stop()
        return True

    if stage == "accepted_before_id":
        def accepted():
            stop()
            return OSError("original response ID not received")
        desktop_wire.expect("POST", CREATE, accepted)
    backend.execute(journal, execution, REQUEST, can_send)
    assert backend.execute(journal, execution, REQUEST, lambda: True)["status"] == "stopped"
    assert desktop_wire.sends == (1 if stage == "accepted_before_id" else 0)
    with closing(sqlite3.connect(journal)) as db:
        assert db.execute("SELECT reservation,cost FROM desktop_submission_v1").fetchone() == (
            20, None if stage == "accepted_before_id" else 0,
        )


@pytest.mark.parametrize("stop_after,should_cancel", [(0, True), (3, True), (4, False)])
def test_stop_after_last_read_checks_cancel_deadline(tmp_path, desktop_wire, stop_after, should_cancel):
    journal = tmp_path / "ledger"
    execution, _ = REQUEST.acquire(journal, "chat", "turn", owner="owner")
    backend = dispatch(desktop_wire)
    desktop_wire.expect("POST", CREATE, payload("in_progress"))
    backend.execute(journal, execution, REQUEST, lambda: True)
    desktop_wire.expect("GET", ORIGINAL, payload("in_progress"))
    reconcile_usage(journal, execution, "chat", "turn", "owner", backend.retrieve)
    desktop_wire.advance(stop_after)
    if should_cancel:
        desktop_wire.expect("POST", ORIGINAL + "/cancel", payload("cancelled"))
    for _ in range(2):
        result = backend.record_verified_stop(journal, execution, "chat", "turn")
        assert result["status"] == "stopped" and result["cost_microusd"] is None
        assert result["response_id"] == "resp_original"
        assert result["provider_status"] == ("cancelled" if should_cancel else "in_progress")
    assert desktop_wire.sends == 1


def test_stopped_owner_reconciliation_settles_late_result_once(tmp_path, desktop_wire):
    journal = tmp_path / "ledger"
    execution, _ = REQUEST.acquire(journal, "chat", "turn", owner="owner")
    backend = dispatch(desktop_wire)
    desktop_wire.expect("POST", CREATE, payload("in_progress"))
    backend.execute(journal, execution, REQUEST, lambda: True)
    desktop_wire.advance(5)
    assert backend.record_verified_stop(journal, execution, "chat", "turn")["status"] == "stopped"
    restarted = dispatch(desktop_wire)
    args = (journal, execution, "chat", "turn")
    assert reconcile_usage(*args, "different-owner", restarted.retrieve)["reason"] == "owner_or_binding_unverified"
    desktop_wire.expect("GET", ORIGINAL, payload("completed", id="resp_wrong", usage={"input_tokens": 7}))
    assert reconcile_usage(*args, "owner", restarted.retrieve)["reason"] == "retrieval_unconfirmed"
    output = [dict(type="message", role="assistant", content=[dict(type="output_text", text="saved")])]
    desktop_wire.expect("GET", ORIGINAL, payload("completed", output=output))
    assert reconcile_usage(*args, "owner", restarted.retrieve)["cost_microusd"] is None
    with closing(sqlite3.connect(journal)) as db:
        assert db.execute("SELECT result_text FROM desktop_result_v1").fetchall() == [("saved",)]
        assert db.execute("SELECT reservation,cost FROM desktop_submission_v1").fetchall() == [(20, None)]
    desktop_wire.expect("GET", ORIGINAL, payload("completed", usage={"input_tokens": 7}, output=output))
    for _ in range(2):
        assert reconcile_usage(*args, "owner", restarted.retrieve)["cost_microusd"] == 7
    assert restarted.execute(journal, execution, REQUEST, lambda: True)["status"] == "stopped"
    assert desktop_wire.sends == 1
    with closing(sqlite3.connect(journal)) as db:
        assert db.execute("SELECT result_text FROM desktop_result_v1").fetchall() == [("saved",)]
        assert db.execute("SELECT cost FROM desktop_submission_v1").fetchall() == [(7,)]
        assert db.execute("SELECT count(*) FROM desktop_usage_audit_v1 WHERE outcome='settled'").fetchone() == (1,)

def test_owner_recovers_missing_output_after_usage_settles_once(tmp_path, desktop_wire):
    from xrefkit_openai_runtime.desktop_handoff import recover_saved_result

    journal = tmp_path / "ledger"
    execution, _ = REQUEST.acquire(journal, "chat", "turn", owner="owner")
    backend = dispatch(desktop_wire)
    desktop_wire.expect("POST", CREATE, payload("in_progress"))
    backend.execute(journal, execution, REQUEST, lambda: True)
    desktop_wire.advance(5)
    backend.record_verified_stop(journal, execution, "chat", "turn")
    args = (journal, execution, "chat", "turn")
    desktop_wire.expect("GET", ORIGINAL, payload("completed", usage={"input_tokens": 7}))
    first = reconcile_usage(*args, "owner", backend.retrieve)
    assert (first["status"], first["reason"], first["cost_microusd"]) == (
        "hold_reconciliation", "result_unavailable", 7,
    )
    with closing(sqlite3.connect(journal)) as db, db:
        db.execute("""CREATE TRIGGER forbid_second_settlement BEFORE UPDATE OF cost ON desktop_submission_v1
                      BEGIN SELECT RAISE(ABORT, 'second settlement'); END""")
    restarted = dispatch(desktop_wire)
    assert reconcile_usage(*args, "other", restarted.retrieve)["reason"] == "owner_or_binding_unverified"
    assert reconcile_usage(*args, "owner", None)["cost_microusd"] == 7
    desktop_wire.expect("GET", ORIGINAL, payload("completed", id="resp_different"))
    failed = reconcile_usage(*args, "owner", restarted.retrieve)
    assert failed["cost_microusd"] == 7 and failed["reason"] == "retrieval_unconfirmed"
    desktop_wire.expect("GET", ORIGINAL, payload("completed"))
    assert reconcile_usage(*args, "owner", restarted.retrieve)["reason"] == "result_unavailable"
    output = [dict(type="message", role="assistant", content=[dict(type="output_text", text="late output")])]
    desktop_wire.expect("GET", ORIGINAL, payload("completed", usage={"input_tokens": 9}, output=output))
    for _ in range(2):
        settled = reconcile_usage(*args, "owner", restarted.retrieve)
        assert settled["status"] == "settled" and settled["cost_microusd"] == 7
    assert recover_saved_result(*args, "owner")["result"] == "late output"
    with closing(sqlite3.connect(journal)) as db:
        assert db.execute("SELECT result_text FROM desktop_result_v1").fetchall() == [("late output",)]
        assert db.execute("SELECT owner,response_id,outcome FROM desktop_usage_audit_v1 ORDER BY attempt").fetchall() == [
            ("owner", "resp_original", reason)
            for reason in ("settled", "retrieval_unconfirmed", "result_unavailable", "already_settled")
        ]
    assert desktop_wire.sends == 1
