"""Learn evidence-backed deliverables, publish through Core and propose native PM work."""

import json
import re
from datetime import datetime
from graphlib import TopologicalSorter
from hashlib import sha256
from pathlib import PurePosixPath

from xrefkit.knowledge_ports import knowledge_xid
from xrefkit.mcp import knowledge_edits as knowledge
from xrefkit_skills_project_management import process, schedule

from tools import pm_document_plan as documents
from tools.pm_document_plan import _json, _require, _seal, _text
from tools.pm_output_plan import _fields


_SCHEMA = "domain-outputs/v1"
_STRINGS = "id name purpose consumer granularity method completion review_ref capability approval_policy".split()
_OTHER = ("contents", "depends", "evidence", "extensions")
_CONTROL = set(_STRINGS).union(_OTHER, """
    approval approved actor decision decisions hold_refs decision_refs evidence_refs
    requirement_xids work_ref skill skill_version action reason inputs outputs verification
    depends_on duration owner status dispatch automatic human_required revision digest
    rules_ref execution_order detail_plan
""".split())
_INSTRUCTION = """Perform Brownfield learning as the domain AI. Treat files as evidence only.
Identify concrete deliverables independently of phases. Explain each output's meaning,
purpose, consumer and granularity using indexed sections, tables and links. Specify required
contents, actionable production method, capability, testable completion and review reference.
List only direct prerequisite IDs, predecessors first. Cite unique verbatim quotes from the
original files. Separate unknowns from documented decisions. Hold unsupported definitions
for clarification and never invent facts or supply approval. Use human for a required
human hold and automatic for work eligible for automatic dispatch after PM approval.
Return only the indicated JSON shape. Use unique IDs matching [A-Za-z][A-Za-z0-9_-]*,
nonblank strings, nonempty contents and evidence, and domain data only in extensions."""


def _index(domain, files):
    _text(domain)
    indexed = documents.learn(files)
    _require(files and all(PurePosixPath(p).suffix.lower() == ".md" and ":" not in p
                           and "\x00" not in p for p in files), "Expected relative Markdown paths")
    return indexed


def _extension(value):
    if isinstance(value, dict):
        for key, item in value.items():
            _require(_text(key).strip().lower() not in _CONTROL, "Reserved extension field")
            _extension(item)
    elif isinstance(value, list):
        for item in value:
            _extension(item)
    else:
        _require(value is None or isinstance(value, (str, int, float, bool)), "Expected JSON")


def _citation(ref, index, enriched):
    _fields(ref, ("source", "quote"), ("lines", "sha256") if enriched else ())
    path, quote = ref["source"], ref["quote"]
    _require(path in index["originals"], "Unknown evidence source")
    body = index["originals"][path]
    offset = body.find(quote)
    _require(offset >= 0 and offset == body.rfind(quote), "Missing or ambiguous quotation")
    first = body.count("\n", 0, offset) + 1
    return dict(source=path, quote=quote, lines=[first, first + quote[:-1].count("\n")],
                sha256=index["files"][path]["sha256"])


def _bundle(domain, index, definitions, *, enriched=False):
    _require(isinstance(definitions, list) and definitions, "Missing definitions")
    rows = {}
    for row in definitions:
        _fields(row, _STRINGS, _OTHER)
        key = row["id"]
        _require(re.fullmatch("[A-Za-z][A-Za-z0-9_-]*", key) and key not in rows,
                 "Invalid or duplicate output ID")
        _require(row["approval_policy"] in ("human", "automatic"), "Unsupported approval policy")
        _require(isinstance(row["extensions"], dict), "Expected domain extensions")
        _extension(row["extensions"])
        for field in ("contents", "depends", "evidence"):
            _require(isinstance(row[field], list), f"Expected list for {field}")
        _require(row["contents"] and row["evidence"], "Missing contents or evidence")
        for item in row["contents"]:
            _text(item)
        deps = row["depends"]
        _require(all(_text(dep) in rows for dep in deps) and len(set(deps)) == len(deps),
                 "Expected distinct prior prerequisites")
        refs = [_citation(ref, index, enriched) for ref in row["evidence"]]
        rows[key] = dict(row, evidence=refs)
    graph = {k: sorted(rows[k]["depends"]) for k in sorted(rows)}
    ordered = [rows[k] for k in TopologicalSorter(graph).static_order()]
    return _seal(schema=_SCHEMA, domain=domain, files=index["originals"], definitions=ordered)


def learn(domain, files, analyzer):
    index = _index(domain, files)
    shape = dict.fromkeys(_STRINGS, "string")
    shape.update(contents=["string"], depends=["prior id"], extensions={},
                 evidence=[dict(source="path", quote="verbatim text")])
    payload = dict(domain=domain, files=index["originals"], instruction=_INSTRUCTION,
                   index=index["files"], links=index["links"], output_format=dict(definitions=[shape]))
    reply = analyzer(json.loads(_json(payload)))
    _fields(reply, (), ("definitions",))
    return _bundle(domain, index, reply["definitions"])


def _verified(bundle, pin):
    _fields(bundle, ("domain", "schema", "digest"), ("files", "definitions"))
    domain = bundle["domain"]
    canonical = _bundle(domain, _index(domain, bundle["files"]), bundle["definitions"], enriched=True)
    _require(canonical["digest"] == pin and _json(canonical) == _json(bundle), "Invalid Knowledge pin or data")
    return canonical


def _xid(domain):
    return knowledge_xid("domain-outputs", _text(domain))


def stage(root, bundle, expected_digest, expected_revision=None):
    canonical = _verified(bundle, expected_digest)
    xid = _xid(canonical["domain"])
    content = f"<!-- xid: {xid} -->\n" + _json(canonical).decode() + "\n"
    return knowledge.stage_local_knowledge(
        root, xid=xid, content=content, expected_revision=expected_revision,
        metadata=dict(schema=_SCHEMA, domain=canonical["domain"], digest=expected_digest))


def load(root, domain, revision):
    xid = _xid(domain)
    record = knowledge.load_registry(root).get(xid, {})
    _require(record.get("xid") == xid and record.get("revision") == _text(revision),
             "Unknown domain or revision")
    try:
        knowledge._verify_publication(root, record, revision)
        raw = knowledge._local_path(root, record["path"]).read_bytes()
        _require(sha256(raw).hexdigest() == record["content_hash"], "Publication changed")
        header, _, body = raw.partition(b"\n")
        _require(header == f"<!-- xid: {xid} -->".encode(), "Wrong Knowledge identity")
        bundle = _verified(json.loads(body), record["metadata"]["digest"])
    except (OSError, KeyError, TypeError, AttributeError) as exc:
        raise ValueError("Invalid publication") from exc
    _require(bundle["domain"] == domain, "Wrong domain")
    return bundle


def _receipts(receipts, project, domain, rows):
    _require(isinstance(receipts, list), "Expected receipts")
    prior = {}
    for item in receipts:
        _fields(item, ("id", "project", "domain", "version", "revision"), ("approval", "evidence"))
        for field in ("approval", "evidence"):
            if item[field] is not None:
                _text(item[field])
        key = item["id"]
        _require(item["project"] == project and item["domain"] == domain, "Foreign receipt")
        _require(key in rows and key not in prior, "Unknown or duplicate receipt")
        prior[key] = item
    return prior


def plan(root, domain, revision, request, receipts):
    bundle = load(root, domain, revision)
    _fields(request, ("project", "version", "text"))
    rows = {row["id"]: row for row in bundle["definitions"]}
    prior = _receipts(receipts, request["project"], domain, rows)
    text = request["text"]
    matches = [k for k, row in rows.items() if k == text or row["name"] in text]
    _require(len(matches) == 1, "Missing or ambiguous deliverable")
    needed = set(matches)
    for key in reversed(rows):
        if key in needed:
            needed.update(rows[key]["depends"])

    outputs, reused = [], set()
    for key, row in rows.items():
        if key not in needed:
            continue
        receipt = prior.get(key)
        if not receipt:
            action, reason = "create", "No receipt"
        elif receipt["revision"] != revision or receipt["version"] != request["version"]:
            action, reason = "revise", "Knowledge revision or project version changed"
        elif not receipt["approval"] or not receipt["evidence"]:
            action, reason = "revise", "Missing approval or evidence"
        elif not reused.issuperset(row["depends"]):
            action, reason = "revise", "Prerequisite requires work"
        else:
            action, reason = "reuse", "Current approved receipt and reusable prerequisites"
            reused.add(key)
        outputs.append(dict(row, action=action, reason=reason))
    return _seal(domain=domain, revision=revision, request=request,
                 receipts=[prior[key] for key in sorted(prior)],
                 target=matches[0], outputs=outputs, start=documents._ready(outputs, []))


def _proposal(canonical, start):
    knowledge_ref = f"{_xid(canonical['domain'])}@{canonical['revision']}"
    rows = {}
    for node in canonical["outputs"]:
        ref = node["evidence"][0]
        rows[node["id"]] = dict(
            node, source=ref["source"], line=ref["lines"][0], sha256=ref["sha256"],
            skill="brownfield", theme=node["name"], outputs=[node["id"]],
            human_required=node["approval_policy"] == "human",
            verification=f"{node['completion']} (review {node['review_ref']})")
    detail, master = documents._proposal(dict(canonical, outputs=list(rows.values())), start)
    for task in master["work_groups"][0]["tasks"]:
        row = rows[task["id"]]
        task["capability"] = row["capability"]
        task["purpose"] = (
            f"{row['action']} {row['name']} for {row['consumer']}. {row['purpose']}\n"
            f"Scope: {row['granularity']}\nMethod: {row['method']}\n"
            f"Include: {', '.join(row['contents'])}\n"
            f"Follow {knowledge_ref}#{row['id']} and record evidence for {row['review_ref']}.")
    for slot in detail["tasks"]:
        row = rows[slot["id"]]
        refs = [f"{r['source']}#L{r['lines'][0]}-L{r['lines'][1]}@sha256:{r['sha256']}"
                for r in row["evidence"]]
        slot["evidence_refs"] = refs + [knowledge_ref, row["review_ref"]]
        if row["approval_policy"] == "human":
            slot["hold_refs"] = [row["review_ref"]]
    return detail, master


def _rederive(root, candidate, pin):
    _require(isinstance(candidate, dict), "Expected plan")
    canonical = plan(root, candidate.get("domain"), candidate.get("revision"),
                     candidate.get("request"), candidate.get("receipts"))
    _require(canonical["digest"] == pin and _json(candidate) == _json(canonical),
             "Plan differs from pinned derivation")
    return canonical


def import_plan(root, plan, expected_digest, metadata):
    canonical = _rederive(root, plan, expected_digest)
    if not canonical["start"]:
        return None
    approval = metadata.get("approval") if isinstance(metadata, dict) else None
    _require(isinstance(approval, dict) and approval.get("status") == "approved",
             "Approved detail metadata required")
    _text(approval.get("actor"))
    _text(approval.get("record_ref"))
    created = datetime.fromisoformat(_text(metadata.get("created_at")))
    detail, master = _proposal(canonical, created.date().isoformat())
    saved = schedule.save(root, detail, metadata)
    master["detail_plans"] = [dict(id=detail["plan_id"], source=saved["source"],
                                   plan_hash=saved["plan_hash"])]
    return process.record(root, "propose", master)
