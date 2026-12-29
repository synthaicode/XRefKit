"""Private MR02 contract tests. All reviewer and document responses are local."""

import hashlib
import json
import os
import re
import socket
import subprocess
import unicodedata
from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tools import pm_review_podman as pod
from tools.pm_mechanism import aggregate_verified, analyze, instructions, review


TRIAL = "trial-732"
REV = "9e781bf6aa52be0d7aad6aab670741ab9814cead"
LINES = ["prepare(token)", "commit(token)", "  "] + [
    f"marker_{i:03}" for i in range(4, 151)
]
SOURCES = {
    "x.py": dict(kind="code", text="\n".join(LINES)),
    "y.py": dict(kind="code", text="finish(token)"),
    "rules.md": dict(kind="spec", text="expected token"),
    "test_x.py": dict(kind="test", text="assert token"),
    "run.txt": dict(kind="measurement", text="measured token"),
}
DOC = dict(id="d1", url="https://docs.python.org/3.12/library/stdtypes.html",
           version="3.12", text="Frozen statement alpha")
QUERY = dict(queries=["sequence semantics"])
SPAN = dict(path="x.py", start=51, end=90)
READ = dict(read=[SPAN])
QUESTION = dict(id="q1", text="When is readiness checked?")
METHOD = dict(id="m1", path="x.py", line=1, premise="ready flag", questions=[QUESTION])
SIDE = dict(actor="caller", object="token", path="x.py", line=1)
PAIR = dict(before=SIDE, after=SIDE | dict(path="y.py"), guarantee="ordered",
            remaining="unverified", begin="prepare", accept="ready", commit="finish",
            uncertain="timeout", counterexample="late reply", limitation="limited trace",
            expected="once", observe="count")
INITIAL = dict(methods=[METHOD], unassessed=[])
KEEP = dict(id="m1", action="keep", reason="still relevant", refs=[], replacement=None)


def cite(path="x.py", start=1, end=1):
    lines = SOURCES[path]["text"].splitlines()
    return dict(source=path, start=start, end=end, quote="\n".join(lines[start-1:end]),
                version=REV)


PUBLIC = dict(source="d1", start=1, end=1, quote=DOC["text"], version=DOC["version"])
CHECK = dict(id="e1", method="m1", question="q1", kind="implementation", status="pass",
             policy="no", claim="internal", reason="flag checked", refs=[cite()], term="")
FINAL = dict(changes=[KEEP], added=[], checks=[CHECK])


def finding(**fields):
    return FINAL | dict(checks=[CHECK | fields])


def raw(value):
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def load(path):
    return json.loads(path.read_bytes())


def summary(receipt, expected=("reader",), trial=TRIAL, revision=REV):
    return aggregate_verified(list(expected), {"reader": receipt}, trial, revision)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected network or process access")

    for module, names in [(subprocess, ("Popen",)), (os, ("system", "popen")),
                          (socket, ("getaddrinfo", "create_connection")),
                          (socket.socket, ("connect", "connect_ex", "sendto"))]:
        for name in names:
            monkeypatch.setattr(module, name, forbidden)


class Script:
    def __init__(self, out):
        self.out = out
        self.prompts = []
        self.queries = []
        self.now = 100

    def run(self, *requests, initial=INITIAL, final=FINAL, condition="Bp", limit=5,
            replies=None, docs=None, elapsed=0, trial=TRIAL):
        script = [initial, *requests, final]
        sources = deepcopy(SOURCES)

        def invoke(prompt):
            i = len(self.prompts)
            self.prompts.append(prompt)
            assert i < len(script)
            if i == len(script) - 1:
                self.now += elapsed
            return dict(text=raw(script[i]), usage=100, event="completed") | (
                (replies or {}).get(i, {})
            )

        def lookup(query):
            self.queries.append(query)
            return deepcopy([DOC] if docs is None else docs[query])

        try:
            receipt = analyze(trial, REV, condition, sources, invoke, lookup,
                              self.out, clock=lambda: self.now, limit=limit)
        finally:
            assert sources == SOURCES
        assert len(self.prompts) == len(script)
        return receipt

    def reject(self, *requests, **kwargs):
        with pytest.raises(ValueError):
            self.run(*requests, **kwargs)

    def snapshot(self, expected=INITIAL):
        data = (self.out / "initial.json").read_bytes()
        assert json.loads(data) == expected
        digest = (self.out / "initial.sha256").read_text().strip()
        assert digest == hashlib.sha256(data).hexdigest()

    def events(self):
        log = (self.out / "events.jsonl").read_text(encoding="utf-8")
        for secret in ("SECRET", "ready flag", "prepare(token)", DOC["text"]):
            assert secret not in log
        rows = [json.loads(line) for line in log.splitlines()]
        assert rows
        for row in rows:
            assert row["trial"] == TRIAL and row["stage"]
            assert type(row["seq"]) is int
            assert type(row["metered"]) is bool
            assert row["usage"] is None or type(row["usage"]) is int
            assert re.fullmatch(r"[\w.-]+", row["event"])
            assert "reason" in row
        assert all(a["seq"] < b["seq"] for a, b in zip(rows, rows[1:]))
        return rows


@pytest.fixture
def case(tmp_path):
    return Script(tmp_path / "private")


@pytest.mark.parametrize("condition", ["Bp", "C1", "C2", "C3"])
def test_guidance(condition):
    text = unicodedata.normalize("NFKC", instructions(condition))
    assert re.search("[ぁ-んァ-ン]", text)
    assert bool(re.search(r"4\D{1,12}6", text)) == (condition in ("Bp", "C2"))
    if condition in ("C1", "C3"):
        assert re.search("追加|後|遅|late|add", text, re.I)
    if condition in ("C2", "C3"):
        assert "before" in text and "after" in text
    for pattern in ("適用|該当|applicab", "期待|予想|expected", "反例|反証|counterexample",
                    "テスト|試験|test"):
        assert re.search(pattern, text, re.I)
    assert not re.search("MR02|XRefKit|評価キー|answer key|pm_mechanism", text, re.I)


def test_two_calls_and_exclusive_output(case):
    receipt = case.run(limit=2)
    case.snapshot()
    assert load(case.out / "candidate.json") == FINAL
    assert summary(receipt) == dict(verdict="pass", missing=[], actions={"reader": {"e1": "verified"}})
    assert any(row["metered"] and row["usage"] == 100 for row in case.events())
    before = (case.out / "initial.json").read_bytes()
    retry = Script(case.out)
    retry.reject(initial=INITIAL | dict(unassessed=["other"]))
    assert not retry.prompts
    assert (case.out / "initial.json").read_bytes() == before


def test_stateless_five_calls(case):
    queries = ["sequence semantics", "iterator order", "entry count", "sequence length"]
    docs = {q: [DOC | dict(id=f"d{i}", text=f"public_marker_{i}", url=DOC["url"] + f"#{i}")]
            for i, q in enumerate(queries, 1)}
    spans = [SPAN, dict(path="x.py", start=1, end=1), dict(path="x.py", start=150, end=150)]
    case.run(dict(queries=queries[:3]), dict(read=spans), dict(queries=queries[3:]), docs=docs)
    assert sorted(case.queries) == sorted(queries)
    first, *later = case.prompts
    for i, line in enumerate(LINES, 1):
        if line.strip():
            assert re.search(rf"(?<!\d)0*{i}\b[^\n]{{0,30}}{re.escape(line)}", first)
    for source in SOURCES.values():
        assert source["text"].splitlines()[0] in first
    for i, prompt in enumerate(later):
        for value in (TRIAL, REV, "m1", "q1", METHOD["premise"], QUESTION["text"], *LINES[:2]):
            assert value in prompt
        assert "marker_120" not in prompt
        if i >= 1:
            for n in range(1, 4):
                assert f"public_marker_{n}" in prompt
        if i >= 2:
            assert all(line in prompt for line in LINES[50:90] + [LINES[-1]])
    assert "public_marker_4" in later[-1]
    audit = b"\n".join(p.read_bytes() for p in case.out.rglob("*") if p.is_file())
    for value in [d[0]["text"] for d in docs.values()] + ["marker_090"]:
        assert value.encode() in audit


@pytest.mark.parametrize("requests", [
    (dict(queries=[]),), (dict(queries=["alpha", "beta", "gamma", "delta"]),),
    (dict(queries=[" "]),), (dict(queries=["src/x.py"]),),
    (dict(queries=["https://docs.python.org"]),), (dict(queries=[1]),),
    (QUERY | READ,), (dict(read=[]),),
    (dict(read=[SPAN | dict(start=i, end=i) for i in range(1, 5)]),),
    (READ, dict(read=[SPAN | dict(start=91, end=92)])),
    (QUERY, dict(queries=["second"]), dict(queries=["third"])),
    *((dict(read=[SPAN | patch]),) for patch in [
        dict(start=50), dict(start=0, end=1), dict(end=50), dict(start=150, end=151),
        dict(path="missing.py"), dict(start=True, end=1), dict(extra=1)]),
])
def test_bad_inquiry(case, requests):
    case.reject(*requests)
    case.snapshot()


@pytest.mark.parametrize("patch", [
    dict(url="http://docs.python.org/spec"), dict(url="https://docs.python.org.evil.invalid"),
    dict(version=" "), dict(id=""), dict(text=42), dict(extra=True), dict(id="x.py"),
])
def test_bad_document(case, patch):
    case.reject(QUERY, docs={QUERY["queries"][0]: [DOC | patch]})
    case.snapshot()


def paired(pair=PAIR):
    return INITIAL | dict(methods=[METHOD | dict(pair=pair)])


@pytest.mark.parametrize("condition", ["C2", "C3"])
def test_pair_required(case, condition):
    case.reject(condition=condition)


@pytest.mark.parametrize("field", list(PAIR))
def test_pair_complete(case, field):
    pair = PAIR.copy()
    del pair[field]
    case.reject(condition="C2", initial=paired(pair))


@pytest.mark.parametrize("patch", [
    dict(before=SIDE | dict(actor=" ")), dict(after=SIDE | dict(line=0)),
    dict(after=SIDE | dict(object=1)), dict(guarantee=" "), dict(extra="field"),
    dict(counterexample="", limitation=""), dict(counterexample="", remaining="verified"),
])
def test_invalid_pair(case, patch):
    case.reject(condition="C3", initial=paired(PAIR | patch))


def test_limited_pair(case):
    case.run(condition="C3", initial=paired(PAIR | dict(
        counterexample="", limitation="No trace is available", remaining="unverified"
    )), final=finding(status="unknown", policy="unknown", refs=[]))


@pytest.mark.parametrize("initial", [
    "not JSON", {}, INITIAL | dict(extra=True), dict(methods=[], unassessed=[]),
    INITIAL | dict(unassessed=[" "]), INITIAL | dict(unassessed="missing"),
    INITIAL | dict(methods=[METHOD, METHOD | dict(questions=[QUESTION | dict(id="q2")])]),
    INITIAL | dict(methods=[METHOD, METHOD | dict(id="m2")]),
    *(INITIAL | dict(methods=[METHOD | patch]) for patch in [
        dict(line=True), dict(line=0), dict(line=151), dict(path="foreign.py"),
        dict(premise=" "), dict(id=""), dict(id="q1"), dict(questions=[]),
        dict(questions=[QUESTION, QUESTION]), dict(questions=[QUESTION | dict(text=" ")]),
        dict(questions=[QUESTION | dict(extra=True)]), dict(extra=True), dict(pair=PAIR),
    ]),
])
def test_invalid_initial(case, initial):
    case.reject(initial=initial)
    assert len(case.prompts) == 1


NEW = dict(id="q2", text="Who commits?")
REVISED = METHOD | dict(questions=[QUESTION, NEW])
CHANGE = KEEP | dict(action="change", replacement=REVISED, refs=[cite()])
EXCLUDE = KEEP | dict(action="exclude", refs=[cite()])
ADDITION = dict(method=METHOD | dict(id="m2", questions=[dict(id="q3", text="When done?")]),
                stage="research", refs=[cite("y.py")], reason="second site")
EXPANDED = dict(changes=[CHANGE], added=[ADDITION], checks=[
    CHECK, CHECK | dict(id="e2", question="q2"),
    CHECK | dict(id="e3", method="m2", question="q3", refs=[cite("y.py")]),
])


def test_cited_changes_and_late_additions(case):
    result = summary(case.run(condition="C1", final=EXPANDED))
    assert result["actions"]["reader"] == dict.fromkeys(("e1", "e2", "e3"), "verified")


@pytest.mark.parametrize("final", [
    "[]", FINAL | dict(extra=True), FINAL | dict(changes=[]),
    FINAL | dict(changes=[KEEP, KEEP]), FINAL | dict(checks=[]),
    FINAL | dict(checks=[CHECK, CHECK]), FINAL | dict(changes=[KEEP | dict(replacement=METHOD)]),
    FINAL | dict(changes=[KEEP | dict(action="drop")]),
    FINAL | dict(changes=[KEEP | dict(reason=" ")]),
    FINAL | dict(changes=[KEEP | dict(refs=[cite() | dict(quote="wrong")])]),
    EXPANDED | dict(checks=EXPANDED["checks"][::2]),
    EXPANDED | dict(checks=EXPANDED["checks"][:2]),
    EXPANDED | dict(checks=[CHECK, EXPANDED["checks"][1] | dict(method="m2"),
                            EXPANDED["checks"][2]]),
    *(EXPANDED | dict(changes=[CHANGE | patch]) for patch in [
        dict(reason=" "), dict(refs=[]), dict(replacement=None),
        dict(replacement=REVISED | dict(id="m4")),
        dict(replacement=REVISED | dict(premise="")),
    ]),
    *(EXPANDED | dict(added=[ADDITION | patch]) for patch in [
        dict(stage="initial"), dict(reason=" "), dict(refs=[]), dict(extra=True),
        dict(method=ADDITION["method"] | dict(id="m1")),
    ]),
    *(finding(**patch) for patch in [
        dict(id="m1"), dict(id="q1"), dict(status="ok"), dict(policy=True),
        dict(kind="spec"), dict(claim="other"), dict(reason=" "), dict(extra=1),
        dict(term=None), dict(refs=[]), dict(status="fail", refs=[]),
    ]),
])
def test_invalid_final(case, final):
    case.reject(final=final, condition="C1")
    case.snapshot()
    assert len(case.prompts) == 2


def test_cannot_replace_original_question_even_with_full_coverage(case):
    change = CHANGE | dict(replacement=METHOD | dict(questions=[NEW]))
    case.reject(final=dict(changes=[change], added=[], checks=[CHECK | dict(question="q2")]))


@pytest.mark.parametrize("patch", [dict(refs=[]), dict(reason=" "), dict(replacement=METHOD)])
def test_invalid_exclusion(case, patch):
    case.reject(final=dict(changes=[EXCLUDE | patch], added=[], checks=[]))


@pytest.mark.parametrize("empty", [True, False])
def test_incomplete(case, empty):
    initial = dict(methods=[] if empty else [METHOD], unassessed=["missing evidence"])
    final = dict(changes=[], added=[], checks=[]) if empty else FINAL
    assert summary(case.run(initial=initial, final=final))["verdict"] == "unknown"


@pytest.mark.parametrize("ref", [
    cite() | dict(source="other.py"), cite() | dict(version="other"),
    cite() | dict(start=True), cite() | dict(end=1.0), cite() | dict(start=0),
    cite() | dict(end=151), cite() | dict(start=2), cite() | dict(quote="prepare"),
    cite() | dict(extra=1), cite(start=3, end=3), cite(end=2) | dict(quote=LINES[0]),
    PUBLIC,
])
def test_even_unknown_requires_valid_citations(case, ref):
    case.reject(final=finding(status="unknown", policy="unknown", refs=[ref]))


@pytest.mark.parametrize("refs", [[cite()], [cite(), cite()], [cite(), cite("rules.md")]])
def test_difference_needs_distinct_code_sites(case, refs):
    case.reject(final=finding(claim="difference", refs=refs))


def test_difference_full_lines(case):
    case.run(final=finding(claim="difference", refs=[cite(end=2), cite("y.py")]))


def test_pair_sites(case):
    case.reject(initial=paired(), condition="C2", final=finding(
        claim="difference", refs=[cite(), cite(start=2, end=2)]))


def test_paired_difference(case):
    case.run(initial=paired(), condition="C2", final=finding(
        claim="difference", refs=[cite(), cite("y.py")]))


def test_test_finding(case):
    case.run(final=finding(kind="test", refs=[cite("test_x.py")]))


def test_test_finding_requires_test(case):
    case.reject(final=finding(kind="test"))


def test_product(case):
    case.run(QUERY, final=finding(claim="product", refs=[cite(), PUBLIC]))


@pytest.mark.parametrize("refs", [
    [PUBLIC], [cite()], [cite(), PUBLIC | dict(version="3.11")],
    [cite(), PUBLIC | dict(quote="Frozen")], [cite("rules.md"), PUBLIC],
])
def test_invalid_product(case, refs):
    case.reject(QUERY, final=finding(claim="product", refs=refs))


@pytest.mark.parametrize("claim", ["absent", "always"])
def test_term_required(case, claim):
    case.reject(final=finding(claim=claim))


@pytest.mark.parametrize("claim", ["absent", "always"])
@pytest.mark.parametrize("term", ["token", "unseenWord"])
def test_counter_search(case, claim, term):
    result = summary(case.run(final=finding(claim=claim, term=term)))
    assert result == dict(verdict="unknown", missing=[], actions={"reader": {"e1": "investigate"}})
    audit = load(case.out / "counter.json")
    data = raw(audit)
    assert "e1" in data and all(path in data for path in SOURCES)

    def hits(obj):
        if isinstance(obj, dict):
            if "hits" in obj:
                yield obj["hits"]
            for item in obj.values():
                yield from hits(item)
        elif isinstance(obj, list):
            for item in obj:
                yield from hits(item)

    matches = list(hits(audit))
    assert matches and any(matches) == (term == "token")


@pytest.mark.parametrize("limit", [1, 6])
def test_invalid_limit(case, limit):
    case.reject(limit=limit)
    assert not case.prompts


def test_reserve_final(case):
    case.reject(QUERY, limit=2)
    assert len(case.prompts) == 2 and not case.queries


def padded_reply(value, size):
    text = raw(value)
    text += " " * (size - len(text.encode("utf-8")))
    assert len(text) < size == len(text.encode("utf-8"))
    return text


@pytest.mark.parametrize("size", [11999, 12000, 262144])
def test_reply_bytes(case, size):
    case.run(final=padded_reply(finding(reason="あ" * 3000), size))


def test_reply_one_byte_over(case):
    text = padded_reply(finding(reason="あ" * 3000), 262144)
    case.reject(final=text + " ")
    case.snapshot()


def test_mr02_reply_prompt(case):
    case.run(QUERY, final=finding(claim="product", refs=[cite(), PUBLIC]))
    for prompt in case.prompts:
        text = " ".join(prompt.lower().split())
        assert "12000" not in text
        assert re.search(r"\b262144\b", text)
        start = text.index("262144")
        limit = text[max(0, start - 60):start + 100]
        assert "utf-8" in limit and "bytes" in limit
        assert re.search(r"at most|no more than|up to|inclusive|maximum|<=|≤|not exceed", limit)
        assert re.search(r"includ\w* (?:all )?whitespace|whitespace (?:is )?(?:included|counts)",
                         limit)


@pytest.mark.parametrize("size", [11999, 12000])
def test_legacy_reply_bytes_and_prompt(case, size):
    initial = dict(methods=[dict(id="m1", path="x.py", line=1, premise="ready",
                                 question="When?")])
    check = dict(id="m1", path="x.py", line=1, status="unknown", policy="unknown",
                 refs=[], reason="あ" * 3000)
    invoke = Mock(side_effect=[raw(initial), padded_reply(dict(checks=[check]), size)])
    args = ("reader", {"x.py": LINES[0]}, invoke, None, case.out)
    if size == 11999:
        assert review(*args)["checks"] == [check]
    else:
        with pytest.raises(ValueError, match="reply exceeds byte budget"):
            review(*args)
    case.snapshot(initial)
    assert invoke.call_count == 2
    for call in invoke.call_args_list:
        assert "under 12000 UTF-8 bytes" in call.args[0]
        assert "262144" not in call.args[0]


def test_mr02_result_bytes(tmp_path):
    path = tmp_path / "result.json"
    text = padded_reply(finding(reason="あ" * 3000), 262144)
    path.write_bytes(text.encode("utf-8"))
    assert pod.read_result(tmp_path, mr02=True) == text
    path.write_bytes((text + " ").encode("utf-8"))
    with pytest.raises(ValueError):
        pod.read_result(tmp_path, mr02=True)


@pytest.mark.parametrize("options", [{}, {"mr02": True}])
def test_result_minimum(tmp_path, options):
    path = tmp_path / "result.json"
    path.write_bytes(b"")
    with pytest.raises(ValueError):
        pod.read_result(tmp_path, **options)
    path.write_bytes(b"0")
    assert pod.read_result(tmp_path, **options) == "0"


def test_default_result_bytes(tmp_path):
    path = tmp_path / "result.json"
    text = padded_reply(finding(reason="あ"), 16384)
    path.write_bytes(text.encode("utf-8"))
    assert pod.read_result(tmp_path) == text
    path.write_bytes((text + " ").encode("utf-8"))
    with pytest.raises(ValueError):
        pod.read_result(tmp_path)


@pytest.mark.parametrize("options", [{}, {"mr02": False}, {"mr02": True}])
def test_step_result_mode(tmp_path, monkeypatch, options):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(pod.tempfile, "TemporaryDirectory", lambda dir: nullcontext("step"))
    monkeypatch.setattr(pod, "_auth", lambda path: path)
    monkeypatch.setattr(socket, "gethostbyname", lambda host: "192.0.2.1")
    cid = "a" * 64
    inspected = raw([dict(Id=cid, Image=pod.IMAGE, Mounts=[])])
    monkeypatch.setattr(pod, "_podman", Mock(side_effect=[cid, inspected, "", ""]))
    monkeypatch.setattr(pod, "validate_mounts", Mock())
    monkeypatch.setattr(pod, "_inspect_exit", Mock())
    monkeypatch.setattr(pod, "_events", Mock(return_value=0))
    reader = Mock(return_value="reply")
    monkeypatch.setattr(pod, "read_result", reader)
    opts = SimpleNamespace(probe=False, auth="auth", cli_dir="cli", model="test", **options)
    assert pod._step(opts, Path("sources"), "prompt", {}, {}) == "reply"
    folder = Path("step/output")
    if options.get("mr02"):
        reader.assert_called_once_with(folder, mr02=True)
    else:
        reader.assert_called_once_with(folder)


def test_inclusive_limits(case):
    case.run(elapsed=900, replies={1: dict(usage=99900)})


@pytest.mark.parametrize("elapsed", [-1, 901])
def test_clock_rejected(case, elapsed):
    case.reject(elapsed=elapsed)
    case.snapshot()


def test_metering_and_sanitized_reasons(tmp_path):
    baseline = Script(tmp_path / "baseline")
    baseline.run()
    cost = 10000 + (len(baseline.prompts[1].encode()) + 2) // 3 + 5000
    remaining = 100000 - cost
    Script(tmp_path / "exact").run(replies={0: dict(usage=remaining)})
    reasons = set()
    for name, index, override in [
        ("preflight", 0, dict(usage=remaining + 1)),
        ("overrun", 1, dict(usage=99901)),
        ("unavailable", 1, dict(usage=None)),
        ("invalid", 1, dict(event="SECRET_EVENT", text=raw(finding(reason="SECRET_CONTENT")))),
    ]:
        script = Script(tmp_path / name)
        script.reject(replies={index: override})
        assert len(script.prompts) == index + 1
        script.snapshot()
        row = script.events()[-1]
        assert re.fullmatch(r"[\w.-]+", row["reason"])
        reasons.add(row["reason"])
    assert len(reasons) == 4


def test_untrusted_events_use_fixed_labels(tmp_path):
    labels = []
    for name in ("opaque_alpha", "opaque_beta"):
        script = Script(tmp_path / name)
        script.reject(replies={0: dict(event=name)})
        rows = script.events()
        assert name not in raw(rows)
        labels.append((rows[-1]["event"], rows[-1]["reason"]))
    assert labels[0] == labels[1]


def test_sibling_actions_and_precedence(case):
    checks = [
        CHECK, CHECK | dict(id="e2", status="fail", policy="yes"),
        CHECK | dict(id="e3", status="fail"),
        CHECK | dict(id="e4", status="fail", policy="unknown"),
        CHECK | dict(id="e5", status="unknown", policy="unknown", refs=[]),
    ]
    receipt = case.run(final=FINAL | dict(checks=checks))
    assert summary(receipt, ("reader", "peer")) == {
        "verdict": "fail", "missing": ["peer"],
        "actions": {"reader": dict(e1="verified", e2="human", e3="repair",
                                   e4="investigate", e5="investigate")},
    }


def test_missing_and_forged(case):
    receipt = case.run()
    assert summary(receipt, ("reader", "peer")) == dict(
        verdict="unknown", missing=["peer"], actions={"reader": {"e1": "verified"}})
    assert aggregate_verified(["reader"], {}, TRIAL, REV) == dict(
        verdict="unknown", missing=["reader"], actions={})
    for forged in (FINAL, load(case.out / "candidate.json")):
        with pytest.raises(ValueError):
            summary(forged)
    with pytest.raises(ValueError):
        summary(receipt, trial="other")
    with pytest.raises(ValueError):
        summary(receipt, revision="0" * 40)


@pytest.mark.parametrize("name", ["initial.json", "initial.sha256", "candidate.json", "evidence"])
def test_revalidate_receipt(case, name):
    receipt = case.run(QUERY, final=finding(claim="product", refs=[cite(), PUBLIC]))
    assert summary(receipt)["verdict"] == "pass"
    if name == "evidence":
        paths = [p for p in case.out.rglob("*") if p.is_file()
                 and p.name != "candidate.json" and DOC["text"].encode() in p.read_bytes()]
        assert paths
        for path in paths:
            path.write_bytes(path.read_bytes().replace(DOC["text"].encode(), b"Altered statement"))
    elif name == "initial.sha256":
        (case.out / name).write_bytes(b"0" * 64)
    else:
        path = case.out / name
        value = load(path)
        if name == "initial.json":
            value["methods"][0]["premise"] = "changed premise"
        else:
            value["checks"][0]["reason"] = "changed reason"
        path.write_bytes(raw(value).encode())
    with pytest.raises(ValueError):
        summary(receipt)


def test_above_guidance(case):
    methods, changes, checks = [], [], []
    for i in range(1, 8):
        mid, qid = f"m{i}", f"q{i}"
        methods.append(METHOD | dict(id=mid, questions=[QUESTION | dict(id=qid)]))
        changes.append(KEEP | dict(id=mid))
        checks.append(CHECK | dict(id=f"e{i}", method=mid, question=qid))
    case.run(initial=dict(methods=methods, unassessed=[]),
             final=dict(changes=changes, added=[], checks=checks))


def test_cited_exclusion(case):
    final = dict(changes=[EXCLUDE], added=[ADDITION], checks=[EXPANDED["checks"][2]])
    assert summary(case.run(condition="C1", final=final))["actions"] == {"reader": {"e3": "verified"}}


def test_no_document_reuse_across_trials(tmp_path):
    product = finding(claim="product", refs=[cite(), PUBLIC])
    Script(tmp_path / "retrieved").run(QUERY, final=product)
    Script(tmp_path / "fresh").reject(final=product, trial="trial-733")


def test_initial_digest_cannot_be_resealed(case):
    receipt = case.run()
    path = case.out / "initial.json"
    path.write_bytes(path.read_bytes().replace(b"ready flag", b"other flag"))
    assert load(path) != INITIAL
    (case.out / "initial.sha256").write_bytes(hashlib.sha256(path.read_bytes()).hexdigest().encode())
    with pytest.raises(ValueError):
        summary(receipt)
