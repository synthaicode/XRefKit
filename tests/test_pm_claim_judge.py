"""PM statement objections against externally pinned XDDP evidence."""

import builtins
import io
import json
import os
from copy import deepcopy
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from test_pm_xddp import case, data, inputs, publication, repo, reseal, spec, startup

from tools import pm_claim_judge as judge, pm_xddp as xd


def evidence(spec, data):
    quality, rules = spec
    plan = xd.brownfield(quality, rules)
    pin = plan["digest"]
    report = xd.run(plan, pin, rules[0]["output"], *data)
    return plan, pin, report, *data


def digest(value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                     allow_nan=False)
    return sha256(raw.encode("utf-8")).hexdigest()


def field(entry, *names):
    value, = [entry[name] for name in names if name in entry]
    return value


@pytest.fixture
def decide(tmp_path):
    log = tmp_path / "judgement.jsonl"
    entries = []

    def check(args, cid, asserted, actual):
        plan, pin, report, sources, targets, links = snapshot = deepcopy(args)
        prior = log.read_bytes() if entries else b""
        attempt = f"attempt-{len(entries) + 1}"
        entry = judge.decide(log, attempt, *args, cid, asserted)
        assert args == snapshot
        entries.append(deepcopy(entry))
        raw = log.read_bytes()
        assert raw.startswith(prior) and raw.endswith(b"\n")
        persisted = [json.loads(line) for line in raw.decode("utf-8").splitlines()]
        assert persisted == entries and digest(persisted) == digest(entries)
        assert entry["digest"] == digest({k: v for k, v in entry.items() if k != "digest"})
        stamp = field(entry, "time", "timestamp", "utc", "time_utc", "timestamp_utc",
                      "at", "decided_at", "recorded_at")
        assert datetime.fromisoformat(stamp.replace("Z", "+00:00")).utcoffset() == timedelta(0)
        assert field(entry, "version", "method_version", "judge_version")
        assert entry["attempt"] == attempt
        assert field(entry, "pin", "plan_pin", "plan_digest") == pin
        assert entry["report_digest"] == report["digest"]
        assert entry["claim_id"] == cid and type(entry["asserted_equal"]) is type(asserted) and entry["asserted_equal"] == asserted
        assert entry["actual_equal"] is actual
        assert isinstance(entry["reason"], str) and entry["reason"].strip()
        assert not entry.get("approved") and not entry.get("cancel_findings")
        if actual is None:
            assert entry["verdict"] == "hold"
            return entry

        assert entry["verdict"] == ("supported" if actual is asserted else "contradicted")
        row, = [r for r in report["rows"] if r["claim_id"] == cid]
        rule, = [r for r in plan["rules"] if r["id"] == row["rule_id"]]
        assert row["result"] is actual
        for key in ("source", "target", "relation"):
            assert entry[key] == rule[key]
        for side, records, key in (("source", sources, "input_id"), ("target", targets, "output_id")):
            assert entry[key] == row[key]
            value = records[rule[side]][row[key]]
            assert entry[side + "_value"] == row[side + "_value"] == value
        for key, records in zip(("source_hash", "target_hash", "links_hash"), (sources, targets, links)):
            assert entry[key] == report[key] == digest(records)
        return entry

    return check


@pytest.mark.parametrize("right,actual", [("local_default", True), ("local_default ", False)])
def test_controlled_statement_at_judgement(spec, data, decide, right, actual):
    data[0]["before"]["A"] = "local_default"
    data[1]["after"]["Y"] = right
    data[1].update(findings=["open"], artifact_status="pending")
    for asserted in (True, False):
        data[0]["ai_text"] = "These differ" if asserted else "These match"
        args = evidence(spec, data)
        report = args[2]
        assert not report["gaps"] and report["status"] == ("checked" if actual else "fail")
        for row in report["rows"]:
            expected = {"A": actual, "B": True}[row["input_id"]]
            entry = decide(args, row["claim_id"], asserted, expected)
            assert judge.verify(entry, *args) is True
        decide(args, "unknown", asserted, None)


@pytest.mark.parametrize("right,actual", [(["青", "赤"], True), (["赤"], False),
                                          (["赤", "赤"], None)])
def test_set_claim(spec, data, decide, right, actual):
    spec[1][0]["relation"] = "set_equal"
    data[0]["before"].update(A=["赤", "青"], B=["青"])
    data[1]["after"].update(Y=["青", "赤"], X=["青"])
    cid = next(r["claim_id"] for r in evidence(spec, data)[2]["rows"] if r["input_id"] == "A")
    data[1]["after"]["Y"] = right
    args = evidence(spec, data)
    assert bool(args[2]["gaps"]) == (actual is None)
    decide(args, cid, True, actual)


def test_invalid_assertions_and_genuine_gap(spec, data, decide):
    args = evidence(spec, data)
    cid = args[2]["rows"][0]["claim_id"]
    for invalid in (0, 1, "false", None):
        decide(args, cid, invalid, None)
    data[0]["before"]["C"] = "緑"
    args = evidence(spec, data)
    assert args[2]["gaps"] and any(r["claim_id"] == cid for r in args[2]["rows"])
    decide(args, cid, True, None)


@pytest.mark.parametrize("change", ["pin", "plan", "seal", "duplicate", "forged",
                                    "inputs", "targets", "links"])
def test_untrusted_replay(spec, data, decide, change):
    args = evidence(spec, data)
    cid = next(r["claim_id"] for r in args[2]["rows"] if r["input_id"] == "A")
    entry = decide(args, cid, False, True)
    plan, pin, report, src, dst, links = deepcopy(args)
    if change == "pin":
        pin = "0" * 64
    elif change == "plan":
        plan["rules"][0]["goal"] = "report"
        plan = reseal(plan)
    elif change == "seal":
        report["digest"] = "0" * 64
    elif change == "duplicate":
        report["rows"].append(deepcopy(next(r for r in report["rows"] if r["claim_id"] == cid)))
        report = reseal(report)
    elif change == "forged":
        next(r for r in report["rows"] if r["claim_id"] == cid)["result"] = False
        report = reseal(report)
    elif change == "inputs":
        src["before"]["B"] = "緑"
    elif change == "targets":
        dst["after"]["X"] = "緑"
    else:
        links.append(["r00", "B", "Y"])
    changed = plan, pin, report, src, dst, links
    assert judge.verify(entry, *changed) is False
    decide(changed, cid, False, None)


def test_entry_integrity(spec, data, decide):
    args = evidence(spec, data)
    entry = decide(args, args[2]["rows"][0]["claim_id"], True, True)
    assert judge.verify(deepcopy(entry), *args) is True
    for edit in (dict(attempt="other"), dict(reason="edited"), dict(digest="0" * 64)):
        assert judge.verify(dict(entry, **edit), *args) is False
    for edit in (dict(verdict="contradicted"), dict(actual_equal=False, verdict="contradicted"),
                 dict(source_value="緑"), dict(target_value="緑")):
        assert judge.verify(reseal(dict(entry, **edit)), *args) is False


@pytest.mark.parametrize("failure", [None, "open", "write", "flush", "fsync"])
@pytest.mark.parametrize("hold", [False, True])
def test_durable_append(spec, data, tmp_path, monkeypatch, decide, failure, hold):
    args = evidence(spec, data)
    cid = "unknown" if hold else args[2]["rows"][0]["claim_id"]
    log = tmp_path / "judgement.jsonl"
    events = []
    audit_fd = None
    real_open, real_sync = io.open, os.fsync

    def track(name, fn, *args, **kwargs):
        events.append(name)
        if name == failure:
            raise OSError(name)
        return fn(*args, **kwargs)

    def opened(path, mode="r", *args, **kwargs):
        nonlocal audit_fd
        if isinstance(path, int) or Path(path) != log or mode.startswith("r"):
            return real_open(path, mode, *args, **kwargs)
        stream = track("open", real_open, path, mode, *args, **kwargs)
        audit_fd = stream.fileno()
        proxy = MagicMock(wraps=stream)
        proxy.__enter__.return_value = proxy
        proxy.__exit__.side_effect = stream.__exit__
        proxy.write.side_effect = lambda value: track("write", stream.write, value)
        proxy.flush.side_effect = lambda: track("flush", stream.flush)
        return proxy

    def sync(fd):
        assert fd == audit_fd
        return track("fsync", real_sync, fd)

    monkeypatch.setattr(io, "open", opened)
    monkeypatch.setattr(builtins, "open", opened)
    monkeypatch.setattr(os, "fsync", sync)
    if failure:
        with pytest.raises(OSError, match=failure):
            judge.decide(log, "attempt-1", *args, cid, True)
    else:
        decide(args, cid, True, None if hold else True)
        assert events.index("write") < events.index("flush") < events.index("fsync")
