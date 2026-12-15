"""Approved retries of the original Desktop assignment, using local test doubles."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from threading import Barrier

import pytest

import xrefkit_openai_runtime
from xrefkit_openai_runtime.desktop_admission import Request
from xrefkit_openai_runtime.desktop_dispatch import (
    BudgetQuote, DesktopDispatch, GenerationNotSent, ProviderReceipt,
)


REQUEST = Request("request", "model", "task")


def quote(_):
    return BudgetQuote("purpose", 20, 20)


def preflight_failure(*_):
    raise GenerationNotSent("generation endpoint was never called")


def unexpected_send(*_):
    pytest.fail("ineligible retry reached the provider")


def allowed():
    return True


def test_approved_retry_is_durable_and_single_use(tmp_path):
    journal = tmp_path / "ledger.sqlite"
    child = """
import sys
from pathlib import Path
from xrefkit_openai_runtime.desktop_admission import Request
from xrefkit_openai_runtime.desktop_dispatch import BudgetQuote, DesktopDispatch, GenerationNotSent
def preflight(*_):
    raise GenerationNotSent("input count unavailable")
backend = DesktopDispatch(lambda _: BudgetQuote("purpose", 20, 20), preflight)
first = backend.execute(Path(sys.argv[1]), "execution", Request("request", "model", "task"), lambda: True)
print(first["attempt_id"])
"""
    package_root = str(Path(xrefkit_openai_runtime.__file__).resolve().parents[1])
    first_id = subprocess.check_output(
        [sys.executable, "-c", child, str(journal)], text=True, timeout=20,
        cwd=tmp_path, env=os.environ | {"PYTHONPATH": package_root},
    ).strip()
    calls = []

    def unavailable(execution, request):
        calls.append((execution, request))
        raise GenerationNotSent("still no generation")

    backend = DesktopDispatch(quote, unavailable)
    assert backend.execute(journal, "execution", REQUEST, allowed)["attempt_id"] == first_id
    barrier = Barrier(4)

    def approve(_):
        barrier.wait(timeout=10)
        return backend.execute(journal, "execution", REQUEST, allowed, retry_of=first_id)

    with ThreadPoolExecutor(max_workers=4) as workers:
        results = list(workers.map(approve, range(4)))
    assert calls == [("execution", REQUEST)]
    second = backend.execute(journal, "execution", REQUEST, allowed)
    assert second["reason"] == "generation_preflight_failed"
    assert second["attempt_id"] != first_id
    assert all(row["attempt_id"] == second["attempt_id"] for row in results)
    sent = []

    def accept(execution, request):
        sent.append((execution, request))
        return ProviderReceipt("resp_original", "completed", 7, "saved")

    restarted = DesktopDispatch(quote, accept)
    final = restarted.execute(journal, "execution", REQUEST, allowed, retry_of=second["attempt_id"])
    assert final["execution_id"] == "execution"
    assert final["response_id"] == "resp_original"
    assert final["cost_microusd"] == 7
    assert restarted.execute(journal, "execution", REQUEST, allowed, retry_of=second["attempt_id"]) == final
    stale = restarted.execute(journal, "execution", REQUEST, allowed, retry_of=first_id)
    assert stale["reason"] == "retry_not_eligible"
    assert sent == [("execution", REQUEST)]
    with closing(sqlite3.connect(journal)) as db:
        attempts = db.execute("SELECT attempt_id,retry_of,reservation FROM desktop_attempt_v1 WHERE execution=?",
                              ("execution",)).fetchall()
        assert len({a for a, _, _ in attempts}) == 3
        assert {(parent, amount) for _, parent, amount in attempts} == {
            (None, 20), (first_id, 20), (second["attempt_id"], 20),
        }
        assert db.execute("SELECT reservation,cost,response_id FROM desktop_submission_v1").fetchall() == [
            (20, 7, "resp_original"),
        ]
        assert db.execute("SELECT not_sent FROM desktop_attempt_v1 ORDER BY sequence").fetchall() == [
            (1,), (1,), (0,),
        ]


def test_retry_retains_unknown_exposure_and_checks_current_budget(tmp_path):
    journal = tmp_path / "ledger.sqlite"
    first = DesktopDispatch(quote, preflight_failure).execute(journal, "first", REQUEST, allowed)

    def unknown(*_):
        raise OSError("generation may have been accepted")

    pending = DesktopDispatch(quote, unknown).execute(journal, "second", REQUEST, allowed)
    assert pending["status"] == "hold_reconciliation"
    backend = DesktopDispatch(quote, unexpected_send)
    assert backend.execute(journal, "second", REQUEST, allowed, retry_of=pending["attempt_id"])["reason"] == "retry_not_eligible"
    assert backend.execute(journal, "second", REQUEST, allowed, retry_of=first["attempt_id"])["reason"] == "retry_not_eligible"
    assert backend.execute(journal, "first", REQUEST, allowed, retry_of=first["attempt_id"])["reason"] == "budget_exceeded"
    assert backend.execute(journal, "first", REQUEST, allowed)["attempt_id"] == first["attempt_id"]
    with closing(sqlite3.connect(journal)) as db:
        assert db.execute("SELECT reservation,cost FROM desktop_submission_v1 WHERE execution='second'").fetchone() == (20, None)
        assert db.execute("SELECT count(*) FROM desktop_attempt_v1").fetchone() == (2,)


def test_verified_stop_takes_priority_over_approved_retry(tmp_path):
    journal = tmp_path / "ledger.sqlite"
    execution, _ = REQUEST.acquire(journal, "thread", "turn")
    first = DesktopDispatch(quote, preflight_failure).execute(journal, execution, REQUEST, allowed)
    backend = DesktopDispatch(quote, unexpected_send)
    assert backend.record_verified_stop(journal, execution, "thread", "turn")["status"] == "stopped"
    assert backend.execute(journal, execution, REQUEST, allowed, retry_of=first["attempt_id"])["status"] == "stopped"


def test_legacy_not_sent_requires_approval_and_legacy_unknown_stays_held(tmp_path):
    journal = tmp_path / "ledger.sqlite"
    with closing(sqlite3.connect(journal)) as db, db:
        db.execute("CREATE TABLE desktop_submission_v1(execution TEXT PRIMARY KEY, purpose TEXT NOT NULL,"
                   "reservation INTEGER NOT NULL, response_id TEXT UNIQUE, provider_status TEXT, cost INTEGER)")
        db.executemany("INSERT INTO desktop_submission_v1 VALUES (?, 'purpose', 5, NULL, ?, ?)",
                       [("unsent", "not_submitted", 0), ("unknown", None, None)])
    backend = DesktopDispatch(quote, unexpected_send)
    old = backend.execute(journal, "unsent", REQUEST, allowed)
    assert old["reason"] == "generation_preflight_failed" and old["attempt_id"]
    assert backend.execute(journal, "unsent", REQUEST, allowed)["attempt_id"] == old["attempt_id"]
    unknown = backend.execute(journal, "unknown", REQUEST, allowed)
    assert unknown["status"] == "hold_reconciliation"
    assert backend.execute(journal, "unknown", REQUEST, allowed, retry_of=unknown["attempt_id"])["reason"] == "retry_not_eligible"
    assert backend.execute(journal, "unknown", REQUEST, allowed, retry_of=old["attempt_id"])["reason"] == "retry_not_eligible"
    assert backend.execute(journal, "unsent", REQUEST, allowed, retry_of=old["attempt_id"])["reason"] == "budget_exceeded"
    # The same legacy proof remains usable once there is sufficient budget.
    legacy = DesktopDispatch(lambda _: BudgetQuote("purpose", 25, 20),
                             lambda *_: ProviderReceipt("resp_legacy", "completed", 3))
    assert legacy.execute(journal, "unsent", REQUEST, allowed, retry_of=old["attempt_id"])["response_id"] == "resp_legacy"
