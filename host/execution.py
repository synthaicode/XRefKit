"""Admission for a trusted bootstrap and its private SQLite queue.

The bootstrap owns inventory, queue, managed witness and work callback. It
must isolate imports and keep approved files stable through execution. This
module neither imports the inspected package nor starts a worker.
"""
import hashlib
import json
import os
import sqlite3
import stat
import secrets
from contextlib import closing, contextmanager
from pathlib import Path
from typing import NamedTuple


class _Binding(NamedTuple):
    package_dir: str
    root: str
    repo: str
    database: str
    identity: str
    sha256: str


def _require(ok, reason):
    if not ok:
        raise PermissionError(reason)


@contextmanager
def _admission():
    try:
        yield
    except PermissionError:
        raise
    except (OSError, sqlite3.Error, KeyError, TypeError, ValueError, RuntimeError) as exc:
        raise PermissionError("cannot verify host admission") from exc


@contextmanager
def _queue_write(conn):
    # Connection context exit does nothing under sqlite3 autocommit=True.
    _require(not conn.in_transaction, "queue connection already in use")
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def _unique_fields(pairs):
    fields = dict(pairs)
    _require(len(fields) == len(pairs), "duplicate inventory field")
    return fields


def _canonical(value):
    path = Path(value)
    _require(str(path.resolve(strict=True)) == str(value), "noncanonical path")
    return path


def _sources(directory):
    # Unlike glob, iterdir propagates directory read failures. Do not follow
    # symlinks or Windows junctions into a different source tree.
    for path in directory.iterdir():
        info = path.lstat()
        _require(not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
                 "redirected package entry")
        if stat.S_ISDIR(info.st_mode):
            yield from _sources(path)
        else:
            _require(stat.S_ISREG(info.st_mode), "invalid package entry")
            if path.suffix.lower() == ".py":
                yield path


def _digest(package):
    names = sorted(path.relative_to(package).as_posix() for path in _sources(package))
    _require("__init__.py" in names and "reservations.py" in names, "incomplete package")
    sha = hashlib.sha256()
    for name in names:
        for data in (name.encode(), (package / name).read_bytes()):
            sha.update(len(data).to_bytes(8, "big"))
            sha.update(data)
    return sha.hexdigest()


def _markers(root, repo, database, identity):
    for directory in (root, *root.parents):
        marker = directory / ".xrefkit-reservations"
        try:
            info = marker.lstat()
        except FileNotFoundError:
            _require(directory != root, "missing reservation marker")
            continue
        _require(stat.S_ISREG(info.st_mode), "invalid reservation marker")
        expected = json.dumps(dict(root=str(directory), repo=repo, database=str(database),
                                   identity=identity), sort_keys=True).encode("ascii")
        with marker.open("rb") as stream:
            _require(stream.read(len(expected) + 1) == expected, "reservation binding mismatch")


def _fingerprint(conn, turn):
    row = conn.execute("""
        SELECT sid, ticket, payload, fingerprint FROM jobs JOIN job_bindings USING(turn)
        WHERE turn=? AND state='ready' AND result IS NULL AND read_token IS NULL
          AND ticket IS NOT NULL AND payload IS NOT NULL
    """, (turn,)).fetchone()
    _require(row is not None, "missing ready work")
    sid, ticket, payload, expected = row
    actual = hashlib.sha256(json.dumps([sid, turn, ticket, payload]).encode()).hexdigest()
    _require(actual == expected, "changed job")
    return actual


class Host:
    def __init__(self, inventory_path, *, witness, registry=None):
        self._inventory = Path(inventory_path).absolute()
        self._registry = None if registry is None else Path(registry)
        self._expected = None
        if self._registry is not None:
            _require(Path(inventory_path).is_absolute() and self._registry.is_absolute(),
                     "absolute host paths required")
        _require(callable(witness), "managed witness required")
        self._witness = witness

    def startup(self, package_dir, root, repo, db):
        with _admission():
            inv = json.loads(self._inventory.read_bytes(), object_pairs_hook=_unique_fields)
            _require(isinstance(inv, dict) and set(inv) == {
                "package_dir", "roots", "repo", "database", "identity", "sha256"
            }, "invalid inventory")
            roots = inv["roots"]
            _require(isinstance(roots, list) and all(
                isinstance(r, str) and Path(r).is_absolute() for r in roots
            ), "invalid registered roots")
            _require(str(package_dir) == inv["package_dir"] and str(root) in roots
                     and str(db) == inv["database"] and repo == inv["repo"],
                     "unregistered execution location")
            identity = inv["identity"]
            _require(all(isinstance(v, str) and v.strip() for v in (repo, identity)),
                     "invalid repository or ledger identity")
            package, root, database = map(_canonical, (package_dir, root, db))
            if self._registry is not None:
                _canonical(self._inventory)
                _require(self._registry.resolve() == self._registry
                         and self._registry not in (database, self._inventory)
                         and not self._registry.is_relative_to(package)
                         and not any(self._registry.is_relative_to(Path(r).resolve()) for r in roots),
                         "registry must be external")
            _require(root.is_dir() and database.is_file(), "invalid checkout or ledger")
            digest = _digest(package)
            _require(digest == inv["sha256"], "unapproved package sources")
            _markers(root, repo, database, identity)
            with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as ledger:
                rows = ledger.execute(
                    "SELECT token FROM pm_reservation_identity WHERE singleton=1"
                ).fetchall()
                _require(rows == [(identity,)], "ledger identity mismatch")
            try:
                managed = self._witness(root, repo, database, identity)
            except Exception as exc:
                raise PermissionError("managed witness unavailable") from exc
            _require(managed is True, "missing managed witness")
            return _Binding(str(package), str(root), repo, str(database), identity, digest)

    def _recheck(self, binding):
        _require(type(binding) is _Binding, "invalid host binding")
        current = self.startup(binding.package_dir, binding.root, binding.repo, binding.database)
        _require(current == binding, "changed host binding")

    def expect(self, turn, binding, fingerprint, check_current):
        """Pin the independently authenticated worker input across lock acquisition."""
        self._expected = (turn, binding, fingerprint)
        self._check_current = check_current

    @contextmanager
    def _external(self, conn, *, enroll=False):
        paths = [path for _, name, path in conn.execute("PRAGMA database_list")
                 if name == "main" and path]
        _require(len(paths) == 1 and conn.in_transaction, "persistent queue transaction required")
        queue = _canonical(paths[0])
        registry = self._registry
        _require(not registry.is_relative_to(queue.parent), "unsafe queue location")
        if not enroll or registry.exists():
            _require(_canonical(registry).is_file(), "invalid registry")
        mode = "rwc" if enroll else "rw"
        with closing(sqlite3.connect(registry.as_uri() + "?mode=" + mode, uri=True)) as db:
            db.execute("PRAGMA synchronous=FULL")
            with _queue_write(db):
                yield db, str(queue)

    def _enroll_external(self, conn, binding):
        with self._external(conn, enroll=True) as (db, path):
            db.execute("""CREATE TABLE IF NOT EXISTS queues(
                path TEXT PRIMARY KEY, nonce TEXT UNIQUE NOT NULL,
                generation INTEGER NOT NULL, binding TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS admissions(
                path TEXT, turn TEXT, fingerprint TEXT NOT NULL, PRIMARY KEY(path,turn))""")
            db.execute("""CREATE TABLE IF NOT EXISTS preclaims(
                path TEXT, turn TEXT, generation INTEGER NOT NULL, PRIMARY KEY(path,turn))""")
            nonce = secrets.token_hex(32)
            db.execute("INSERT INTO queues VALUES(?,?,0,?)", (path, nonce, json.dumps(binding)))
            conn.execute("""CREATE TABLE main.host_enrollment(
                singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                nonce TEXT NOT NULL, generation INTEGER NOT NULL)""")
            conn.execute("INSERT INTO main.host_enrollment VALUES(1,?,0)", (nonce,))
            # Fence legacy entry points before either database commits. A split
            # enrollment must remain fenced even if the queue is restored.
            signal = Path(path).with_name(".managed-required")
            with signal.open("xb") as marker:
                marker.write(b"managed\n")
                marker.flush()
                os.fsync(marker.fileno())

    @contextmanager
    def _current(self, conn, binding):
        with self._external(conn) as (db, path):
            db.execute("SELECT path,turn,fingerprint FROM admissions LIMIT 0")
            db.execute("SELECT path,turn,generation FROM preclaims LIMIT 0")
            row = db.execute("SELECT nonce,generation,binding FROM queues WHERE path=?",
                             (path,)).fetchone()
            _require(row is not None and row[2] == json.dumps(binding), "unregistered queue")
            nonce, generation, _ = row
            local = conn.execute("SELECT singleton,nonce,generation FROM main.host_enrollment")
            _require(local.fetchall() == [(1, nonce, generation)], "stale or replaced queue")
            yield db, path, generation

    def verify_queue(self, conn, binding):
        """Check enrollment before any intake activity on the queue."""
        with _admission(), self._current(conn, binding):
            pass

    def _advance(self, conn, binding, turn, fingerprint, *, claim):
        # Hold the local write lock across the independent external commit.
        # On a split the generation mismatch deliberately requires recovery.
        with self._current(conn, binding) as (db, path, generation):
            if claim:
                admitted = db.execute("SELECT fingerprint FROM admissions WHERE path=? AND turn=?",
                                      (path, turn)).fetchall()
                _require(admitted == [(fingerprint,)], "unverified admission")
                db.execute("INSERT INTO preclaims VALUES(?,?,?)", (path, turn, generation + 1))
            else:
                db.execute("INSERT INTO admissions VALUES(?,?,?)", (path, turn, fingerprint))
            db.execute("UPDATE queues SET generation=generation+1 WHERE path=?", (path,))
        changed = conn.execute("UPDATE main.host_enrollment SET generation=? WHERE singleton=1",
                               (generation + 1,))
        _require(changed.rowcount == 1, "lost enrollment")

    def enroll_queue(self, conn, binding):
        """Fence the entire private queue before starting operations.

        Only trusted bootstrap calls this. The schema object itself is the
        fence, independent of job lifetime and checkout marker availability.
        """
        with _admission(), _queue_write(conn):
            self._recheck(binding)
            if self._registry is not None:
                return self._enroll_external(conn, binding)
            _require(any(name == "main" and path for _, name, path in
                         conn.execute("PRAGMA database_list")), "persistent queue required")
            conn.execute("""CREATE TABLE IF NOT EXISTS main.host_enrollment(
                singleton INTEGER PRIMARY KEY CHECK(singleton=1))""")
            conn.execute("INSERT OR IGNORE INTO main.host_enrollment VALUES(1)")

    def enqueue(self, conn, turn, binding):
        """Attach admission in the caller's queue transaction."""
        with _admission():
            self._check_mode(conn)
            self._recheck(binding)
            fingerprint = _fingerprint(conn, turn)
            conn.execute("""CREATE TABLE IF NOT EXISTS host_bindings(
                turn TEXT PRIMARY KEY, fingerprint TEXT NOT NULL,
                package_dir TEXT NOT NULL, root TEXT NOT NULL, repo TEXT NOT NULL,
                database TEXT NOT NULL, identity TEXT NOT NULL, sha256 TEXT NOT NULL)""")
            conn.execute("INSERT INTO host_bindings VALUES(?,?,?,?,?,?,?,?)",
                         (turn, fingerprint, *binding))
            if self._registry is not None:
                self._advance(conn, binding, turn, fingerprint, claim=False)

    def _check_mode(self, conn):
        if self._registry is None:
            columns = conn.execute("PRAGMA main.table_info(host_enrollment)")
            _require(not any(row[1] == "generation" for row in columns), "registry required")

    def dispatch(self, conn, turn, work):
        """Claim once on a fresh worker connection. The worker owns completion."""
        with _admission():
            _require(callable(work), "invalid worker context")
            with _queue_write(conn):
                self._check_mode(conn)
                fingerprint = _fingerprint(conn, turn)
                row = conn.execute("""
                    SELECT package_dir, root, repo, database, identity, sha256
                    FROM host_bindings WHERE turn=? AND fingerprint=?
                """, (turn, fingerprint)).fetchone()
                _require(row is not None, "missing host binding")
                binding = _Binding(*row)
                self._recheck(binding)
                if self._registry is not None:
                    if self._expected is not None:
                        _require(self._expected == (turn, binding, fingerprint),
                                 "worker input changed")
                        self._check_current()
                    self._advance(conn, binding, turn, fingerprint, claim=True)
                changed = conn.execute(
                    "UPDATE jobs SET state='claimed' WHERE turn=? AND state='ready'", (turn,)
                )
                _require(changed.rowcount == 1, "lost assignment")
        return work()
