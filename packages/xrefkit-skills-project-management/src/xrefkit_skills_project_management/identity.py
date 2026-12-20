"""Offline Managed retirement adapter for a host-supplied organization provider.

Provision once on protected durable storage outside ledger backups. Loss or
rollback requires host intervention. Consumption precedes the Managed commit,
so a failed retirement requires fresh authorization and fresh evidence.
"""

import math
import sqlite3
from contextlib import closing
from hashlib import sha256
from pathlib import Path


_SCHEMA = (
    "CREATE TABLE consumed (digest BLOB PRIMARY KEY "
    "CHECK(typeof(digest) = 'blob' AND length(digest) = 32)) WITHOUT ROWID"
)
_TEXT_FIELDS = ("root", "repo", "token", "action", "reason")
_IDS = ("reservationID", "executionID", "dispatch_id")


def _require(condition):
    if not condition:
        raise PermissionError("retirement authorization denied")


def _identifier(value):
    _require(type(value) is str and value and value == value.strip())
    return value


def _time(value):
    _require(type(value) in (int, float) and math.isfinite(value))
    return value


def _scope(value):
    """Validate both sides before equality, including integer generation."""
    _require(type(value) is dict and set(value) == {*_TEXT_FIELDS, "generation", "receipt"})
    _require(all(type(value[k]) is str and value[k].strip() for k in _TEXT_FIELDS))
    _require(value["action"] == "retire_unsent" and type(value["generation"]) is int)
    receipt = value["receipt"]
    _require(type(receipt) is dict and set(receipt) == set(_IDS))
    for key in _IDS:
        _identifier(receipt[key])
    return value


def _principal(provider, alias, required_role=None):
    identity = provider.identity(_identifier(alias))
    _require(identity["active"] is True)
    roles = identity["roles"]
    _require(type(roles) in (list, tuple, set, frozenset))
    _require(all(type(role) is str and role.strip() for role in roles))
    _require(required_role is None or required_role in roles)
    return _identifier(identity["id"])


def _open(path):
    # mode=rw prevents implicit enrollment even if the file disappears.
    return closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True))


class OrganizationVerifier:
    def __init__(self, provider, receipts_path):
        self.provider = provider
        self.receipts_path = Path(receipts_path).absolute()

    @staticmethod
    def provision(receipts_path):
        """Exclusively create the store. Never reset an existing file."""
        path = Path(receipts_path).absolute()
        path.touch(mode=0o600, exist_ok=False)
        with _open(path) as db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute(_SCHEMA)
            db.commit()

    def _consume(self, grant_id, proof, queue_id, destination_id):
        # Both providers share one evidence namespace, including across runs.
        keys = (("grant", grant_id), ("proof", proof),
                ("evidence", queue_id), ("evidence", destination_id))
        rows = [(sha256((kind + "\0" + value).encode()).digest(),)
                for kind, value in keys]
        with _open(self.receipts_path) as db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            _require(db.execute("SELECT sql FROM sqlite_master").fetchall() == [(_SCHEMA,)])
            _require(db.execute("PRAGMA integrity_check").fetchall() == [("ok",)])
            # A duplicate aborts the batch. Closing without commit rolls it back.
            db.executemany("INSERT INTO consumed VALUES (?)", rows)
            db.commit()

    def verify(self, authorization, scope, now):
        try:
            return self._verify(authorization, scope, now)
        except Exception:
            # Provider errors may contain credentials. Do not propagate them.
            pass
        raise PermissionError("retirement authorization denied")

    def _verify(self, authorization, scope, now):
        _time(now)
        _scope(scope)
        provider = self.provider
        grant = provider.grant(_identifier(authorization))
        _require(_scope(grant["scope"]) == scope and now < _time(grant["expires"]))
        grant_id = _identifier(grant["id"])
        proof = _identifier(grant["no_send_proof"])

        requester = _principal(provider, grant["requester"], "PM")
        approver = _principal(provider, grant["approver"], "ops")
        executor = _principal(provider, grant["executor"])
        _require(len({requester, approver, executor}) == 3)

        receipt = provider.receipt(scope["receipt"]["dispatch_id"])
        _require(_scope(receipt["scope"]) == scope)
        _require(_identifier(receipt["executor"]) == executor)

        evidence = []
        for source, lookup in (("queue", provider.queue), ("destination", provider.destination)):
            record = lookup(proof)
            _require(_identifier(record["source"]) == source)
            _require(_identifier(record["proof"]) == proof and record["unsent"] is True)
            _require(_scope(record["scope"]) == scope)
            _require(_identifier(record["executor"]) == executor)
            _require(now < _time(record["expires"]))
            evidence.append(_identifier(record["id"]))
        _require(evidence[0] != evidence[1])

        self._consume(grant_id, proof, *evidence)
        return dict(requester=requester, requester_role="PM", approver=approver,
                    approver_role="ops", executor=executor, no_send_proof=proof)
