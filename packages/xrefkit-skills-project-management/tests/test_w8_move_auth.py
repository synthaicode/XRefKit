"""Offline contract for PM identity.OrganizationVerifier.

OrganizationVerifier.provision(receipts_path) explicitly creates a durable file.
OrganizationVerifier(provider, receipts_path).verify(authorization, scope, now)
returns exactly PRINCIPALS or raises PermissionError. Opening or verifying
must never initialize missing or damaged storage. Only opaque strings select
grants. Grant parties are aliases, receipt and evidence executors canonical IDs.
Provider methods below return copies or None and may raise OSError.
"""

from copy import deepcopy
from itertools import combinations
import multiprocessing
import socket

import pytest

from xrefkit_skills_project_management.identity import OrganizationVerifier
from .test_w8_ready_ops import (
    IDS, PRINCIPALS, REASON, X, enrolled, offline as offline, retire, snapshot,
    stopped, token,
)


PARTIES = ("requester", "approver", "executor")
EVIDENCE = ("queue", "destination")
SCOPED = ("grant", "receipt", *EVIDENCE)
FIELDS = ("root", "repo", "token", "generation", "action", "reason", *IDS)


class Provider:
    def __init__(self, scope, now, suffix=""):
        self.handle = "opaque-17" + suffix
        self.dispatch = scope["receipt"]["dispatch_id"]
        self.resolved = []
        self.outage = None
        self.proof = proof = PRINCIPALS["no_send_proof"] + suffix
        self.records = {
            "grant": dict(id="grant-17" + suffix, scope=deepcopy(scope), expires=now + 10,
                          requester="A", approver="B", executor="C", no_send_proof=proof),
            "receipt": dict(scope=deepcopy(scope), executor=PRINCIPALS["executor"]),
            "alternate": dict(id="other", active=True, roles=[]),
        }
        for party, roles in zip(PARTIES, (["PM"], ["ops"], [])):
            self.records[party] = dict(id=PRINCIPALS[party], active=True, roles=roles)
        for source in EVIDENCE:
            self.records[source] = dict(id=source + "-17" + suffix, source=source,
                                        proof=proof, scope=deepcopy(scope),
                                        executor=PRINCIPALS["executor"],
                                        expires=now + 10, unsent=True)

    def lookup(self, name):
        if name == self.outage:
            raise OSError("offline fixture unavailable")
        return deepcopy(self.records.get(name))

    def grant(self, opaque_string):
        return self.lookup("grant") if opaque_string == self.handle else None

    def identity(self, alias):
        self.resolved.append(alias)
        return self.lookup(dict(zip("ABCD", (*PARTIES, "alternate"))).get(alias, "unknown"))

    def receipt(self, dispatch_id):
        return self.lookup("receipt") if dispatch_id == self.dispatch else None

    def queue(self, proof):
        return self.lookup("queue") if proof == self.proof else None

    def destination(self, proof):
        return self.lookup("destination") if proof == self.proof else None


@pytest.fixture
def prepared(tmp_path):
    job = enrolled(tmp_path)
    row = stopped(job)
    scope = dict(root=str(job.root.resolve()), repo=job.repo, token=token(job),
                 generation=job.witness.generation(), action="retire_unsent",
                 reason=REASON, receipt={k: row[k] for k in IDS})
    path = tmp_path / "receipts.db"
    OrganizationVerifier.provision(path)
    assert path.is_file()
    provider = Provider(scope, job.now)
    job.adapter = OrganizationVerifier(provider, path)
    return job, row, scope, provider, path


def arguments(scope, authorization):
    return dict(receipt=scope["receipt"].copy(), reason=REASON, authorization=authorization)


def test_retirement(prepared):
    job, row, scope, provider, _ = prepared
    provider.resolved.clear()
    job.now += 1
    retire(job, row, arguments(scope, provider.handle))
    assert set(provider.resolved) == set("ABC")
    retired, = job.rows()
    assert retired["state"] == "retired_unsent" and not retired["scopes"]
    assert job.sent() == []
    audit, = job.witness.audit()
    expected = dict(PRINCIPALS, **scope["receipt"], scope=scope, reason=REASON,
                    time=job.now, timestamp=job.now, before="before_send", after="retired_unsent")
    assert {k: audit[k] for k in expected} == expected


def denied(prepared, authorization=None):
    job, row, scope, provider, _ = prepared
    if authorization is None:
        authorization = provider.handle
    before = snapshot(job)
    with pytest.raises(PermissionError):
        retire(job, row, arguments(scope, authorization))
    assert snapshot(job) == before
    assert job.rows() == [row] and set(row["scopes"]) == {X}
    assert job.sent() == []
    # Managed also checks claims. Require the adapter itself to reject them.
    separate = job.tmp / "direct.db"
    OrganizationVerifier.provision(separate)
    verifier = OrganizationVerifier(provider, separate)
    with pytest.raises(PermissionError):
        verifier.verify(authorization, scope, job.now)


@pytest.mark.parametrize("record", SCOPED)
@pytest.mark.parametrize("field", (*FIELDS, "executor"))
def test_mismatch(prepared, record, field):
    data = prepared[3].records[record]
    if field == "executor":
        data[field] = "D" if record == "grant" else "other"
    else:
        target = data["scope"]["receipt"] if field in IDS else data["scope"]
        target[field] += 1 if field == "generation" else "-other"
    denied(prepared)


@pytest.mark.parametrize("record", (*SCOPED, *PARTIES))
@pytest.mark.parametrize("fault", ("missing", "outage"))
def test_unavailable(prepared, record, fault):
    provider = prepared[3]
    if fault == "outage":
        provider.outage = record
    else:
        del provider.records[record]
    denied(prepared)


@pytest.mark.parametrize("record,field", [
    (name, key) for name, keys in [
        ("grant", ("id", "scope", "expires", *PARTIES, "no_send_proof")),
        ("receipt", ("scope", "executor")),
        *((party, ("id", "active", "roles")) for party in PARTIES),
        *((source, ("id", "source", "proof", "scope", "executor", "expires", "unsent"))
          for source in EVIDENCE),
    ] for key in keys
])
def test_missing_field(prepared, record, field):
    del prepared[3].records[record][field]
    denied(prepared)


@pytest.mark.parametrize("record", ("grant", *EVIDENCE))
@pytest.mark.parametrize("offset", (0, -1))
def test_expiry(prepared, record, offset):
    prepared[3].records[record]["expires"] = prepared[0].now + offset
    denied(prepared)


@pytest.mark.parametrize("source", EVIDENCE)
@pytest.mark.parametrize("field", ("proof", "unsent", "source", "id"))
def test_independent_evidence(prepared, source, field):
    records = prepared[3].records
    other = records["destination" if source == "queue" else "queue"]
    records[source][field] = {"proof": "wrong", "unsent": False}.get(field, other[field])
    denied(prepared)


@pytest.mark.parametrize("fault", ["claims", "unknown", *PARTIES, "PM", "ops"])
def test_current_authority(prepared, fault):
    provider = prepared[3]
    if fault == "claims":
        return denied(prepared, dict(PRINCIPALS))
    if fault == "unknown":
        return denied(prepared, "unknown")
    if fault in PARTIES:
        provider.records[fault]["active"] = False
    else:
        provider.records["requester" if fault == "PM" else "approver"]["roles"] = []
    denied(prepared)


@pytest.mark.parametrize("left,right", tuple(combinations(PARTIES, 2)))
def test_canonical_collision(prepared, left, right):
    records = prepared[3].records
    records[left]["id"] = records[right]["id"]
    denied(prepared)


def consume(prepared):
    job, _, scope, provider, _ = prepared
    provider.resolved.clear()
    assert job.adapter.verify(provider.handle, deepcopy(scope), job.now) == PRINCIPALS
    assert set(provider.resolved) == set("ABC")


def child_setup(barrier):
    def block(*args, **kwargs):
        raise AssertionError("unexpected network access")

    socket.getaddrinfo = block
    for name in ("connect", "connect_ex", "bind", "sendto"):
        setattr(socket.socket, name, block)
    attempt.barrier = barrier


def attempt(provider, path, scope, now):
    verifier = OrganizationVerifier(provider, path)
    attempt.barrier.wait(timeout=20)
    try:
        return verifier.verify(provider.handle, scope, now)
    except PermissionError:
        return None


def spawned(prepared, provider, count=1):
    job, _, scope, _, path = prepared
    ctx = multiprocessing.get_context("spawn")
    with ctx.Pool(count, initializer=child_setup, initargs=(ctx.Barrier(count),)) as pool:
        return pool.starmap_async(attempt, [(provider, path, scope, job.now)] * count,
                                  chunksize=1).get(timeout=45)


@pytest.mark.parametrize("reuse", ("all", "grant", "proof", *EVIDENCE, "none"))
def test_restart(prepared, reuse):
    job, _, scope, original, _ = prepared
    consume(prepared)
    fresh = Provider(scope, job.now, "-new")
    if reuse == "all":
        fresh = original
    elif reuse == "proof":
        fresh.proof = fresh.records["grant"]["no_send_proof"] = original.proof
        for source in EVIDENCE:
            fresh.records[source]["proof"] = original.proof
    elif reuse != "none":
        fresh.records[reuse]["id"] = original.records[reuse]["id"]
    expected = dict(PRINCIPALS, no_send_proof=fresh.records["grant"]["no_send_proof"])
    assert spawned(prepared, fresh) == [expected if reuse == "none" else None]


def test_atomic_consumption(prepared):
    results = spawned(prepared, prepared[3], 2)
    assert results.count(PRINCIPALS) == results.count(None) == 1


@pytest.mark.parametrize("damage", ("missing", "empty", "corrupt"))
def test_receipt_loss(prepared, damage):
    job, _, scope, provider, path = prepared
    consume(prepared)
    if damage == "missing":
        path.unlink()
    else:
        path.write_bytes(b"" if damage == "empty" else b"broken")
    before = path.read_bytes() if path.exists() else None
    fresh = Provider(scope, job.now, "-new")
    with pytest.raises(PermissionError):
        OrganizationVerifier(fresh, path).verify(fresh.handle, scope, job.now)
    assert (path.read_bytes() if path.exists() else None) == before
