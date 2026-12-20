"""Standard catalog adapters. Trusted callbacks are installed by the host only."""
import hashlib
import json
import sqlite3
from contextlib import closing

from ..knowledge_ports import decide_validity, knowledge_xid
from ..runtime_control.ledger import digest, encode
from . import knowledge_edits as edits
from .audit import _process_lock


def _key(query):
    key = query["key"].strip()
    namespace = query.get("namespace", "local").strip()
    if not key or not namespace:
        raise ValueError("empty Knowledge identity")
    return namespace, key


class KnowledgeReader:
    def __init__(self, catalog, *, inputs=None, generations=None, identities=None):
        self.catalog = catalog
        self.root = catalog.repo_root
        self.inputs = inputs
        self.generations = generations
        self.identities = identities

    def readback(self, xid):
        row = edits.load_registry(self.root).get(xid)
        if not row or not row.get("active"):
            return dict(xid=xid, revision=None)
        rev = row.get("revision") or row["content_hash"]
        edits._verify_publication(self.root, row, rev)
        body = self.catalog.expand_knowledge(xid)["content"]
        if body != (self.root / row["path"]).read_text(encoding="utf-8"):
            raise ValueError("catalog readback mismatch")
        result = dict(row.get("metadata", {}), xid=xid, revision=rev)
        if self.generations:
            service, observed = self.generations(xid, rev)
            result.update(service_xid=service, generations=observed)
        return result

    def resolve_knowledge_identity(self, query):
        namespace, key = _key(query)
        if self.identities:
            owner = self.identities(namespace, key)
            if owner:
                if owner["catalog"] != "local":
                    return dict(status="foreign", catalog=owner["catalog"], xid=owner["xid"])
                active = self.readback(owner["xid"])
                if not active["revision"]:
                    raise ValueError("unverified local identity")
                return dict(status="found", catalog="local", xid=owner["xid"], revision=active["revision"])
        matches = []
        for xid, row in edits.load_registry(self.root).items():
            if not row.get("active"):
                continue
            data = row.get("metadata", {})
            if (data.get("namespace"), data.get("key")) == (namespace, key):
                matches.append(xid)
        if len(matches) > 1:
            raise ValueError("ambiguous identity")
        if matches:
            xid, = matches
            return dict(status="found", catalog="local", xid=xid, revision=self.readback(xid)["revision"])
        xid = knowledge_xid(namespace, key)
        if xid in self.catalog._known_xids():
            return dict(status="conflict", catalog="owner", xid=xid)
        return {"status": "absent"}

    def dependents(self, xid, revision):
        parents = []
        for parent, row in edits.load_registry(self.root).items():
            if row.get("active"):
                for link in self.readback(parent).get("links", []):
                    if link == xid or (isinstance(link, dict) and link.get("xid") == xid
                                       and link.get("revision", revision) == revision):
                        parents.append(parent)
                        break
        return sorted(parents)

    def check_knowledge_validity(self, query):
        xid = query.get("xid")
        if not xid:
            keys = query.get("keys", [])
            if len(keys) != 1:
                return decide_validity(query, {}, None)
            identity = self.resolve_knowledge_identity({"key": keys[0]})
            if identity["status"] in ("foreign", "conflict"):
                return decide_validity(query, {"prohibited": True}, None)
            xid = identity.get("xid")
        try:
            current = self.readback(xid) if xid else {}
        except ValueError:
            return decide_validity(query, {"tampered": True}, None)
        trusted = self.inputs(query) if self.inputs else None
        if current.get("links") and trusted:
            pins = {}
            def walk(record, seen):
                for link in record.get("links", []):
                    if not isinstance(link, dict) or link.get("xid") in seen or not link.get("revision"):
                        return False
                    child = self.readback(link["xid"])
                    if (child["revision"] != link["revision"] or not child.get("manifest")
                            or not walk(child, seen | {link["xid"]})):
                        return False
                    pins[child["xid"]] = {k: child[k] for k in ("xid", "revision", "manifest")}
                return True
            trusted = dict(trusted, dependencies_verified=walk(current, {xid}), dependency_pins=list(pins.values()))
        if current.get("revision") and not set(query["scope"]).issubset(current.get("scope", [])):
            return decide_validity(query, {}, None)
        return decide_validity(query, current if current.get("revision") else None, trusted)


class KnowledgeUpdater:
    """Admin process only. Keep operation results separate from the searchable catalog."""

    def __init__(self, catalog, *, authorize, gate_request, approval, identities=None):
        self.catalog = catalog
        self.root = catalog.repo_root
        self.reader = KnowledgeReader(catalog, identities=identities)
        self.authorize, self.gate_request, self.approval = authorize, gate_request, approval
        self.db = self.root / ".xrefkit" / "knowledge-operations.sqlite"
        self.db.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("CREATE TABLE IF NOT EXISTS operations(id TEXT PRIMARY KEY, binding TEXT, result TEXT, packet TEXT)")

    def _check(self, p):
        if self.authorize(p) is not True:
            raise PermissionError("updater authority unavailable")

    def get_knowledge_operation(self, operation_id):
        with closing(sqlite3.connect(self.db)) as db:
            row = db.execute("SELECT result FROM operations WHERE id=?", (operation_id,)).fetchone()
        if not row:
            return {"status": "unexecuted"}
        original = row[0]
        result = json.loads(original)
        if result["status"] == "unknown" and result["action"] in ("new", "revision"):
            row = edits.load_registry(self.root).get(result["xid"])
            if row and ("pending_revision" in row or not row.get("active")):
                candidate = edits.review_candidate(self.root, row)
                if candidate.get("revision") and candidate["revision"] == result["revision"]:
                    result.update(status="staged", catalog="local")
                    with closing(sqlite3.connect(self.db)) as db, db:
                        db.execute("UPDATE operations SET result=? WHERE id=? AND result=?",
                                   (encode(result), operation_id, original))
        if result["status"] == "unknown" and result["action"] == "activate":
            active = self.reader.readback(result["xid"])
            row = edits.load_registry(self.root).get(result["xid"], {})
            if (active["revision"] == result["revision"] and result.get("gate_id")
                    and row.get("governance_packet_hash") == result["gate_id"]):
                result["status"] = "applied"
        return result

    def _run(self, action, p, perform):
        if digest(p["candidate"]) != p["request_hash"] or not p["operation_id"]:
            raise ValueError("invalid operation")
        op, binding = p["operation_id"], digest([action, p])
        with _process_lock(self.db), closing(sqlite3.connect(self.db)) as db:
            old = db.execute("SELECT binding FROM operations WHERE id=?", (op,)).fetchone()
            if old:
                if old[0] != binding:
                    raise ValueError("operation conflict")
                return self.get_knowledge_operation(op)
            self._check(p)
            result = dict(status="unknown", action=action, request_hash=p["request_hash"],
                          xid=p.get("xid"), revision=p.get("revision"), gate_id=p.get("gate_id"))
            db.execute("INSERT INTO operations VALUES (?,?,?,NULL)", (op, binding, encode(result)))
            db.commit()
            data, packet = perform(db)
            result.update(data)
            db.execute("UPDATE operations SET result=?,packet=? WHERE id=?", (encode(result), encode(packet), op))
            db.commit()
            return result

    def _stage(self, proposal, revise):
        candidate = proposal["candidate"]
        namespace, key = _key(candidate)
        def perform(db):
            found = self.reader.resolve_knowledge_identity(candidate)
            xid = proposal.get("xid") or knowledge_xid(namespace, key)
            if revise:
                if found.get("catalog") != "local" or found["xid"] != xid:
                    raise ValueError("not a local identity")
            elif (found["status"] != "absent" or xid != knowledge_xid(namespace, key)
                  or xid in self.catalog._known_xids()):
                raise ValueError("identity belongs to another target")
            meta = {k: candidate[k] for k in ("manifest", "conditions", "links", "evidence", "scope")}
            if not meta["evidence"] or not meta["scope"]:
                raise ValueError("missing evidence")
            meta.update(namespace=namespace, key=key)
            content = candidate["content"]
            if not edits.first_xid(content):
                content = f"<!-- xid: {xid} -->\n" + content
            # Save the exact staging target before crossing the registry write boundary.
            intent = dict(status="unknown", action="revision" if revise else "new",
                          request_hash=proposal["request_hash"], xid=xid,
                          revision=edits._revision(hashlib.sha256(content.encode()).hexdigest(), meta))
            db.execute("UPDATE operations SET result=? WHERE id=?", (encode(intent), proposal["operation_id"]))
            db.commit()
            self._check(proposal)
            row = edits.stage_local_knowledge(self.root, xid=xid, content=content,
                    expected_revision=proposal.get("expected_revision"), metadata=meta)
            return {k: row[k] for k in ("xid", "revision", "catalog", "status")}, None
        return self._run("revision" if revise else "new", proposal, perform)

    def stage_knowledge(self, proposal):
        return self._stage(proposal, False)

    def stage_knowledge_revision(self, proposal):
        return self._stage(proposal, True)

    def _target(self, p, db):
        row = edits.review_candidate(self.root, edits.load_registry(self.root)[p["xid"]])
        if row["revision"] != p["revision"] or row["expected_revision"] != p.get("expected_revision"):
            raise ValueError("candidate changed")
        if not any(r["status"] == "staged" and all(r[k] == p[k] for k in ("xid", "revision", "request_hash"))
                   for r in (json.loads(raw) for raw, in db.execute("SELECT result FROM operations"))):
            raise ValueError("missing staged request")

    def prepare_update_gate(self, proposal):
        def perform(db):
            self._target(proposal, db)
            request = self.gate_request(proposal)
            self._check(proposal)
            packet = self.catalog.prepare_update_gate("knowledge", proposal["xid"], **request)["packet"]
            self._target(proposal, db)
            return dict(status="prepared", gate_id=packet["packet_hash"]), packet
        return self._run("prepare", proposal, perform)

    def activate_local_knowledge(self, proposal):
        def perform(db):
            self._target(proposal, db)
            for raw, saved in db.execute("SELECT result,packet FROM operations WHERE packet IS NOT NULL"):
                gate = json.loads(raw)
                if gate["status"] == "prepared" and all(
                        gate[k] == proposal[k] for k in ("gate_id", "xid", "revision", "request_hash")):
                    packet = json.loads(saved)
                    break
            else:
                raise ValueError("unknown gate")
            governance = self.approval(packet)
            self._check(proposal)
            self.catalog.activate_local_knowledge(proposal["xid"], packet=packet,
                    before_commit=lambda: self._check(proposal), **governance)
            return dict(status="applied"), None
        return self._run("activate", proposal, perform)
