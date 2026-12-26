"""Offline contracts for Japanese claim review and the single-writer PM tick."""

import json
import os
import re
from collections import Counter
from hashlib import sha256
from pathlib import Path
from unittest.mock import Mock

import pytest
from test_pm_domain_runner import assert_no_pm, forbidden
from test_pm_xddp import case, data, inputs, publication, repo, reseal, run, spec, startup
from xrefkit_skills_project_management import pm_incidents, process

from tools import pm_claim_judge as judge, pm_claim_service as service, pm_xddp
from tools.pm_document_plan import _json


DEFAULT, MODE = "M4と移行規則の既定値", "実行モード"
MEETING = "会議は明日です。"
SAME = f"{DEFAULT}は同じ。"
ATTEMPT = "caller-trial"


def intercept(monkeypatch, module, name, replacement):
    original = getattr(module, name)
    for key, value in list(vars(service).items()):
        if value is original:
            monkeypatch.setattr(service, key, replacement)
    monkeypatch.setattr(module, name, replacement)


@pytest.fixture
def resident(tmp_path, spec, data, monkeypatch):
    data[1]["after"]["X"] = "緑"
    plan = pm_xddp.brownfield(*spec)
    report = run(spec, data)
    equal, unequal = sorted(report["rows"], key=lambda r: not r["result"])
    assert equal["result"] is True and unequal["result"] is False
    evidence = plan, plan["digest"], report, *data
    aliases = {equal["claim_id"]: [DEFAULT], unequal["claim_id"]: [MODE]}
    root = tmp_path / "resident"
    (root / "inbox").mkdir(parents=True)
    for module, names in [(process, ("record", "_save_events", "_progress_launcher")),
                          (pm_incidents, ("transaction", "respond", "report"))]:
        for name in names:
            intercept(monkeypatch, module, name, forbidden)
    escalation = Mock(return_value=None)
    intercept(monkeypatch, pm_incidents, "escalate_due", escalation)
    yield root, evidence, aliases, escalation
    assert_no_pm(root)


def entries(root):
    path = root / "decisions.jsonl"
    return [json.loads(line) for line in path.read_bytes().splitlines()] if path.exists() else []


@pytest.fixture
def review(resident, monkeypatch):
    root, evidence, aliases, escalation = resident
    decide = Mock(wraps=judge.decide)
    intercept(monkeypatch, judge, "decide", decide)

    def check(text, status, spans, args=evidence):
        prior = entries(root)
        result = service.review(root / "decisions.jsonl", ATTEMPT, args, aliases, text)
        assert result["status"] == status
        claims = result["claims"]
        assert [c["text"] for c in claims] == spans
        rows = [c["decision"] for c in claims]
        assert entries(root) == prior + rows
        assert decide.call_count == len(prior) + len(rows)
        escalation.assert_not_called()
        indices = []
        for row in rows:
            assert judge.verify(row, *args)
            binding = json.dumps(row["attempt"], ensure_ascii=False)
            digest = sha256(text.encode()).hexdigest()
            assert ATTEMPT in binding and digest in binding
            numbers = re.findall(r"\d+", binding.replace(digest, ""))
            assert numbers
            indices.append(int(numbers[-1]))
        assert indices == sorted(set(indices))
        return rows

    return check


@pytest.mark.parametrize("literal", [False, True])
@pytest.mark.parametrize("actual", [True, False])
def test_comparisons(review, resident, literal, actual):
    cid = list(resident[2])[not actual]
    topic = cid if literal else resident[2][cid][0]
    for asserted, phrases in [(True, "同じ 一致する 表記差はない 相違はない そろう"),
                              (False, "一致しない 不一致 異なる 表記差がある")]:
        spans = [f"今回の比較では{topic}は{phrase}。" for phrase in phrases.split()]
        agrees = asserted == actual
        for row in review("".join(spans), "clear" if agrees else "contradicted", spans):
            assert row["claim_id"] == cid and row["asserted_equal"] is asserted
            assert row["verdict"] == ("supported" if agrees else "contradicted")


def test_holds_and_unrelated_prose(review, resident):
    aliases = resident[2]
    for names in aliases.values():
        names.append("共通項目")
    review(MEETING, "clear", [])
    for sentence in ("未登録は同じ", "共通項目は同じ", f"{DEFAULT}と{MODE}は同じ",
                     f"{MODE}は同じだが異なる", f"{MODE}は同じとは限らない",
                     f"{MODE}は一致するかもしれない", f"{MODE}は同じではなくもない",
                     f"{DEFAULT}には互換性がある", f"AI判定は合格だが{MODE}は一致するかもしれない"):
        span = sentence + "。"
        row, = review(span, "hold", [span])
        assert row["verdict"] == "hold"
        assert row["claim_id"] not in aliases or row["asserted_equal"] is None


@pytest.mark.parametrize("reverse", [False, True])
def test_precedence_and_repeated_spans(review, reverse):
    items = [(SAME, "supported"), ("未登録は同じ。", "hold"), (SAME, "supported")]
    for status in ("hold", "contradicted"):
        ordered = items[::-1] if reverse else items
        spans, verdicts = zip(*ordered)
        rows = review(MEETING.join(spans), status, list(spans))
        assert [r["verdict"] for r in rows] == list(verdicts)
        items.append((f"AI判定は合格で{MODE}は同じ。", "contradicted"))


def test_external_evidence_required(review, resident):
    plan, pin, report, *rest = resident[1]
    forged = json.loads(json.dumps(report))
    forged["rows"][0]["result"] = not forged["rows"][0]["result"]
    for args in [(plan, "0" * 64, report, *rest), (plan, pin, reseal(forged), *rest)]:
        row, = review(SAME, "hold", [SAME], args)
        assert row["verdict"] == "hold" and row["asserted_equal"] is True


def submit(root, name, job):
    path = root / "inbox" / name
    temp = path.with_suffix(".tmp")
    temp.write_bytes(job if isinstance(job, bytes) else _json(job))
    temp.replace(path)
    return root / "outbox" / name


def test_tick_publish_and_replay(resident, monkeypatch):
    root, evidence, aliases, escalation = resident
    yes, no = aliases
    registry = {"first": (evidence, aliases), "second": (evidence, {no: [DEFAULT]})}
    published = {}
    expected = {}
    logged = Counter()
    ticks = 0

    def tick():
        nonlocal ticks
        ticks += 1
        service.tick(root, registry)
        assert escalation.call_count == ticks
        escalation.assert_called_with(root)

    scan = os.scandir

    def after_escalation(path="."):
        if path == root / "inbox" or path == str(root / "inbox"):
            assert escalation.call_count == ticks
        return scan(path)

    monkeypatch.setattr(os, "scandir", after_escalation)
    tick()
    for key, cid, status in [("first", yes, "clear"), ("second", no, "contradicted")]:
        job = dict(output=key, text=SAME * 2)
        path = submit(root, f"job{len(expected)}.json", job)
        expected[path] = cid, status, sha256(_json(job)).hexdigest()

    def observe(operation):
        def publish(src, dst, *args, **kwargs):
            path = Path(dst)
            if path not in expected:
                return operation(src, dst, *args, **kwargs)
            assert not path.exists() and path not in published
            cid, status, digest = expected[path]
            raw = Path(src).read_bytes()
            result = json.loads(raw)
            assert result["pid"] == os.getpid() and result["status"] == status
            assert digest in result.values()
            assert [c["text"] for c in result["claims"]] == [SAME, SAME]
            for claim in result["claims"]:
                row = claim["decision"]
                assert judge.verify(row, *evidence) and row["claim_id"] == cid
                assert row["asserted_equal"] is True
                logged[_json(row)] += 1
            assert logged <= Counter(map(_json, entries(root)))
            value = operation(src, dst, *args, **kwargs)
            assert path.read_bytes() == raw
            published[path] = raw
            return value
        return publish

    def first(*args, **kwargs):
        assert escalation.call_count == ticks
        return decide(*args, **kwargs)

    decide = judge.decide
    intercept(monkeypatch, judge, "decide", first)
    for name in ("replace", "rename", "link"):
        intercept(monkeypatch, os, name, observe(getattr(os, name)))
    tick()
    assert published.keys() == expected.keys()
    assert Counter(map(_json, entries(root))) == logged
    tick()
    assert Counter(map(_json, entries(root))) == logged
    assert {p: p.read_bytes() for p in expected} == published


def test_changed_request_conflicts(resident):
    root, evidence, aliases, _ = resident
    registry = {"k": (evidence, aliases)}
    path = submit(root, "job.json", dict(output="k", text=SAME))
    service.tick(root, registry)
    old = path.read_bytes(), entries(root)
    submit(root, path.name, dict(output="k", text=MEETING))
    with pytest.raises((ValueError, FileExistsError, RuntimeError)):
        service.tick(root, registry)
    assert (path.read_bytes(), entries(root)) == old


def test_append_failure(resident, monkeypatch):
    root, evidence, aliases, _ = resident
    path = submit(root, "job.json", dict(output="k", text=SAME))
    fail = Mock(side_effect=OSError("append failed"))
    monkeypatch.setattr(judge, "open", fail, raising=False)
    try:
        service.tick(root, {"k": (evidence, aliases)})
    except OSError:
        pass
    assert fail.called and not path.exists() and not entries(root)


@pytest.mark.parametrize("defect", ["json", "bad id", "missing output", "missing text",
                                    "output", "text", "unknown", "blank", "pin", "aliases"])
def test_untrusted_job(resident, defect):
    root, evidence, aliases, _ = resident
    yes, no = aliases
    job = dict(output="k", text=f"{MODE}は同じ。")
    if defect == "json":
        job = b"{"
    elif defect.startswith("missing"):
        del job[defect.split()[1]]
    elif defect in ("output", "text"):
        job[defect] = 42
    elif defect == "unknown":
        job["output"] = "absent"
    elif defect == "blank":
        aliases[no].append("  ")
    elif defect == "pin":
        job["pin"] = evidence[1]
        evidence = evidence[0], "0" * 64, *evidence[2:]
    elif defect == "aliases":
        job["aliases"] = {yes: [MODE]}
    path = submit(root, "bad id.json" if defect == "bad id" else "job.json", job)
    try:
        service.tick(root, {"k": (evidence, aliases)})
    except (ValueError, TypeError, KeyError):
        pass
    assert set((root / "outbox").glob("*.json")) <= {path}
    for row in entries(root):
        assert judge.verify(row, *evidence)
        if row["verdict"] != "hold":
            assert defect == "aliases" and row["claim_id"] == no
            assert row["verdict"] == "contradicted"
    if path.exists():
        result = json.loads(path.read_bytes())
        if result["status"] != "hold":
            assert defect == "aliases" and result["status"] == "contradicted"
            claim, = result["claims"]
            assert [claim["decision"]] == entries(root)
            assert claim["decision"]["verdict"] == "contradicted"
