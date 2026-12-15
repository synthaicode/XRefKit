"""Desktop result persistence, offline handoff acknowledgement and audited recovery."""

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from uuid import uuid4

import pytest

import xrefkit_openai_runtime
from xrefkit_openai_runtime import desktop_launcher as launcher
from xrefkit_openai_runtime.desktop_admission import Request
from xrefkit_openai_runtime.desktop_dispatch import BudgetQuote, DesktopDispatch, ProviderReceipt
from xrefkit_openai_runtime.desktop_handoff import handoff_result, recover_saved_result

from desktop_delivery_fixture import DeliveryRecorder


@pytest.fixture
def saved_result(tmp_path):
    journal = tmp_path / "journal.sqlite"
    request = Request("assignment", "model", "offline")
    execution, _ = request.acquire(journal, "chat", "turn", owner="owner")
    backend = DesktopDispatch(lambda _: BudgetQuote("fixture", 10, 10),
                              lambda *_: ProviderReceipt("resp_original", "in_progress", None))
    backend.execute(journal, execution, request, lambda: True)
    return journal, execution, backend, DeliveryRecorder(tmp_path)


@pytest.mark.parametrize("stage", ["after_save", "after_claim", "after_acceptance"])
def test_restart_preserves_result_and_never_reoffers_an_uncertain_handoff(saved_result, stage):
    journal, execution, backend, recorder = saved_result
    args = (journal, execution, "chat", "turn")
    def offer():
        return handoff_result(*args, lambda: True, recorder.accept)

    assert offer() == "result_unavailable"
    if stage != "after_save":
        backend.record_retrieved_receipt(journal, execution, ProviderReceipt("resp_original", "completed", 3, "saved"))
    assert handoff_result(journal, execution, "chat", "wrong", lambda: True, recorder.accept) == "origin_unconfirmed"
    assert handoff_result(*args, lambda: False, recorder.accept) == "origin_unconfirmed"
    assert recorder.offers == []

    # Match the exact package imported by the test runner, including installed wheel checks.
    package = Path(xrefkit_openai_runtime.__file__).resolve().parents[1]
    process = subprocess.run(
        [sys.executable, str(Path(__file__).with_name("desktop_delivery_fixture.py")), str(journal), execution, stage],
        cwd=journal.parent, env=os.environ | {"PYTHONPATH": str(package)}, timeout=15,
    )
    assert process.returncode == 73
    expected_status = "handed_off" if stage == "after_save" else "handoff_unconfirmed"
    for _ in range(2):
        assert offer() == expected_status
    expected_count = 0 if stage == "after_claim" else 1
    assert recorder.offers == [["chat", "turn", "saved"]] * expected_count
    assert recover_saved_result(*args, "owner")["status"] == "hold"
    assert backend.record_verified_stop(*args)["status"] == "stopped"
    assert offer() == "origin_stopped"
    assert recover_saved_result(*args, "wrong")["status"] == "hold"
    for _ in range(2):
        assert recover_saved_result(*args, "owner")["result"] == "saved"
    with closing(sqlite3.connect(journal)) as db:
        assert db.execute("SELECT result_text FROM desktop_result_v1").fetchall() == [("saved",)]
        assert db.execute("SELECT completed FROM desktop_handoff_v1").fetchall() == [(int(stage == "after_save"),)]
        assert db.execute("SELECT owner FROM desktop_recovery_audit_v1").fetchall() == [("owner",)] * 2


@pytest.mark.parametrize("interruption", ["none", "before_rollback", "audit_failure"])
def test_recovery_cli_finishes_stop_rollback_only_once(tmp_path, monkeypatch, capsys, desktop_wire, interruption):
    thread, turn = (str(uuid4()) for _ in range(2))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("CODEX_THREAD_ID", thread)
    owner = "owner"
    monkeypatch.setattr(launcher.host, "authenticated_owner", lambda: owner)
    codex_dir = tmp_path / "codex"
    monkeypatch.setenv("CODEX_HOME", str(codex_dir))
    rollout = codex_dir / "sessions" / f"rollout-test-{thread}.jsonl"
    rollout.parent.mkdir(parents=True)
    def event(target):
        return json.dumps({"type": "event_msg", "payload": {"type": "turn_aborted", "turn_id": target}}) + "\n"
    rollout.write_text(event(str(uuid4())))
    ledger = launcher._desktop_journal()
    ledger.parent.mkdir(parents=True)
    request = Request("assignment", "m", "fixture")
    execution, _ = request.acquire(ledger, thread, turn, owner=owner)
    backend = DesktopDispatch(lambda _: BudgetQuote("p", 10, 10),
                              lambda *_: ProviderReceipt("resp_original", "completed", 3, "saved"))
    backend.execute(ledger, execution, request, lambda: True)
    launcher.host._set_admission(True)

    def recover(expected, target=turn):
        assert launcher.main(["--turn-id", target, "--recover-saved-result", execution]) == expected
        return json.loads(capsys.readouterr().out)

    assert "result" not in recover(2)
    with rollout.open("a") as stream:
        stream.write(event(turn))
    owner = "other"
    assert "result" not in recover(2)
    owner = "owner"
    assert "result" not in recover(2, str(uuid4()))
    with closing(sqlite3.connect(ledger)) as db:
        assert db.execute("SELECT count(*) FROM desktop_stop_v1").fetchone() == (0,)
    with launcher.host._admission() as db:
        assert db.execute("SELECT enabled FROM desktop_admission_v1").fetchone() == (1,)
    if interruption == "before_rollback":
        # Process dies between recording the verified Stop and rolling back the profile.
        assert backend.record_verified_stop(ledger, execution, thread, turn)["status"] == "stopped"
    if interruption == "audit_failure":
        with closing(sqlite3.connect(ledger)) as db, db:
            db.execute("""CREATE TABLE desktop_recovery_audit_v1(
                execution TEXT NOT NULL, owner TEXT NOT NULL,
                accessed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
            db.execute("""CREATE TRIGGER reject_view BEFORE INSERT ON desktop_recovery_audit_v1
                          BEGIN SELECT RAISE(ABORT, 'audit unavailable'); END""")
        assert "result" not in recover(2)
        with launcher.host._admission() as db:
            assert db.execute("SELECT enabled FROM desktop_admission_v1").fetchone() == (0,)
        with closing(sqlite3.connect(ledger)) as db, db:
            assert db.execute("SELECT execution FROM desktop_stop_v1").fetchall() == [(execution,)]
            assert db.execute("SELECT count(*) FROM desktop_recovery_audit_v1").fetchone() == (0,)
            db.execute("DROP TRIGGER reject_view")
        # Recovery now depends entirely on the verified Stop committed before audit failure.
        rollout.rename(rollout.with_suffix(".archived"))
    assert recover(0)["result"] == "saved"
    with launcher.host._admission() as db:
        assert db.execute("SELECT enabled FROM desktop_admission_v1").fetchone() == (0,)
    launcher.host._set_admission(True)
    assert recover(0)["result"] == "saved"
    with launcher.host._admission() as db:
        assert db.execute("SELECT enabled FROM desktop_admission_v1").fetchone() == (1,)
    with closing(sqlite3.connect(ledger)) as db:
        assert db.execute("SELECT count(*) FROM desktop_stop_v1").fetchone() == (1,)
        assert db.execute("SELECT result_text FROM desktop_result_v1").fetchall() == [("saved",)]
        assert db.execute("SELECT owner FROM desktop_recovery_audit_v1").fetchall() == [("owner",)] * 2
    assert desktop_wire.calls == []

@pytest.mark.parametrize("lost_origin", ["host_inactive", "journal_stop"])
def test_expired_origin_after_handoff_claim_has_no_host_offer(saved_result, lost_origin):
    journal, execution, backend, recorder = saved_result
    args = (journal, execution, "chat", "turn")
    backend.record_retrieved_receipt(journal, execution, ProviderReceipt("resp_original", "completed", 3, "saved"))

    def verify_origin():
        # Simulate a host state change precisely after the durable claim.
        with closing(sqlite3.connect(journal)) as db:
            found = db.execute("SELECT 1 FROM sqlite_master WHERE name='desktop_handoff_v1'").fetchone()
            claimed = found and db.execute("SELECT 1 FROM desktop_handoff_v1 WHERE execution=?", (execution,)).fetchone()
        if claimed and lost_origin == "journal_stop":
            backend.record_verified_stop(*args)
        return not (claimed and lost_origin == "host_inactive")

    assert handoff_result(*args, verify_origin, recorder.accept) in {"origin_unconfirmed", "origin_stopped"}
    assert recorder.offers == []
    with closing(sqlite3.connect(journal)) as db:
        assert db.execute("SELECT result_text FROM desktop_result_v1").fetchall() == [("saved",)]
        assert db.execute("SELECT count(*) FROM desktop_handoff_v1").fetchone() == (0,)
    if lost_origin == "host_inactive":
        assert handoff_result(*args, lambda: True, recorder.accept) == "handed_off"
        assert recorder.offers == [["chat", "turn", "saved"]]
    else:
        assert recover_saved_result(*args, "owner")["result"] == "saved"

def test_competing_handoff_cannot_offer_while_first_acceptance_is_pending(saved_result):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    journal, execution, backend, recorder = saved_result
    args = (journal, execution, "chat", "turn")
    backend.record_retrieved_receipt(journal, execution, ProviderReceipt("resp_original", "completed", 3, "saved"))
    entered, release = Event(), Event()

    def slow_accept(*args):
        entered.set()
        assert release.wait(10)
        return recorder.accept(*args)

    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(handoff_result, *args, lambda: True, slow_accept)
        try:
            assert entered.wait(10)
            assert handoff_result(*args, lambda: True, recorder.accept) == "handoff_unconfirmed"
            assert recorder.offers == []
        finally:
            release.set()
        assert pending.result(timeout=10) == "handed_off"
    assert handoff_result(*args, lambda: True, recorder.accept) == "handed_off"
    assert recorder.offers == [["chat", "turn", "saved"]]
