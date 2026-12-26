"""Public PM proof contract and isolated stdio boundary."""

import builtins
import io
import json
import os
import sys
from copy import deepcopy

import pytest

from tools import pm_review_proof as proof


PLAN = {
    "scope": "attempt-7/plan-2",
    "documents": {
        "left": {"word": "Cat", "copy": "Cat", "n": 2},
        "right": {"word": "cat", "copy": "cat", "n": 3},
        "unused": {"note": "old"},
    },
    "checks": {
        "x": dict(method="exact_equal", left=["left", "word"], right=["right", "word"]),
        "y": dict(method="compare_number", left=["left", "n"], right=["right", "n"]),
        "z": dict(method="exact_equal", left=["left", "word"], right=["right", "word"]),
    },
    "required": {"A": ["x", "y"], "B": ["x", "z"]},
}
REQUESTS = [dict(id="A", checks=["x", "y"]), dict(id="B", checks=["x", "z"])]
PASS = dict(status="pass", findings=[
    dict(id="A", results={"x": False, "y": -1}),
    dict(id="B", results={"x": False, "z": False}),
])


def verdict(log, submission=PASS, expected="hold", plan=PLAN):
    result = proof.gate(*deepcopy((plan, log, submission)))
    assert result["status"] == expected
    assert isinstance(result["reasons"], list)
    return result


@pytest.mark.parametrize("method,left,right,want", [
    ("exact_equal", "A", "A", True), ("exact_equal", "A", "a", False),
    ("set_equal", ["a", "b"], ["b", "a"], True),
    ("set_equal", ["a", "b"], ["a", "c"], False),
    ("verify_count", [], 0, True), ("verify_count", [], 1, False),
    ("verify_quote", "bc", "abcd", True), ("verify_quote", "cb", "abcd", False),
    ("verify_quote", "", "abcd", False),
    ("verify_reference", "ab", ["ab"], True), ("verify_reference", "a", ["ab"], False),
    ("compare_number", -2, 1, -1), ("compare_number", 3, 3, 0),
    ("compare_number", 8, 1, 1),
    ("unknown", "a", "a", None), ("exact_equal", 1, 1, None),
    ("set_equal", ["a", "a"], ["a"], None), ("set_equal", [], ["b", "b"], None),
    ("set_equal", [1], ["1"], None), ("compare_number", True, 1, None),
    ("compare_number", 1, False, None), ("compare_number", 1.0, 1, None),
    ("verify_count", [], -1, None), ("verify_count", [], False, None),
    ("verify_count", "abc", 3, None), ("verify_quote", "x", [], None),
    ("verify_reference", "a", "abc", None), ("verify_reference", "a", ["a", 1], None),
])
def test_operands(method, left, right, want):
    plan = dict(scope="attempt/1", documents={"d": {"l": left, "r": right}},
                checks={"k": dict(method=method, left=["d", "l"], right=["d", "r"])},
                required={"A": ["k"]})
    requests = [dict(id="A", checks=["k"])]
    if want is None:
        with pytest.raises(ValueError):
            proof.execute(plan, requests)
        return
    row, = proof.execute(plan, requests)["executions"]
    assert type(row["result"]) is type(want) and row["result"] == want


@pytest.mark.parametrize("plan", [
    None, {}, dict(PLAN, scope=" \t"), dict(PLAN, documents=[]),
    dict(PLAN, required={"A": ["x", "y"], "B": ["unknown"]}),
    dict(PLAN, checks=dict(PLAN["checks"], z=dict(PLAN["checks"]["z"], left=["left", "missing"]))),
])
def test_invalid_plan_even_if_bad_check_unused(plan):
    with pytest.raises(ValueError):
        proof.execute(plan, REQUESTS[:1])


@pytest.mark.parametrize("requests", [
    None, {}, [None], [{"id": "A"}], [dict(id="A", checks="x")],
    [dict(id="?", checks=["x"])], [dict(id="A", checks=["?"])],
    [dict(id="A", checks=["x"]), dict(id="A", checks=["y"])],
])
def test_invalid_requests(requests):
    with pytest.raises(ValueError):
        proof.execute(deepcopy(PLAN), requests)


@pytest.fixture
def log():
    return json.loads(json.dumps(proof.execute(deepcopy(PLAN), deepcopy(REQUESTS))))


def edges(log):
    return {(e["id"], e["key"]): e["check_id"] for e in log["links"]}


def test_identity_and_coverage(log):
    x, y = (edges(log)["A", k] for k in ("x", "y"))
    assert x and y and x != y
    assert len(log["executions"]) == 2 and len(log["links"]) == 4
    assert {r["check_id"] for r in log["executions"]} == {x, y}
    assert edges(log) == {("A", "x"): x, ("A", "y"): y, ("B", "x"): x, ("B", "z"): x}
    reordered = json.loads(json.dumps(PLAN, sort_keys=True))
    assert edges(proof.execute(reordered, REQUESTS[::-1])) == edges(log)
    partial = proof.execute(PLAN, [REQUESTS[0], dict(id="B", checks=["z"])])
    assert edges(partial) == {k: v for k, v in edges(log).items() if k != ("B", "x")}
    verdict(partial)


@pytest.mark.parametrize("change", ["scope", "method", "left", "right", "left_doc", "right_doc"])
def test_identity_inputs(log, change):
    plan = deepcopy(PLAN)
    if change == "scope":
        plan["scope"] += "/retry"
    elif change == "method":
        plan["checks"]["x"]["method"] = "verify_quote"
    elif change.endswith("_doc"):
        plan["documents"][change[:-4]]["note"] = "new"
    else:
        plan["checks"]["x"][change][1] = "copy"
    assert edges(proof.execute(plan, REQUESTS))["A", "x"] != edges(log)["A", "x"]
    verdict(log, plan=plan)


def test_log_and_plan_binding(log):
    for bad in (None, {}, [], dict(log, executions=[None]), dict(log, links="bad")):
        verdict(bad)
    stale = deepcopy(PLAN)
    stale["documents"]["unused"]["note"] = "changed"
    verdict(log, plan=stale)
    for name in ("executions", "links"):
        rows = log[name]
        for bad in (rows[1:], rows + rows[:1], rows + [dict(rows[0], check_id="extra")]):
            verdict(dict(log, **{name: bad}))
        swapped = deepcopy(log)
        a, b = (r for r in swapped[name] if name == "executions" or r["id"] == "A")
        a["check_id"], b["check_id"] = b["check_id"], a["check_id"]
        verdict(swapped)


def test_provenance(log):
    row = next(r for r in log["executions"] if r["check_id"] == edges(log)["A", "x"])
    metadata = row.keys() - {"check_id", "result"}
    data = json.dumps({k: row[k] for k in metadata})
    for token in ("exact_equal", "left", "right", "word"):
        assert token in data
    assert "version" in data.lower()
    for field in metadata:
        original = row[field]
        row[field] = "tampered"
        verdict(log)
        row[field] = original


def test_observations_and_forgery(log):
    for status in ("pass", "blocked"):
        submission = dict(PASS, status=status)
        result = verdict(log, submission, "verified")
        assert "pass" not in result.values() or status == "pass"
    for key, wrong in (("x", True), ("y", 1)):
        changed = deepcopy(PASS)
        changed["findings"][0]["results"][key] = wrong
        verdict(log, changed, "contradicted")
    forged = deepcopy(log)
    for row in forged["executions"]:
        if row["check_id"] == edges(log)["A", "y"]:
            row["result"] = 1
    matching = deepcopy(PASS)
    matching["findings"][0]["results"]["y"] = 1
    verdict(forged, matching)


def test_strict_submission(log):
    a, b = PASS["findings"]
    for bad in (None, {}, dict(PASS, status="ok"), dict(PASS, verdict="pass"),
                {"findings": [a, b]}, {"status": "pass"}, dict(PASS, findings=None)):
        verdict(log, bad)
    for findings in ([a], [a, b, a], [a, b, dict(a, id="?")], [dict(a, id="?"), b],
                     [{"id": "A"}, b], [dict(a, comment="override"), b]):
        verdict(log, dict(PASS, findings=findings))
    for results in ({"x": False}, {"x": False, "y": -1, "z": False},
                    {"x": False, "?": -1}, {"x": 0, "y": -1}, {"x": False, "y": True}):
        verdict(log, dict(PASS, findings=[dict(a, results=results), b]))
    plan = deepcopy(PLAN)
    plan["documents"]["left"]["n"] = 4
    verdict(proof.execute(plan, REQUESTS),
            dict(PASS, findings=[dict(a, results={"x": False, "y": True}), b]), plan=plan)
    for row in log["executions"]:
        if row["result"] is False:
            row["result"] = 0
    verdict(log)


def rpc(ident, method, **params):
    message = dict(jsonrpc="2.0", method=method, params=params)
    return message if ident is None else dict(message, id=ident)


def call(ident, name="check", **extra):
    return rpc(ident, "tools/call", name=name, arguments=dict(requests=REQUESTS, **extra))


def rejected(reply):
    return "error" in reply or reply["result"].get("isError") is True


@pytest.mark.parametrize("failure", [None, "exists", "write", "flush", "fsync"])
def test_stdio(monkeypatch, failure):
    messages = [
        rpc(1, "initialize", protocolVersion="2024-11-05", capabilities={},
            clientInfo={"name": "test", "version": "1"}),
        rpc(None, "notifications/initialized"), rpc(2, "ping"), rpc(3, "tools/list"),
        call(4, "other"), call(5, path="/tmp/other"), call(6, requests="bad"),
        call(7), call(8),
    ]
    out = io.StringIO()
    events = []
    attempts = []

    class Ledger(io.StringIO):
        def write(self, data):
            events.append(("write", data))
            if failure == "write":
                raise OSError("write failed")
            return super().write(data)

        def fileno(self):
            return 123

        def flush(self):
            events.append(("flush", self.getvalue()))
            if failure == "flush":
                raise OSError("flush failed")

    ledger = Ledger()

    def opened(path, mode="r", *args, **kwargs):
        path = os.fspath(path).replace("\\", "/")
        if path == "/sources/assignment.json":
            assert mode in ("r", "rt", "rb")
            data = json.dumps({"proof_plan": PLAN})
            return io.BytesIO(data.encode()) if "b" in mode else io.StringIO(data)
        attempts.append((path, mode))
        if failure == "exists" or len(attempts) > 1:
            raise FileExistsError(path)
        return ledger

    def sync(fd):
        assert fd == ledger.fileno()
        assert events[-1] == ("flush", ledger.getvalue())
        assert [json.loads(line)["id"] for line in out.getvalue().splitlines()] == list(range(1, 7))
        events.append(("fsync", ledger.getvalue()))
        if failure == "fsync":
            raise OSError("sync failed")

    with monkeypatch.context() as patch:
        patch.setattr(sys, "stdin", io.StringIO("".join(json.dumps(m) + "\n" for m in messages)))
        patch.setattr(sys, "stdout", out)
        patch.setattr(builtins, "open", opened)
        patch.setattr(io, "open", opened)
        patch.setattr(os, "fsync", sync)
        proof.main()

    replies = [json.loads(line) for line in out.getvalue().splitlines()]
    assert [r["id"] for r in replies] == list(range(1, 9))
    assert "capabilities" in replies[0]["result"]
    assert replies[1]["result"] == {}
    tool, = replies[2]["result"]["tools"]
    assert tool["name"] == "check"
    assert set(tool["inputSchema"]["properties"]) == {"requests"}
    assert all(rejected(replies[i]) for i in (3, 4, 5, 7))
    assert attempts and all(p == "/home/j5/proof.json" and "x" in m for p, m in attempts)
    if failure:
        assert rejected(replies[6])
        if failure != "exists":
            assert failure in [kind for kind, _ in events]
        return
    assert len(attempts) == 1
    assert not rejected(replies[6])
    content, = replies[6]["result"]["content"]
    assert content["type"] == "text"
    saved, = [json.loads(data) for kind, data in events if kind == "fsync"]
    assert json.dumps(saved, sort_keys=True) == json.dumps(json.loads(content["text"]), sort_keys=True)
    verdict(saved, expected="verified")
