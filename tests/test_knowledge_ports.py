"""Discovery durability and trusted validity checks on isolated inputs."""
import hashlib

import pytest

from xrefkit.knowledge_ports import DiscoveryStore, decide_validity


def discovery():
    return dict(observation_id="O1", work_id="W", kind="table", summary="shared reference",
                evidence_ref="trace", hash=hashlib.sha256(b"data").hexdigest(), visibility="local")


def test_H02_restart_and_conflict(tmp_path):
    def connect():
        return DiscoveryStore(tmp_path / "db", evidence=lambda ref: b"data")

    store = connect()
    item = discovery()
    assert store.get_discovery("S", "O1")["status"] == "absent"
    receipt = store.record_discovery("S", item)
    assert receipt["receipt_id"] and receipt["hash"] == item["hash"]
    assert receipt["source"] == "S" and receipt["observation_id"] == "O1"
    reopened = connect()
    assert reopened.get_discovery("S", "O1")["receipt_id"] == receipt["receipt_id"]
    assert reopened.record_discovery("S", item)["receipt_id"] == receipt["receipt_id"]
    conflict = reopened.record_discovery("S", dict(item, summary="changed"))
    assert conflict["status"] == "conflict"
    assert reopened.record_discovery("S", item)["receipt_id"] == receipt["receipt_id"]


@pytest.mark.parametrize("field", list(discovery()) + ["tamper"])
def test_H02_refuse_unverified(tmp_path, field):
    store = DiscoveryStore(tmp_path / "db", evidence=lambda ref: b"data")
    item = discovery()
    if field == "tamper":
        item["hash"] = "0" * 64
    else:
        del item[field]
    with pytest.raises(ValueError):
        store.record_discovery("S", item)
    assert store.get_discovery("S", "O1")["status"] == "absent"


@pytest.mark.parametrize("verdict,reuse", [
    ("no_match", []), ("prohibited", []), ("indeterminate", []),
    ("reinvestigate", []), ("partial", ["a"]), ("reusable", ["a", "b"]),
])
def test_H04_partition_and_pins(verdict, reuse):
    query = dict(scope=["a", "b"], rules_rev="r", input_rev="i", evaluated_at=1)
    record = dict(xid="ABCDEF123456", revision="v1", manifest={"a": "1", "b": "2"},
                  evidence={"a": "ref1", "b": "ref2"}, conditions={"rules_rev": "r"}, links=[])
    trusted = dict(input_rev="i", rules_rev="r", manifest=record["manifest"].copy())
    if verdict == "no_match":
        record = None
    elif verdict == "prohibited":
        record["revoked"] = True
    elif verdict == "indeterminate":
        trusted = None
    elif verdict == "reinvestigate":
        trusted["manifest"] = {"a": "9", "b": "9"}
    elif verdict == "partial":
        trusted["manifest"]["b"] = "9"
    result = decide_validity(query, record, trusted)
    assert result["verdict"] == verdict
    assert result["decision_id"] and result["reasons"]
    assert sorted(result["reuse"]) == reuse
    assert sorted(result["reuse"] + result["investigate"]) == query["scope"]
    if reuse:
        pin, = result["pins"]
        assert pin["xid"] == record["xid"] and pin["revision"] == "v1" and pin["manifest"]
        assert all(result["evidence"][key] for key in reuse)


def test_H02_multiple_origins_and_disposition(tmp_path):
    store = DiscoveryStore(tmp_path / "db", evidence=lambda ref: b"data")
    receipts = {store.record_discovery(source, discovery())["receipt_id"] for source in ("A", "B")}
    assert len(receipts) == 2 and set(store.pending("W")) == receipts
    for receipt in receipts:
        with pytest.raises(ValueError):
            store.disposition(receipt, dict(kind="hold", owner="operator"))
        store.disposition(receipt, dict(kind="new", candidate="draft"))
    reopened = DiscoveryStore(tmp_path / "db", evidence=lambda ref: b"data")
    assert not reopened.pending("W")
    assert set(reopened.origins("draft")) == receipts


def test_H04_boundary_and_missing_dependencies():
    query = dict(scope=["a", "b", "c"], rules_rev="r", input_rev="i", evaluated_at=1)
    record = dict(xid="ABCDEF123456", revision="v1", manifest=dict(a="1", b="2", c="3"),
                  evidence=dict(a="ea", b="eb", c="ec"), conditions={"rules_rev": "r"}, links=[])
    trusted = dict(input_rev="i", rules_rev="r", manifest=dict(a="1", b="2", c="4"),
                   boundary={"c": ["b"]})
    answer = decide_validity(query, record, trusted)
    assert answer["reuse"] == ["a"] and sorted(answer["investigate"]) == ["b", "c"]
    assert answer == decide_validity(query, record, trusted)
    unknown = decide_validity(query, dict(record, links=["unconfirmed"]), trusted)
    assert unknown["verdict"] == "indeterminate" and not unknown["reuse"]
    broad = decide_validity(query, record, dict(trusted, unbounded=True))
    assert broad["verdict"] == "reinvestigate" and not broad["reuse"]


def test_H02_crash_after_commit(tmp_path):
    import subprocess
    import sys

    script = """
import os, sys, json
from xrefkit.knowledge_ports import DiscoveryStore
from pathlib import Path

store = DiscoveryStore(Path(sys.argv[1]), evidence=lambda ref: b'data')
receipt = store.record_discovery('S', json.loads(sys.argv[2]))
print(receipt['receipt_id'], flush=True)
os._exit(37)
"""
    import json
    db = tmp_path / "db"
    child = subprocess.run([sys.executable, "-B", "-c", script, str(db), json.dumps(discovery())],
                           capture_output=True, text=True, timeout=30)
    assert child.returncode == 37, child.stderr
    store = DiscoveryStore(db, evidence=lambda ref: pytest.fail("receipt already stored"))
    assert store.record_discovery("S", discovery())["receipt_id"] == child.stdout.strip()
    assert store.pending("W") == [child.stdout.strip()]
