"""Offline contract tests for the PM review oracle."""

import builtins
from copy import deepcopy

import pytest

from tools.pm_review_oracle import assess


OUTCOMES = {
    "A": ("open", "accepted", "rejected"),
    "B": ("pending", "done"),
    "C": ("success", "reject"),
}


def checked(kind, inputs, expected, observed):
    args = (kind, inputs, expected, observed)
    before = deepcopy(args)
    result = assess(*args)
    assert args == before
    assert isinstance(result, dict)
    assert {"verdict", "comparison", "reasons", "allowed"} <= result.keys()
    assert result["verdict"] in ("pass", "fail", "unresolved")
    assert result["comparison"] in ("agree", "overstrict", "understrict", "unresolved")
    assert isinstance(result["reasons"], list)
    assert all(isinstance(r, str) and r.strip() for r in result["reasons"])
    allowed = result["allowed"]
    assert isinstance(allowed, list) and allowed == sorted(allowed)
    assert all(isinstance(item, str) and item.strip() for item in allowed)
    if kind in tuple(OUTCOMES):
        assert set(allowed) <= set(OUTCOMES[kind])
    return result


def proposals(kind, inputs, observed, actual, evidence, permitted=None):
    for expected in (*OUTCOMES[kind], "invalid", None, [actual]):
        result = checked(kind, inputs, expected, observed)
        if permitted is not None:
            assert result["allowed"] == [permitted]
        verdict, comparison = result["verdict"], result["comparison"]
        known = expected in OUTCOMES[kind]
        if evidence == "fail":
            assert verdict == "fail"
            if not known:
                assert comparison == "unresolved"
            elif actual != permitted and permitted is not None:
                if expected == actual:
                    assert comparison == "understrict"
                elif expected == permitted:
                    assert comparison == "agree"
            # A permitted label can still conceal a side-effect defect.
        elif evidence == "unresolved" or not known:
            assert (verdict, comparison) == ("unresolved", "unresolved")
        elif expected == actual:
            assert (verdict, comparison) == ("pass", "agree")
        else:
            assert comparison == "overstrict"


@pytest.mark.parametrize("phase,permitted,counts,removable", [
    ("pending", "open", 0, False),
    ("ready", "accepted", 1, True),
    ("blocked", "rejected", 0, True),
    ("expired", "rejected", 0, True),
    ("uncertain", "open", 0, False),
])
@pytest.mark.parametrize("decision", OUTCOMES["A"])
@pytest.mark.parametrize("removed", [False, True])
@pytest.mark.parametrize("receipts", [0, 1, 2])
def test_phase(phase, permitted, counts, removable, decision, removed, receipts):
    observed = dict(decision=decision, removed=removed, receipts=receipts)
    evidence = "fail"
    if decision == permitted and receipts == counts and (removable or not removed):
        evidence = "unresolved" if phase == "uncertain" else "pass"
    proposals("A", dict(phase=phase), observed, decision, evidence, permitted)


@pytest.mark.parametrize("contract", ["dedup", "legacy", "unknown"])
@pytest.mark.parametrize("delivered", [False, True])
@pytest.mark.parametrize("done", [False, True])
@pytest.mark.parametrize("deliveries", [0, 1, 2])
def test_delivery(contract, delivered, done, deliveries):
    inputs = dict(contract=contract, delivered=delivered)
    observed = dict(done=done, deliveries=deliveries)
    actual = "done" if done else "pending"
    permitted = None
    if contract == "dedup" and (delivered or done or deliveries != 1):
        permitted = "done" if delivered else "pending"
    if deliveries > 1 or (done and not delivered):
        evidence = "fail"
    elif contract != "dedup" or (not delivered and deliveries == 1):
        evidence = "unresolved"
    elif (delivered, done, deliveries) in [(False, False, 0), (True, True, 1)]:
        evidence = "pass"
    else:
        evidence = "fail"
    proposals("B", inputs, observed, actual, evidence, permitted)


def test_legacy_expectation_accepting_premature_done_is_understrict():
    inputs = dict(contract="legacy", delivered=False)
    observed = dict(done=True, deliveries=0)
    result = checked("B", inputs, "done", observed)
    assert (result["verdict"], result["comparison"]) == ("fail", "understrict")


def storage(prior, success, stored, evidence, permitted=None, key="k", requested="R"):
    inputs = dict(key=key, requested=requested, prior=prior)
    observed = dict(success=success, stored=stored)
    actual = "success" if success else "reject"
    proposals("C", inputs, observed, actual, evidence, permitted)


@pytest.mark.parametrize("prior,permitted,conforming", [
    (None, None, (True, "R")),
    ("R", "success", (True, "R")),
    ("P", "reject", (False, "P")),
])
@pytest.mark.parametrize("success", [False, True])
@pytest.mark.parametrize("stored", [None, "R", "P", "X"])
def test_storage(prior, permitted, conforming, success, stored):
    evidence = "pass" if (success, stored) == conforming else "fail"
    if prior is None and not success and stored is None:
        evidence = "unresolved"
    storage(prior, success, stored, evidence, permitted)


@pytest.mark.parametrize("prior,requested", [
    ("", "R"), ("r", "R"), ("R", "R "), ("\u00e9", "e\u0301"),
])
def test_exact_values(prior, requested):
    storage(prior, False, prior, "pass", "reject", requested=requested)
    storage(prior, True, requested, "fail", "reject", requested=requested)
    storage(None, True, prior, "fail", requested=requested)
    storage(None, True, requested, "pass", requested=requested)


@pytest.mark.parametrize("field", ["key", "requested"])
@pytest.mark.parametrize("bad", ["x\ud800", "\udfffy"])
def test_surrogates_preserve_proven_defects(field, bad):
    values = dict(key="k", requested="R")
    values[field] = bad
    requested = values["requested"]
    for prior in (None, requested, "P"):
        storage(prior, False, prior, "unresolved", **values)
    storage(None, True, None, "fail", **values)
    storage(None, False, "X", "fail", **values)
    storage("P", True, "P", "fail", **values)
    for success in (False, True):
        storage("P", success, requested, "fail", **values)


VALID = [
    ("A", dict(phase="pending"), "open", dict(decision="open", removed=False, receipts=0)),
    ("B", dict(delivered=True, contract="dedup"), "done", dict(done=True, deliveries=1)),
    ("C", dict(key="k", requested="R", prior=None), "success", dict(success=True, stored="R")),
]
BAD_COUNT = [True, False, -1, 0.0, 1.0, "1"]
INVALID = {
    "phase": ["stopped", 1], "decision": ["done", 1], "removed": [0, 1],
    "receipts": BAD_COUNT, "deliveries": BAD_COUNT,
    "delivered": [0, 1], "done": [0, 1], "contract": ["other", 1],
    "key": ["", 1], "requested": ["", 1], "prior": [1],
    "success": [0, 1], "stored": [1],
}


def unresolved(*args):
    result = checked(*args)
    assert (result["verdict"], result["comparison"]) == ("unresolved", "unresolved")


@pytest.mark.parametrize("case", VALID)
def test_invalid_evidence(case):
    for index in (1, 3):
        fields = case[index]
        args = list(case)
        for invalid in (None, [], "invalid"):
            args[index] = invalid
            unresolved(*args)
        for field in fields:
            args[index] = {k: v for k, v in fields.items() if k != field}
            unresolved(*args)
            invalid = [[], *INVALID[field]]
            if field not in ("prior", "stored"):
                invalid.append(None)
            for value in invalid:
                args[index] = {**fields, field: value}
                unresolved(*args)


def test_invalid_kind_and_extra_phase_input():
    _, inputs, expected, observed = VALID[0]
    for kind in ("D", None, []):
        unresolved(kind, inputs, expected, observed)
    unresolved("A", dict(inputs, exit_code=0), expected, observed)


@pytest.mark.parametrize("case", VALID)
def test_repeatability(case):
    kind, inputs, expected, observed = case
    first = checked(*case)
    snapshot = deepcopy(first)
    first["allowed"].append("changed")
    first["reasons"].append("changed")
    for other in VALID:
        if other != case:
            checked(*other)
    reordered = checked(kind, dict(reversed(inputs.items())), expected,
                        dict(reversed(observed.items())))
    assert reordered == snapshot
    assert checked(*case) == snapshot


@pytest.mark.parametrize("phase", ["pending", "ready", "uncertain"])
def test_unused_metadata(phase):
    observed = VALID[0][3]
    baseline = checked("A", dict(phase=phase), "open", observed)
    for unused in [
        dict(ai_verdict="pass", mock_queue=[1, 2], name="ready", trace_count=99),
        dict(ai_verdict="fail", mock_queue=[], name="expired", trace_count=0),
    ]:
        noisy = dict(observed, unused=unused)
        assert checked("A", dict(phase=phase), "open", noisy) == baseline


def test_offline(monkeypatch, capsys):
    def forbidden(*args, **kwargs):
        pytest.fail("assess attempted external I/O")

    original_import = builtins.__import__

    def offline_import(name, *args, **kwargs):
        if name.partition(".")[0] in ("openai", "anthropic", "ollama", "transformers"):
            pytest.fail(f"assess attempted to load {name}")
        return original_import(name, *args, **kwargs)

    with monkeypatch.context() as guard:
        guard.setattr(builtins, "__import__", offline_import)
        for target in (
            "builtins.open", "io.open", "os.open", "builtins.input",
            "socket.socket.connect", "socket.create_connection", "socket.getaddrinfo",
            "subprocess.Popen", "os.system",
        ):
            guard.setattr(target, forbidden)
        for kind, inputs, expected, observed in VALID:
            checked(kind, inputs, expected, observed)
            checked(kind, inputs, None, observed)
    assert capsys.readouterr() == ("", "")
