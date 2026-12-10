"""Derive attributed viewpoints and verify separately versioned technical artifacts.

Callers supply resolved source snapshots and stage methods. A result records the
independent evaluator's observations; acceptance is owned by the approved plan.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from datetime import datetime

from . import decision_checklist, principle_discovery

ROUTES = {"requirement_design", "existing_system"}
CLASSES = {"establish", "preserve", "side_effect"}


def _text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} requires a nonempty string")
    return value


def _mapping(value, name):
    if not isinstance(value, dict):
        raise ValueError(f"{name} requires an object")
    return value


def _rows(value, name):
    if not isinstance(value, list):
        raise ValueError(f"{name} requires a list")
    return [_mapping(row, name) for row in value]


def _texts(value, name):
    if not isinstance(value, list):
        raise ValueError(f"{name} requires a list of strings")
    return sorted({_text(item, name) for item in value})


def _choice(value, allowed, name):
    if not isinstance(value, str) or value not in allowed:
        raise ValueError(f"invalid {name}: {value!r}")
    return value


def _hash(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value):
        raise ValueError("expected a lowercase SHA-256 digest")
    return value


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _digest(value):
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def _unique(rows):
    return [json.loads(value) for value in sorted({_json(row) for row in rows})]


def _seal(kind, fields):
    value = {"kind": kind, "schema_version": 1, **fields}
    return {**value, "content_sha256": _digest(value)}


def _check(value, kind):
    _mapping(value, kind)
    if (value.get("kind") != kind or value.get("schema_version") != 1
            or value.get("content_sha256") != _digest({k: v for k, v in value.items() if k != "content_sha256"})):
        raise ValueError(f"invalid {kind} or changed contents")


def _ref(value):
    _mapping(value, "source reference")
    return {"id": _text(value.get("id"), "source id"),
            "revision": _text(value.get("revision"), "source revision"), "sha256": _hash(value.get("sha256"))}


def _time(value):
    try:
        stamp = datetime.fromisoformat(_text(value, "timestamp"))
    except ValueError as exc:
        raise ValueError("expected an ISO 8601 timestamp") from exc
    if stamp.utcoffset() is None:
        raise ValueError("timestamp must include an offset")
    return stamp


def _inputs(request, gaps):
    for row in _rows(request.get("rules", []), "rules"):
        selector = _mapping(row.get("when", {}), "rule selector")
        supported = {"stage", "artifact_type", "change_class", "targets", "dependencies", "contracts", "invariants"}
        if set(selector) - supported:
            raise ValueError("unsupported rule selector")
        applies = True
        missing = []
        for field, values in selector.items():
            allowed = _texts(values, "selector values")
            if not allowed:
                raise ValueError("empty rule selector")
            current = request.get(field)
            if current is None:
                missing.append(field)
            else:
                actual = _texts(current if isinstance(current, list) else [current], field)
                if not set(actual).intersection(allowed):
                    applies = False
        if applies:
            for field in missing:
                gaps.add(f"{row.get('id')}: {field} required for rule applicability")
            yield row, row.get("route", "requirement_design"), row.get("classification", "establish"), "Rule", "rule", {"when": {k: sorted(v) for k, v in selector.items()}}
    for criterion in _rows(request.get("approved_criteria", []), "approved criteria"):
        cid = _text(criterion.get("id"), "approved criterion id")
        row = {**criterion, "criterion_ids": [cid], "required": True}
        yield row, "requirement_design", row.get("classification", "establish"), "Rule", "plan_criterion", {}
    for row in _rows(request.get("requirements", []), "requirements"):
        yield row, "requirement_design", "establish", "Rule", "requirement", {}
    for row in _rows(request.get("design_facts", []), "design facts"):
        yield row, "requirement_design", "preserve", "Rule", "design_observation", {}
    system = _mapping(request.get("existing_system", {}), "existing_system")
    for row in _rows(system.get("findings", []), "system findings"):
        yield row, "existing_system", "preserve", "Rule", "observation", {}
    if "findings" not in system:
        gaps.add("existing system structure and behavior not investigated")
    gaps.update(_texts(system.get("unresolved", []), "system unresolved"))
    knowledge = _rows(request.get("knowledge", []), "knowledge")
    discovery = request.get("knowledge_discovery")
    if discovery is not None:
        snapshot = principle_discovery.discover(discovery["context"], discovery["configured"],
                                                discovery["catalog"], discovery.get("prior", {}))
        resolved = {row["xid"] for row in knowledge}
        for xid in sorted(snapshot["matches"].keys() - resolved):
            gaps.add(f"{xid}: Knowledge resolution pending ({', '.join(snapshot['matches'][xid])})")
        gaps.update(f"Knowledge area not covered: {area}" for area in snapshot["uncovered_areas"])
        gaps.update(f"Knowledge discovery flag unknown: {flag}" for flag in snapshot["unknown_flags"])
    for k in knowledge:
        applicability = _choice(k.get("applicability"), {"applies", "unresolved", "not_applicable"}, "applicability")
        xid = _text(k.get("xid"), "Knowledge XID")
        if applicability == "unresolved":
            gaps.add(f"{xid}: {_text(k.get('reason'), 'application reason')}")
        source = _ref({"id": xid, "revision": k.get("revision"), "sha256": k.get("sha256")})
        extra = {"retrieval": _choice(k.get("retrieval"), {"explicit", "search"}, "retrieval"),
                 "reason": _text(k.get("reason"), "application reason"), "applicability": applicability}
        row = {**k, "id": k.get("id", xid), "source": source, "required": False}
        yield row, k.get("route"), k.get("classification"), "Knowledge", "knowledge_judgment", extra
    for row in _rows(request.get("inferences", []), "inferences"):
        yield {**row, "required": False}, row.get("route"), row.get("classification"), "Inference", "hypothesis", {}
    skill = request.get("skill_definition")
    if skill is not None:
        meta = _mapping(skill.get("metadata"), "SkillDefinition metadata")
        source = _ref({"id": meta["xid"], "revision": skill["content_hash"], "sha256": skill["content_hash"]})
        for criterion in meta["criteria"]:
            row = {"id": f"{meta['skill_id']}/{criterion['id']}", "statement": criterion["statement"], "source": source}
            yield row, "requirement_design", "establish", "Rule", "skill_criterion", {"verification": criterion["verification"]}
        for need in meta["knowledge_needs"]:
            missing = set(need["seed_xids"]) - {k["xid"] for k in knowledge}
            for xid in missing:
                gaps.add(f"{need['id']}: unresolved seed {xid} ({need['required_when']})")
            if not need["seed_xids"] and not any(k.get("need_id") == need["id"] for k in knowledge):
                gaps.add(f"{need['id']}: search pending for {need['query']} ({need['required_when']})")
    engineering = request.get("engineering")
    if engineering is not None:
        selection = decision_checklist.select(engineering["prepared"], engineering["resolution"])
        source = _ref({"id": "engineering-decision-checklist", "revision": selection["revision"],
                       "sha256": hashlib.sha256(decision_checklist.DEFINITIONS.read_bytes()).hexdigest()})
        for check in selection["checks"].values():
            applies = check["applicability"]["applies"]
            row = {"id": check["check_id"], "source": source, "statement": check["question"],
                   "required": check["required"] and applies}
            extra = {"applicability": "applies" if applies else "not_applicable",
                     "related_xids": sorted(check["related_xids"])}
            if applies:
                gaps.update(f"{check['check_id']}: Knowledge gap {area}" for area in check["knowledge_gaps"])
            yield row, "requirement_design", "establish", "Rule", "engineering_check", extra


def derive(request):
    """Return the immutable deterministic coverage and advisory semantic links."""
    _mapping(request, "derivation request")
    context = {key: _text(request.get(key), key) for key in ("work_item", "stage", "artifact_type")}
    plan = _mapping(request.get("plan"), "plan")
    context["plan"] = {key: _text(plan.get(key), key) for key in ("plan_id", "revision")}
    gaps = set(_texts(request.get("unresolved", []), "unresolved"))
    views = {}
    identities = defaultdict(set)
    candidate_basis = defaultdict(list)
    for row, route, default_class, origin, basis, extra in _inputs(request, gaps):
        source = _ref(row.get("source"))
        identity = {"key": _text(row.get("id"), "source viewpoint id"),
                    "statement": _text(row.get("statement"), "viewpoint statement"),
                    "condition": _text(row.get("condition", "always"), "application condition"),
                    "classification": _choice(row.get("classification", default_class), CLASSES, "classification")}
        if extra.get("when"):
            identity["when"] = extra["when"]
        if row.get("target"):
            identity["target"] = _text(row["target"], "viewpoint target")
        # Hypotheses never merge into an observed or rule-based obligation.
        if origin == "Inference":
            identity["hypothesis"] = True
        vid = "V-" + _digest(identity)
        identities[identity["key"]].add(vid)
        v = views.setdefault(vid, {"id": vid, **identity, "required": False, "sources": [], "criterion_ids": []})
        required = row.get("required", True)
        if type(required) is not bool:
            raise ValueError("required must be boolean")
        v["required"] |= required
        extra = {**extra, **{key: _text(row[key], key) for key in ("quote", "reason", "need_id", "locator") if key in row}}
        v["sources"].append({"route": _choice(route, ROUTES, "route"), "origin": origin,
                             "basis": basis, "reference": source, **extra})
        v["criterion_ids"].extend(_texts(row.get("criterion_ids", []), "criterion_ids"))
        if (basis not in {"engineering_check", "skill_criterion"} and extra.get("applicability") != "not_applicable"
                and (basis in {"requirement", "plan_criterion"} or row.get("stakeholder_state"))):
            state = _text(row.get("stakeholder_state", identity["statement"]), "stakeholder state")
            details = {key: _text(row[key], key) for key in ("owner", "verification", "evidence_required", "reason",
                                                               "allowed", "disallowed") if key in row}
            requirement_id = row.get("requirement_id", row["id"] if basis == "requirement" else None)
            candidate_basis[(vid, state)].append({"basis": basis, "source": source,
                                                  "requirement_id": requirement_id, **details})

    for v in views.values():
        v["criterion_ids"] = sorted(set(v["criterion_ids"]))
        v["sources"] = _unique(v["sources"])
    relations = []
    for r in _rows(request.get("relations", []), "relations"):
        start, end = r.get("from_id"), r.get("to_id")
        if start not in views or end not in views or start == end:
            raise ValueError("semantic links must join two known viewpoints")
        relations.append({"from_id": start, "to_id": end, "reason": _text(r.get("reason"), "relation reason"),
                          "kind": _choice(r.get("kind"), {"possible_duplicate", "possible_inclusion", "conflict"}, "relation")})
    for relation in relations:
        if relation["kind"] == "conflict":
            gaps.add(f"unresolved conflict: {relation['from_id']} / {relation['to_id']}")
    for key, ids in identities.items():
        if len(ids) > 1:
            gaps.add(f"{key}: differing viewpoint definitions require applicability review")
    ordered = sorted(views.values(), key=lambda v: v["id"])
    criteria = []
    linked_ids = {vid: list(v["criterion_ids"]) for vid, v in views.items()}
    for (vid, state), records in sorted(candidate_basis.items()):
        view = views[vid]
        criterion_ids = linked_ids[vid]
        if not criterion_ids:
            identity = {"plan": context["plan"]["plan_id"], "viewpoint": vid, "state": state}
            criterion_ids = ["CR-" + _digest(identity)]
            view["criterion_ids"] = sorted(set(view["criterion_ids"] + criterion_ids))
        basis = _unique(records)
        candidate = {"viewpoint_id": vid, "statement": state, "criterion_ids": criterion_ids,
                     "decision": "candidate", "basis": basis, "target": context["artifact_type"]}
        # Candidate fields reflect the supplied sources. Ambiguous or absent authority
        # and verification details must be resolved before the PM plan can adopt them.
        for field in ("requirement_id", "owner", "reason", "verification", "evidence_required"):
            values = sorted({entry[field] for entry in basis if entry.get(field)})
            candidate[field] = values[0] if len(values) == 1 else None
        candidate["needs_confirmation"] = [field for field in ("requirement_id", "owner", "reason", "verification",
                                                                 "evidence_required") if candidate[field] is None]
        criteria.append(candidate)
    return _seal("derivation", {**context, "viewpoints": ordered, "relations": _unique(relations),
                                "criteria_candidates": criteria, "unresolved": sorted(gaps)})


def build_checklist(derivation, specification, previous=None):
    """Bind stage-owned methods to individual viewpoints, retaining mandatory coverage."""
    _check(derivation, "derivation")
    spec = _mapping(specification, "specification")
    fields = {key: _text(spec.get(key), key) for key in ("id", "revision", "target_id", "author", "generated_at")}
    generated = _time(fields["generated_at"])
    draft = spec.get("draft_started_at")
    if previous is None and draft is not None and generated >= _time(draft):
        _text(spec.get("late_reason"), "reason for late initial generation")
    views = {v["id"]: v for v in derivation["viewpoints"]}
    items = {}
    covered = set()
    for m in _rows(spec.get("methods", []), "methods"):
        item = {k: _text(m.get(k), k) for k in ("id", "method", "condition", "evidence_required", "evaluator")}
        if "method_source" in m:
            item["method_source"] = _ref(m["method_source"])
        ids = _texts(m.get("viewpoint_ids"), "viewpoint_ids")
        if not ids or set(ids) - views.keys() or item["id"] in items:
            raise ValueError("method requires unique check id and known viewpoints")
        item["viewpoint_ids"] = ids
        item["required"] = any(views[i]["required"] for i in ids)
        item["criterion_ids"] = sorted({c for i in ids for c in views[i]["criterion_ids"]})
        items[item["id"]] = item
        covered.update(ids)
    unresolved = set(derivation["unresolved"])
    for v in views.values():
        if all(s.get("applicability") == "not_applicable" for s in v["sources"]):
            continue
        if v["id"] not in covered and (v["required"] or v["criterion_ids"] or v.get("hypothesis")):
            unresolved.add(f"{v['id']}: verification method missing")
    context = {k: derivation[k] for k in ("stage", "work_item", "artifact_type", "plan")}
    if previous is not None:
        _check(previous, "checklist")
        if (any(previous[k] != fields[k] for k in ("id", "target_id"))
                or any(previous[k] != context[k] for k in ("stage", "work_item", "artifact_type"))
                or previous["plan"]["plan_id"] != context["plan"]["plan_id"]
                or previous["revision"] == fields["revision"] or generated <= _time(previous["generated_at"])):
            raise ValueError("incompatible checklist revision")
        _text(spec.get("addition_reason"), "revision reason")
        for old in previous["viewpoints"]:
            if old["required"] and not views.get(old["id"], {}).get("required"):
                raise ValueError("required viewpoint removed or relaxed")
        for old in previous["items"]:
            if old["required"] and items.get(old["id"]) != old:
                raise ValueError("required check removed or changed")
    return _seal("checklist", {**context, **fields, "items": [items[k] for k in sorted(items)],
                               "viewpoints": derivation["viewpoints"], "unresolved": sorted(unresolved),
                               "draft_started_at": draft, "late_reason": spec.get("late_reason"),
                               "addition_reason": spec.get("addition_reason"),
                               "previous_sha256": previous["content_sha256"] if previous else None,
                               "derivation_sha256": derivation["content_sha256"]})


def evaluate(checklist, submission, verify_file=None, prior=None):
    """Record evidence for exactly one checklist and target revision."""
    _check(checklist, "checklist")
    target = _ref(submission.get("target"))
    if target["id"] != checklist["target_id"] or submission.get("checklist_sha256") != checklist["content_sha256"]:
        raise ValueError("target or checklist mismatch")
    author = _text(submission.get("target_author"), "target author")
    evaluator = _text(submission.get("evaluator"), "evaluator")
    if author == evaluator:
        raise ValueError("independent evaluator required")
    checks = {c["id"]: c for c in checklist["items"]}
    rows = {}
    if prior is not None:
        _check(prior, "evaluation")
        if (prior["target"] != target or prior["target_author"] != author or
                prior["checklist_sha256"] != checklist["content_sha256"]):
            raise ValueError("previous evaluation belongs to a different target or checklist")
        for prior_row in prior["results"]:
            assigned = checks[prior_row["check_id"]]["evaluator"]
            if assigned != evaluator and prior_row.get("evaluator") == assigned:
                for proof in prior_row["evidence"]:
                    if verify_file is not None and verify_file(proof["path"], proof["sha256"]) is False:
                        raise ValueError("previous evaluation evidence changed")
                rows[prior_row["check_id"]] = dict(prior_row)
    for row in _rows(submission.get("results"), "results"):
        key = _text(row.get("check_id"), "check_id")
        if key not in checks or key in rows or checks[key]["evaluator"] != evaluator:
            raise ValueError("unknown, duplicate or unassigned check")
        status = _choice(row.get("status"), {"PASS", "FAIL", "UNKNOWN"}, "status")
        evidence = []
        for p in _rows(row.get("evidence", []), "evidence"):
            proof = {"path": _text(p.get("path"), "evidence path"), "sha256": _hash(p.get("sha256"))}
            if verify_file is not None and verify_file(proof["path"], proof["sha256"]) is False:
                raise ValueError("verification evidence content mismatch")
            evidence.append(proof)
        coverage = []
        mandatory = {v["id"] for v in checklist["viewpoints"] if v["required"] and v["id"] in checks[key]["viewpoint_ids"]}
        if status == "PASS" and len(mandatory) > 1:
            by_id = {}
            for disposition in _rows(row.get("coverage", []), "coverage"):
                vid = _text(disposition.get("viewpoint_id"), "coverage viewpoint")
                proofs = _rows(disposition.get("evidence"), "coverage evidence")
                if vid in by_id or vid not in mandatory or not proofs or any(p not in evidence for p in proofs):
                    raise ValueError("coverage must link each required viewpoint to verified evidence")
                by_id[vid] = {"viewpoint_id": vid, "reason": _text(disposition.get("reason"), "coverage reason"),
                              "evidence": _unique(proofs)}
            if set(by_id) != mandatory:
                raise ValueError("per-viewpoint coverage missing for shared check")
            coverage = [by_id[vid] for vid in sorted(by_id)]
        unresolved = _texts(row.get("unresolved", []), "unresolved")
        if status in ("PASS", "FAIL") and not evidence:
            raise ValueError("a verified disposition requires evidence")
        if (status == "PASS" and unresolved) or (status == "UNKNOWN" and not unresolved):
            raise ValueError("unresolved findings conflict with status")
        impacts = _texts(row.get("affected_criterion_ids", []), "affected criteria")
        known = {cid for viewpoint in checklist["viewpoints"] for cid in viewpoint["criterion_ids"]}
        if set(impacts) - known:
            raise ValueError("acceptance impact refers to an unknown criterion")
        if impacts and (status == "PASS" or not row.get("impact_reason")):
            raise ValueError("acceptance impact requires a finding and a reason")
        rows[key] = {"evaluator": evaluator, "coverage": coverage, "affected_criterion_ids": impacts, "impact_reason": row.get("impact_reason"),
                     "check_id": key, "status": status, "reason": _text(row.get("reason"), "evaluation reason"),
                     "evidence": _unique(evidence), "unresolved": unresolved, "risks": _texts(row.get("risks", []), "risks")}
    for key, c in checks.items():
        rows.setdefault(key, {"check_id": key, "status": "UNKNOWN", "reason": "not evaluated",
                              "evidence": [], "risks": [], "unresolved": [f"{key}: not evaluated"]})
        rows[key].update({"criterion_ids": c["criterion_ids"], "viewpoint_ids": c["viewpoint_ids"], "required": c["required"]})
    gaps = set(checklist["unresolved"])
    for row in rows.values():
        if (row["status"] != "PASS" and not row["criterion_ids"] and
                not row.get("affected_criterion_ids") and not row.get("impact_reason")):
            gaps.add(f"{row['check_id']}: impact on acceptance unresolved")
    return _seal("evaluation", {"target": target, "target_author": author, "evaluator": evaluator,
                                "stage": checklist["stage"], "plan": checklist["plan"],
                                "checklist_id": checklist["id"], "checklist_revision": checklist["revision"],
                                "checklist_sha256": checklist["content_sha256"], "unresolved": sorted(gaps),
                                "results": [rows[k] for k in sorted(rows)]})


def summarize(criteria, evaluations):
    """Project current immutable results against the caller's expected plan criteria and stages."""
    groups = defaultdict(list)
    seen = set()
    for e in _rows(evaluations, "evaluations"):
        _check(e, "evaluation")
        key = (e["plan"]["plan_id"], e["plan"]["revision"], e["stage"], e["target"]["id"], e["checklist_id"])
        if key in seen:
            raise ValueError("multiple evaluations of the same target and checklist; select the current revision")
        seen.add(key)
        for r in e["results"]:
            for cid in set(r["criterion_ids"]).union(r.get("affected_criterion_ids", [])):
                groups[(key[0], key[1], cid)].append((e, r))
    rows = []
    for c in _rows(criteria, "criteria"):
        ref = {k: _text(c.get(k), k) for k in ("plan_id", "revision", "criterion_id")}
        stages = _texts(c.get("required_stages"), "required stages")
        if not stages:
            raise ValueError("criterion requires at least one expected stage")
        evidence, checks, risks, gaps = [], [], set(), set()
        expected = {}
        for target in _rows(c.get("required_targets", []), "required targets"):
            key = (_text(target.get("stage"), "target stage"), _text(target.get("target_id"), "target id"))
            if key in expected or key[0] not in stages:
                raise ValueError("duplicate or out-of-scope expected target")
            expected[key] = target
        matched = set()
        checked = set()
        statuses = set()
        for e, r in groups[(ref["plan_id"], ref["revision"], ref["criterion_id"])]:
            target_key = (e["stage"], e["target"]["id"])
            if expected and target_key not in expected:
                continue
            target = expected.get(target_key, {})
            if (any(target[k] != e["target"][k] for k in ("revision", "sha256") if k in target)
                    or target.get("checklist_sha256", e["checklist_sha256"]) != e["checklist_sha256"]):
                continue
            matched.add(target_key)
            checked.add(e["stage"])
            statuses.add(r["status"])
            checks.append({"stage": e["stage"], "target": e["target"], "checklist_id": e["checklist_id"],
                           "checklist_revision": e["checklist_revision"], "check_id": r["check_id"], "status": r["status"],
                           "evaluator": r.get("evaluator")})
            evidence.extend(r["evidence"])
            risks.update(r["risks"])
            gaps.update(r["unresolved"])
            gaps.update(e["unresolved"])
        gaps.update(f"{stage}/{target}: no current verification" for stage, target in expected.keys() - matched)
        gaps.update(f"{stage}: no verification" for stage in set(stages) - checked)
        status = "FAIL" if "FAIL" in statuses else "UNKNOWN" if gaps or "UNKNOWN" in statuses else "PASS"
        rows.append({**ref, "required_stages": stages, "status": status, "checks": _unique(checks),
                     "evidence": _unique(evidence), "risks": sorted(risks), "unresolved": sorted(gaps)})
    return {"rows": rows}
