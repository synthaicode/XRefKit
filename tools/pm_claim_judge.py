"""Judge one controlled statement. Verdicts never approve work or clear findings."""

import os
from datetime import datetime, timedelta, timezone
from hashlib import sha256

from tools import pm_xddp
from tools.pm_document_plan import _json, _seal


_INVALID = (ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError,
            OverflowError)


def _decision(plan, pin, report, inputs, targets, links, claim_id, asserted_equal):
    def hold(reason):
        # Bind even an unsuccessful replay to the evidence presented at judgement.
        try:
            fingerprint = sha256(_json([plan, report, inputs, targets, links])).hexdigest()
        except _INVALID:
            fingerprint = None
        return dict(verdict="hold", actual_equal=None, reason=reason,
                    evidence_digest=fingerprint)

    if type(pin) is not str or type(report) is not dict:
        return hold("Invalid plan pin or report")
    try:
        current = pm_xddp.run(plan, pin, report["output"], inputs, targets, links)
        # Python equality alone would accept 0 and 1 in place of booleans.
        if report != current or _json(report) != _json(current):
            return hold("Sealed report differs from pinned replay")
        if current["gaps"]:
            return hold("Incomplete comparison evidence")
        if type(asserted_equal) is not bool:
            return hold("Expected a boolean assertion")
        matches = [r for r in current["rows"] if r["claim_id"] == claim_id]
        if type(claim_id) is not str or len(matches) != 1:
            return hold("Unknown or ambiguous claim")
        row = matches[0]
        rule, = [r for r in plan["rules"] if r["id"] == row["rule_id"]]
        actual = row["result"]
        if type(actual) is not bool:
            return hold("Invalid comparison result")
        supported = actual is asserted_equal
        return dict(verdict="supported" if supported else "contradicted",
                    reason="Comparison agrees with assertion" if supported else
                           "Comparison contradicts assertion",
                    actual_equal=actual, source=rule["source"], target=rule["target"],
                    relation=rule["relation"], input_id=row["input_id"],
                    output_id=row["output_id"], source_value=row["source_value"],
                    target_value=row["target_value"], source_hash=current["source_hash"],
                    target_hash=current["target_hash"], links_hash=current["links_hash"])
    except _INVALID:
        return hold("Invalid plan, external pin, report or evidence")


def _audit_value(value):
    try:
        _json(value)
    except _INVALID:
        return {"invalid_type": type(value).__name__}
    return value


def _entry(timestamp, attempt, plan, pin, report, inputs, targets, links,
           claim_id, asserted_equal):
    result = _decision(plan, pin, report, inputs, targets, links, claim_id, asserted_equal)
    digest = report.get("digest") if type(report) is dict else None
    return _seal(version="pm_claim_judge/v1", timestamp=timestamp, attempt=attempt,
                 plan_pin=_audit_value(pin), report_digest=_audit_value(digest),
                 claim_id=_audit_value(claim_id), asserted_equal=_audit_value(asserted_equal),
                 **result)


def decide(log_path, attempt, plan, pin, report, inputs, targets, links,
           claim_id, asserted_equal):
    """Append and sync one judgement before returning. The caller owns the sole writer."""
    entry = _entry(datetime.now(timezone.utc).isoformat(), attempt, plan, pin, report,
                   inputs, targets, links, claim_id, asserted_equal)
    line = _json(entry) + b"\n"
    with open(log_path, "ab") as stream:
        if stream.write(line) != len(line):
            raise OSError("Incomplete judgement append")
        stream.flush()
        os.fsync(stream.fileno())
    return entry


def verify(entry, plan, pin, report, inputs, targets, links):
    """Replay without writing and compare the entire entry including its seal."""
    if type(entry) is not dict:
        return False
    try:
        stamp = entry["timestamp"]
        if datetime.fromisoformat(stamp).utcoffset() != timedelta(0):
            return False
        expected = _entry(stamp, entry["attempt"], plan, pin, report, inputs, targets,
                          links, entry["claim_id"], entry["asserted_equal"])
        if expected.get("evidence_digest", "") is None:
            return False
        return entry == expected and _json(entry) == _json(expected)
    except _INVALID:
        return False
