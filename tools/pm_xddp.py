"""Deterministic Brownfield comparisons. Checked evidence conveys no approval."""

import json
import re
from copy import deepcopy
from hashlib import sha256

from tools import pm_reason_check
from tools.pm_document_plan import _json, _require, _seal, _text


_VERSION = "pm_xddp/v1"
_FIELDS = {"id", "output", "requirements", "source", "target", "relation", "goal"}


def _hash(value):
    encoded = _json(value)
    # JSON coercion must not let tuples impersonate lists or numbers impersonate keys.
    _require(json.loads(encoded) == value, "Expected lossless JSON")
    return sha256(encoded).hexdigest()


def _evidence_hash(value, label, gaps):
    try:
        return _hash(value)
    except (ValueError, RecursionError):
        gaps.append(f"Invalid JSON in {label}")
        return None


def _verified(obj):
    _require(type(obj) is dict, "Expected sealed object")
    body = obj.copy()
    digest = body.pop("digest", None)
    _require(digest == _hash(body), "Invalid digest")
    return digest


def _name(value):
    return type(value) is str and bool(value.strip())


def _names(items):
    return (type(items) is list and all(map(_name, items))
            and len(set(items)) == len(items))


def _scope(quality):
    _verified(quality)
    plan = quality["plan"]
    _verified(plan)
    context = quality["context"]
    for field in ("domain", "revision", "target"):
        _require(_text(plan[field]) == context[field], "Inconsistent quality context")
    _text(quality["materials"])
    nodes = plan["outputs"]
    _require(type(nodes) is list and nodes, "Missing outputs")
    inherited = {xid for item in context["snapshot"]["requirements"]
                 for xid in item["requirement_xids"]}
    depends, required = {}, {}
    # build() emits predecessors before each consumer.
    for node in nodes:
        output = _text(node["id"])
        parents = node["depends"]
        _require(output not in depends and _names(parents)
                 and set(parents) <= depends.keys(), "Invalid output graph")
        stage = quality["stages"][output]
        goals = quality["goals"][output]
        _require(type(goals) is dict and stage["output"] == output
                 and stage["depends"] == parents and stage["goals"] == goals,
                 "Inconsistent stage")
        xids = {key.removeprefix("requirement.") for key in goals
                if key.startswith("requirement.")}
        _require(xids and xids == inherited and all(re.fullmatch("[A-F0-9]{12}", x) for x in xids)
                 and all(map(_name, goals.values())), "Invalid requirement goals")
        depends[output] = parents
        required[output] = xids
    _require(plan["target"] in depends and depends.keys() == quality["goals"].keys()
             == quality["stages"].keys(), "Inconsistent output scope")
    return depends, required


def brownfield(quality, rules):
    """Compile the complete output graph and its per-output requirement coverage."""
    try:
        depends, required = _scope(quality)
    except (KeyError, TypeError, AttributeError, IndexError) as exc:
        raise ValueError("Malformed Brownfield quality plan") from exc
    _require(type(rules) is list and rules, "Expected nonempty rule list")
    covered = {output: set() for output in depends}
    ids = set()
    for rule in rules:
        _require(type(rule) is dict and set(rule) in (_FIELDS, _FIELDS | {"keyed"})
                 and rule.get("keyed", True) is True, "Invalid rule fields")
        rid = _text(rule["id"])
        output = _text(rule["output"])
        _text(rule["source"])
        _text(rule["target"])
        _require(rid not in ids and output in required, "Duplicate rule or unknown output")
        _require(rule["relation"] in ("exact_equal", "set_equal")
                 and rule["goal"] in ("match", "report"), "Invalid comparison")
        xids = rule["requirements"]
        _require(_names(xids) and xids and set(xids) <= required[output],
                 "Invalid rule requirements")
        ids.add(rid)
        covered[output].update(xids)
    _require(covered == required, "Incomplete requirement coverage")
    return _seal(method_version=_VERSION, quality_digest=quality["digest"],
                 domain=quality["plan"]["domain"], revision=quality["plan"]["revision"],
                 depends=deepcopy(depends), rules=deepcopy(sorted(rules, key=lambda r: r["id"])))


def _pinned(plan, pin):
    _require(_verified(plan) == pin and plan.get("method_version") == _VERSION
             and type(plan.get("depends")) is dict and plan["depends"]
             and type(plan.get("rules")) is list and plan["rules"], "Invalid plan or pin")


def _selected(plan, pin, output):
    _pinned(plan, pin)
    _require(_name(output) and output in plan["depends"], "Unknown output")
    rules = {r["id"]: r for r in plan["rules"] if r["output"] == output}
    _require(rules, "Missing output rules")
    return rules


def _valid(value, relation):
    if relation == "exact_equal":
        return type(value) is str and bool(value)
    return (relation == "set_equal" and type(value) is list and bool(value)
            and all(type(v) is str and v for v in value) and len(set(value)) == len(value))


def _records(data, field):
    records = data.get(field) if type(data) is dict else None
    return records if type(records) is dict else {}


def _row(pin, rule, source_id, target_id, left, right):
    rid = rule["id"]
    exact = rule["relation"] == "exact_equal"
    result = pm_reason_check.literal(left, right) == "equal" if exact else set(left) == set(right)
    verdict = "一致" if result else "相違"
    requirements = rule["requirements"]
    text = (f"要件 {', '.join(requirements)}（規則 {rid}）について、"
            f"入力 {source_id} の「{left}」と出力 {target_id} の「{right}」は{verdict}します。")
    return dict(rule_id=rid, input_id=source_id, output_id=target_id, result=result,
                claim_id=_hash([pin, rid, source_id, target_id]), text=text,
                requirements=requirements.copy(), source_value=deepcopy(left),
                target_value=deepcopy(right))


def _edges(links, rules, gaps):
    edges = {rid: set() for rid in rules}
    if type(links) is not list:
        gaps.append("Expected link list")
        return edges
    for index, edge in enumerate(links):
        if type(edge) is not list or len(edge) != 3 or not all(map(_name, edge)):
            gaps.append(f"Malformed link {index}")
            continue
        rid, a, b = edge
        if rid not in rules or (a, b) in edges[rid]:
            gaps.append(f"Unknown rule or duplicate link {index}")
        elif rules[rid].get("keyed") and a != b:
            gaps.append(f"Key mismatch at link {index}")
        else:
            edges[rid].add((a, b))
    return edges


def _field(data, rule, side, gaps):
    records = _records(data, rule[side])
    label = f"{rule['id']} {side} {rule[side]}"
    if not records:
        gaps.append(f"Missing or empty {label}")
    valid = {}
    for key, value in records.items():
        if not _name(key) or not _valid(value, rule["relation"]):
            gaps.append(f"Invalid {label} record {key}")
        else:
            valid[key] = value
    return valid


def _status(gaps, failed):
    return "hold" if gaps else "fail" if failed else "checked"


def run(plan, pin, output, inputs, targets, links):
    """Resolve only authorized edges and check both directions independently per rule."""
    rules = _selected(plan, pin, output)
    return _compare(rules, pin, output, inputs, targets, links)


def _compare(rules, pin, output, inputs, targets, links):
    gaps, rows = [], []
    source_hash = _evidence_hash(inputs, "inputs", gaps)
    target_hash = _evidence_hash(targets, "targets", gaps)
    links_hash = _evidence_hash(links, "links", gaps)
    edges = _edges(links, rules, gaps)
    failed = False
    for rid, rule in rules.items():
        left = _field(inputs, rule, "source", gaps)
        right = _field(targets, rule, "target", gaps)
        pending, orphans = set(left), set(right)
        for a, b in sorted(edges[rid]):
            if a not in left or b not in right:
                gaps.append(f"{rid} unresolved link {a} -> {b}")
                continue
            pending.discard(a)
            orphans.discard(b)
            row = _row(pin, rule, a, b, left[a], right[b])
            rows.append(row)
            if rule["goal"] == "match" and not row["result"]:
                failed = True
        gaps.extend(f"{rid} missing edge for input {a}" for a in sorted(pending))
        gaps.extend(f"{rid} orphan target {b}" for b in sorted(orphans))

    return _seal(method_version=_VERSION, plan_digest=pin, output=output,
                 status=_status(gaps, failed), gaps=sorted(gaps), rows=rows,
                 source_hash=source_hash, target_hash=target_hash, links_hash=links_hash,
                 rules=deepcopy(list(rules.values())))


def run_stage(quality, plan, pin, output, inputs, targets, links):
    _pinned(plan, pin)
    _require(_verified(quality) == plan.get("quality_digest"), "Quality digest mismatch")
    return run(plan, pin, output, inputs, targets, links)


def expand_stage(quality, plan, pin, output, inputs, targets):
    """Derive identity edges only. Keep both original populations for coverage."""
    rules = _selected(plan, pin, output)
    links = []
    for rid, rule in rules.items():
        _require(rule.get("keyed") is True, "Explicit mapping required")
        left = _records(inputs, rule["source"])
        right = _records(targets, rule["target"])
        links.extend([rid, key, key] for key in left.keys() & right.keys() if _name(key))
    links.sort()
    return links, run_stage(quality, plan, pin, output, inputs, targets, links)


def _report(report):
    _verified(report)
    _require(report.get("method_version") == _VERSION
             and report.get("status") in ("checked", "fail", "hold")
             and type(report.get("gaps")) is list
             and bool(report["gaps"]) == (report["status"] == "hold")
             and type(report.get("rows")) is list and type(report.get("rules")) is list
             and report["rules"] and _name(report.get("output")), "Invalid XDDP report")
    for key in ("plan_digest", "source_hash", "target_hash", "links_hash"):
        _require(_name(report.get(key)) and re.fullmatch("[0-9a-f]{64}", report[key]),
                 "Missing evidence digest")


def verify_current(report, inputs, targets, links):
    """Check the sealed evidence against the current, unmodified data and mapping."""
    try:
        _report(report)
        rules = {r["id"]: r for r in report["rules"]}
        replay = _compare(rules, report["plan_digest"], report["output"], inputs, targets, links)
        return report["digest"] == replay["digest"]
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return False


def _claims(report):
    _report(report)
    _require(not report["gaps"], "Incomplete evidence")
    rules = {r["id"]: r for r in report["rules"]}
    claims, represented = {}, set()
    failed = False
    for row in report["rows"]:
        rid = row["rule_id"]
        rule = rules[rid]
        a, b = row["input_id"], row["output_id"]
        left, right = row["source_value"], row["target_value"]
        _require(rule["output"] == report["output"] and _name(a) and _name(b)
                 and (not rule.get("keyed") or a == b)
                 and all(_valid(v, rule["relation"]) for v in (left, right)),
                 "Invalid comparison evidence")
        expected = _row(report["plan_digest"], rule, a, b, left, right)
        claim = expected["claim_id"]
        _require(_json(row) == _json(expected) and claim not in claims, "Invalid claim")
        represented.add(rid)
        claims[claim] = expected["text"]
        if rule["goal"] == "match" and not expected["result"]:
            failed = True
    _require(claims and represented == rules.keys()
             and report["status"] == _status([], failed), "Incomplete or inconsistent report")
    return claims


def render(report, template):
    """Substitute once, checking explicit comparison terms only in template prose."""
    try:
        claims = _claims(report)
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("Malformed claim evidence") from exc
    _require(type(template) is str, "Expected text template")
    parts = re.split(r"(\{\{[a-f0-9]{64}\}\})", template)
    for i, part in enumerate(parts):
        if i % 2:
            key = part[2:-2]
            _require(key in claims, "Unknown or repeated claim")
            parts[i] = claims.pop(key)
        else:
            _require(not re.search(r"\{\{|\}\}|一致|異な|相違|同じ|等しい|違う", part),
                     "Unregistered comparison or placeholder")
    _require(not claims, "Missing claims")
    return "".join(parts)


def check_outputs(plan, pin, reports):
    """Check complete forward coverage and dependency readiness without authorizing work."""
    _pinned(plan, pin)
    depends = plan["depends"]
    if type(reports) is not dict:
        return dict(status="hold", gaps=["Expected output reports"])
    gaps = [f"Foreign output {key}" for key in reports if key not in depends]
    checked = set()
    failed = False
    for output in depends:
        if output not in reports:
            gaps.append(f"Missing report for {output}")
            continue
        report = reports[output]
        try:
            _claims(report)
            expected = [r for r in plan["rules"] if r["output"] == output]
            _require(report["plan_digest"] == pin and report["output"] == output
                     and _json(report["rules"]) == _json(expected), "Report binding mismatch")
        except (ValueError, KeyError, TypeError, AttributeError):
            gaps.append(f"Invalid or incomplete report for {output}")
            continue
        if report["status"] == "checked":
            checked.add(output)
        else:
            failed = True
    for output, parents in depends.items():
        gaps.extend(f"{output} unmet dependency {parent}" for parent in parents
                    if parent not in checked)
    return dict(status=_status(gaps, failed), gaps=gaps)
