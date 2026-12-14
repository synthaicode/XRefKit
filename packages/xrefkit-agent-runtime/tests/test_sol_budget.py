"""Offline SOL budget checks against a pre-existing SQLite reservation ledger."""

import hashlib
import socket
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest


START = "2026-12-13T13:00:00Z"
END = "2026-12-20T15:00:00Z"
OLD = ("before", 1, "2026-12-13T12:17:53Z", 2_217_234, 1_250_000)


def reservations(profile):
    with closing(sqlite3.connect(profile["ledger"])) as db:
        return db.execute(
            "SELECT request_id, step, timestamp, prior, amount FROM reservations ORDER BY rowid"
        ).fetchall()


@pytest.fixture
def trial(tmp_path, monkeypatch):
    def no_network(*args, **kwargs):
        pytest.fail("reserve must not contact a provider")

    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setattr(socket, "getaddrinfo", no_network)
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    import agent

    monkeypatch.setattr(agent, "timestamp", lambda: START)
    monkeypatch.setattr(agent, "bound_microusd", lambda body: 1)
    endpoint = "https://sol-example.services.ai.azure.com/openai/v1"
    monkeypatch.setattr(agent, "SOL_ENDPOINT_SHA256", hashlib.sha256(endpoint.encode()).hexdigest(),
                        raising=False)
    profile = dict(
        provider="azure-openai",
        endpoint=endpoint,
        deployment="gpt-6.2-sol-1",
        budgetPeriod="sol-20261220",
        ledger=str(tmp_path / "ledger.sqlite"),
        priorMicrousd=0,
        reserveMicrousd=1_250_000,
    )
    with closing(sqlite3.connect(profile["ledger"])) as db, db:
        db.execute("""CREATE TABLE reservations (
            request_id TEXT NOT NULL, step INTEGER NOT NULL, timestamp TEXT NOT NULL,
            prior INTEGER NOT NULL, amount INTEGER NOT NULL CHECK(amount > 0))""")
        db.execute("INSERT INTO reservations VALUES (?,?,?,?,?)", OLD)
    return agent, profile


def test_sol_azure_managed_budget_allows_total_above_95_usd(trial, monkeypatch):
    agent, profile = trial
    assert agent.reserve(profile, {}, "start", 1) == 1
    monkeypatch.setattr(agent, "timestamp", lambda: "2026-12-20T14:59:59Z")
    for number in range(1, 78):
        assert agent.reserve(profile, {}, f"later-{number}", 1) == 1
    rows = reservations(profile)
    assert rows[0] == OLD
    assert rows[1][2] == START
    assert len(rows[1:]) == 78
    assert sum(row[4] for row in rows[1:]) == 97_500_000


@pytest.mark.parametrize("when", ["2026-12-13T12:59:59Z", END, "2026-12-21T00:00:00Z"])
def test_sol_outside_window_refused_before_reserving(trial, monkeypatch, when):
    agent, profile = trial
    monkeypatch.setattr(agent, "timestamp", lambda: when)
    with pytest.raises(agent.Hold):
        agent.reserve(profile, {}, "invalid-time", 1)
    assert reservations(profile) == [OLD]


@pytest.mark.parametrize("override", [
    dict(budgetPeriod="sol-20261221"),
    dict(provider="openai"),
    dict(deployment="gpt-6.2-sol-2"),
    dict(endpoint="https://example-test.services.ai.azure.com/openai/v1"),
])
def test_sol_rejects_unapproved_scope_even_for_small_reservations(trial, override):
    agent, profile = trial
    with pytest.raises(agent.Hold):
        agent.reserve(dict(profile, **override), {}, "wrong-scope", 1)
    assert reservations(profile) == [OLD]


def test_legacy_budget_still_counts_old_reservations_without_opt_in(trial):
    agent, profile = trial
    del profile["budgetPeriod"]
    profile["reserveMicrousd"] = 20_000_000 - OLD[3] - OLD[4] + 1
    with pytest.raises(agent.Hold):
        agent.reserve(profile, {}, "legacy", 1)
    assert reservations(profile) == [OLD]
