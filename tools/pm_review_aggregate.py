"""Aggregate offline coverage observations using coordinator-owned bindings."""

import json
from operator import itemgetter

from tools import pm_review_routing


_META = ("project", "target_version", "rules_rev")
_CHECK = ("id", "status", "path", "line", "reason")
_SUGGESTION = ("related_id", "path", "line", "proposal")
_POLICY = {"policy_limit", "provider_gap"}
_TECHNICAL = {
    "trace_gap": "tester",
    "execution_error": "runtime",
    "rule_gap": "test_designer",
    "test_gap": "test_designer",
    "implementation": "implementer",
}


def _text(value):
    if type(value) is not str or not value.strip():
        raise ValueError("expected nonblank text")
    return value


def _fields(record, required, optional=()):
    required = set(required)
    if type(record) is not dict or not required <= record.keys() <= required.union(optional):
        raise ValueError(f"expected fields {required} with optional {optional}")


def _mapping(value):
    if type(value) is not dict or not value:
        raise ValueError("expected a nonempty mapping")
    for key in value:
        _text(key)
    return value


def _validate_plan(plan):
    _fields(plan, (*_META, "evaluated_at", "files", "topics", "reviews"))
    for key in _META:
        _text(plan[key])
    if type(plan["evaluated_at"]) is not int or plan["evaluated_at"] <= 0:
        raise ValueError("invalid evaluation time")
    lines = {}
    for path, source in _mapping(plan["files"]).items():
        if type(source) is not str:
            raise ValueError("expected source text")
        lines[path] = source.splitlines()

    topics = _mapping(plan["topics"])
    for topic in topics.values():
        _fields(topic, ("kind", "domain", "signal", "facts", "impact"))
        for value in topic.values():
            _text(value)
        if topic["kind"] not in ("A", "B", "C"):
            raise ValueError("invalid topic kind")
        if topic["signal"] not in _POLICY and topic["signal"] not in _TECHNICAL:
            raise ValueError("invalid topic signal")

    attempts = set()
    bound = set()
    for review in _mapping(plan["reviews"]).values():
        _fields(review, ("view", "attempt_id", "bindings"))
        _text(review["view"])
        attempt = _text(review["attempt_id"])
        if attempt in attempts:
            raise ValueError("duplicate planned attempt")
        attempts.add(attempt)
        bound.update(_text(t) for t in _mapping(review["bindings"]).values())
    if bound != topics.keys():
        raise ValueError("bindings must cover exactly the planned topics")
    return lines


def _citation(item, lines):
    source = lines.get(_text(item["path"]), ())
    line = item["line"]
    if type(line) is not int or not 1 <= line <= len(source) or not source[line - 1].strip():
        raise ValueError("invalid source citation")


def _verdict(statuses):
    if "gap" in statuses:
        return "fail"
    return "unknown" if "unknown" in statuses else "pass"


def _validate_candidate(candidate, bindings, lines):
    _fields(candidate, ("op", "checks"), ("verdict", "suggestions"))
    checks = candidate["checks"]
    if candidate["op"] != "finish" or type(checks) is not list:
        raise ValueError("expected finish with checks")
    remaining = set(bindings)
    statuses = set()
    for check in checks:
        _fields(check, _CHECK)
        if _text(check["id"]) not in remaining:
            raise ValueError("duplicate or unplanned check")
        remaining.remove(check["id"])
        if _text(check["status"]) not in ("covered", "unknown", "gap"):
            raise ValueError("invalid check status")
        statuses.add(check["status"])
        _text(check["reason"])
        _citation(check, lines)
    if remaining:
        raise ValueError("missing planned checks")
    if "verdict" in candidate and candidate["verdict"] != _verdict(statuses):
        raise ValueError("inconsistent candidate verdict")

    suggestions = candidate.get("suggestions", [])
    if type(suggestions) is not list or len(suggestions) > 5:
        raise ValueError("invalid finish suggestions")
    for item in suggestions:
        _fields(item, _SUGGESTION)
        if _text(item["related_id"]) not in bindings:
            raise ValueError("unplanned suggestion reference")
        _text(item["proposal"])
        _citation(item, lines)


def _collect(plan, reports, lines):
    if type(reports) is not list:
        raise ValueError("expected a report list")
    seen = {}
    sources = {topic: [] for topic in plan["topics"]}
    suggestions = []
    for report in reports:
        _fields(report, (*_META, "review_id", "view", "attempt_id", "candidate"))
        rid = _text(report["review_id"])
        review = plan["reviews"].get(rid)
        if review is None or any(report[k] != plan[k] for k in _META):
            raise ValueError("unplanned review or version")
        if any(report[k] != review[k] for k in ("view", "attempt_id")):
            raise ValueError("review identity mismatch")
        bindings = review["bindings"]
        candidate = report["candidate"]
        # Validate even redeliveries: Python equality equates True and 1.
        _validate_candidate(candidate, bindings, lines)
        if rid in seen:
            if seen[rid] != report:
                raise ValueError("different redelivery for one review")
            continue
        seen[rid] = report
        origin = dict(review_id=rid, view=review["view"], attempt_id=review["attempt_id"])
        for check in candidate["checks"]:
            topic = bindings[check["id"]]
            sources[topic].append({**origin, **{k: check[k] for k in _CHECK}})
        for item in candidate.get("suggestions", []):
            suggestions.append({**origin, **{k: item[k] for k in _SUGGESTION}})
    if seen.keys() != plan["reviews"].keys():
        raise ValueError("missing planned review")
    suggestions.sort(key=itemgetter("review_id", *_SUGGESTION))
    return sources, suggestions


def _policy_ticket(plan, topic_id, sources, store):
    topic = plan["topics"][topic_id]
    refs = [{k: source[k] for k in ("review_id", "id", "path", "line")} for source in sources]
    row = dict(kind=topic["kind"], verdict="unresolved", reasons=["outside_contract"])
    context = {k: plan[k] for k in (*_META, "evaluated_at")}
    context.update(condition=topic_id, domain=topic["domain"], signal=topic["signal"],
                   facts=topic["facts"], impact=topic["impact"],
                   evidence=json.dumps(refs, ensure_ascii=False))
    return pm_review_routing.route(row, context, store=store)


def aggregate(plan, reports, *, store=None):
    """Validate the complete batch before consulting any local policy decisions."""
    lines = _validate_plan(plan)
    sources, suggestions = _collect(plan, reports, lines)
    groups, policy, other = [], [], []
    observed = set()
    for topic_id in sorted(sources):
        items = sorted(sources[topic_id], key=itemgetter("review_id", "id"))
        statuses = {item["status"] for item in items}
        observed.update(statuses)
        if "gap" in statuses:
            status = "conflict" if "covered" in statuses else "gap"
        else:
            status = "unknown" if "unknown" in statuses else "covered"
        group = dict(topic=topic_id, status=status, sources=items, owner=None, ticket=None)
        groups.append(group)
        if status == "covered":
            continue

        signal = plan["topics"][topic_id]["signal"]
        if signal in _POLICY:
            ticket = _policy_ticket(plan, topic_id, items, store)
            group.update(owner=ticket["owner"], ticket=ticket)
            if ticket["status"] != "reused":
                policy.append(group)
                continue
        elif status == "conflict" or (signal == "implementation" and status == "unknown"):
            group["owner"] = "tester"
        else:
            group["owner"] = _TECHNICAL[signal]
        other.append(group)

    return dict(verdict=_verdict(observed), policy=policy, other=other,
                groups=groups, suggestions=suggestions)
