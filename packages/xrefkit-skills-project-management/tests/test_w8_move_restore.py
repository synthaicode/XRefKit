"""Offline restore drill for Managed(root, witness, adapter, anchor=RecoveryAnchor(path)).

After stop_new(), retire_unsent(execution, *, receipt, reason, authorization)
uses OrganizationVerifier(provider, receipts_path).verify(authorization, scope, now).
Witness and anchor expose generation() and audit() independently. A fresh
Service must raise PermissionError on open for stale or altered history.
With current history, sending(execution, dispatch_id, recheck) stays forbidden
for the retired issue and enter_serial() may proceed.
"""

import pytest

from .test_w8_move_auth import OrganizationVerifier, Provider, arguments
from .test_w8_move_ledger import corrupt, denied, enrolled, reopen, stores
from .test_w8_ready_ops import (
    IDS, PRINCIPALS, REASON, backup, connect, dump, offline as offline,
    retire, stopped, token,
)


def copy_pair(job, label, *, restore=False):
    for path in stores(job):
        saved = path.with_suffix(f".{label}")
        source, target = (saved, path) if restore else (path, saved)
        assert source.is_file()
        backup(source, target)
        assert dump(target) == dump(source)


def check_retired(job, row, expected):
    retired, = job.rows()
    assert retired["state"] == "retired_unsent" and not retired["scopes"]
    assert {key: retired[key] for key in IDS} == expected["scope"]["receipt"]
    with job.service() as service, pytest.raises(PermissionError):
        service.sending(row["executionID"], row["dispatch_id"], lambda: True)
    assert job.rows() == [retired]
    assert job.witness.audit() == job.anchor.audit() == [expected]
    assert job.sent() == []


@pytest.fixture
def retired_issue(tmp_path):
    job = enrolled(tmp_path)
    row = stopped(job)
    assert job.rows() == [row] and row["state"] == "before_send"
    generation = job.witness.generation()
    assert job.anchor.generation() == generation
    copy_pair(job, "stale")
    print("DRILL stopped before_send, host and witness saved")

    scope = dict(root=str(job.root.resolve()), repo=job.repo, token=token(job),
                 generation=generation, action="retire_unsent", reason=REASON,
                 receipt={key: row[key] for key in IDS})
    receipts = tmp_path / "receipts.db"
    OrganizationVerifier.provision(receipts)
    reads = set()

    class TracedProvider(Provider):
        def lookup(self, name):
            reads.add(name)
            return super().lookup(name)

    provider = TracedProvider(scope, job.now)
    job.adapter = OrganizationVerifier(provider, receipts)
    retire(job, row, arguments(scope, provider.handle))
    assert set(provider.resolved) == set("ABC")
    assert {"requester", "approver", "executor", "receipt", "queue", "destination"} <= reads
    expected = dict(PRINCIPALS, **scope["receipt"], scope=scope, reason=REASON,
                    time=job.now, timestamp=job.now, before="before_send", after="retired_unsent")
    assert job.anchor.generation() == job.witness.generation() == generation + 1
    check_retired(job, row, expected)
    print("DRILL roles and unsent evidence verified, retirement audited, delayed send denied")
    return job, row, expected


def test_restore_pair(retired_issue):
    job, row, expected = retired_issue
    copy_pair(job, "latest")
    anchor = dump(job.path)
    copy_pair(job, "stale", restore=True)
    assert job.witness.generation() < job.anchor.generation()
    assert dump(job.path) == anchor
    for _ in range(2):
        denied(job, lambda: reopen(job))
    print("DRILL stale pair refused twice")

    copy_pair(job, "latest", restore=True)
    assert dump(job.path) == anchor
    assert job.witness.generation() == job.anchor.generation()
    check_retired(job, row, expected)
    with job.service() as service:
        service.enter_serial()
    with connect(job.tmp) as db:
        assert db.execute("SELECT mode FROM pm_reservation_policy WHERE repo=?",
                          (job.repo,)).fetchone() == ("serial",)
    check_retired(job, row, expected)
    print("DRILL latest pair restored, serial, one audit, no sends")


@pytest.mark.parametrize("fault", ["reason", "delete"])
def test_old_witness_audit_refused(retired_issue, fault):
    job, _, expected = retired_issue
    with job.service() as service:
        service.enter_serial()
    generation = job.anchor.generation()
    assert generation > expected["scope"]["generation"] + 1
    corrupt(job, fault)
    assert job.witness.generation() == job.anchor.generation() == generation
    assert job.witness.audit() != job.anchor.audit() == [expected]
    denied(job, lambda: reopen(job))
    print("DRILL old witness audit refused", fault)
