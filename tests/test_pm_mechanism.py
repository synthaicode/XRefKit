"""Contract tests for isolated mechanism reviews."""

import hashlib
import json
import os
import re
import socket
import subprocess

import pytest

from tools.pm_mechanism import aggregate, review


SOURCES = {"a.py": "if ready:\n   \n    handle()\n", "b.py": "raise AssertionError('inert')\n"}
REQUEST = "対象の実装方式と試験の妥当性をレビューしてください"
METHOD = dict(id="m1", path="a.py", line=1, premise="ready flag", question="when set?")
INITIAL = {"methods": [METHOD]}
DOC = dict(id="s1", url="https://example.invalid/spec", version="v17", text="Frozen rule")
QUERY = {"queries": ["flag semantics"]}


def check(mid="m1", status="unknown", policy="unknown", **changes):
    return dict(id=mid, path="a.py", line=1, status=status, policy=policy,
                refs=[] if status == "unknown" else ["s1"], reason="flag behavior") | changes


def candidate(verdict, *checks):
    return {"checks": list(checks), "verdict": verdict}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected process or network access")

    for module, names in [(subprocess, ["Popen"]), (os, ["system", "popen"]),
                          (socket, ["getaddrinfo", "create_connection"])]:
        for name in names:
            monkeypatch.setattr(module, name, forbidden)
    for name in ("connect", "connect_ex", "sendto"):
        monkeypatch.setattr(socket.socket, name, forbidden)


def raw(value):
    if isinstance(value, str):
        return value
    return " \t" + json.dumps(value, ensure_ascii=False) + "  \n"


def snapshot(out, initial):
    data = (out / "initial.json").read_bytes()
    assert json.loads(data) == initial
    digest = hashlib.sha256(data).hexdigest().encode()
    matches = {p: p.read_bytes() for p in out.rglob("*")
               if p.is_file() and p.name != "initial.json"
               and digest in p.read_bytes().lower()}
    assert matches, "Missing separate SHA256 of initial.json"
    return {out / "initial.json": data, **matches}


def run(out, *steps, role="Inspect flags", error=None, **kwargs):
    """Each step is a reply or a (query, frozen hits) lookup event."""
    prompts, trace, sealed = [], [], {}
    replies = [raw(s) for s in steps if not isinstance(s, tuple)]
    expected = [s[0] if isinstance(s, tuple) else None for s in steps]

    def event(query):
        trace.append(query)
        assert trace == expected[:len(trace)]
        verify_raw()
        if prompts and not sealed:
            sealed.update(snapshot(out, json.loads(replies[0])))
        for path, data in sealed.items():
            assert path.read_bytes() == data

    def verify_raw():
        for i, reply in enumerate(replies[:len(prompts)], 1):
            assert (out / f"reply-{i}.txt").read_bytes() == reply.encode()

    def invoke(prompt):
        event(None)
        assert isinstance(prompt, str)
        prompts.append(prompt)
        return replies[len(prompts) - 1]

    def lookup(query):
        assert isinstance(query, str)
        event(query)
        return json.loads(json.dumps(steps[len(trace) - 1][1]))

    target = out / "candidate.json"
    if error:
        with pytest.raises(error):
            review(role, SOURCES.copy(), invoke, lookup, out, **kwargs)
        assert not target.exists()
        result = None
    else:
        result = review(role, SOURCES.copy(), invoke, lookup, out, **kwargs)
        assert json.loads(target.read_bytes()) == result
    assert trace == expected
    verify_raw()
    for path, data in sealed.items():
        assert path.read_bytes() == data
    return result, prompts


def numbered_source(prompt, number, code):
    # Keep JSON fields together even in pretty-printed or adjacent records.
    for record in re.findall(r"\{[^{}]*\}", prompt):
        if code in record and re.search(rf'"line"\s*:\s*"?{number}\b', record):
            return True
    return re.search(rf"(?<!\d)0*{number}\b[^\d\n{{}}]*{re.escape(code)}", prompt)


def test_isolated_history_and_evidence(tmp_path):
    for tag, foreign in [("Copper72", "Silver83"), ("Silver83", "Copper72")]:
        role = f"Inspect transitions for {tag}"
        out = tmp_path / tag
        method = METHOD | dict(premise=f"flag-{tag}", question=f"timing-{tag}", line=3)
        first = DOC | dict(text=f"raise AssertionError('rule-{tag}')")
        second = dict(id="s2", url="https://example.invalid/update", version="v29",
                      text=f"update-{tag}")
        q1, q2 = f"flags {tag}", f"timing {tag}"
        final = check(status="pass", line=3, refs=["s1", "s2"], reason=f"supported-{tag}")
        result, prompts = run(
            out, {"methods": [method]}, {"queries": [q1]}, (q1, [first]),
            {"queries": [q2]}, (q2, [first.copy(), second]), {"checks": [final]},
            role=role, limit=4,
        )
        assert result == candidate("pass", final)
        stored = b"\n".join(p.read_bytes() for p in out.rglob("*") if p.is_file()
                            and not p.name.startswith("reply-"))
        for doc in (first, second):
            for value in doc.values():
                assert value.encode() in stored
        for i, prompt in enumerate(prompts):
            assert role in prompt and REQUEST in prompt and foreign not in prompt
            assert "a.py" in prompt and "b.py" in prompt
            for number, code in [(1, "if ready:"), (3, "    handle()"), (1, "raise AssertionError('inert')")]:
                assert numbered_source(prompt, number, code)
            keys = ["methods", *method] if not i else ["checks", *final]
            for key in keys:
                assert re.search(rf"\b{key}\b", prompt)
            if i in (1, 2):
                assert "queries" in prompt
            if i:
                assert method["premise"] in prompt and method["question"] in prompt
                guidance = prompt.replace(REQUEST, "").replace(role, "")
                for value in (method["premise"], method["question"], q1, q2,
                              *first.values(), *second.values()):
                    guidance = guidance.replace(value, "")
                for pattern in (
                    "applicab|applies|適用", "counter[ -]?example|反例",
                    "expect|期待|予想", "evidence|根拠|証拠", "infer|推論|推測|推定",
                    r"\bcode\b|implementation|実装|コード", r"\btests?\b|testing|試験|テスト",
                    "gap|missing|unverified|不足|未検証|未確認|欠落",
                ):
                    assert re.search(pattern, guidance, re.I)
            for phase, query, doc in [(2, q1, first), (3, q2, second)]:
                assert (query in prompt) == (i >= phase)
                assert (doc["text"] in prompt) == (i >= phase)
                if i >= phase:
                    assert all(value in prompt for value in doc.values())


def test_existing_output(tmp_path):
    sentinel = tmp_path / "initial.json"
    sentinel.write_bytes(b"preserve")
    run(tmp_path, error=(ValueError, FileExistsError))
    assert list(tmp_path.iterdir()) == [sentinel]
    assert sentinel.read_bytes() == b"preserve"


@pytest.mark.parametrize("options", [{"role": ""}, {"role": " "}, {"role": 42}, {"limit": 1}])
def test_invalid_input(tmp_path, options):
    run(tmp_path / "out", error=ValueError, **options)


@pytest.mark.parametrize("bad", [
    "{", "null", [], QUERY, {"checks": [check()]}, {"methods": []}, {"methods": METHOD},
    INITIAL | {"extra": 1}, '{"methods":[],"methods":' + json.dumps([METHOD]) + '}',
    raw(INITIAL).replace('"id":', '"id":"other","id":'),
    {"methods": [METHOD, METHOD | {"line": 3}]},
    {"methods": [{k: v for k, v in METHOD.items() if k != "question"}]},
    *({"methods": [METHOD | change]} for change in [
        {"extra": 1}, {"id": " "}, {"id": 1}, {"premise": 2}, {"question": []},
    ]),
])
def test_invalid_first_reply(tmp_path, bad):
    run(tmp_path / "out", bad, error=ValueError)


@pytest.mark.parametrize("change", [
    {"path": "absent.py"}, {"path": "b.py", "line": 3}, {"line": 0}, {"line": 4},
    {"line": 2}, {"line": True}, {"line": "1"}, {"line": 1.0},
])
@pytest.mark.parametrize("final", [False, True])
def test_invalid_location(tmp_path, change, final):
    steps = [INITIAL, {"checks": [check(**change)]}] if final else [{"methods": [METHOD | change]}]
    run(tmp_path / "out", *steps, error=ValueError)


@pytest.mark.parametrize("limit", [2, 3, 4])
def test_budget_and_no_hits(tmp_path, limit):
    steps = [INITIAL]
    for terms in [["x" * 100, "flag semantics", "state"], ["transition"]][:limit - 2]:
        steps.append({"queries": terms})
        steps.extend((term, []) for term in terms)
    result, _ = run(tmp_path / "out", *steps, {"checks": [check()]}, limit=limit)
    assert result == candidate("unknown", check())


@pytest.mark.parametrize("terms", [
    [], ["a", "b", "c", "d"], ["a", "a"], ["a", " "], [""], ["x" * 101],
    ["https://example.invalid"], ["http://host"], ["../file"], ["dir/file"],
    [r"C:\dir\file"], ["a\nb"], ["a\rb"], [1], "term",
])
def test_invalid_batch_before_any_lookup(tmp_path, terms):
    run(tmp_path / "out", INITIAL, {"queries": terms}, error=ValueError)


@pytest.mark.parametrize("count,options,last", [
    (0, {"limit": 2}, "new"), (1, {"limit": 3}, "new"),
    (2, {}, "new"), (1, {}, "first"),
])
def test_no_excess_or_repeated_research(tmp_path, count, options, last):
    steps = [INITIAL]
    for term in ["first", "second"][:count]:
        steps.extend([{"queries": [term]}, (term, [])])
    run(tmp_path / "out", *steps, {"queries": [last]}, error=ValueError, **options)


@pytest.mark.parametrize("doc", [
    None, {"id": "s1"}, DOC | {"extra": 1}, DOC | {"url": "http://example.invalid"},
    DOC | {"version": 3}, DOC | {"text": []}, DOC | {"id": False},
])
def test_bad_evidence(tmp_path, doc):
    run(tmp_path / "out", INITIAL, QUERY, ("flag semantics", [doc]), error=ValueError)


def test_conflicting_evidence(tmp_path):
    run(tmp_path / "out", INITIAL, QUERY, ("flag semantics", [DOC]),
        {"queries": ["update"]}, ("update", [DOC | {"text": "changed"}]), error=ValueError)


def test_no_hits_cannot_support_pass(tmp_path):
    run(tmp_path / "out", INITIAL, QUERY, ("flag semantics", []),
        {"checks": [check(status="pass")]}, error=ValueError)


def test_prior_review_cannot_supply_refs(tmp_path):
    doc = DOC | {"id": "s73"}
    final = check(status="pass", refs=[doc["id"]])
    result, _ = run(tmp_path / "first", INITIAL, QUERY, ("flag semantics", [doc]),
                    {"checks": [final]})
    assert result == candidate("pass", final)
    run(tmp_path / "second", INITIAL, QUERY, ("flag semantics", []),
        {"checks": [final]}, error=ValueError)


@pytest.mark.parametrize("bad", [
    INITIAL, "{", {"queries": ["x"], "extra": 1}, {"checks": []}, {"checks": check()},
    {"checks": [check()], "verdict": "unknown"}, {"checks": [check(), check()]},
    {"checks": [{k: v for k, v in check().items() if k != "policy"}]},
    raw({"checks": [check()]}).replace('"status":', '"status":"pass","status":'),
    *({"checks": [item]} for item in [
        check("foreign"), check(status="ok"), check(policy="maybe"), check(extra=True),
        check(reason=1), check(refs="s1"), check(refs=["missing"]),
        check(status="pass", refs=["s1", "missing"]), check(status="pass", refs=[]),
        check(status="fail", refs=[]),
    ]),
])
def test_invalid_later_reply(tmp_path, bad):
    run(tmp_path / "out", INITIAL, QUERY, ("flag semantics", [DOC]), bad, error=ValueError)


@pytest.mark.parametrize("statuses,verdict", [
    (["pass", "unknown"], "unknown"), (["pass", "unknown", "fail"], "fail"),
])
@pytest.mark.parametrize("reverse", [True, False])
def test_coverage_and_priority(tmp_path, statuses, verdict, reverse):
    methods = [METHOD | {"id": f"m{i}"} for i in range(1, len(statuses) + 1)]
    checks = [check(m["id"], status) for m, status in zip(methods, statuses)]
    if reverse:
        checks.reverse()
    steps = [{"methods": methods}, QUERY, ("flag semantics", [DOC])]
    run(tmp_path / "partial", *steps, {"checks": checks[:-1]}, error=ValueError)
    result, _ = run(tmp_path / "complete", *steps, {"checks": checks})
    assert result == candidate(verdict, *checks)


PASS = candidate("pass", check(status="pass"))
FAIL = candidate("fail", check(status="fail", policy="yes"),
                 check("m2", "fail", "no"), check("m3", "fail"), check("m4"))
ACTIONS = {"m1": "human", "m2": "repair", "m3": "investigate", "m4": "investigate"}


@pytest.mark.parametrize("results,missing,verdict,actions", [
    ({}, ["a", "b"], "unknown", {}),
    ({"a": PASS}, ["b"], "unknown", {"a": {"m1": "verified"}}),
    ({"b": FAIL}, ["a"], "fail", {"b": ACTIONS}),
    ({"a": PASS, "b": FAIL}, [], "fail", {"a": {"m1": "verified"}, "b": ACTIONS}),
    ({"a": PASS, "b": PASS}, [], "pass", {"a": {"m1": "verified"}, "b": {"m1": "verified"}}),
    ({"a": candidate("unknown", check()), "b": PASS}, [], "unknown",
     {"a": {"m1": "investigate"}, "b": {"m1": "verified"}}),
])
def test_aggregate(results, missing, verdict, actions):
    assert aggregate(["a", "b"], results) == dict(verdict=verdict, missing=missing, actions=actions)


@pytest.mark.parametrize("roles,result", [
    (["a", "a"], PASS), (["a"], candidate("unknown", check(), check())),
    (["a"], candidate("pass", check(status="bad"))),
    (["a"], candidate("bad", check())), (["a"], candidate("pass", check())),
    (["a"], candidate("unknown", check(status="fail"))),
])
def test_invalid_aggregate(roles, result):
    with pytest.raises(ValueError):
        aggregate(roles, {"a": result})
