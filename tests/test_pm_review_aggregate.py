"""Offline contract for merging coordinator-bound coverage reviews."""

import json
import socket
import subprocess
from copy import deepcopy
from unittest.mock import Mock

import pytest

from tools import pm_review_aggregate as audit
from tools import pm_review_routing as routing


PATH = "tests/test_delivery.py"
META = dict(project="P", target_version="v2", rules_rev="r3")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def blocked(*args, **kwargs):
        pytest.fail("aggregation attempted dispatch")

    monkeypatch.setattr(subprocess, "Popen", blocked)
    monkeypatch.setattr(socket.socket, "connect", blocked)


def case(signals, *votes):
    """Each row gives one viewpoint's statuses in topic insertion order."""
    topics = {key: dict(kind="B", domain="delivery", signal=signal,
                        facts="No receipt", impact="Delivery delayed")
              for key, signal in signals.items()}
    plan = dict(META, evaluated_at=100, files={PATH: "submit()\n  \nassert received\n"},
                topics=topics, reviews={})
    reports = []
    for i, row in enumerate(votes):
        rid = f"review-{i}"
        identity = dict(view=f"view-{i}", attempt_id=f"attempt-{i}")
        bindings = {f"check-{i}-{j}": topic for j, topic in enumerate(topics)}
        plan["reviews"][rid] = dict(identity, bindings=bindings)
        checks = [dict(id=key, status=status, path=PATH, line=1 + 2 * (i % 2),
                       reason=f"Observation from view {i}")
                  for key, status in zip(bindings, row.split(), strict=True)]
        reports.append(dict(META, **identity, review_id=rid,
                            candidate=dict(op="finish", checks=checks)))
    return plan, reports


def checked(plan, reports, **kwargs):
    before = deepcopy((plan, reports))
    result = audit.aggregate(plan, reports, **kwargs)
    assert (plan, reports) == before
    assert json.loads(json.dumps(result, allow_nan=False)) == result
    assert set(result) == {"verdict", "policy", "other", "groups", "suggestions"}
    groups = result["groups"]
    assert [g["topic"] for g in groups] == sorted(plan["topics"])
    actions = result["policy"] + result["other"]
    assert sorted(actions, key=lambda g: g["topic"]) == [
        g for g in groups if g["status"] != "covered"]
    for group in groups:
        assert {"owner", "ticket"} <= group.keys()
        if group["status"] == "covered":
            assert not group["owner"]
        expected = []
        for rid, review in plan["reviews"].items():
            report = next(r for r in reports if r["review_id"] == rid)
            for check in report["candidate"]["checks"]:
                if review["bindings"][check["id"]] == group["topic"]:
                    expected.append(dict(check, review_id=rid, view=review["view"],
                                         attempt_id=review["attempt_id"]))
        assert len(group["sources"]) == len(expected)
        for item in expected:
            check_id = item.pop("id")
            assert any(src.get("id", src.get("check_id")) == check_id
                       and item.items() <= src.items() for src in group["sources"])
    return result


@pytest.mark.parametrize("extra", [(), ("covered covered", "covered covered", "unknown unknown")])
def test_crossed_views_cannot_outvote_conflicts(extra):
    plan, reports = case(dict(limit="policy_limit", code="implementation"),
                         "covered gap", "gap covered", *extra)
    result = checked(plan, reports)
    assert result["verdict"] == "fail"
    code, limit = result["groups"]
    assert code["status"] == limit["status"] == "conflict"
    assert result["policy"] == [limit]
    assert limit["owner"] == limit["ticket"]["owner"] == "requirements_owner"
    assert result["other"] == [code]
    assert code["owner"] == "tester"
    assert not code.get("fix_authorized")
    assert not (code["ticket"] or {}).get("fix_authorized")


def test_bindings_merge_different_lines_and_separate_identical_observations():
    result = checked(*case(dict(z="implementation", a="implementation", ok="policy_limit"),
                           "gap gap covered", "gap gap covered"))
    assert result["verdict"] == "fail"
    assert result["policy"] == []
    assert len(result["other"]) == 2
    assert all(g["status"] == "gap" and g["owner"] == "implementer"
               for g in result["other"])
    assert result["groups"][1]["status"] == "covered"


@pytest.mark.parametrize("votes,status,verdict,owner", [
    (("covered", "covered"), "covered", "pass", None),
    (("unknown",), "unknown", "unknown", "tester"),
    (("covered", "unknown"), "unknown", "unknown", "tester"),
    (("gap", "unknown"), "gap", "fail", "implementer"),
])
def test_status_precedence(votes, status, verdict, owner):
    result = checked(*case(dict(code="implementation"), *votes))
    group, = result["groups"]
    assert (group["status"], result["verdict"]) == (status, verdict)
    assert (group["owner"] or None) == owner
    assert result["policy"] == []


def test_independent_pass_and_unknown():
    plan, reports = case(dict(first="policy_limit", second="implementation"),
                         "covered covered", "unknown unknown")
    for i, report in enumerate(reports):
        candidate = report["candidate"]
        removed = candidate["checks"].pop(1 - i)
        del plan["reviews"][report["review_id"]]["bindings"][removed["id"]]
        candidate["verdict"] = ("pass", "unknown")[i]
    result = checked(plan, reports)
    assert result["verdict"] == "unknown"
    assert [g["status"] for g in result["groups"]] == ["covered", "unknown"]
    assert result["other"] == result["groups"][1:]


@pytest.mark.parametrize("signal,owner", [
    ("trace_gap", "tester"), ("execution_error", "runtime"),
    ("rule_gap", "test_designer"), ("test_gap", "test_designer"),
    ("implementation", "implementer"),
])
def test_technical_gap(signal, owner):
    result = checked(*case(dict(issue=signal), "gap"))
    assert result["verdict"] == "fail"
    group, = result["other"]
    assert (group["status"], group["owner"]) == ("gap", owner)


@pytest.mark.parametrize("signal,owner,vote,verdict", [
    ("provider_gap", "design_owner", "unknown", "unknown"),
    ("policy_limit", "requirements_owner", "gap", "fail"),
])
@pytest.mark.parametrize("kind", ["A", "B", "C"])
def test_trusted_routing_and_reuse(monkeypatch, tmp_path, signal, owner, vote, verdict, kind):
    plan, reports = case(dict(timeout=signal), vote, vote)
    plan["topics"]["timeout"]["kind"] = kind
    authority = Mock()
    store = routing.KnowledgeStore(tmp_path / "review.sqlite", authority)
    original = routing.route
    calls = []

    def spy(row, context, *, store=None):
        ticket = original(row, context, store=store)
        calls.append((deepcopy(row), deepcopy(context), store, deepcopy(ticket)))
        return ticket

    for module in (audit, routing):
        for name, value in list(vars(module).items()):
            if value is original:
                monkeypatch.setattr(module, name, spy)

    result = checked(plan, reports, store=store)
    group, = result["policy"]
    ticket = group["ticket"]
    assert group["owner"] == ticket["owner"] == owner
    assert ticket["status"] == "escalated" and ticket["question"]
    assert result["verdict"] == verdict
    row, ctx, dependency, returned = calls[0]
    assert dependency is store and ticket == returned
    assert (row["kind"], row["verdict"], row["reasons"]) == (
        kind, "unresolved", ["outside_contract"])
    expected = dict(META, condition="timeout", evaluated_at=100, domain="delivery",
                    signal=signal, facts="No receipt", impact="Delivery delayed")
    assert expected.items() <= ctx.items()
    assert ctx["evidence"].strip()
    for report in reports:
        assert report["review_id"] in ctx["evidence"]
        for check in report["candidate"]["checks"]:
            assert check["id"] in ctx["evidence"]
    assert checked(plan, reports[::-1], store=store) == result
    assert calls[-1][1]["evidence"] == ctx["evidence"]
    for i in range(len(reports)):
        changed = deepcopy(reports)
        check = changed[i]["candidate"]["checks"][0]
        check["line"] = 3 if check["line"] == 1 else 1
        calls.clear()
        checked(plan, changed, store=store)
        assert calls[-1][1]["evidence"] != ctx["evidence"]

    authority.return_value = dict(receipt_id="R", actor="Alice", role=owner, human=True,
                                  approved=True, revoked=False, scope=deepcopy(ticket["scope"]),
                                  decision="Wait", rationale="Avoid retries", evidence="minutes/1",
                                  review_if=ticket["review_if"], expires_at=110)
    store.save(ticket, "R")
    reused = checked(plan, reports, store=store)
    assert reused["verdict"] == verdict and reused["policy"] == []
    action, = reused["other"]
    assert action["ticket"]["status"] == "reused"
    assert not action["ticket"].get("question")


def suggest(check):
    return dict(related_id=check["id"], path=PATH, line=3, proposal="Add a receipt assertion")


def test_covered_suggestion_preserves_pass_and_provenance():
    plan, reports = case(dict(code="implementation"), "covered")
    report, = reports
    candidate = report["candidate"]
    item = suggest(candidate["checks"][0])
    candidate["suggestions"] = [item]
    result = checked(plan, reports)
    assert result["verdict"] == "pass"
    assert result["policy"] == result["other"] == []
    suggestion, = result["suggestions"]
    assert item.items() <= suggestion.items()
    for key in ("review_id", "view", "attempt_id"):
        assert suggestion[key] == report[key]


def test_suggestions_order_and_redelivery():
    plan, reports = case(dict(z="policy_limit", a="implementation"), "gap unknown", "gap covered")
    baseline = checked(plan, reports)
    assert baseline["suggestions"] == []
    expected = []
    for report in reports:
        candidate = report["candidate"]
        candidate["verdict"] = "fail"
        candidate["suggestions"] = [suggest(c) for c in candidate["checks"]]
        for item in candidate["suggestions"]:
            expected.append(dict(item, **{k: report[k] for k in ("review_id", "view", "attempt_id")}))
    result = checked(plan, reports)
    assert dict(result, suggestions=[]) == baseline
    assert len(result["suggestions"]) == len(expected)
    for item in expected:
        assert any(item.items() <= s.items() for s in result["suggestions"])
    for key in ("topics", "reviews"):
        plan[key] = dict(reversed(plan[key].items()))
    for report in reports:
        report["candidate"]["checks"].reverse()
        report["candidate"]["suggestions"].reverse()
    assert checked(plan, reports[::-1] + deepcopy(reports)) == result


@pytest.mark.parametrize("change", [
    lambda p, r: r.pop(),
    lambda p, r: r.append(dict(r[0], review_id="extra")),
    lambda p, r: r.append(dict(r[0], candidate=dict(r[0]["candidate"], verdict="pass"))),
    lambda p, r: r[0]["candidate"]["checks"].clear(),
    lambda p, r: r[0]["candidate"]["checks"].append(deepcopy(r[0]["candidate"]["checks"][0])),
    lambda p, r: p["topics"].update(extra=deepcopy(p["topics"]["code"])),
    lambda p, r: p["reviews"]["review-0"]["bindings"].update(extra="code"),
    lambda p, r: p["reviews"]["review-0"]["bindings"].update({"check-0-0": "missing"}),
    lambda p, r: (p["reviews"]["review-1"].update(attempt_id="attempt-0"),
                  r[1].update(attempt_id="attempt-0")),
    lambda p, r: (p["reviews"]["review-0"].update(bindings={" ": "code"}),
                  r[0]["candidate"]["checks"][0].update(id=" ")),
    lambda p, r: (p.update(reviews={}, topics={}), r.clear()),
])
def test_reject_invalid_coverage_or_replay(change):
    plan, reports = case(dict(code="implementation"), "covered", "unknown")
    change(plan, reports)
    with pytest.raises(ValueError):
        audit.aggregate(plan, reports)


@pytest.mark.parametrize("key", ["rules_rev", "attempt_id"])
def test_reject_matching_blank_identity(key):
    plan, reports = case(dict(code="implementation"), "gap")
    record = plan if key == "rules_rev" else plan["reviews"]["review-0"]
    record[key] = reports[0][key] = " "
    with pytest.raises(ValueError):
        audit.aggregate(plan, reports)


@pytest.mark.parametrize("target,patch", [
    *(("plan", dict(evaluated_at=t)) for t in (True, 0, -1, 1.5, "100")),
    *(("report", {key: "different"}) for key in (*META, "view", "attempt_id", "review_id")),
    ("plan", {"owner": "tester"}),
    ("topic", {"kind": "D"}), ("topic", {"signal": "other"}),
    ("topic", {"route": "runtime"}),
    ("report", {"approved": True}), ("report", {"extra": 1}),
    ("candidate", {"op": "read"}), ("candidate", {"checks": {}}),
    ("candidate", {"suggestions": {}}), ("candidate", {"verdict": "pass"}),
    ("candidate", {"verdict": "unknown"}), ("candidate", {"authority": True}),
    ("check", {"owner": "implementer"}), ("check", {"topic": "code"}),
    ("check", {"reason": " "}), ("check", {"id": " "}),
    ("check", {"id": "missing"}), ("check", {"status": "pass"}),
    ("suggestion", {"related_id": "missing"}), ("suggestion", {"proposal": " "}),
    ("suggestion", {"route": "implementer"}),
    *((target, {"line": line}) for target in ("check", "suggestion")
      for line in (True, 0, -1, 2, 4, 1.0, "1")),
    *((target, {"path": "missing.py"}) for target in ("check", "suggestion")),
    ("plan", "files"), ("review", "bindings"), ("topic", "facts"),
    ("report", "project"), ("candidate", "op"), ("check", "reason"),
    ("suggestion", "related_id"),
])
def test_reject_invalid_fields(target, patch):
    plan, reports = case(dict(code="implementation"), "gap")
    candidate = reports[0]["candidate"]
    check, = candidate["checks"]
    candidate["suggestions"] = [suggest(check)]
    record = dict(plan=plan, topic=plan["topics"]["code"], review=plan["reviews"]["review-0"],
                  report=reports[0], candidate=candidate, check=check,
                  suggestion=candidate["suggestions"][0])[target]
    if isinstance(patch, str):
        del record[patch]
    else:
        record.update(patch)
    with pytest.raises(ValueError):
        audit.aggregate(plan, reports)
