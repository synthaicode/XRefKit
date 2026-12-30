"""Learn and read version-pinned, evidence-backed agreements scoped to one project and domain."""
import hashlib
import json
import re
from pathlib import Path
from datetime import datetime, timezone

from xrefkit.knowledge_ports import knowledge_xid
from xrefkit.mcp import knowledge_edits
from xrefkit.mcp.audit import _process_lock
from xrefkit.skillrun import _atomic_write_text


def _bytes(value):
    # Existing Knowledge hashes and extraction tokens depend on this exact encoding.
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)+"\n").encode("utf-8")


def _hash(value):
    return hashlib.sha256(value).hexdigest()


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _text(value, name):
    _require(isinstance(value, str) and bool(value.strip()), f"{name}: nonempty text required")
    return value


def _fields(value, required, optional=()):
    _require(isinstance(value, dict), "object required")
    _require(set(required) <= value.keys(), f"missing fields: {sorted(set(required)-value.keys())}")
    _require(not value.keys()-set(required)-set(optional), f"unsupported fields: {sorted(value.keys()-set(required)-set(optional))}")


def response_schema():
    text = {"type": "string"}

    def record(**fields):
        return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}

    def array(item):
        return {"type": "array", "items": item}

    def choices(*values):
        return {"type": "string", "enum": list(values)}

    agreement = record(key=text, decision=text, rule=text, condition=text,
                       stakeholder={"type": ["string", "null"]},
                       basis=choices("agreed", "inferred", "conflicting"),
                       evidence=array(record(source=text, quote=text)))
    return record(agreements=array(agreement))


def _version(ref):
    _require(isinstance(ref, dict) and re.fullmatch("[A-F0-9]{12}", str(ref.get("xid")))
             and re.fullmatch("[a-f0-9]{64}", str(ref.get("content_hash"))), "invalid Knowledge version")
    return ref["xid"] + "-" + ref["content_hash"] + ".md"


def _path(root, relative):
    path = (root / relative).resolve()
    _require(path.is_relative_to(root.resolve()), "Knowledge path outside project")
    return path


def _body(xid, rule):
    return f"<!-- xid: {xid} -->\n" + _bytes(rule).decode("utf-8")


def _read_version(root, ref, namespace):
    name = _version(ref)
    record = knowledge_edits.load_registry(root).get(ref["xid"], {})
    _require(record.get("domain") == namespace and ref["content_hash"] in record.get("criteria_versions", []),
             "unknown project Knowledge version")
    path = _path(root, knowledge_edits.CONTENT_RELATIVE / name)
    raw = path.read_bytes()
    _require(_hash(raw) == ref["content_hash"], "Knowledge version mismatch")
    body = raw.decode("utf-8")
    return json.loads(body.split("\n", 1)[1])


def _source_index(passages):
    _require(isinstance(passages, list), "sources must be a list")
    sources = {}
    for source in passages:
        _fields(source, ("id", "revision", "location", "text"), ("kind", "representation"))
        if "kind" in source:
            _require(source["kind"] in ("rule", "artifact", "context"), "unknown source kind")
        for key, value in source.items():
            _text(value, key)
        _require(source["id"] not in sources, "duplicate source identifier")
        sources[source["id"]] = source
    _require(sources, "provide at least one authorized passage")
    return sources


def _cited_passage(item, sources):
    source = sources.get(_text(item["source"], "source"))
    _require(source and _text(item["quote"], "quote") in source["text"], "unmatched source quote")
    return {"source": source["id"], "revision": source["revision"], "location": source["location"],
            "source_hash": _hash(source["text"].encode()), "quote": item["quote"],
            **({"representation": source["representation"]} if "representation" in source else {})}


def _stage(root, prepared, namespace):
    # Publish the whole batch with one registry replacement under Core's overlay lock.
    # Immutable files left by an interrupted writer can be verified and reused on retry.
    directory = _path(root, knowledge_edits.CONTENT_RELATIVE)
    directory.mkdir(parents=True, exist_ok=True)
    with _process_lock(root / ".xrefkit" / "overlay-registry"):
        edits = knowledge_edits.load_registry(root)
        changed = False
        for xid, (ref, body) in prepared.items():
            existing = edits.get(xid, {})
            _require(not existing or existing.get("domain") == namespace, "XID belongs to another Knowledge domain")
            path = _path(root, knowledge_edits.CONTENT_RELATIVE / _version(ref))
            if path.exists():
                _require(path.read_bytes() == body.encode(), "stored revision conflicts with extracted rule")
            else:
                _atomic_write_text(path, body)
            versions = list(existing.get("criteria_versions", []))
            if ref["content_hash"] in versions:
                continue
            versions.append(ref["content_hash"])

            now = datetime.now(timezone.utc).isoformat(timespec="seconds")
            record = {**existing, "xid": xid, "domain": namespace, "criteria_versions": versions,
                      "created_at": existing.get("created_at", now), "updated_at": now, "source_kind": "local_new"}
            if not existing.get("active"):
                record.pop("pending_revision", None)
                record.update(active=False, path=path.relative_to(root).as_posix(), content_hash=ref["content_hash"])
            else:
                record["pending_revision"] = {"path": path.relative_to(root).as_posix(), "content_hash": ref["content_hash"]}
            edits[xid] = record
            changed = True
        if changed:
            knowledge_edits._write_registry(root, edits)
    return [ref for ref, _ in prepared.values()]


def _agreement_namespace(domain):
    _text(domain, "domain")
    _require(domain == domain.strip(), "remove surrounding whitespace from domain")
    return "agreement:" + domain


def read_agreement(root, domain, ref):
    """Read one frozen agreement point only in the requested project and domain."""
    return _read_version(root, ref, _agreement_namespace(domain))


def agreement_catalog(root, domain):
    namespace = _agreement_namespace(domain)
    summaries = []
    for xid, row in knowledge_edits.load_registry(root).items():
        if row.get("domain") == namespace and row.get("criteria_versions"):
            ref = {"xid": xid, "content_hash": row["criteria_versions"][-1]}
            point = _read_version(root, ref, namespace)
            active = bool(row.get("active") and row.get("content_hash") == ref["content_hash"])
            summaries.append({**ref, "active": active, **{field: point[field] for field in
                                       ("domain", "key", "decision", "condition", "rule", "basis", "stakeholder")}})
    return summaries


def extract_agreements(root, domain, request, analyzer):
    """Learn evidence-backed agreement points from the selected domain's sources."""
    namespace = _agreement_namespace(domain)
    _fields(request, ("sources",), ("previous_agreements",))
    sources = _source_index(request["sources"])
    previous = request.get("previous_agreements", [])
    _require(isinstance(previous, list), "previous_agreements must list frozen revisions")
    prior_keys = [{"key": read_agreement(root, domain, ref)["key"], **ref} for ref in previous]
    token = _hash(_bytes([1, domain, request]))
    cache = _path(root, Path("work/domain-agreements/extractions") / (token + ".json"))
    cache.parent.mkdir(parents=True, exist_ok=True)
    with _process_lock(cache):
        if cache.exists():
            response = json.loads(cache.read_text(encoding="utf-8"))
        else:
            response = analyzer({
                "stage": "extract_domain_agreements", "domain": domain,
                "sources": list(sources.values()), "previous_agreements": prior_keys,
                "instruction": (
                    "Learn what the people in this domain agreed about from the supplied passages. "
                    "Identify the decision, what was agreed, the conditions under which it applies, "
                    "and the parties when documented (otherwise null). Do not assume a target artifact, "
                    "business subject, level of detail or document layout. Mark agreed only for a decision "
                    "or operative rule documented by designated rule sources. For agreed, cite only "
                    "rule passages that directly establish the claim; a related example is separate evidence "
                    "for an inference, not support for a binding decision. Preserve exceptions. "
                    "Mark conclusions drawn from examples or regularities inferred. Mark incompatible "
                    "statements conflicting and cite both. Do not invent a decision when evidence is absent. "
                    "Quote evidence verbatim by source ID, use the source language, and reuse a prior "
                    "logical key for the same decision. Return an empty agreements list when appropriate."
                ),
                "response_schema": response_schema(),
            })
        _fields(response, ("agreements",))
        _require(isinstance(response["agreements"], list), "agreements must be a list")
        prepared = {}
        for row in response["agreements"]:
            _fields(row, ("key", "decision", "rule", "condition", "stakeholder", "basis", "evidence"))
            for field in ("key", "decision", "rule", "condition"):
                _text(row[field], field)
            if row["stakeholder"] is not None:
                _text(row["stakeholder"], "stakeholder")
            basis = row["basis"]
            _require(basis in ("agreed", "inferred", "conflicting"), "invalid agreement basis")
            _require(isinstance(row["evidence"], list) and row["evidence"], "agreement requires evidence")
            evidence = []
            for citation in row["evidence"]:
                _fields(citation, ("source", "quote"))
                passage = _cited_passage(citation, sources)
                evidence.append({**passage, "kind": sources[passage["source"]].get("kind", "context")})
            if basis == "agreed" and not all(p["kind"] == "rule" for p in evidence):
                basis = "inferred"
            if basis == "conflicting":
                _require(len({(p["source"], p["quote"]) for p in evidence}) >= 2,
                         "conflicting agreement requires both passages")
            xid = knowledge_xid(namespace, row["key"])
            _require(xid not in prepared, "duplicate logical agreement key")
            body = _body(xid, {**row, "domain": domain, "basis": basis, "evidence": evidence})
            prepared[xid] = ({"xid": xid, "content_hash": _hash(body.encode())}, body)
        if not cache.exists():
            _atomic_write_text(cache, json.dumps(response, ensure_ascii=False))
        return _stage(root, prepared, namespace)
