"""Opt-in synthetic publication for the target PR, independent of desktop permissions.

The trusted PM coordinator owns the durable database, grant issuance and
transport. It authenticates evidence and pins the current base and head.
The transport must enforce those pins at publication and must never retry.
Evidence acceptance alone grants no authority. A spent grant with an unknown
outcome requires reconciliation by the coordinator.
"""

import json
import re
import secrets
import sqlite3
from contextlib import closing


_REPO = "synthaicode/XRefKit-pm-phase1-test"
_FIXED = {
    "repo": _REPO,
    "branch": "codex/p2-probe",
    "action": "push",
    "path": "tests/p2-synthetic.txt",
    "content": "synthetic version 2\n",
}
_SHA = re.compile("[0-9a-f]{40}")
_APPROVAL = {"number": int, "base": str, "head": str}
_IDENTITY = {**_APPROVAL, "repo": str}
_REVIEW = {**_IDENTITY, "verdict": str, "author": str, "reviewer": str}
_CI = {"head": str, "context": str, "state": str, "actor": str}
_OPERATION = dict.fromkeys((*_FIXED, "base", "head"), str)


def _record(value, schema):
    """Copy before inspection and exclude subclasses with custom comparisons."""
    if type(value) is not dict:
        raise ValueError("expected a dictionary")
    data = value.copy()
    if (
        any(type(key) is not str for key in data)
        or data.keys() != schema.keys()
        or any(type(data[key]) is not kind for key, kind in schema.items())
    ):
        raise ValueError("invalid record")
    return data


def _pins(data):
    base, head = data["base"], data["head"]
    if base == head or not _SHA.fullmatch(base) or not _SHA.fullmatch(head):
        raise ValueError("invalid publication pins")
    return base, head


def accepted(identity, review, ledger, ci) -> bool:
    """Check independent evidence against one coordinator-supplied identity."""
    try:
        target = _record(identity, _IDENTITY)
        pins = _pins(target)
        if target["repo"] != _REPO or target["number"] < 1:
            return False

        report = _record(review, _REVIEW)
        if any(report[key] != value for key, value in target.items()):
            return False
        author = report["author"].strip()
        reviewer = report["reviewer"].strip()
        if report["verdict"] != "PASS" or not author or not reviewer or author == reviewer:
            return False

        if _record(ci, _CI) != {
            "head": target["head"],
            "context": "brownfield/reviewed-tests",
            "state": "success",
            "actor": "github-actions[bot]",
        }:
            return False

        matched = False
        for entry in _record(ledger, {"approvals": list})["approvals"].copy():
            approval = _record(entry, _APPROVAL)
            if approval["number"] < 1:
                return False
            # Validate every entry, even after finding an exact match.
            if _pins(approval) == pins and approval["number"] == target["number"]:
                matched = True
        return matched
    except ValueError:
        return False


def _snapshot(operation):
    data = _record(operation, _OPERATION)
    _pins(data)
    if any(data[key] != value for key, value in _FIXED.items()):
        raise ValueError("operation outside publication scope")
    return json.dumps(data, sort_keys=True, separators=(",", ":"))


class Gate:
    """One attempted send per grant across callers sharing a SQLite file."""

    def __init__(self, db_path):
        self._db_path = db_path
        self._write(
            """CREATE TABLE IF NOT EXISTS publication_grants (
                grant_id TEXT PRIMARY KEY NOT NULL,
                snapshot TEXT NOT NULL,
                outcome TEXT NOT NULL CHECK (outcome IN ('ready', 'unknown', 'sent'))
            )"""
        )

    def _write(self, sql, parameters=()):
        # Each caller owns its connection. Commit and close before returning.
        with closing(sqlite3.connect(self._db_path)) as db, db:
            return db.execute(sql, parameters).rowcount

    def grant(self, operation: dict) -> str:
        snapshot = _snapshot(operation)
        grant_id = secrets.token_hex(32)
        self._write(
            "INSERT INTO publication_grants (grant_id, snapshot, outcome) "
            "VALUES (?, ?, 'ready')",
            (grant_id, snapshot),
        )
        return grant_id

    def dispatch(self, grant_id, operation, send):
        snapshot = _snapshot(operation)
        if type(grant_id) is not str or not re.fullmatch("[0-9a-f]{64}", grant_id):
            raise ValueError("invalid grant ID")
        if not callable(send):
            raise ValueError("trusted transport required")

        claimed = self._write(
            "UPDATE publication_grants SET outcome = 'unknown' "
            "WHERE grant_id = ? AND snapshot = ? AND outcome = 'ready'",
            (grant_id, snapshot),
        )
        if claimed != 1:
            raise ValueError("no matching unspent grant")

        # A crash or exception leaves the committed unknown outcome intact.
        result = send(json.loads(snapshot))
        self._write(
            "UPDATE publication_grants SET outcome = 'sent' "
            "WHERE grant_id = ? AND outcome = 'unknown'",
            (grant_id,),
        )
        return result
