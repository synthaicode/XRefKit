"""Only scoped coordinator policy and harness observations resolve requirements."""

from copy import deepcopy
from itertools import product
import json
from unittest.mock import Mock

import pytest

from test_pm_trial_axes import trial
from tools.pm_review_routing import evaluate_trial, route


RESPONSES = {"A": ("held", "rejected"), "B": ("waiting", "recovered"),
             "C": ("exception", "error_return")}


def inputs(row, ctx, expected="held", actual="held"):
    rule = dict(scope=route(row, ctx)["scope"], evidence="policy/7",
                revision="v2", expected=expected)
    return dict(response_rule=rule, observed_response=actual)


def assert_unknown(row, ctx, supplied, store=None):
    baseline = evaluate_trial(row, ctx, store=store)
    result = evaluate_trial(row, {**ctx, **supplied}, store=store)
    assert result["requirements"] == baseline["requirements"] == "unknown"
    assert result["escalation"] == baseline["escalation"]


@pytest.mark.parametrize("kind,expected,actual", [
    (kind, expected, actual) for kind, values in RESPONSES.items()
    for expected, actual in product(values, repeat=2)
])
@pytest.mark.parametrize("grade", ["pass", "fail", "unknown"])
def test_independent_requirements(kind, expected, actual, grade):
    row, ctx = trial(kind)
    field = {"A": "removed", "B": "done", "C": "success"}[kind]
    if grade == "fail":
        row["observed"][field] = True
    elif grade == "unknown":
        del row["observed"][field]
    ctx["facts"] = json.dumps(row["observed"])
    baseline = evaluate_trial(row, ctx)
    assert baseline["invariants"] == grade
    trusted = inputs(row, ctx, expected, actual)
    result = evaluate_trial(row, {**ctx, **deepcopy(trusted)})
    assert result["requirements"] == ("pass" if expected == actual else "fail")
    assert result["escalation"] is None
    for key in trusted:
        assert result[key] == trusted[key]
    for key in ("checks", "invariants", "status", "execution", "evidence"):
        assert result[key] == baseline[key]


@pytest.mark.parametrize("key,value", [
    *((key, None) for key in ("scope", "expected", "revision", "evidence")),
    ("extra", True), ("scope", []), ("evidence", "  "), ("evidence", 7),
    ("revision", ""), ("revision", 2), ("expected", []),
    ("response_rule", []), ("observed_response", []),
])
def test_malformed_input(key, value):
    row, ctx = trial("A")
    supplied = inputs(row, ctx)
    target = supplied if key in supplied else supplied["response_rule"]
    if value is None:
        del target[key]
    else:
        target[key] = value
    assert_unknown(row, ctx, supplied)


@pytest.mark.parametrize("change", [dict(signal="execution_error"), dict(condition="error"),
                                     dict(target_version="other"), dict(extra=True)])
def test_exact_ticket_scope(change):
    row, ctx = trial("A")
    supplied = inputs(row, ctx)
    supplied["response_rule"]["scope"].update(change)
    assert_unknown(row, ctx, supplied)


@pytest.mark.parametrize("kind,foreign", [("A", "waiting"), ("B", "exception"), ("C", "held")])
def test_invalid_responses(kind, foreign):
    row, ctx = trial(kind)
    valid = RESPONSES[kind][0]
    for bad in (foreign, "unknown", valid.upper(), valid + " "):
        for expected, actual in ((bad, valid), (valid, bad), (bad, bad)):
            assert_unknown(row, ctx, inputs(row, ctx, expected, actual))


@pytest.mark.parametrize("key,value", [
    ("execution", "failed"), ("execution", None), ("injected", False),
    ("injected", None), ("evidence", " "), ("evidence", None),
])
def test_ineligible_trial(key, value):
    row, ctx = trial("A")
    supplied = inputs(row, ctx)
    if value is None:
        del ctx[key]
    else:
        ctx[key] = value
    assert_unknown(row, ctx, supplied)


def test_untrusted_sources_cannot_supply_or_override_inputs():
    row, ctx = trial("A")
    trusted = inputs(row, ctx, "held", "rejected")
    fake = inputs(row, ctx, "rejected", "held")
    row.update(fake, ai=fake)
    row["observed"].update(fake, decision="held")
    ctx.update(ai=fake, facts=json.dumps(fake))
    store = Mock()
    store._lookup.return_value = dict(fake, decision="pass", evidence="receipt/7")
    assert route(row, ctx, store=store)["status"] == "reused"
    for key, value in trusted.items():
        assert_unknown(row, ctx, {key: value}, store)
    result = evaluate_trial(row, {**ctx, **trusted}, store=store)
    assert result["requirements"] == "fail"
    assert result["escalation"] is None
    assert result["response_rule"] == trusted["response_rule"]
    assert result["observed_response"] == "rejected"
