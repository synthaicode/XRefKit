"""Explicit, offline enrollment by a trusted host with quiescent roots.

Keep one witness per ledger outside all working trees and ledger backups.
The host protects both marker files and supplies the adapter. Its verify()
authenticates the executor, requester, approver and no-send evidence, checks
the exact scope and expiry, and consumes the credential once. No recovery
or enrollment is attempted by opening a service.
"""

import json
import sqlite3
import stat
from contextlib import closing, contextmanager, nullcontext
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

from . import request_ledger as ledger
from .recovery import RecoveryAnchor, _binding
from .reservations import (
    _CONTROL, _MARKER, _canonical_binding, _install_marker, _require, _schema,
    database, protected,
)


class SQLiteWitness:
    def __init__(self, path):
        self.path = Path(path).resolve()

    @contextmanager
    def _open(self, *, write=False):
        # URI mode prevents sqlite from silently creating a missing witness.
        uri = self.path.as_uri() + ("?mode=rw" if write else "?mode=ro")
        try:
            connection = sqlite3.connect(uri, uri=True, isolation_level=None)
        except sqlite3.Error as exc:
            raise PermissionError("cannot open reservation witness") from exc
        with closing(connection) as db:
            try:
                if write:
                    db.execute("PRAGMA synchronous=FULL")
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            except sqlite3.Error as exc:
                raise PermissionError("cannot lock reservation witness") from exc
            yield db

    def generation(self):
        with self._open() as db:
            return db.execute("SELECT generation FROM witness WHERE id=1").fetchone()[0]

    def audit(self):
        with self._open() as db:
            return [json.loads(record) for record, in db.execute(
                "SELECT record FROM audit ORDER BY generation")]


class _WriteTransaction(tuple):
    # Preserve three-value unpacking while keeping evidence local to this write.
    expected_record = None


class Managed:
    def __init__(self, root, witness, adapter, *, checkpoint=None, anchor=None):
        _require(anchor is None or isinstance(anchor, RecoveryAnchor), "invalid recovery anchor")
        self.anchor = anchor
        self.root = Path(root).resolve()
        self.witness = witness
        self.adapter = adapter
        self.checkpoint = checkpoint if checkpoint is not None else lambda name: None

    def _location(self, db, root):
        try:
            self._check_paths(db, root)
        except (OSError, sqlite3.Error) as exc:
            raise PermissionError("cannot verify external store locations") from exc

    def _check_paths(self, db, root):
        path = self.witness.path
        _require(root.is_dir() and database(db) and not path.is_relative_to(root)
                 and path == path.resolve() and path != Path(database(db)).resolve()
                 and not (path.exists() and path.samefile(database(db))),
                 "independent external witness required")
        if self.anchor is not None:
            recovery = self.anchor.path
            _require(recovery == recovery.resolve() and not recovery.is_relative_to(root)
                     and recovery not in (path, Path(database(db)).resolve()),
                     "independent external recovery anchor required")

    def _recovery(self, *, write=False):
        if self.anchor is None:
            return nullcontext()
        return self.anchor._open(write=write)

    def _control(self, db, pair):
        # An anchored root must never match a legacy pair, even if both
        # databases lose their pm_recovery tables.
        if self.anchor is None:
            return pair
        return json.dumps([pair, *_binding(db)])

    def _install(self, db, repo, root, pair):
        self._location(db, root)
        _require(not protected(root), "root already protected")
        _install_marker(root, _canonical_binding(root, db, repo), pair=self._control(db, pair))

    def provision(self, db, repo):
        """One-time setup. Never overwrite even an empty or damaged witness."""
        _require(not db.in_transaction and isinstance(repo, str) and repo.strip(),
                 "repository and independent transaction required")
        self._location(db, self.root)
        _require(not protected(self.root), "root already protected")
        with ledger._transaction(db, write=True):
            _require(not db.execute(
                "SELECT 1 FROM sqlite_master WHERE lower(name) IN "
                "('pm_reservation_managed', 'pm_recovery')"
            ).fetchone(), "already managed")
            try:
                if self.anchor is not None:
                    _require(not self.anchor.path.exists(), "recovery anchor already exists")
                self.witness.path.touch(exist_ok=False)
                if self.anchor is not None:
                    self.anchor.path.touch(exist_ok=False)
            except OSError as exc:
                raise PermissionError("cannot provision external stores") from exc
            _schema(db)
            pair = uuid4().hex
            token, = db.execute(
                "SELECT token FROM pm_reservation_identity WHERE singleton=1").fetchone()
            db.execute("""CREATE TABLE pm_reservation_managed(
                id INTEGER PRIMARY KEY CHECK(id=1), pair TEXT NOT NULL,
                generation INTEGER NOT NULL)""")
            db.execute("INSERT INTO pm_reservation_managed VALUES(1, ?, 0)", (pair,))
            with self.witness._open(write=True) as external:
                external.execute("""CREATE TABLE witness(
                    id INTEGER PRIMARY KEY CHECK(id=1), pair TEXT NOT NULL,
                    generation INTEGER NOT NULL, repo TEXT NOT NULL,
                    token TEXT NOT NULL, path TEXT NOT NULL)""")
                external.execute("INSERT INTO witness VALUES(1, ?, 0, ?, ?, ?)",
                                 (pair, repo, token, str(self.witness.path)))
                external.execute("CREATE TABLE roots(root TEXT PRIMARY KEY)")
                external.execute("INSERT INTO roots VALUES(?)", (str(self.root),))
                external.execute("CREATE TABLE audit(generation INTEGER PRIMARY KEY, record TEXT)")
                with self._recovery(write=True) as anchor:
                    if anchor is not None:
                        self.anchor._initialize(anchor, db, external, repo)
                    self._install(db, repo, self.root, pair)
                    self._commit(external, anchor)

    def enroll_root(self, db, repo, root):
        """Enroll another clone through an already enrolled, current root."""
        root = Path(root).resolve()
        with self.write(db, repo) as (external, _, _):
            self._install(db, repo, root, self._pair(db)[0])
            external.execute("INSERT INTO roots VALUES(?)", (str(root),))

    @staticmethod
    def _pair(db):
        row = db.execute("""SELECT pair, generation, token
            FROM pm_reservation_managed JOIN pm_reservation_identity
            ON id=singleton WHERE id=1""").fetchone()
        _require(row, "missing managed ledger identity")
        return tuple(row)

    def _check(self, db, repo, external, anchor):
        try:
            pair, generation, token = self._pair(db)
            _require(isinstance(pair, str) and len(pair) == 32
                     and all(c in "0123456789abcdef" for c in pair)
                     and type(generation) is int and generation >= 0,
                     "invalid managed identity or generation")
            current = external.execute(
                "SELECT pair, generation, token, repo, path FROM witness WHERE id=1").fetchone()
            _require(current == (pair, generation, token, repo, str(self.witness.path)),
                     "reservation rollback or witness mismatch")
            _require(external.execute("SELECT 1 FROM roots WHERE root=?",
                                      (str(self.root),)).fetchone(), "unenrolled root")
            if anchor is None:
                for store in (db, external):
                    _require(not store.execute(
                        "SELECT 1 FROM sqlite_master WHERE lower(name)='pm_recovery'"
                    ).fetchone(), "recovery anchor required")
            else:
                self.anchor._verify(anchor, db, external, repo, generation)
            for name, expected in ((_CONTROL, self._control(db, pair).encode("ascii")),
                                   (_MARKER, _canonical_binding(self.root, db, repo))):
                marker = self.root / name
                _require(stat.S_ISREG(marker.lstat().st_mode), "invalid managed marker")
                with marker.open("rb") as stream:
                    _require(stream.read(len(expected) + 1) == expected,
                             "managed binding mismatch")
            return external, generation, token
        except PermissionError:
            raise
        except (sqlite3.Error, OSError, TypeError, ValueError) as exc:
            raise PermissionError("cannot verify managed pair or ledger rollback") from exc

    def validate(self, db, repo):
        self._location(db, self.root)
        with self.witness._open() as external, self._recovery() as anchor:
            self._check(db, repo, external, anchor)

    def _commit(self, external, anchor):
        # Keep the ledger writer lock until all external stores are durable.
        # A split commit leaves a generation mismatch fencing every clone.
        if anchor is not None:
            self.checkpoint("before_anchor_commit")
            anchor.execute("COMMIT")
        self.checkpoint("before_witness_commit")
        external.execute("COMMIT")
        self.checkpoint("before_ledger_commit")

    @contextmanager
    def write(self, db, repo):
        _require(not db.in_transaction, "managed write requires its own commit")
        self._location(db, self.root)
        with ledger._transaction(db, write=True):
            with self.witness._open(write=True) as external, self._recovery(write=True) as anchor:
                transaction = _WriteTransaction(self._check(db, repo, external, anchor))
                yield transaction
                db.execute("UPDATE pm_reservation_managed SET generation=generation+1 WHERE id=1")
                external.execute("UPDATE witness SET generation=generation+1 WHERE id=1")
                if anchor is not None:
                    self.anchor._advance(anchor, db, external, repo, transaction[1],
                                         transaction.expected_record)
                self._commit(external, anchor)

    def authorize(self, transaction, repo, receipt, reason, authorization, now):
        external, generation, token = transaction
        ids = ("reservationID", "executionID", "dispatch_id")
        _require(authorization is not None and isinstance(reason, str) and reason.strip()
                 and set(receipt) == set(ids), "scoped retirement authorization required")
        scope = dict(root=str(self.root), repo=repo, token=token, generation=generation,
                     action="retire_unsent", receipt=receipt, reason=reason)
        _require(callable(getattr(self.adapter, "verify", None)), "trusted adapter required")
        claims = self.adapter.verify(authorization, deepcopy(scope), now)
        principals = ("requester", "approver", "executor")
        fields = (*principals, "no_send_proof", "requester_role", "approver_role")
        _require(isinstance(claims, dict) and all(
            isinstance(claims.get(k), str) and claims[k].strip() for k in fields)
            and claims["requester_role"] == "PM" and claims["approver_role"] == "ops"
            and len({claims[k].strip() for k in principals}) == 3,
            "distinct authenticated principals and no-send proof required")
        audit = {k: claims[k] for k in fields}
        audit.update(receipt, reason=reason, time=now, timestamp=now, scope=scope,
                     before="before_send", after="retired_unsent")
        record = json.dumps(audit)
        if self.anchor is not None:
            transaction.expected_record = record
        self.checkpoint("before_audit_insert")
        external.execute("INSERT INTO audit VALUES(?, ?)", (generation, record))
        if self.anchor is not None:
            _require(external.execute("SELECT record FROM audit WHERE generation=?",
                                      (generation,)).fetchall() == [(record,)],
                     "retirement evidence not persisted")
        self.checkpoint("after_audit_insert")
        return claims["approver"]
