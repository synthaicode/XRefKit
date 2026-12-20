"""Durable internal discovery intake and deterministic Knowledge validity."""
import hashlib
import json
import sqlite3
from contextlib import closing

from .runtime_control.ledger import digest, encode


def knowledge_xid(namespace, key):
    """Preserve the PM domain agreement byte format."""
    raw = json.dumps([namespace, key], ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
    return hashlib.sha256((raw + "\n").encode()).hexdigest()[:12].upper()


class DiscoveryStore:
    """Only the trusted collector owns the database and evidence resolver."""

    def __init__(self, path, evidence):
        self.path, self.evidence = path, evidence
        with closing(sqlite3.connect(path)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS discoveries(
                    source TEXT, oid TEXT, work TEXT, item TEXT, evidence BLOB, receipt TEXT UNIQUE,
                    PRIMARY KEY(source, oid));
                CREATE TABLE IF NOT EXISTS outcomes(receipt TEXT, decision TEXT, candidate TEXT);
            """)

    @staticmethod
    def _receipt(source, row):
        if row is None:
            return {"status": "absent"}
        raw, receipt, data = row
        item = json.loads(raw)
        if hashlib.sha256(data).hexdigest() != item["hash"] or digest([source, item]) != receipt:
            raise ValueError("damaged discovery")
        return dict(status="stored", source=source, observation_id=item["observation_id"],
                    hash=item["hash"], item_digest=digest(item), receipt_id=receipt, unverified=[])

    def get_discovery(self, source, oid):
        with closing(sqlite3.connect(self.path)) as db:
            return self._receipt(source, db.execute(
                "SELECT item,receipt,evidence FROM discoveries WHERE source=? AND oid=?",
                (source, oid)).fetchone())

    def record_discovery(self, source, item):
        work = item.get("work_ref") or item.get("work_id")
        if not (source and work and (item.get("type") or item.get("kind")) and all(
                item.get(k) for k in ("observation_id", "summary", "evidence_ref", "hash", "visibility"))):
            raise ValueError("incomplete observation")
        oid = item["observation_id"]
        old = self.get_discovery(source, oid)
        if old["status"] == "absent":
            data = self.evidence(item["evidence_ref"])
            if not isinstance(data, bytes) or hashlib.sha256(data).hexdigest() != item["hash"]:
                raise ValueError("unverified evidence")
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("INSERT OR IGNORE INTO discoveries VALUES (?,?,?,?,?,?)",
                           (source, oid, work, encode(item), data, digest([source, item])))
            old = self.get_discovery(source, oid)
        return old if old.get("item_digest") == digest(item) else {"status": "conflict"}

    def disposition(self, receipt, decision):
        required = {"new": ["candidate"], "revision": ["candidate"], "reuse": ["xid", "revision"],
                    "discard": ["reason"], "hold": ["owner", "deadline"]}
        kind = decision.get("kind")
        if kind not in required or not all(decision.get(k) for k in required[kind]):
            raise ValueError("incomplete disposition")
        with closing(sqlite3.connect(self.path)) as db, db:
            if not db.execute("SELECT 1 FROM discoveries WHERE receipt=?", (receipt,)).fetchone():
                raise ValueError("unknown receipt")
            db.execute("INSERT INTO outcomes VALUES (?,?,?)", (receipt, encode(decision), decision.get("candidate")))

    def pending(self, work):
        with closing(sqlite3.connect(self.path)) as db:
            return [r[0] for r in db.execute(
                "SELECT receipt FROM discoveries WHERE work=? AND receipt NOT IN (SELECT receipt FROM outcomes)",
                (work,))]

    def origins(self, candidate):
        with closing(sqlite3.connect(self.path)) as db:
            return [r[0] for r in db.execute("SELECT DISTINCT receipt FROM outcomes WHERE candidate=?", (candidate,))]


def decide_validity(query, record, trusted):
    """Only host observations can establish input equality."""
    scope = set(query["scope"])
    reuse, pins, evidence = set(), [], {}
    if record and (record.get("revoked") or record.get("prohibited") or record.get("tampered")):
        verdict = "prohibited"
    elif record is None:
        verdict = "no_match"
    elif not trusted or any(not query.get(k) or query[k] != trusted.get(k)
                            for k in ("rules_rev", "input_rev")) or query.get("evaluated_at") is None:
        verdict = "indeterminate"
    else:
        conditions = record.get("conditions", {})
        before, after = record.get("manifest"), trusted.get("manifest")
        basis = record.get("evidence", {})
        if (not isinstance(conditions, dict) or not isinstance(before, dict) or not isinstance(after, dict) or not isinstance(basis, dict)
                or not conditions.get("rules_rev") or not record.get("revision")
                or not record.get("xid") or not scope or record.get("links") and trusted.get("dependencies_verified") is not True
                or query.get("evidence") and trusted.get("verified_evidence") != query["evidence"]
                or any(not after.get(k) or not before.get(k) or not basis.get(k) for k in scope)
                or any(k not in trusted for k in conditions)):
            verdict = "indeterminate"
        elif any(trusted[k] != v for k, v in conditions.items()):
            verdict = "reinvestigate"
        else:
            changed = {k for k in set(before) | set(after) if before.get(k) != after.get(k)}
            boundary = trusted.get("boundary", {})
            if (changed - scope - set(boundary) or changed and trusted.get("unbounded")
                    or changed and query.get("type") == "Graph" and not changed.issubset(boundary)):
                verdict = "reinvestigate"
            else:
                reuse = scope - changed
                frontier = list(changed)
                visited = set()
                while frontier:
                    key = frontier.pop()
                    if key not in visited:
                        visited.add(key)
                        reuse.difference_update(boundary.get(key, []))
                        frontier.extend(boundary.get(key, []))
                verdict = "reusable" if reuse == scope else "partial" if reuse else "reinvestigate"
                if reuse:
                    pins = [{k: record[k] for k in ("xid", "revision", "manifest")}]
                    pins.extend(trusted.get("dependency_pins", []))
                    evidence = {k: basis[k] for k in sorted(reuse)}
    return dict(verdict=verdict, decision_id=digest([query, record, trusted]), reuse=sorted(reuse),
                investigate=sorted(scope - reuse), pins=pins, evidence=evidence, reasons=[verdict],
                rules_rev=query.get("rules_rev"), evaluated_at=query.get("evaluated_at"))
