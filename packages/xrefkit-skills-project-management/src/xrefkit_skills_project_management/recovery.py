"""Independent SQLite recovery evidence for explicitly enrolled managed pairs.

Keep this file under separate administration, outside ledger/witness backups.
SQLite triggers guard ordinary DML, not an administrator who controls the file.
"""

import json
import sqlite3
from contextlib import closing, contextmanager
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from .reservations import _require


def _rows(db, query, args=()):
    return [tuple(row) for row in db.execute(query, args)]


def _history(db):
    return _rows(db, "SELECT generation, record FROM audit ORDER BY generation")


def _digest(value):
    try:
        encoded = json.dumps(value, separators=(",", ":")).encode("ascii")
    except (TypeError, ValueError) as exc:
        raise PermissionError("invalid recovery data") from exc
    return sha256(encoded).hexdigest()


def _state(db, external, repo):
    # Keep raw record text, including nested fields. Include row identities,
    # absent policy, and every enrolled clone in the committed snapshot.
    return _digest([
        _rows(db, """SELECT repo, dispatch, execution, record FROM pm_reservations
                     WHERE repo=? ORDER BY execution""", (repo,)),
        _rows(db, "SELECT repo, mode FROM pm_reservation_policy WHERE repo=?", (repo,)),
        _rows(external, "SELECT root FROM roots ORDER BY root"),
        _rows(external, "SELECT pair, generation, repo, token, path FROM witness"),
    ])


def _binding(db):
    rows = _rows(db, "SELECT anchor_id, path FROM pm_recovery")
    _require(len(rows) == 1 and all(isinstance(v, str) and v for v in rows[0]),
             "invalid recovery binding")
    return rows[0]


class RecoveryAnchor:
    def __init__(self, path):
        self.path = Path(path).resolve()

    @contextmanager
    def _open(self, *, write=False):
        uri = self.path.as_uri() + ("?mode=rw" if write else "?mode=ro")
        try:
            with closing(sqlite3.connect(uri, uri=True, isolation_level=None)) as db:
                if write:
                    db.execute("PRAGMA synchronous=FULL")
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db
        except sqlite3.Error as exc:
            raise PermissionError("cannot verify recovery anchor") from exc

    def _read(self, anchor):
        rows = _rows(anchor, "SELECT anchor_id, path, generation, state, history FROM head")
        _require(len(rows) == 1, "missing recovery head")
        identity, path, generation, state, digest = rows[0]
        guards = _rows(anchor, """SELECT name FROM sqlite_master
                                  WHERE type='trigger' AND tbl_name='audit'""")
        _require({name for name, in guards} == {"forbid_UPDATE", "forbid_DELETE", "append_only"},
                 "missing or unexpected recovery audit guards")
        history = _history(anchor)
        _require(identity and path == str(self.path) and type(generation) is int
                 and generation >= 0 and digest == _digest(history),
                 "invalid recovery head or evidence")
        return (identity, path), generation, state, history

    def generation(self):
        with self._open() as anchor:
            return self._read(anchor)[1]

    def audit(self):
        with self._open() as anchor:
            try:
                return [json.loads(record) for _, record in self._read(anchor)[3]]
            except (TypeError, ValueError) as exc:
                raise PermissionError("invalid recovery evidence") from exc

    def _initialize(self, anchor, db, external, repo):
        binding = uuid4().hex, str(self.path)
        for store in (db, external):
            store.execute("CREATE TABLE pm_recovery(anchor_id TEXT NOT NULL, path TEXT NOT NULL)")
            store.execute("INSERT INTO pm_recovery VALUES(?, ?)", binding)
        anchor.execute("""CREATE TABLE head(
            anchor_id TEXT PRIMARY KEY, path TEXT NOT NULL, generation INTEGER NOT NULL,
            state TEXT NOT NULL, history TEXT NOT NULL)""")
        anchor.execute("INSERT INTO head VALUES(?, ?, 0, ?, ?)",
                       (*binding, _state(db, external, repo), _digest([])))
        anchor.execute("CREATE TABLE audit(generation INTEGER PRIMARY KEY, record TEXT NOT NULL)")
        # REPLACE can skip SQLite delete triggers, so fence collisions on insert too.
        for event in ("UPDATE", "DELETE"):
            anchor.execute(f"""CREATE TRIGGER forbid_{event} BEFORE {event} ON audit
                BEGIN SELECT RAISE(ABORT, 'immutable recovery evidence'); END""")
        anchor.execute("""CREATE TRIGGER append_only BEFORE INSERT ON audit
            WHEN NEW.generation IS NOT (SELECT generation FROM head)
              OR EXISTS(SELECT 1 FROM audit WHERE generation=NEW.generation)
            BEGIN SELECT RAISE(ABORT, 'invalid recovery generation'); END""")

    def _verify(self, anchor, db, external, repo, generation):
        binding, current, state, history = self._read(anchor)
        _require(binding == _binding(db) == _binding(external)
                 and current == generation and state == _state(db, external, repo)
                 and history == _history(external),
                 "recovery rollback or evidence mismatch")

    def _advance(self, anchor, db, external, repo, generation, expected_record=None):
        history = _history(anchor)
        if expected_record is not None:
            row = (generation, expected_record)
            history.append(row)
            anchor.execute("INSERT INTO audit VALUES(?, ?)", row)
        anchor.execute("UPDATE head SET generation=?, state=?, history=?",
                       (generation + 1, _state(db, external, repo), _digest(history)))
        _require(history == _history(anchor) == _history(external), "retirement history changed")
