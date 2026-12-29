"""Local WSL timing trial. Run python -B -m tests.p3c_supervised_shift."""

import hashlib
import json
import math
import re
import shutil
import tempfile
from pathlib import Path
from time import monotonic
from unittest.mock import patch

from tools import pm_attempts as pm


IMAGE = "0e5f10e5de2b14379e457261a748add8e527b1829d85fcaf4178bcc2daa9213b"
CASE, REV, SECONDS = "trial", "same-revision", 30
MAX_REMOVALS = 3


def trace(command, observations):
    def invoke(*args):
        op = "inspect" if args[:2] == ("container", "inspect") else args[0]
        if op not in {"info", "create", "inspect", "start", "kill", "wait", "rm", "ps"}:
            op = "other"
        event = {"command": op, "start": monotonic(), "ok": False}
        observations.append(event)
        try:
            result = command(*args)
        finally:
            event["end"] = monotonic()
        event["ok"] = result is not None
        if op == "inspect":
            event["status"] = "unknown"
            try:
                info, = json.loads(result)
                state = info["State"]
                status = state["Status"]
                if status in ("created", "configured", "running", "stopped", "exited"):
                    event["status"] = status
                event["exit_code"] = pm._exit_code(state.get("ExitCode"))
            except (ValueError, KeyError, TypeError, RecursionError):
                pass
        return result

    return invoke


def trial(root, row):
    runner = pm.PodmanRunner(root, lambda case, rev: (case, rev) == (CASE, REV),
                             max_removals=MAX_REMOVALS)
    observations = row["observations"]
    script = pm._SCRIPTS["ok"] + "; busybox sleep %.3f" % (row["delay_ms"] / 1000)
    with patch.dict(pm._SCRIPTS, shift=script), patch.object(
            pm, "_podman", trace(pm._podman, observations)):
        row["start"] = monotonic()
        try:
            aid, outcome = runner.run(CASE, REV, "shift", SECONDS)
            row.update(aid=aid, outcome=outcome)
        except Exception as exc:
            row["error"] = type(exc).__name__
        finally:
            row["end"] = monotonic()
            row["elapsed"] = row["end"] - row["start"]
            deadline = getattr(runner, "deadline", None)
            if type(deadline) not in (int, float) or not math.isfinite(deadline):
                deadline = None
            row["deadline"] = deadline

        operations = [e["command"] for e in observations]
        row["rm_count"] = operations.count("rm")
        started = next((e["end"] for e in observations
                        if e["command"] == "start" and e["ok"]), None)
        exit_at = next((e["end"] for e in observations
                        if started is not None and e["start"] >= started
                        and e["command"] == "inspect" and e["ok"]
                        and e.get("status") == "exited"
                        and type(e.get("exit_code")) is int and e["exit_code"] == 0), None)
        row["exit_at"] = exit_at
        row["timing_miss"] = (None if deadline is None or started is None
                              else exit_at is None or exit_at >= deadline)

        # One fresh private ledger per trial. Preserve it on ambiguous startup.
        with runner.store._transaction() as db:
            records = db.execute("SELECT * FROM attempts").fetchall()
        if len(records) != 1:
            return
        record, = records
        key, cid, receipt = record["aid"], record["cid"], record["receipt"]
        row.update(ledger_aid=key, **{k: record[k] for k in (
            "state", "status", "exit_code", "decision", "reason", "cleanup", "digest")})
        if "observed_at" in record.keys():
            row["observed_at"] = record["observed_at"]
        expected = ('{"attempt":"%s","value":"ok"}' % key).encode()
        row["receipt_count"] = int(receipt is not None)
        row["receipt_verified"] = (receipt == expected and
                                   hashlib.sha256(expected).hexdigest() == record["digest"])
        if not re.fullmatch("[0-9a-f]{64}", cid or ""):
            return
        row["cid"] = cid
        listing = pm._podman("ps", "-aq", "--no-trunc", "--filter", "id=" + cid)
        row["absent"] = None if listing is None else listing == ""
        row["passed"] = (
            row.get("aid") == key and row.get("outcome") == record["decision"] == "accepted"
            and record["status"] == "exited" and record["exit_code"] == 0
            and row["receipt_verified"] and record["state"] == "closed"
            and record["cleanup"] == "done" and row["absent"] is True
            and all(operations.count(op) == 1 for op in ("create", "start"))
            and 1 <= row["rm_count"] <= MAX_REMOVALS
            and row["timing_miss"] is False
        )


def main():
    if pm._IMAGE != IMAGE or not hasattr(pm.PodmanRunner, "run"):
        raise SystemExit("Expected the pinned image and supervised runner")
    passed = True
    for cycle in range(1, 5):
        for delay_ms in range(0, 41, 5):
            root = Path(tempfile.mkdtemp(prefix="p3c-shift-", dir="/tmp"))
            row = dict(cycle=cycle, delay_ms=delay_ms, seconds=SECONDS, image=IMAGE,
                       case=CASE, revision=REV, observations=[], passed=False,
                       absent=None, cleanup=None, receipt_verified=False)
            try:
                trial(root, row)
                if (row.get("state") == "closed" and row["cleanup"] == "done"
                        and row["absent"] is True):
                    shutil.rmtree(root)
                else:
                    row["recovery_store"] = str(root)
            except Exception as exc:
                row.update(passed=False, recovery_store=str(root), error=type(exc).__name__)
            print(json.dumps(row, allow_nan=False), flush=True)
            if "recovery_store" in row:
                return 1
            passed &= row["passed"]
    return int(not passed)


if __name__ == "__main__":
    raise SystemExit(main())
