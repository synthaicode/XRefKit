"""Offline preflight. Live identity, immutable audit storage and production
high-water enforcement remain unverified.
"""

from contextlib import closing
from copy import deepcopy
import json
import sqlite3

import pytest

from xrefkit_skills_project_management.managed import SQLiteWitness
from .test_w8_ready_ops import (
    Adapter, IDS, PRINCIPALS, REASON, X, backup, enrolled, grant,
    offline as offline, retire, snapshot, stopped,
)


class TrustedAdapter(Adapter):
    def __init__(self):
        super().__init__()
        self.available = True
        self.roles = {"pat": "PM", "lee": "ops"}
        self.executor = "sam"
        self.proofs = {}

    def verify(self, authorization, scope, now):
        claims = super().verify(authorization, scope, now)
        if not self.available:
            raise PermissionError("identity provider unavailable")
        for party in ("requester", "approver"):
            claims[party + "_role"] = self.roles.get(claims[party])
        claims["executor"] = self.executor
        proof = claims["no_send_proof"]
        evidence = self.proofs.get(proof)
        if not evidence or evidence[0] != scope or now >= evidence[1]:
            raise PermissionError("invalid, expired or spent no-send proof")
        del self.proofs[proof]
        return claims


@pytest.fixture
def prepared(tmp_path):
    job = enrolled(tmp_path)
    job.adapter = TrustedAdapter()
    row = stopped(job)
    args = grant(job, row)
    scope, _, _ = job.adapter.pending[args["authorization"]]
    job.adapter.proofs[PRINCIPALS["no_send_proof"]] = deepcopy(scope), job.now + 5
    return job, row, args, deepcopy(scope)


@pytest.mark.parametrize("fault", [
    "outage", "lost_pm", "lost_ops", "expired", "spent", "requester", "approver",
    "stale", *IDS,
])
def test_denied(prepared, fault):
    job, row, args, scope = prepared
    provider = job.adapter
    if fault == "outage":
        provider.available = False
    elif fault in ("lost_pm", "lost_ops"):
        del provider.roles["pat" if fault == "lost_pm" else "lee"]
    elif fault == "expired":
        job.now += 5  # Authorization remains valid for another five ticks.
    elif fault == "spent":
        provider.verify(args["authorization"], scope, job.now)
        args = grant(job, row)
    elif fault in ("requester", "approver"):
        provider.executor = PRINCIPALS[fault]
    elif fault == "stale":
        with job.service() as service:
            service.stop_new()
        assert job.witness.generation() > scope["generation"]
    else:
        # Replay a different receipt's grant against the valid ledger row.
        other = grant(job, dict(row, **{fault: "0" * 64}))
        assert other["receipt"][fault] != row[fault]
        args["authorization"] = other["authorization"]

    before = snapshot(job)
    with pytest.raises(PermissionError):
        retire(job, row, args)
    assert provider.calls[-1] == (
        args["authorization"], dict(scope, generation=job.witness.generation()), job.now)
    assert snapshot(job) == before
    assert job.rows() == [row] and set(row["scopes"]) == {X}
    assert job.sent() == []


def test_external_record(prepared):
    job, row, args, scope = prepared
    job.now += 1
    retire(job, row, args)
    assert job.adapter.calls == [(args["authorization"], scope, job.now)]
    assert not job.adapter.proofs
    retired, = job.rows()
    assert retired["state"] == "retired_unsent" and not retired["scopes"]
    assert job.sent() == []
    (job.tmp / "host.db").unlink()
    record, = SQLiteWitness(job.tmp / "witness.db").audit()
    expected = dict(PRINCIPALS, **scope["receipt"], scope=scope, reason=REASON,
                    time=job.now, timestamp=job.now, before="before_send", after="retired_unsent")
    assert {key: record[key] for key in expected} == expected


@pytest.mark.parametrize("change", ["edit", "delete"])
def test_generation_accepts_altered_history(prepared, change):
    job, row, args, _ = prepared
    retire(job, row, args)
    generation = job.witness.generation()
    record, = job.witness.audit()
    with closing(sqlite3.connect(job.witness.path)) as db, db:
        if change == "edit":
            record["reason"] = "altered"
            db.execute("UPDATE audit SET record=?", (json.dumps(record),))
        else:
            db.execute("DELETE FROM audit")
    assert job.witness.audit() == ([record] if change == "edit" else [])
    assert job.witness.generation() == generation
    current, = job.rows()
    assert current["state"] == "retired_unsent"
    assert job.sent() == []


def guarded_reopen(job, high_water):
    if job.witness.generation() < high_water:
        raise PermissionError("independent rollback guard")
    return job.rows()


def test_restore_boundaries(prepared):
    job, row, args, scope = prepared
    host, witness = job.tmp / "host.db", job.witness.path
    old_host, old_witness = job.tmp / "old-host.db", job.tmp / "old-witness.db"
    backup(host, old_host)
    backup(witness, old_witness)
    retire(job, row, args)
    high_water = job.witness.generation()  # Held outside both backups.
    assert high_water > scope["generation"]
    assert guarded_reopen(job, high_water)[0]["state"] == "retired_unsent"

    backup(old_host, host)
    with pytest.raises(PermissionError, match="(?i)rollback"):
        job.rows()
    backup(old_witness, witness)
    assert job.witness.generation() == scope["generation"]
    assert job.rows() == [row]
    before = snapshot(job)
    with pytest.raises(PermissionError, match="independent rollback guard"):
        guarded_reopen(job, high_water)
    assert snapshot(job) == before
    assert job.sent() == []
