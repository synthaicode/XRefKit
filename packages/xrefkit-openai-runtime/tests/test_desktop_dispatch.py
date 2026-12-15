from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import os
from pathlib import Path
from time import monotonic
import sqlite3
import subprocess
import sys
from uuid import uuid4

import pytest

import xrefkit_openai_runtime
from xrefkit_openai_runtime.desktop_admission import Request
from xrefkit_openai_runtime.desktop_dispatch import BudgetQuote, DesktopDispatch, ProviderReceipt


def test_parallel_replay_reserves_and_submits_once(tmp_path):
    journal = tmp_path / "journal.sqlite"
    request = Request(str(uuid4()), "desktop-model", "Offline request")
    sent = []

    def submit(execution, selected):
        assert selected == request
        with closing(sqlite3.connect(journal)) as db:
            assert db.execute(
                "SELECT reservation, response_id FROM desktop_submission_v1 WHERE execution = ?",
                (execution,),
            ).fetchone() == (20, None)
        sent.append(execution)
        return ProviderReceipt("resp_fixture", "completed", 7)

    quote = lambda _: BudgetQuote("fixture", 20, 20)
    backend = DesktopDispatch(quote, submit)
    with ThreadPoolExecutor(max_workers=4) as workers:
        results = list(workers.map(
            lambda _: backend.execute(journal, "first", request, lambda: True), range(12),
        ))
    assert sent == ["first"]
    assert any(result["status"] == "settled" for result in results)
    replay = DesktopDispatch(quote, submit).execute(journal, "first", request, lambda: True)
    assert replay["response_id"] == "resp_fixture"
    assert replay["cost_microusd"] == 7
    assert backend.execute(journal, "next", request, lambda: True)["reason"] == "budget_exceeded"


def test_failed_submission_retains_reservation_and_never_replays(tmp_path):
    journal = tmp_path / "journal.sqlite"
    request = Request(str(uuid4()), "desktop-model", "Offline request")
    attempts = []

    def submit(execution, _):
        attempts.append(execution)
        raise OSError("simulated lost response")

    quote = lambda _: BudgetQuote("fixture", 30, 20)
    backend = DesktopDispatch(quote, submit)
    assert backend.execute(journal, "first", request, lambda: False)["reason"] == "desktop_send_disabled"
    first = backend.execute(journal, "first", request, lambda: True)
    assert first["status"] == "hold_reconciliation"
    assert DesktopDispatch(quote, submit).execute(journal, "first", request, lambda: True) == first
    assert backend.execute(journal, "next", request, lambda: True)["reason"] == "budget_exceeded"
    assert attempts == ["first"]


def test_response_without_confirmed_usage_keeps_original_id(tmp_path):
    journal = tmp_path / "journal.sqlite"
    request = Request(str(uuid4()), "desktop-model", "Offline request")

    def submit(execution, _):
        assert execution == "first"
        return ProviderReceipt("resp_pending", "in_progress", None)

    backend = DesktopDispatch(lambda _: BudgetQuote("fixture", 20, 20), submit)
    first = backend.execute(journal, "first", request, lambda: True)
    assert first["response_id"] == "resp_pending"
    assert first["status"] == "hold_reconciliation"
    assert backend.execute(journal, "first", request, lambda: True) == first
    assert backend.execute(journal, "next", request, lambda: True)["reason"] == "budget_exceeded"


def test_windows_profile_cap_is_shared_across_journals_and_processes(tmp_path):
    thread, turn, first_id, second_id = (str(uuid4()) for _ in range(4))
    origin = dict(hostId="local", threadId=thread, turnId=turn, status="inProgress")
    rollout = tmp_path / "rollout.jsonl"
    rollout.write_text(json.dumps({
        "type": "turn_context", "payload": {"turn_id": turn, "model": "effective-model"},
    }) + "\n", encoding="utf-8")
    config = tmp_path / "api.json"
    config.write_text('{"enabled":true}', encoding="utf-8")
    task = tmp_path / "task.txt"
    task.write_text("Offline fixture", encoding="utf-8")
    profile_dir = tmp_path / "profile" / "XRefKit"
    profile_dir.mkdir(parents=True)
    with closing(sqlite3.connect(profile_dir / "desktop-api-host.sqlite")) as db, db:
        db.execute("CREATE TABLE desktop_pilot_v1 (execution TEXT PRIMARY KEY)")
        db.execute("INSERT INTO desktop_pilot_v1 VALUES ('historical')")

    package_root = Path(xrefkit_openai_runtime.__file__).resolve().parents[1]
    env = os.environ | {
        "LOCALAPPDATA": str(profile_dir.parent),
        "CODEX_THREAD_ID": thread,
        "PYTHONPATH": str(package_root),
    }
    script = """
import sys
from pathlib import Path
from xrefkit_openai_runtime import desktop_launcher
from xrefkit_openai_runtime.desktop_dispatch import BudgetQuote, DesktopDispatch, ProviderReceipt

root = Path(sys.argv[1])
desktop_launcher.host._local_rollout = lambda _: root / "rollout.jsonl"
desktop_launcher._core_startup = lambda *_, **__: {"status": "core_runtime_ready"}
def submit(execution, request):
    assert request.model == "effective-model"
    (root / (execution + ".send")).touch(exist_ok=False)
    return ProviderReceipt("resp_fixture", "in_progress", None)

backend = DesktopDispatch(lambda _: BudgetQuote("purpose", 20, 20), submit)
raise SystemExit(desktop_launcher.main(sys.argv[2:], dispatch=backend))
"""

    def launch(request_id, journal):
        process = subprocess.run(
            [sys.executable, "-c", script, str(tmp_path), "--check-admission",
             "--turn-id", turn, "--journal", str(journal), "--api-config", str(config),
             "--request-input", str(task), "--request-id", request_id],
            input=(json.dumps(origin) + "\n") * 2, capture_output=True, text=True, env=env, timeout=30,
        )
        assert process.returncode == 2, process.stderr
        return json.loads(process.stdout.splitlines()[-1])

    with ThreadPoolExecutor(max_workers=2) as workers:
        first = workers.submit(launch, first_id, tmp_path / "one.sqlite")
        second = workers.submit(launch, second_id, tmp_path / "two.sqlite")
        outcomes = {first_id: first.result(), second_id: second.result()}
    accepted, = (key for key, value in outcomes.items() if value["status"] == "hold_reconciliation")
    denied, = (key for key, value in outcomes.items() if value.get("reason") == "budget_exceeded")
    assert outcomes[accepted]["response_id"] == "resp_fixture"
    assert launch(accepted, tmp_path / "three.sqlite") == outcomes[accepted]
    assert launch(denied, tmp_path / "four.sqlite")["reason"] == "budget_exceeded"
    assert len(list(tmp_path.glob("*.send"))) == 1
    with closing(sqlite3.connect(profile_dir / "desktop-runtime.sqlite")) as db:
        assert db.execute("SELECT reservation, cost FROM desktop_submission_v1").fetchall() == [(20, None)]
    with closing(sqlite3.connect(profile_dir / "desktop-api-host.sqlite")) as db:
        assert db.execute("SELECT execution FROM desktop_pilot_v1").fetchall() == [("historical",)]


@pytest.mark.parametrize("approved_retry", [False, True])
def test_restart_after_provider_acceptance_before_receipt(tmp_path, approved_retry):
    journal = tmp_path / "restart.sqlite"
    accepted = tmp_path / "provider-accepted"
    child = """
import os
from pathlib import Path
import sys

from xrefkit_openai_runtime.desktop_admission import Request
from xrefkit_openai_runtime.desktop_dispatch import BudgetQuote, DesktopDispatch, GenerationNotSent

def accept(execution, request):
    Path(sys.argv[2]).write_text(execution)
    os._exit(73)

def preflight(*args):
    raise GenerationNotSent("generation never started")

quote = lambda _: BudgetQuote("fixture", 20, 20)
args = (Path(sys.argv[1]), "original", Request("request", "desktop-model", "fixture"), lambda: True)
prior = None
if sys.argv[3] == "retry":
    prior = DesktopDispatch(quote, preflight).execute(*args)["attempt_id"]
DesktopDispatch(quote, accept).execute(*args, retry_of=prior)
"""
    scenario = "retry" if approved_retry else "first"
    process = subprocess.run([sys.executable, "-c", child, str(journal), str(accepted), scenario], timeout=15)
    assert process.returncode == 73
    assert accepted.read_text() == "original"

    def unexpected_submit(*_):
        raise AssertionError("an ambiguous send must never be submitted again")

    backend = DesktopDispatch(lambda _: BudgetQuote("fixture", 20, 20), unexpected_submit)
    request = Request("request", "desktop-model", "fixture")
    outcome = backend.execute(journal, "original", request, lambda: True)
    assert outcome["status"] == "hold_reconciliation"
    assert outcome["response_id"] is None
    if approved_retry:
        with closing(sqlite3.connect(journal)) as db:
            prior_id, = db.execute("SELECT retry_of FROM desktop_attempt_v1 WHERE attempt_id=?",
                                   (outcome["attempt_id"],)).fetchone()
        assert backend.execute(journal, "original", request, lambda: True, retry_of=prior_id) == outcome
    assert backend.execute(journal, "original", request, lambda: True,
                           retry_of=outcome["attempt_id"])["reason"] == "retry_not_eligible"
    assert backend.record_retrieved_receipt(
        journal, "original", ProviderReceipt("unverified", "completed", 7, "fixture"),
    )["reason"] == "response_unconfirmed"
    assert backend.execute(journal, "next", request, lambda: True)["reason"] == "budget_exceeded"


def test_late_receipt_preserves_first_result_and_settles_once(tmp_path):
    journal = tmp_path / "late.sqlite"
    request = Request("request", "desktop-model", "fixture")
    backend = DesktopDispatch(
        lambda _: BudgetQuote("fixture", 20, 20),
        lambda *_: ProviderReceipt("resp_original", "in_progress", None),
    )
    backend.execute(journal, "original", request, lambda: True)
    assert backend.record_retrieved_receipt(
        journal, "original", ProviderReceipt("resp_other", "completed", 1, "wrong"),
    )["reason"] == "response_unconfirmed"
    unknown = backend.record_retrieved_receipt(
        journal, "original", ProviderReceipt("resp_original", "completed", None, "saved"),
    )
    assert unknown["status"] == "hold_reconciliation"
    with ThreadPoolExecutor(max_workers=4) as workers:
        results = list(workers.map(
            lambda _: backend.record_retrieved_receipt(
                journal, "original", ProviderReceipt("resp_original", "completed", 7, "duplicate"),
            ), range(8),
        ))
    assert all(result["cost_microusd"] == 7 for result in results)
    assert backend.record_retrieved_receipt(
        journal, "original", ProviderReceipt("resp_original", "completed", 9, "different"),
    )["cost_microusd"] == 7
    with closing(sqlite3.connect(journal)) as db:
        assert db.execute("SELECT * FROM desktop_result_v1").fetchall() == [("original", "saved")]


def test_handoff_preserves_result_when_acceptance_is_unknown(tmp_path):
    from xrefkit_openai_runtime.desktop_handoff import handoff_result

    journal = tmp_path / "handoff.sqlite"
    request = Request("request", "desktop-model", "fixture")
    execution, _ = request.acquire(journal, "chat", "turn")
    backend = DesktopDispatch(
        lambda _: BudgetQuote("fixture", 20, 20),
        lambda *_: ProviderReceipt("resp_original", "completed", 7, "saved"),
    )
    backend.execute(journal, execution, request, lambda: True)
    deliveries = []

    def deliver(thread, turn, result):
        deliveries.append((thread, turn, result))
        with closing(sqlite3.connect(journal)) as db:
            assert db.execute("SELECT completed FROM desktop_handoff_v1").fetchone() == (0,)
        return False

    assert handoff_result(journal, execution, "wrong", "turn", lambda: True, deliver) == "origin_unconfirmed"
    assert handoff_result(journal, execution, "chat", "turn", lambda: False, deliver) == "origin_unconfirmed"
    for _ in range(2):
        assert handoff_result(
            journal, execution, "chat", "turn", lambda: True, deliver,
        ) == "handoff_unconfirmed"
    assert deliveries == [("chat", "turn", "saved")]
    assert backend.record_verified_stop(journal, execution, "chat", "turn")["status"] == "stopped"
    assert handoff_result(journal, execution, "chat", "turn", lambda: True, deliver) == "origin_stopped"
    assert deliveries == [("chat", "turn", "saved")]
    with closing(sqlite3.connect(journal)) as db:
        assert db.execute("SELECT result_text FROM desktop_result_v1").fetchone() == ("saved",)


def test_late_verified_stop_cancels_original_once_and_holds_unknown_usage(tmp_path):
    journal = tmp_path / "stop.sqlite"
    request = Request("request", "desktop-model", "fixture")
    execution, _ = request.acquire(journal, "chat", "turn")
    sent, cancelled = [], []

    def submit(*_):
        sent.append(execution)
        return ProviderReceipt("resp_original", "in_progress", None, background=True)

    def cancel(response_id):
        cancelled.append(response_id)
        return ProviderReceipt(response_id, "cancelled", None)

    backend = DesktopDispatch(
        lambda _: BudgetQuote("fixture", 20, 20), submit,
        cancel=cancel, cancel_before=monotonic() + 30,
    )
    assert backend.execute(journal, execution, request, lambda: True)["status"] == "hold_reconciliation"
    assert backend.record_verified_stop(journal, execution, "chat", "other")["reason"] == "origin_unconfirmed"
    with ThreadPoolExecutor(max_workers=4) as workers:
        list(workers.map(lambda _: backend.record_verified_stop(journal, execution, "chat", "turn"), range(8)))
    result = backend.execute(journal, execution, request, lambda: True)
    assert result["status"] == "stopped"
    assert result["provider_status"] == "cancelled"
    assert result["cost_microusd"] is None
    assert sent == [execution]
    assert cancelled == ["resp_original"]


def test_verified_stop_without_eligible_response_blocks_replay(tmp_path):
    request = Request("request", "desktop-model", "fixture")
    cases = [
        (None, 30),
        (ProviderReceipt("", "in_progress", None, background=True), 30),
        (ProviderReceipt("resp_original", "in_progress", None, background=True), -1),
        (ProviderReceipt("resp_original", "in_progress", None), 30),
    ]
    for index, (receipt, time_left) in enumerate(cases):
        journal = tmp_path / f"hold-{index}.sqlite"
        execution, _ = request.acquire(journal, "chat", "turn")

        def unexpected_cancel(_):
            raise AssertionError("no eligible response must mean no provider cancellation")

        backend = DesktopDispatch(
            lambda _: BudgetQuote("fixture", 20, 20), lambda *_: receipt,
            cancel=unexpected_cancel, cancel_before=monotonic() + time_left,
        )
        if receipt is not None:
            backend.execute(journal, execution, request, lambda: True)
        assert backend.record_verified_stop(journal, execution, "chat", "turn")["status"] == "stopped"
        assert backend.execute(journal, execution, request, lambda: True)["status"] == "stopped"


def test_stop_racing_completion_preserves_original_result(tmp_path):
    journal = tmp_path / "stop-completion.sqlite"
    request = Request("request", "desktop-model", "fixture")
    execution, _ = request.acquire(journal, "chat", "turn")
    backend = DesktopDispatch(
        lambda _: BudgetQuote("fixture", 20, 20),
        lambda *_: ProviderReceipt("resp_original", "in_progress", None, background=True),
        cancel=lambda original: ProviderReceipt(original, "completed", 7, "late result"),
        cancel_before=monotonic() + 30,
    )
    backend.execute(journal, execution, request, lambda: True)
    result = backend.record_verified_stop(journal, execution, "chat", "turn")
    assert result["status"] == "stopped"
    assert result["provider_status"] == "completed"
    assert result["cost_microusd"] == 7
    with closing(sqlite3.connect(journal)) as db:
        assert db.execute("SELECT result_text FROM desktop_result_v1").fetchone() == ("late result",)


def test_stop_watcher_outlives_launcher_and_keeps_saved_result(tmp_path):
    journal = tmp_path / "watched.sqlite"
    rollout = tmp_path / "rollout.jsonl"
    rollout.write_text("", encoding="utf-8")
    request = Request("request", "desktop-model", "fixture")
    execution, _ = request.acquire(journal, "chat", "turn", owner="fixture-owner")
    backend = DesktopDispatch(
        lambda _: BudgetQuote("fixture", 20, 20),
        lambda *_: ProviderReceipt("resp_original", "completed", None, "saved result"),
    )
    backend.execute(journal, execution, request, lambda: True)
    launcher = """
from pathlib import Path
import sys

from xrefkit_openai_runtime.desktop_stop_watch import launch_stop_watch

launch_stop_watch(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], "chat", "turn", 10)
"""
    subprocess.run([sys.executable, "-c", launcher, str(rollout), str(journal), execution],
                   timeout=5, check=True)
    abort = lambda turn: json.dumps({
        "type": "event_msg", "payload": {"type": "turn_aborted", "turn_id": turn},
    })
    with rollout.open("a", encoding="utf-8") as stream:
        stream.write(abort("different") + "\n" + abort("turn"))
    from time import sleep

    sleep(0.25)
    with closing(sqlite3.connect(journal)) as db:
        assert db.execute("SELECT * FROM desktop_stop_v1").fetchall() == []
    with rollout.open("a", encoding="utf-8") as stream:
        stream.write("\n")
    deadline = monotonic() + 5
    with closing(sqlite3.connect(journal)) as db:
        while not db.execute("SELECT 1 FROM desktop_stop_v1 WHERE execution = ?", (execution,)).fetchone():
            assert monotonic() < deadline, "worker did not record the matching Stop after launcher exit"
            sleep(0.05)
        assert db.execute("SELECT result_text FROM desktop_result_v1").fetchone() == ("saved result",)
    assert backend.execute(journal, execution, request, lambda: True)["status"] == "stopped"


def test_concurrent_owner_readback_audits_one_settlement(tmp_path):
    from threading import Barrier
    from xrefkit_openai_runtime.desktop_reconcile import reconcile_usage

    journal = tmp_path / "concurrent-reconcile.sqlite"
    request = Request("request", "desktop-model", "fixture")
    execution, _ = request.acquire(journal, "chat", "turn", owner="fixture-owner")
    backend = DesktopDispatch(
        lambda _: BudgetQuote("fixture", 20, 20),
        lambda *_: ProviderReceipt("resp_original", "in_progress", None),
    )
    backend.execute(journal, execution, request, lambda: True)
    simultaneous = Barrier(2)

    def retrieve(response_id):
        simultaneous.wait(timeout=5)
        return ProviderReceipt(response_id, "completed", 7, "saved")

    with ThreadPoolExecutor(max_workers=2) as workers:
        outcomes = list(workers.map(
            lambda _: reconcile_usage(journal, execution, "chat", "turn", "fixture-owner", retrieve), range(2),
        ))
    assert [outcome["cost_microusd"] for outcome in outcomes] == [7, 7]
    with closing(sqlite3.connect(journal)) as db:
        assert db.execute("SELECT outcome FROM desktop_usage_audit_v1 ORDER BY outcome").fetchall() == [
            ("already_settled",), ("settled",),
        ]
        assert db.execute("SELECT count(*) FROM desktop_result_v1").fetchone() == (1,)


def test_zero_usage_after_cancel_stays_reserved_until_late_readback(tmp_path):
    from xrefkit_openai_runtime.desktop_reconcile import reconcile_usage

    journal = tmp_path / "cancel-zero.sqlite"
    request = Request("request", "desktop-model", "fixture")
    execution, _ = request.acquire(journal, "chat", "turn", owner="fixture-owner")
    backend = DesktopDispatch(
        lambda _: BudgetQuote("fixture", 20, 20),
        lambda *_: ProviderReceipt("resp_original", "in_progress", None, background=True),
        cancel=lambda rid: ProviderReceipt(rid, "cancelled", 0, background=True),
        cancel_before=monotonic() + 30,
    )
    backend.execute(journal, execution, request, lambda: True)
    assert backend.record_verified_stop(journal, execution, "chat", "turn")["cost_microusd"] is None

    # Reproduce a cancellation journal written by the previous Runtime.
    with closing(sqlite3.connect(journal)) as db, db:
        db.execute("UPDATE desktop_submission_v1 SET cost = 0 WHERE execution = ?", (execution,))
    args = (journal, execution, "chat", "turn", "fixture-owner")
    assert backend.execute(journal, "new", request, lambda: True)["reason"] == "budget_exceeded"
    assert reconcile_usage(*args, lambda rid: ProviderReceipt(rid, "cancelled", 0))["cost_microusd"] is None
    assert reconcile_usage(*args, lambda rid: ProviderReceipt(rid, "cancelled", 7))["cost_microusd"] == 7

    def unexpected_read(_):
        raise AssertionError("settled replay must not query provider")

    assert reconcile_usage(*args, unexpected_read)["cost_microusd"] == 7
    with closing(sqlite3.connect(journal)) as db:
        assert db.execute("SELECT outcome FROM desktop_usage_audit_v1 ORDER BY attempt").fetchall() == [
            ("hold_reconciliation",), ("settled",),
        ]


def test_detached_stop_cancels_original_without_settling_unknown_usage(tmp_path, monkeypatch):
    from xrefkit_openai_runtime.desktop_stop_watch import watch_local_stop

    journal = tmp_path / "late-stop.sqlite"
    rollout = tmp_path / "rollout.jsonl"
    rollout.write_text(json.dumps({
        "type": "event_msg", "payload": {"type": "turn_aborted", "turn_id": "turn"},
    }) + "\n")
    request = Request("request", "desktop-model", "fixture")
    execution, _ = request.acquire(journal, "chat", "turn", owner="fixture-owner")
    backend = DesktopDispatch(
        lambda _: BudgetQuote("fixture", 20, 20),
        lambda *_: ProviderReceipt("resp_original", "in_progress", None, background=True),
    )
    backend.execute(journal, execution, request, lambda: True)
    calls = []

    def wire(method, path, timeout, body, *, project):
        calls.append((method, path, project))
        assert 0 < timeout <= 2
        return 200, {"id": "resp_original", "model": "desktop-model", "status": "cancelled", "background": True,
                     "usage": {"input_tokens": 0, "output_tokens": 0}}

    monkeypatch.setattr("xrefkit_openai_runtime.desktop_host._background_request", wire)
    before = monotonic() + 5
    watch_local_stop(rollout, journal, execution, "wrong", "turn", before,
                     cancel_project="fixture-project", cancel_before=before, cancel_timeout=2)
    assert calls == []
    for _ in range(2):
        watch_local_stop(rollout, journal, execution, "chat", "turn", before,
                         cancel_project="fixture-project", cancel_before=before, cancel_timeout=2)
    assert calls == [("POST", "/v1/responses/resp_original/cancel", "fixture-project")]
    with closing(sqlite3.connect(journal)) as db:
        assert db.execute("SELECT provider_status,cost,reservation FROM desktop_submission_v1").fetchone() == (
            "cancelled", None, 20,
        )


def test_detached_watch_before_id_and_late_id_replay(tmp_path):
    from time import sleep

    journal = tmp_path / "lost-receipt.sqlite"
    rollout = tmp_path / "rollout"
    rollout.write_text("")
    request = Request("request", "m", "fixture")
    execution, _ = request.acquire(journal, "chat", "turn")
    script = """
import os, sys
from pathlib import Path
from xrefkit_openai_runtime.desktop_admission import Request
from xrefkit_openai_runtime.desktop_dispatch import BudgetQuote, DesktopDispatch
from xrefkit_openai_runtime.desktop_stop_watch import launch_stop_watch
journal, rollout = map(Path, sys.argv[1:3])
execution = sys.argv[3]
def arm(attempt):
    launch_stop_watch(rollout, journal, execution, 'chat', 'turn', 10, watch_attempt=attempt)
backend = DesktopDispatch(lambda _: BudgetQuote('fixture', 20, 20), lambda *_: os._exit(72))
backend.execute(journal, execution, Request('request', 'm', 'fixture'), lambda: True, arm_watch=arm)
"""
    child = subprocess.run([sys.executable, "-c", script, str(journal), str(rollout), execution], timeout=8)
    assert child.returncode == 72
    rollout.write_text(json.dumps({"type": "event_msg", "payload": {
        "type": "turn_aborted", "turn_id": "turn",
    }}) + "\n")
    deadline = monotonic() + 8
    with closing(sqlite3.connect(journal)) as db, db:
        while not db.execute("SELECT 1 FROM desktop_stop_v1 WHERE execution=?", (execution,)).fetchone():
            assert monotonic() < deadline, "detached watcher did not record Stop after process exit"
            sleep(0.05)
        assert db.execute("SELECT response_id,reservation,cost FROM desktop_submission_v1").fetchone() == (
            None, 20, None)
        db.execute("UPDATE desktop_submission_v1 SET response_id='resp_late', provider_status='in_progress'")
        db.execute("INSERT INTO desktop_background_v1 VALUES (?)", (execution,))
    def forbidden(*_):
        pytest.fail("the Stop observed before the response ID cannot authorize provider I/O")
    backend = DesktopDispatch(forbidden, forbidden, cancel=forbidden, cancel_before=monotonic() + 5)
    assert backend.record_verified_stop(journal, execution, "chat", "turn")["response_id"] == "resp_late"
    assert backend.execute(journal, execution, request, lambda: True)["status"] == "stopped"


@pytest.mark.parametrize("first_observation", ["legacy", "after_deadline"])
def test_existing_stop_cannot_gain_cancel_authority(tmp_path, first_observation):
    journal = tmp_path / "status.sqlite"
    request = Request("request", "m", "fixture")
    execution, _ = request.acquire(journal, "chat", "turn")
    backend = DesktopDispatch(lambda _: BudgetQuote("p", 20, 20),
                              lambda *_: ProviderReceipt("resp_original", "queued", None, background=True))
    backend.execute(journal, execution, request, lambda: True)
    def forbidden(_):
        pytest.fail("prior stop must remain ineligible")
    from xrefkit_openai_runtime.desktop_dispatch import record_verified_stop
    if first_observation == "legacy":
        with closing(sqlite3.connect(journal)) as db, db:
            db.execute("INSERT INTO desktop_stop_v1(execution) VALUES (?)", (execution,))
    else:
        record_verified_stop(journal, execution, "chat", "turn", cancel=forbidden,
                             cancel_before=monotonic() - 1)
    assert record_verified_stop(journal, execution, "chat", "turn", cancel=forbidden,
                                cancel_before=monotonic() + 10)["status"] == "stopped"


def test_detached_rollback_failure_does_not_lose_cancel_or_stop(tmp_path, monkeypatch):
    from xrefkit_openai_runtime import desktop_stop_watch as watch

    journal = tmp_path / "rollback.sqlite"
    request = Request("request", "m", "fixture")
    execution, _ = request.acquire(journal, "chat", "turn")
    backend = DesktopDispatch(lambda _: BudgetQuote("p", 20, 20),
                              lambda *_: ProviderReceipt("resp_original", "queued", None, background=True))
    attempt = backend.execute(journal, execution, request, lambda: True)["attempt_id"]
    calls = []
    def rollback(target, *, legacy):
        assert target == execution and not legacy
        calls.append(("admission", False))
        if len(calls) == 1:
            raise sqlite3.OperationalError("profile busy")
    def cancel(_, response):
        calls.append(("cancel", response))
        return ProviderReceipt(response, "cancelled", None)
    reads = iter([(True, 50)])
    monkeypatch.setattr(watch.host, "_read_abort", lambda *_: next(reads))
    monkeypatch.setattr(watch.host, "_rollback_stop", rollback)
    monkeypatch.setattr(watch.ResponsesTransport, "cancel", cancel)
    deadline = monotonic() + 5
    watch.watch_local_stop(tmp_path / "rollout", journal, execution, "chat", "turn", deadline,
                           cancel_project="proj_fixture", cancel_before=deadline, cancel_timeout=2,
                           rollback=True, watch_attempt=attempt)
    assert calls == [("admission", False), ("cancel", "resp_original"), ("admission", False)]


@pytest.mark.parametrize("observed_stop", [True, False])
def test_detached_watch_retirement_after_preflight(tmp_path, observed_stop):
    from xrefkit_openai_runtime.desktop_dispatch import GenerationNotSent, record_verified_stop
    from xrefkit_openai_runtime.desktop_handoff import handoff_result

    journal = tmp_path / "preflight.sqlite"
    request = Request("request", "m", "fixture")
    execution, _ = request.acquire(journal, "chat", "turn")
    def unsent(*_):
        raise GenerationNotSent("preflight")
    backend = DesktopDispatch(lambda _: BudgetQuote("p", 20, 20), unsent)
    attempt = backend.execute(journal, execution, request, lambda: True,
                              stopped_origin=lambda: ("chat", "turn") if observed_stop else None)["attempt_id"]
    rollback = []
    def watch(attempt):
        return record_verified_stop(journal, execution, "chat", "turn", watch_attempt=attempt,
                                    rollback=lambda: rollback.append(False))
    with closing(sqlite3.connect(journal)) as db:
        assert db.execute("SELECT count(*) FROM desktop_stop_v1").fetchone() == (int(observed_stop),)
    if observed_stop:
        assert watch(attempt)["status"] == "stopped"
        assert rollback == [False]
    else:
        assert watch(attempt)["reason"] == "watch_retired"
        backend = DesktopDispatch(lambda _: BudgetQuote("p", 20, 20),
                                  lambda *_: ProviderReceipt("resp_child", "completed", 1, "answer"))
        child = backend.execute(journal, execution, request, lambda: True, retry_of=attempt)["attempt_id"]
        assert watch(attempt)["reason"] == "watch_retired"
        assert handoff_result(journal, execution, "chat", "turn", lambda: True, lambda *_: True) == "handed_off"
        assert watch(child)["reason"] == "watch_retired"
        assert rollback == []


@pytest.mark.parametrize("legacy", [False, True])
def test_profile_stop_rollback_and_explicit_enable(tmp_path, monkeypatch, legacy):
    from xrefkit_openai_runtime import desktop_host as host
    from xrefkit_openai_runtime.desktop_dispatch import restore_stop_for_recovery

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    journal = tmp_path / "journal.sqlite"
    request = Request("request", "m", "fixture")
    execution, _ = request.acquire(journal, "chat", "turn")
    if legacy:
        with closing(sqlite3.connect(journal)) as db, db:
            db.execute("CREATE TABLE desktop_stop_v1 (execution TEXT PRIMARY KEY, cancel_claimed INTEGER DEFAULT 0)")
            db.execute("INSERT INTO desktop_stop_v1(execution) VALUES (?)", (execution,))
    backend = DesktopDispatch(lambda _: BudgetQuote("p", 20, 20), lambda *_: pytest.fail("unexpected generation"))
    host._set_admission(True)
    stop = lambda: backend.record_verified_stop(journal, execution, "chat", "turn", rollback_stop=host._rollback_stop)
    assert stop()["status"] == "stopped"
    with host._admission() as db:
        assert db.execute("SELECT enabled FROM desktop_admission_v1").fetchone() == (int(legacy),)
    host._set_admission(True)
    assert stop()["status"] == "stopped"
    with closing(sqlite3.connect(journal)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        assert restore_stop_for_recovery(db, execution, lambda: pytest.fail("no rollout required")) is legacy
    with host._admission() as db:
        assert db.execute("SELECT enabled FROM desktop_admission_v1").fetchone() == (1,)
        assert db.execute("SELECT execution FROM desktop_rollback_v1").fetchall() == [(execution,)]
