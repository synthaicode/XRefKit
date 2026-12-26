"""Offline contract tests for PM objection decisions."""

import builtins
from copy import deepcopy
import os
import socket
import subprocess
from unittest.mock import Mock

import pytest

from tools import pm_reason_check
from tools.pm_reason_check import evaluate, literal


KEEP = "keep_objection"
DISCARD = "discard_objection"
ESCALATE = "escalate"


def sources():
    return {
        "policy": "A😀B requires full review. Shared phrase.",
        "document": "😀B records full review. Shared phrase.",
    }


def claim(key):
    return {"id": key, "text": "The review requirement is unclear."}


def comparison(assertion="different"):
    return {
        "left": ["policy", 1, 2],
        "right": ["document", 0, 1],
        "assertion": assertion,
    }


def item(key, verdict="valid"):
    return {
        "id": key,
        "verdict": verdict,
        "basis": "The policy and record describe the review.",
        "source": "policy",
        "quote": "requires full review",
        "document": "records full review",
    }


def check(result, expected):
    assert isinstance(result, dict)
    assert list(result) == list(expected)
    for key, action in expected.items():
        row = result[key]
        assert isinstance(row, dict)
        assert set(row) == {"action", "reason", "recheck"}
        assert row["action"] == action
        assert isinstance(row["reason"], str) and row["reason"]
        assert row["recheck"] is (action == DISCARD)


@pytest.mark.parametrize(("left", "right", "expected"), [
    ("A😀B", "A😀B", "equal"),
    ("  ", "  ", "equal"),
    ("A", "a", "different"),
    (" A", "A", "different"),
    ("a b", "a  b", "different"),
    ("é", "e\u0301", "different"),
])
def test_literal_compares_codepoints(left, right, expected):
    assert literal(left, right) == expected


@pytest.mark.parametrize("bad", ["", None, False, 1, b"A", [], {}])
def test_literal_rejects_invalid_operands(bad):
    for pair in [(bad, "A"), ("A", bad), (bad, bad)]:
        with pytest.raises((TypeError, ValueError)):
            literal(*pair)


@pytest.mark.parametrize("claims", [
    None, {}, "claim", claim("a"), [None], [[]], ["a"], [{}],
    [{"id": "a"}], [{"text": "missing id"}],
    [claim("a"), {"id": "a", "text": "Another objection"}],
])
def test_malformed_claims_raise_even_without_ai(claims):
    with pytest.raises(ValueError):
        evaluate(claims, sources(), None)


@pytest.mark.parametrize("field", ["id", "text"])
@pytest.mark.parametrize("bad", ["", " \t\n", None, 7, False, [], {}])
def test_claim_requires_nonblank_strings(field, bad):
    with pytest.raises(ValueError):
        evaluate([{**claim("a"), field: bad}], sources(), None)


@pytest.mark.parametrize("bad", [
    None, [], "equal", {},
    *[{k: v for k, v in comparison().items() if k != missing}
      for missing in ("left", "right", "assertion")],
    *[comparison(value) for value in ("same", "Equal", "", None, True, {})],
])
def test_malformed_comparison_raises(bad):
    with pytest.raises(ValueError):
        evaluate([{**claim("a"), "comparison": bad}], sources(), None)


@pytest.mark.parametrize("side", ["left", "right"])
@pytest.mark.parametrize("span", [
    None, {}, "abc", [], ["policy", 0], ["policy", 0, 1, 2],
    ["absent", 0, 1], [{}, 0, 1],
    ["policy", -1, 2], ["policy", 0, -1],
    ["policy", False, 2], ["policy", 0, True],
    ["policy", 0.5, 2], ["policy", 0, 1.5],
    ["policy", "0", 1], ["policy", 0, None],
    ["policy", 2, 1], ["policy", 1, 1],
    ["policy", 0, 4], ["policy", 4, 5],
])
def test_invalid_span_on_either_side_raises(side, span):
    comp = comparison()
    comp[side] = span
    with pytest.raises(ValueError):
        evaluate([{**claim("a"), "comparison": comp}],
                 {"policy": "A😀B", "document": "😀"}, None)


@pytest.mark.parametrize(("policy", "document", "left", "right", "assertion"), [
    ("A😀B", "😀", [1, 2], [0, 1], "different"),
    ("A", "B", [0, 1], [0, 1], "equal"),
])
def test_contradiction_overrides_supported_valid(policy, document, left, right, assertion):
    comp = {"left": ["policy", *left], "right": ["document", *right],
            "assertion": assertion}
    objection = {"id": "a", "text": f"The codes are {assertion}.", "comparison": comp}
    evidence = dict(item("a"), quote=policy, document=document)
    result = evaluate([objection], {"policy": policy, "document": document},
                      {"items": [evidence]})
    check(result, {"a": DISCARD})


@pytest.mark.parametrize(("verdict", "action"), [
    ("valid", KEEP), ("unknown", ESCALATE), ("invalid", DISCARD),
])
def test_confirmed_assertions_and_duplicate_quotes_leave_judgment_to_ai(verdict, action):
    claims = [
        dict(claim("same"), comparison=comparison("equal"), text="The codes match."),
        dict(claim("diff"), text="The codes differ.", comparison={
            "left": ["policy", 0, 1], "right": ["document", 1, 2], "assertion": "different",
        }),
        claim("semantic"),
    ]
    items = [item("same", verdict), item("diff", verdict),
             dict(item("semantic", verdict), quote="Shared phrase", document="Shared phrase")]
    check(evaluate(claims, sources(), {"items": items}),
          {"same": action, "diff": action, "semantic": action})


def test_verdicts_join_by_id_in_claim_order():
    claims = [claim("z"), claim("a"), claim("m")]
    response = {"items": [item("m", "unknown"), item("a", "invalid"), item("z")]}
    check(evaluate(claims, sources(), response), {"z": KEEP, "a": DISCARD, "m": ESCALATE})


def review():
    claims = [claim("z"), dict(claim("code"), text="The codes differ.",
                               comparison=comparison()), claim("a")]
    return claims, [item("z"), item("code"), item("a", "invalid")]


@pytest.mark.parametrize("bad", [
    None, False, 1, "response", [], {}, {"items": None}, {"items": {}},
    {"items": "items"}, {"items": 1}, {"items": []},
    {"items": review()[1], "extra": True},
    {"items": review()[1][::2]},
    {"items": review()[1] + [item("other")]},
    {"items": review()[1] + [item("a")]},
])
def test_bad_envelope_or_id_set_preserves_only_contradiction(bad):
    claims, _ = review()
    check(evaluate(claims, sources(), bad), {"z": ESCALATE, "code": DISCARD, "a": ESCALATE})


@pytest.mark.parametrize("replacement", [
    None, [], "item", {}, {k: v for k, v in item("z").items() if k != "id"},
    *[item(key) for key in ("wrong", "a", " z ", {}, [], None, True, 1)],
])
def test_unusable_identity_invalidates_other_ai_decisions(replacement):
    claims, items = review()
    items[0] = replacement
    check(evaluate(claims, sources(), {"items": items}),
          {"z": ESCALATE, "code": DISCARD, "a": ESCALATE})


@pytest.mark.parametrize("verdict", ["valid", "invalid"])
@pytest.mark.parametrize("change", [
    *[key for key in item("z") if key != "id"],
    {"extra": "approve"}, {"verdict": "VALID"}, {"verdict": "approve"}, {"verdict": []},
    {"basis": " \t"}, {"basis": None}, {"basis": {}},
    {"source": "missing"}, {"source": []}, {"source": "document", "quote": "records"},
    {"quote": "Requires full review"}, {"quote": "requires review"},
    {"quote": "records full review"}, {"quote": " requires full review "},
    {"document": "Records full review"}, {"document": "records review"},
    {"document": "requires full review"}, {"document": " records full review "},
    *[{field: value} for field in ("quote", "document") for value in ("", " ", None, [], 1)],
])
def test_bad_evidence_is_local_with_intact_ids(change, verdict):
    claims, items = review()
    claims.append(claim("supported"))
    items.append(item("supported"))
    items[0]["verdict"] = verdict
    if isinstance(change, str):
        del items[0][change]
    else:
        items[0].update(change)
    check(evaluate(claims, sources(), {"items": items}),
          {"z": ESCALATE, "code": DISCARD, "a": DISCARD, "supported": KEEP})


def test_bad_evidence_cannot_undo_a_contradiction():
    claims, items = review()
    del items[1]["quote"]
    check(evaluate(claims, sources(), {"items": items}),
          {"z": KEEP, "code": DISCARD, "a": DISCARD})


def test_all_discards_still_require_recheck_without_another_vote_or_execution(monkeypatch):
    claims, items = review()
    items[0].update(verdict="invalid", basis="pm_execution_probe()")
    inputs = (claims, sources(), {"items": items})
    before = deepcopy(inputs)
    forbidden = Mock(side_effect=AssertionError("unexpected execution or recursive vote"))
    monkeypatch.setattr(builtins, "pm_execution_probe", forbidden, raising=False)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(os, "system", forbidden)
    # Call the imported function once and catch re-entry through its module.
    monkeypatch.setattr(pm_reason_check, "evaluate", forbidden)
    result = evaluate(*inputs)
    forbidden.assert_not_called()
    assert inputs == before
    check(result, {"z": DISCARD, "code": DISCARD, "a": DISCARD})
