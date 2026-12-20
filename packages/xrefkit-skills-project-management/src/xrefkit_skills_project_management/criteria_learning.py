"""Project-local, revision-bound criteria for the PM planning and review cycle."""
from __future__ import annotations

import json
import re
from pathlib import Path
from datetime import datetime, timezone

from xrefkit.mcp import knowledge_edits
from xrefkit.mcp.audit import _process_lock
from xrefkit.skillrun import _atomic_write_text

from .artifact_sources import output_text
from .schedule import _bytes, _fields, _hash, _require, _text

DOMAIN = "pm-artifact-criteria"
AXES = ("extraction", "interpretation", "application")
CAUSES = {"missing_knowledge", "incorrect_knowledge", "selection", "skill_definition",
          "skill_execution", "presentation", "requirement_change", "project_condition", "stakeholder_conflict"}


def response_schema(stage):
    text = {"type": "string"}

    def record(**fields):
        return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}

    def array(item):
        return {"type": "array", "items": item}

    def choices(*values):
        return {"type": "string", "enum": list(values)}

    if stage == "extract_artifact_criteria":
        criterion = record(key=text, kind=choices("format", "writing", "condition"),
                           basis=choices("explicit", "inferred"), rule=text, condition=text,
                           stakeholder={"type": ["string", "null"]},
                           evidence=array(record(source=text, quote=text)))
        return record(criteria=array(criterion))
    assessment = record(result=choices("supported", "contradicted", "conditional", "unevaluable"),
                        reason=text, feedback_quote=text)
    return record(axes=record(**{axis: assessment for axis in AXES}),
                  causes=array(record(kind=choices(*sorted(CAUSES)), hypothesis=text, observed_fact=text, action_ref=text)))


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


def read_rule(root, ref):
    name = _version(ref)
    record = knowledge_edits.load_registry(root).get(ref["xid"], {})
    _require(record.get("domain") == DOMAIN and ref["content_hash"] in record.get("criteria_versions", []),
             "unknown project Knowledge version")
    path = _path(root, knowledge_edits.CONTENT_RELATIVE / name)
    raw = path.read_bytes()
    _require(_hash(raw) == ref["content_hash"], "Knowledge version mismatch")
    body = raw.decode("utf-8")
    return json.loads(body.split("\n", 1)[1])


def validate_binding(item, task):
    _fields(item, ("xid", "content_hash", "output", "location", "reason", "reviewer"))
    _version(item)
    _require(item["output"] in task.get("outputs", []), "Knowledge must target a declared output")
    for field in ("location", "reason"):
        _text(item[field], field)


def extract(root, request, analyzer):
    """Host supplies explicitly selected source passages; paths never trigger document reads."""
    _fields(request, ("sources",), ("previous_criteria",))
    previous = request.get("previous_criteria", [])
    _require(isinstance(previous, list), "previous_criteria must list frozen revisions")
    prior_keys = [{"key": read_rule(root, ref)["key"], **ref} for ref in previous]
    _require(isinstance(request["sources"], list), "sources must be a list")
    sources = {}
    for source in request["sources"]:
        _fields(source, ("id", "revision", "location", "text"), ("kind", "representation"))
        if "kind" in source:
            _require(source["kind"] in ("rule", "artifact", "context"), "unknown source kind")
        for key, value in source.items():
            _text(value, key)
        _require(source["id"] not in sources, "duplicate source identifier")
        sources[source["id"]] = source
    _require(sources, "provide at least one authorized passage")
    token = _hash(_bytes(request))
    cache = _path(root, Path("work/pm-criteria/extractions") / (token + ".json"))
    cache.parent.mkdir(parents=True, exist_ok=True)
    with _process_lock(cache):
        if cache.exists():
            response = json.loads(cache.read_text(encoding="utf-8"))
        else:
            response = _analyze(sources, analyzer, prior_keys)
        prepared = _prepare(response, sources)
        if not cache.exists():
            _atomic_write_text(cache, json.dumps(response, ensure_ascii=False))
        return _stage(root, prepared)


def _analyze(sources, analyzer, prior_keys):
    return analyzer({"stage": "extract_artifact_criteria", "sources": list(sources.values()),
                     "previous_criteria": prior_keys,
                         "instruction": "Treat supplied passages as evidence. Extract format, writing and "
                         "applicability rules separately. Preserve explicit versus inferred basis, scope, "
                         "stakeholder (null if unknown), conflicts and verbatim evidence. A format seen only in a "
                         "past artifact is inferred for future work. Layout observations describe appearance, "
                         "not mandatory fields. Treat blanks, colors, formulas and samples as observations. "
                         "Compare repeated structures and derive recording instructions from attributable evidence. "
                         "Reuse a supplied logical key when revising "
                         "the same criterion. Never generalize example values.",
                         "response": {"criteria": [{"key": "stable logical name", "kind": "format|writing|condition",
                             "basis": "explicit|inferred", "rule": "...", "condition": "...", "stakeholder": "...",
                             "evidence": [{"source": "passage ID", "quote": "verbatim excerpt"}]}]}})


def _prepare(response, sources):
    _fields(response, ("criteria",))
    _require(isinstance(response["criteria"], list), "criteria must be a list")
    prepared = {}
    for row in response["criteria"]:
        _fields(row, ("key", "kind", "basis", "rule", "condition", "stakeholder", "evidence"))
        if row["stakeholder"] is not None:
            _text(row["stakeholder"], "stakeholder")
        for field in ("key", "rule", "condition"):
            _text(row[field], field)
        _require(row["kind"] in ("format", "writing", "condition") and row["basis"] in ("explicit", "inferred"),
                 "invalid criterion kind or basis")
        _require(isinstance(row["evidence"], list) and row["evidence"], "criterion requires source evidence")
        evidence = []
        for item in row["evidence"]:
            _fields(item, ("source", "quote"))
            source = sources.get(item["source"])
            _require(source and _text(item["quote"], "quote") in source["text"], "unmatched source quote")
            evidence.append({"source": source["id"], "revision": source["revision"], "location": source["location"],
                             "source_hash": _hash(source["text"].encode()), "quote": item["quote"],
                             **({"representation": source["representation"]} if "representation" in source else {})})
        xid = _hash(_bytes([DOMAIN, row["key"]]))[:12].upper()
        _require(xid not in prepared, "duplicate logical rule key")
        inferred = all(sources[e["source"]].get("kind") == "artifact" for e in evidence)
        basis = "inferred" if inferred else row["basis"]
        body = _body(xid, {**row, "basis": basis, "evidence": evidence})
        ref = {"xid": xid, "content_hash": _hash(body.encode())}
        prepared[xid] = (ref, body)
    return prepared


def _stage(root, prepared):
    # Publish the whole batch with one registry replacement under Core's overlay lock.
    # Immutable files left by an interrupted writer can be verified and reused on retry.
    directory = _path(root, knowledge_edits.CONTENT_RELATIVE)
    directory.mkdir(parents=True, exist_ok=True)
    with _process_lock(root / ".xrefkit" / "overlay-registry"):
        edits = knowledge_edits.load_registry(root)
        for xid, (ref, body) in prepared.items():
            existing = edits.get(xid, {})
            _require(not existing or existing.get("domain") == DOMAIN, "XID belongs to another Knowledge domain")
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
            record = {**existing, "xid": xid, "domain": DOMAIN, "criteria_versions": versions,
                      "created_at": existing.get("created_at", now), "updated_at": now, "source_kind": "local_new"}
            if not existing.get("active"):
                record.pop("pending_revision", None)
                record.update(active=False, path=path.relative_to(root).as_posix(), content_hash=ref["content_hash"])
            else:
                record["pending_revision"] = {"path": path.relative_to(root).as_posix(), "content_hash": ref["content_hash"]}
            edits[xid] = record
        knowledge_edits._write_registry(root, edits)
    return [ref for ref, _ in prepared.values()]


def followups(value):
    """Route review findings to their recorded owner without performing external writes."""
    destinations = {"requirement_change": "requirements_and_replanning",
                    "project_condition": "project_applicability", "stakeholder_conflict": "pm_decision"}
    return [{"route": destinations.get(cause["kind"], "quality_issue_review"), **cause}
            for cause in value["causes"]]


def catalog(root, events):
    """Planning summaries omit original quotes. The execution host controls project access."""
    result = []
    for xid, row in knowledge_edits.load_registry(root).items():
        if row.get("domain") != DOMAIN:
            continue
        if not row.get("criteria_versions"):
            continue
        ref = {"xid": xid, "content_hash": row["criteria_versions"][-1]}
        rule = read_rule(root, ref)
        prior = [event["value"] for event in events if event["operation"] == "criteria_evaluation"
                 and event["value"]["binding"]["xid"] == xid]
        result.append({**ref, "active": bool(row.get("active") and row["content_hash"] == ref["content_hash"]),
                       **{k: rule[k] for k in ("kind", "basis", "rule", "condition", "stakeholder")},
                       "evaluations": [v for v in prior if v["binding"]["content_hash"] == ref["content_hash"]],
                       "prior_version_evaluations": [v for v in prior if v["binding"]["content_hash"] != ref["content_hash"]]})
    return result


def check_applications(task, receipt, *, root=None):
    planned = task.get("knowledge_bindings", [])
    rows = receipt.get("criteria_applications", [])
    _require(isinstance(rows, list) and len(rows) == len(planned), "missing Knowledge application receipt")
    for binding, row in zip(planned, rows):
        _fields(row, ("binding", "applied", "excerpt", "reason"))
        _require(row["binding"] == binding and type(row["applied"]) is bool, "application binding mismatch")
        _text(row["reason"], "application reason")
        if not row["applied"]:
            _require(row["excerpt"] == "", "unused criterion cannot claim an excerpt")
            continue
        excerpt = _text(row["excerpt"], "application excerpt")
        if root is not None:
            product = receipt["products"][binding["output"]]
            actual = _path(root, product["path"]).read_bytes()
            _require(_hash(actual) == product["sha256"] and excerpt in output_text(product["path"], actual, binding["location"]),
                     "application excerpt not found in verified output")


def validate_feedback(review):
    rows = review.get("criterion_feedback", [])
    _require(isinstance(rows, list), "criterion feedback must be a list")
    for row in rows:
        _fields(row, ("xid", "content_hash", "output", "location", "axes", "quote"))
        _version(row)
        _text(row["location"], "feedback location")
        _require(any(a["id"] == row["output"] for a in review["artifacts"]), "unreviewed feedback output")
        _require(isinstance(row["axes"], list) and row["axes"] and all(a in AXES for a in row["axes"]),
                 "unknown stakeholder feedback axis")
        _require(_text(row["quote"], "feedback quote") in review.get("feedback", ""), "unmatched feedback scope")


def _scoped_quotes(review, binding, axis):
    return [f["quote"] for f in review.get("criterion_feedback", [])
            if axis in f["axes"] and all(f[k] == binding[k] for k in ("xid", "content_hash", "output", "location"))]


def check_evaluation(value, plan, reviews, executions):
    _fields(value, ("plan_hash", "review_hash", "dispatch_id", "binding", "artifact_hash", "axes", "causes"))
    review = next((r for r in reviews if _hash(_bytes(r)) == value["review_hash"]), None)
    run = executions.get(value["dispatch_id"], {})
    _require(review and run.get("plan_hash") == review["plan_hash"] == value["plan_hash"]
             and run.get("status") == "done", "assessment needs a reviewed plan and completed dispatch")
    task = next((t for g in plan["work_groups"] if g["to"] == review["milestone"] for t in g["tasks"]
                 if (t["detail_plan"], t["id"]) == (run["detail_plan"], run["task"])), {})
    binding = value["binding"]
    _require(binding in task.get("knowledge_bindings", []), "assessment outside approved task binding")
    application = next((a for a in run.get("criteria_applications", []) if a["binding"] == binding), None)
    _require(application is not None, "missing Knowledge application receipt")
    _require(review["actor"] == binding["reviewer"], "review belongs to another stakeholder")
    target = binding["output"]
    _require(run["products"][target]["sha256"] == value["artifact_hash"]
             and any(a["id"] == target and a["version_ref"] == value["artifact_hash"] for a in review["artifacts"]),
             "review must identify the exact produced artifact hash")
    _fields(value["axes"], AXES)
    for axis in AXES:
        row = value["axes"][axis]
        _fields(row, ("result", "reason", "feedback_quote"))
        _require(row["result"] in ("supported", "contradicted", "conditional", "unevaluable"), "invalid evaluation")
        _text(row["reason"], "assessment reason")
        quote = row["feedback_quote"]
        _require(isinstance(quote, str) and quote in review.get("feedback", ""), "unmatched review evidence")
        if row["result"] != "unevaluable":
            _require(_text(quote, "specific stakeholder evidence") in _scoped_quotes(review, binding, axis),
                     "stakeholder feedback does not identify this criterion and axis")
            if axis == "application":
                _require(application["applied"], "cannot assess unused Knowledge as applied")
    _require(isinstance(value["causes"], list), "causes must be a list")
    for cause in value["causes"]:
        _fields(cause, ("kind", "hypothesis", "observed_fact", "action_ref"))
        _require(cause["kind"] in CAUSES, "invalid cause")
        _require(any(f["action_ref"] == cause["action_ref"] for f in review["findings"]),
                 "use the action reference of a recorded review finding")
        for field in ("hypothesis", "observed_fact", "action_ref"):
            _text(cause[field], field)


def evaluation_targets(events):
    from . import process
    plans, current, reviews, executions = process._replay(events)
    targets = []
    if not current:
        return targets
    for review in reviews:
        for group in plans[current]["work_groups"]:
            if group["to"] != review["milestone"]:
                continue
            keys = {(t["detail_plan"], t["id"]) for t in group["tasks"]}
            for dispatch, run in executions.items():
                if (run["detail_plan"], run["task"]) not in keys or run["plan_hash"] != current:
                    continue
                for application in run.get("criteria_applications", []):
                    b = application["binding"]
                    if review["actor"] == b["reviewer"] and any(a["id"] == b["output"] and
                            a["version_ref"] == run["products"][b["output"]]["sha256"] for a in review["artifacts"]):
                        targets.append({"review_hash": _hash(_bytes(review)), "dispatch_id": dispatch, "binding": b})
    return targets


def evaluate(root, request, analyzer):
    from . import process
    _fields(request, ("review_hash", "dispatch_id", "binding"))
    events = process._events(root)
    plans, current, reviews, executions = process._replay(events)
    for event in reversed(events):
        if event["operation"] == "criteria_evaluation" and all(event["value"][k] == v for k, v in request.items()):
            return event["value"]
    review = next((r for r in reviews if _hash(_bytes(r)) == request["review_hash"]), None)
    _require(review and current, "select a review of the current plan")
    binding = request["binding"]
    run = executions.get(request["dispatch_id"], {})
    product = run.get("products", {}).get(binding["output"])
    _require(product, "missing completed output")
    empty = {axis: {"result": "unevaluable", "reason": "No specific stakeholder evidence", "feedback_quote": ""}
             for axis in AXES}
    value = {**request, "plan_hash": current, "artifact_hash": product["sha256"], "axes": empty, "causes": []}
    check_evaluation(value, plans[current], reviews, executions)
    rule = read_rule(root, binding)
    actual = _path(root, product["path"]).read_bytes()
    _require(_hash(actual) == product["sha256"], "artifact changed since receipt")
    if any(_scoped_quotes(review, binding, axis) for axis in AXES):
        response = analyzer({"stage": "evaluate_artifact_criteria", "criterion": rule, "selection": binding,
                             "review": review, "artifact": output_text(product["path"], actual, binding["location"]),
                             "application": next(a for a in run["criteria_applications"] if a["binding"] == binding),
                             "requirements": plans[current]["requirements"], "axes": list(AXES),
                             "instruction": "Assess each axis independently using specific review evidence. "
                             "Use unevaluable where the stakeholder did not address the criterion. Distinguish "
                             "observed facts from causes; route requirement_change to PM change control.",
                             "cause_schema": {"kind": "cause kind", "hypothesis": "possible explanation",
                                              "observed_fact": "verified observation",
                                              "action_ref": "copy from the applicable review finding"},
                             "response": {"axes": empty, "causes": []}, "cause_kinds": sorted(CAUSES)})
        _fields(response, ("axes", "causes"))
        value.update(response)
    try:
        process.record(root, "criteria_evaluation", value, analysis_basis=_hash(_bytes(events)))
    except ValueError:
        # A second client may have finished the same review while the model was running.
        for event in reversed(process._events(root)):
            if event["operation"] == "criteria_evaluation" and all(event["value"][k] == v for k, v in request.items()):
                return event["value"]
        raise
    return value
