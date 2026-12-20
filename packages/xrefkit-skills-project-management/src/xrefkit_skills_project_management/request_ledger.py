"""Repository-scoped request revisions, pair analysis and local owner inboxes."""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from sqlite3 import Connection as DB

Ref = tuple[str, int]


@dataclass(frozen=True, order=True)
class Resource:
    kind: str
    key: str

    def __post_init__(self) -> None:
        if self.kind not in ("file", "capability"):
            raise ValueError("unknown resource kind")


@dataclass(frozen=True)
class Change:
    target: Resource
    effect: str

    def __post_init__(self) -> None:
        if self.effect not in ("write", "add", "remove", "unresolved"):
            raise ValueError("unknown change effect")


@dataclass(frozen=True)
class Request:
    id: str
    owner: str
    criteria: tuple[str, ...]
    reads: tuple[Resource, ...]
    changes: tuple[Change, ...]
    missing: tuple[str, ...] = ()


@dataclass(frozen=True)
class Version:
    ref: Ref
    prior: int | None
    request: Request


@dataclass(frozen=True, order=True)
class Cause:
    source: Ref
    affected: Ref
    target: Resource
    effect: str
    use: str


@dataclass(frozen=True)
class Evidence:
    repo: str
    pair: tuple[Ref, Ref]
    causes: tuple[Cause, ...]
    missing: tuple[str, ...]
    draft: str
    publish: str
    order: tuple[Ref, ...]


def _schema(db: DB) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS pm_request_versions (
            repo TEXT NOT NULL, request_id TEXT NOT NULL, revision INTEGER NOT NULL,
            snapshot TEXT NOT NULL,
            PRIMARY KEY (repo, request_id, revision)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS pm_request_inbox (
            repo TEXT NOT NULL, owner TEXT NOT NULL,
            pair TEXT NOT NULL, evidence TEXT NOT NULL,
            PRIMARY KEY (repo, owner, pair)
        )
    """)


@contextmanager
def _transaction(db: DB, *, write: bool = False) -> Iterator[None]:
    # Serialize writers before checking heads. Never commit a caller's transaction.
    immediate = write and not db.in_transaction
    db.execute("BEGIN IMMEDIATE" if immediate else "SAVEPOINT pm_request_ledger")
    try:
        _schema(db)
        if write:
            # Older ledgers can still be opened by the read-only console.
            db.execute("""
                CREATE TABLE IF NOT EXISTS pm_request_notices (
                    repo TEXT NOT NULL, pair TEXT NOT NULL, PRIMARY KEY (repo, pair)
                )
            """)
        if write and not immediate:
            # Acquire the write lock in a caller's deferred transaction too.
            db.execute("UPDATE pm_request_versions SET revision = revision WHERE 0")
        yield
        db.execute("COMMIT" if immediate else "RELEASE pm_request_ledger")
    except BaseException:
        if db.in_transaction:
            if immediate:
                db.execute("ROLLBACK")
            else:
                db.execute("ROLLBACK TO pm_request_ledger")
                db.execute("RELEASE pm_request_ledger")
        raise


def _version(revision: int, snapshot: str) -> Version:
    data = json.loads(snapshot)
    request = Request(
        data["id"], data["owner"], tuple(data["criteria"]),
        tuple(Resource(**item) for item in data["reads"]),
        tuple(Change(Resource(**item["target"]), item["effect"]) for item in data["changes"]),
        tuple(data["missing"]),
    )
    return Version((request.id, revision), revision - 1 or None, request)


def _latest(db: DB, repo: str, request_id: str) -> Version | None:
    row = db.execute(
        "SELECT revision, snapshot FROM pm_request_versions "
        "WHERE repo = ? AND request_id = ? ORDER BY revision DESC LIMIT 1",
        (repo, request_id),
    ).fetchone()
    return _version(*row) if row else None


def save(db: DB, repo: str, request: Request, *, expected: int) -> Version:
    with _transaction(db, write=True):
        current = _latest(db, repo, request.id)
        revision = current.ref[1] if current else 0
        if expected != revision:
            raise ValueError("stale request revision")
        if current and current.request.owner != request.owner:
            raise ValueError("request owner cannot change")
        snapshot = json.dumps(asdict(request))
        db.execute(
            "INSERT INTO pm_request_versions (repo, request_id, revision, snapshot) "
            "VALUES (?, ?, ?, ?)",
            (repo, request.id, revision + 1, snapshot),
        )
        return _version(revision + 1, snapshot)


def get(db: DB, repo: str, ref: Ref) -> Version:
    with _transaction(db):
        row = db.execute(
            "SELECT revision, snapshot FROM pm_request_versions "
            "WHERE repo = ? AND request_id = ? AND revision = ?",
            (repo, *ref),
        ).fetchone()
        if row is None:
            raise ValueError("unknown request revision")
        return _version(*row)


def _current(db: DB, repo: str, ref: Ref) -> Version:
    version = _latest(db, repo, ref[0])
    if version is None or version.ref != ref:
        raise ValueError("unknown or stale request revision")
    return version


def _compare(repo: str, left: Version, right: Version) -> Evidence:
    pair = (left.ref, right.ref)
    causes: set[Cause] = set()
    gaps: set[str] = set()
    orders: set[tuple[Ref, Ref]] = set()
    for source, affected in ((left, right), (right, left)):
        request = source.request
        gaps.update(f"{request.id}:{field}" for field in request.missing)
        reads = set(affected.request.reads)
        for change in request.changes:
            target, effect = change.target, change.effect
            if effect == "unresolved":
                gaps.add(f"{request.id}:unresolved:{target.kind}:{target.key}")
            if target in reads:
                causes.add(Cause(source.ref, affected.ref, target, effect, "read"))
                if effect == "remove":
                    orders.add((affected.ref, source.ref))
                else:
                    orders.add((source.ref, affected.ref))

    shared = {c.target for c in left.request.changes} & {c.target for c in right.request.changes}
    for target in shared:
        causes.add(Cause(left.ref, right.ref, target, "write", "write"))

    order: tuple[Ref, ...] = ()
    if gaps or shared or len(orders) > 1:
        draft = publish = "hold"
    elif orders:
        draft, publish = "allowed", "dependent"
        order = orders.pop()
    else:
        draft = publish = "parallel"
    return Evidence(repo, pair, tuple(sorted(causes)), tuple(sorted(gaps)), draft, publish, order)


def _pair(db: DB, repo: str, a: Ref, b: Ref) -> tuple[Version, Version]:
    if a[0] == b[0]:
        raise ValueError("a pair requires different requests")
    first, second = sorted((a, b))
    return _current(db, repo, first), _current(db, repo, second)


def analyze(db: DB, repo: str, a: Ref, b: Ref) -> Evidence:
    with _transaction(db):
        return _compare(repo, *_pair(db, repo, a, b))


def deliver(db: DB, repo: str, evidence: Evidence) -> int:
    if evidence.repo != repo or len(evidence.pair) != 2:
        raise ValueError("invalid repository or evidence pair")
    with _transaction(db, write=True):
        left, right = _pair(db, repo, *evidence.pair)
        canonical = _compare(repo, left, right)
        if evidence != canonical:
            raise ValueError("evidence does not match current requests")
        db.execute("DELETE FROM pm_request_notices WHERE repo=? AND pair=?",
                   (repo, json.dumps(canonical.pair)))
        return _notify(db, canonical, {left.request.owner, right.request.owner})


def _notify(db, evidence, owners):
    pair = json.dumps(evidence.pair)
    snapshot = json.dumps(asdict(evidence))
    cursor = db.executemany(
        "INSERT INTO pm_request_inbox (repo, owner, pair, evidence) VALUES (?, ?, ?, ?) "
        "ON CONFLICT (repo, owner, pair) DO UPDATE SET evidence=excluded.evidence "
        "WHERE pm_request_inbox.evidence <> excluded.evidence",
        [(evidence.repo, owner, pair, snapshot) for owner in sorted(owners)],
    )
    return cursor.rowcount


def _delivered_peers(db, repo, version):
    """Include previous revisions so discovery cannot silently replace a prior decision."""
    rows = db.execute(
        "SELECT i.pair FROM pm_request_inbox i WHERE i.repo=? AND i.owner=? "
        "AND NOT EXISTS (SELECT 1 FROM pm_request_notices n "
        "WHERE n.repo=i.repo AND n.pair=i.pair)", (repo, version.request.owner)
    )
    peers = set()
    for (pair,) in rows:
        left, right = json.loads(pair)
        if left[0] == version.request.id:
            peers.add(right[0])
        elif right[0] == version.request.id:
            peers.add(left[0])
    return peers


def _comparison(db, repo, current, other):
    item = _compare(repo, *sorted((current, other), key=lambda v: v.ref))
    owners = {current.request.owner, other.request.owner}
    pair = json.dumps(item.pair)
    rows = dict(db.execute(
        "SELECT owner, evidence FROM pm_request_inbox WHERE repo=? AND pair=?", (repo, pair)
    ))
    snapshot = json.dumps(asdict(item))
    fresh = all(rows.get(owner) == snapshot for owner in owners)
    notice = db.execute("SELECT 1 FROM pm_request_notices WHERE repo=? AND pair=?",
                        (repo, pair)).fetchone()
    return item, fresh, bool(notice)


def _independently_seeded(db, repo, version):
    for key in _delivered_peers(db, repo, version):
        other = _latest(db, repo, key)
        if other:
            item, fresh, notice = _comparison(db, repo, version, other)
            if fresh and not notice and item.draft != "hold":
                return True
    return False


def _coverage(db, repo, current):
    """Compare every head under the caller's write lock, before deciding admission."""
    heads = db.execute(
        "SELECT DISTINCT request_id FROM pm_request_versions WHERE repo=? AND request_id<>?",
        (repo, current.request.id),
    )
    result = []
    for (key,) in heads:
        other = _latest(db, repo, key)
        item, fresh, notice = _comparison(db, repo, current, other)
        if not fresh:
            db.execute("INSERT OR IGNORE INTO pm_request_notices VALUES (?,?)",
                       (repo, json.dumps(item.pair)))
            _notify(db, item, {current.request.owner, other.request.owner})
        result.append((other, item, fresh, notice or not fresh))
    return result


def _evidence(snapshot: str) -> Evidence:
    data = json.loads(snapshot)
    first, second = data["pair"]
    causes = tuple(
        Cause(tuple(c["source"]), tuple(c["affected"]), Resource(**c["target"]),
              c["effect"], c["use"])
        for c in data["causes"]
    )
    return Evidence(
        data["repo"], (tuple(first), tuple(second)), causes, tuple(data["missing"]),
        data["draft"], data["publish"], tuple(map(tuple, data["order"])),
    )


def inbox(db: DB, repo: str, owner: str) -> tuple[Evidence, ...]:
    with _transaction(db):
        rows = db.execute(
            "SELECT evidence FROM pm_request_inbox WHERE repo = ? AND owner = ? ORDER BY rowid",
            (repo, owner),
        )
        return tuple(_evidence(row[0]) for row in rows)
