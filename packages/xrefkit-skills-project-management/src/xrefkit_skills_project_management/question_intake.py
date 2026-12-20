"""Transactional intake of normalized question facts supplied by the host."""

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from hashlib import sha256
from uuid import uuid4

DB = sqlite3.Connection
Ref = tuple[str, int]


@dataclass(frozen=True, slots=True)
class Candidate:
    segment: str
    kind: str
    project: str | None
    question: str | None
    expected: int
    present: str | None = None
    goal: str | None = None
    procedure: bool = False
    missing: tuple[str, ...] = ()
    links: tuple[Ref, ...] = ()
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class Revision:
    question: str
    project: str
    version: int
    prior: int | None
    parent: str | None
    derived_from: str | None
    waits_for: tuple[str, ...]
    label: str
    candidate: Candidate


@dataclass(frozen=True, slots=True)
class Result:
    segment: str
    status: str
    revision: Revision | None


def _identifier(value: str) -> None:
    if type(value) is not str or not value.strip():
        raise ValueError("Expected a nonempty identifier")


def _scope(repo: str, allowed: frozenset[str]) -> None:
    _identifier(repo)
    if type(allowed) is not frozenset:
        raise TypeError("Expected a frozenset of projects")
    for project in allowed:
        _identifier(project)


def _validate(item: Candidate) -> None:
    if type(item) is not Candidate:
        raise TypeError("Expected a Candidate")
    _identifier(item.segment)
    _identifier(item.kind)
    if item.kind not in {"new", "ack", "resume", "correct", "child"}:
        raise ValueError("Unknown candidate kind")
    for value in (item.project, item.question):
        if value is not None:
            _identifier(value)
    for fact in (item.present, item.goal, item.reason):
        if fact is not None and type(fact) is not str:
            raise TypeError("Expected optional text")
    if type(item.expected) is not int or item.expected < 0:
        raise ValueError("Expected a nonnegative version")
    if type(item.procedure) is not bool:
        raise TypeError("Expected a boolean procedure flag")
    if type(item.missing) is not tuple or type(item.links) is not tuple:
        raise TypeError("Expected tuples for missing and links")
    for requirement in item.missing:
        _identifier(requirement)
    for link in item.links:
        if type(link) is not tuple or len(link) != 2:
            raise ValueError("Expected a request and version pair")
        _identifier(link[0])
        if type(link[1]) is not int or link[1] <= 0:
            raise ValueError("Expected a positive request version")


def _label(item: Candidate) -> str:
    if item.present is None:
        return "explore" if item.goal is None else "investigate"
    if item.goal is None:
        return "explore_goals"
    if not item.procedure:
        return "design"
    return "wait" if item.missing else "ready"


@contextmanager
def _transaction(db: DB):
    # Reserve the writer up front when we own the transaction. A savepoint
    # inherits the caller's snapshot and must leave commit to the caller.
    nested = db.in_transaction
    db.execute("SAVEPOINT question_intake" if nested else "BEGIN IMMEDIATE")
    try:
        yield
        db.execute("RELEASE question_intake" if nested else "COMMIT")
    except BaseException:
        if db.in_transaction:
            if nested:
                db.execute("ROLLBACK TO question_intake")
                db.execute("RELEASE question_intake")
            else:
                db.execute("ROLLBACK")
        raise


def _initialized(db: DB) -> bool:
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='question_revisions'"
    ).fetchone() is not None


def _initialize(db: DB) -> None:
    db.execute("""
        CREATE TABLE question_revisions (
            repo TEXT NOT NULL, question TEXT NOT NULL, version INTEGER NOT NULL,
            project TEXT NOT NULL, origin_session TEXT NOT NULL, parent TEXT,
            label TEXT NOT NULL, candidate TEXT NOT NULL,
            PRIMARY KEY (repo, question, version)
        )
    """)
    db.execute("""
        CREATE TABLE question_receipts (
            repo TEXT NOT NULL, session TEXT NOT NULL, utterance TEXT NOT NULL,
            segment TEXT NOT NULL, project TEXT, fingerprint BLOB NOT NULL,
            status TEXT NOT NULL, question TEXT, version INTEGER,
            PRIMARY KEY (repo, session, utterance, segment),
            FOREIGN KEY (repo, question, version)
                REFERENCES question_revisions (repo, question, version)
        )
    """)


def _revision(row) -> Revision:
    question, project, version, parent, label, payload = row
    fields = json.loads(payload)
    fields["missing"] = tuple(fields["missing"])
    fields["links"] = tuple(tuple(link) for link in fields["links"])
    return Revision(question, project, version, version - 1 or None,
                    parent, parent, (), label, Candidate(**fields))


_SELECT = """
    SELECT question, project, version, parent, label, candidate
    FROM question_revisions WHERE repo=? AND question=? AND project=?
"""


def history(db: DB, repo: str, question: str, *, project: str,
            allowed: frozenset[str]) -> tuple[Revision, ...]:
    _scope(repo, allowed)
    _identifier(question)
    _identifier(project)
    if project not in allowed or not _initialized(db):
        return ()
    rows = db.execute(_SELECT + " ORDER BY version", (repo, question, project))
    return tuple(_revision(row) for row in rows)


def _segment(db: DB, repo: str, session: str, utterance: str,
             item: Candidate, allowed: frozenset[str], write) -> Result:
    unavailable = Result(item.segment, "unavailable", None)
    project = item.project
    if project is not None and project not in allowed:
        return unavailable

    origin, current, parent = session, 0, None
    target = item.kind in {"resume", "correct", "child"}
    if target:
        head = db.execute("""
            SELECT project, origin_session, version, parent
            FROM question_revisions WHERE repo=? AND question=?
            ORDER BY version DESC LIMIT 1
        """, (repo, item.question)).fetchone()
        if head is None or head[0] not in allowed:
            return unavailable
        actual, origin, current, parent = head
        if project is None:
            if session != origin:
                return unavailable
            project = actual

    key = (repo, session, utterance, item.segment)
    payload = json.dumps(asdict(item), sort_keys=True, separators=(",", ":"))
    fingerprint = sha256(payload.encode("utf-8")).digest()
    receipt = db.execute("""
        SELECT project, fingerprint, status, question, version
        FROM question_receipts
        WHERE repo=? AND session=? AND utterance=? AND segment=?
    """, key).fetchone()
    if receipt is not None:
        saved_project, saved_hash, status, question, version = receipt
        if saved_project is not None and saved_project not in allowed:
            return unavailable
        if fingerprint != saved_hash:
            return Result(item.segment, "conflict", None)
        revision = None
        if question is not None:
            row = db.execute(_SELECT + " AND version=?",
                             (repo, question, saved_project, version)).fetchone()
            revision = _revision(row)
        return Result(item.segment, status, revision)

    if target and project != actual:
        return unavailable
    if not target and item.question is not None:
        raise ValueError("Only targeted candidates may specify a question")
    if item.kind == "new" and project is None:
        return unavailable

    revision = None
    if item.expected != current:
        status = "stale"
    elif item.kind == "ack":
        status = "ack"
    elif item.kind == "resume":
        status = "resumed"
        row = db.execute(_SELECT + " AND version=?",
                         (repo, item.question, project, current)).fetchone()
        revision = _revision(row)
    else:
        if item.kind == "correct":
            status = "corrected"
            question, version = item.question, current + 1
        else:
            status = "created"
            question, version = uuid4().hex, 1
            origin = session
            parent = item.question if item.kind == "child" else None
        label = _label(item)
        write("""
            INSERT INTO question_revisions
                (repo, question, version, project, origin_session, parent, label, candidate)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (repo, question, version, project, origin, parent, label, payload))
        revision = Revision(question, project, version, version - 1 or None,
                            parent, parent, (), label, item)

    write("""
        INSERT INTO question_receipts
            (repo, session, utterance, segment, project, fingerprint, status, question, version)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (*key, project, fingerprint, status,
          revision.question if revision else None,
          revision.version if revision else None))
    return Result(item.segment, status, revision)


def intake(db: DB, repo: str, session: str, utterance: str,
           candidates: tuple[Candidate, ...], *,
           allowed: frozenset[str]) -> tuple[Result, ...]:
    """Process a turn atomically, leaving any enclosing transaction open."""
    _scope(repo, allowed)
    _identifier(session)
    _identifier(utterance)
    if type(candidates) is not tuple:
        raise TypeError("Expected a tuple of candidates")
    for item in candidates:
        _validate(item)
    if not candidates:
        return ()

    with _transaction(db):
        if not _initialized(db):
            # An unavailable lookup alone must leave even a fresh database intact.
            can_create = any(
                (c.kind == "new" and c.project in allowed)
                or (c.kind == "ack" and (c.project is None or c.project in allowed))
                for c in candidates
            )
            if not can_create:
                return tuple(Result(c.segment, "unavailable", None) for c in candidates)
            _initialize(db)
        # A correction and its branches refer to the same pre-turn revision.
        # Stage their writes until every sibling has passed the usual checks.
        edits = [c.question for c in candidates if c.kind == "correct"]
        if not any(c.kind == "child" and c.question in edits for c in candidates):
            return tuple(_segment(db, repo, session, utterance, item, allowed, db.execute)
                         for item in candidates)

        pending = []

        def stage(sql, params):
            pending.append((sql, params))

        results = tuple(_segment(db, repo, session, utterance, item, allowed, stage)
                        for item in candidates)
        statuses = {r.status for r in results}
        if len(set(edits)) != len(edits) or len({c.segment for c in candidates}) != len(candidates):
            statuses.add("conflict")
        for failure in ("unavailable", "conflict", "stale"):
            if failure in statuses:
                return tuple(Result(c.segment, failure, None) for c in candidates)
        for sql, params in pending:
            db.execute(sql, params)
        return results
