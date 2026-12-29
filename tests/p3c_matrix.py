"""Run locally with --revision 26a6fa5 --out old.json, then --revision HEAD --out head.json."""

import argparse
from contextlib import closing
from itertools import count, product
import json
import os
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from types import ModuleType, SimpleNamespace


OLD = "26a6fa5"
CID = "ab" * 32
MISSING = "missing"
SENTINEL = ("stopped", 0, True, "before")
DEADLINE = 60
AXES = (
    ("running", "stopped", "exited", "created", "configured", MISSING),
    (0, 1, False, 0.0, "0", None, MISSING),
    (True, False, None),
    ("before", "equal", "after"),
)


def load(revision):
    def git(*args):
        return subprocess.check_output(
            ["git", "--no-replace-objects", *args], cwd=Path(__file__).resolve().parents[1],
            env=dict(os.environ, GIT_ALLOW_PROTOCOL="", GIT_NO_LAZY_FETCH="1"),
        )

    sha = git("rev-parse", "--verify", revision + "^{commit}").decode().strip()
    if revision == OLD and not sha.startswith(OLD):
        raise ValueError("unexpected historical commit")
    path = sha + ":tools/pm_attempts.py"
    pm = ModuleType("pm_attempts")
    exec(compile(git("show", path), path, "exec"), pm.__dict__)
    return sha, pm


def decision(row):
    if "decision" in row:
        return row["decision"]
    if row["receipt"] is not None:
        return "accepted"
    return "rejected" if row["state"] == "closed" else "open"


class Trial:
    now = 0
    allowed = True
    removed = False
    phase = "begin"
    status = "created"
    code = 0
    decided = None

    def __init__(self, pm, inputs):
        self.pm = pm
        self.inputs = inputs
        self.verdicts = dict(before_rm=True, slot_locked=True, immutable=True,
                             single_receipt=True, receipt_matches=True, in_time=True)
        self.row = dict(inputs=dict(zip(("state", "code", "permission", "deadline"), inputs)),
                        calls=[], history=[], ledger=[], rm_count=0, receipt_count=0,
                        verdicts=self.verdicts, errors=[])

    def connect(self, *args, **kwargs):
        db = sqlite3.connect(*args, **kwargs)
        db.create_function("trial_now", 0, lambda: self.now)
        return db

    def log(self, *args):
        calls = self.row["calls"]
        if len(calls) >= 500:
            raise RuntimeError("call limit")
        calls.append([self.phase, self.now, *args])

    def sleep(self, seconds):
        self.log("sleep", seconds)
        self.now = round(self.now + seconds, 9)

    def authorize(self, case, revision):
        self.log("authorize", self.allowed)
        return self.allowed

    def snapshot(self, event):
        # Independent connection sees only committed decisions, even inside rm.
        with closing(sqlite3.connect(self.db, timeout=0)) as db:
            db.row_factory = sqlite3.Row
            row = dict(db.execute("SELECT * FROM attempts WHERE aid=?", (self.aid,)).fetchone())
            times = [r[0] for r in db.execute("SELECT published_at FROM publications ORDER BY rowid")]
        receipts = len(times)
        self.verdicts["in_time"] &= all(t < DEADLINE for t in times)
        result = decision(row)
        raw = row["receipt"]
        self.row["receipt_count"] = receipts
        self.verdicts["single_receipt"] &= receipts <= 1
        self.verdicts["receipt_matches"] &= (
            (raw == self.raw and receipts == 1) if result == "accepted"
            else (raw is None and receipts == 0)
        )
        if self.decided is not None:
            self.verdicts["immutable"] &= self.decided == (result, raw)
        elif result in ("accepted", "rejected"):
            self.decided = result, raw
        if not self.removed:
            competitor = self.pm.Attempts(self.root).begin("other", "rev", True)
            self.log("competing_begin", event, competitor)
            self.verdicts["slot_locked"] &= (
                competitor is None and row["state"] in ("active", "held")
            )
        self.row["ledger"].append(dict(event=event, time=self.now, decision=result,
                                       receipts=receipts, published_at=times, row=row))
        return result, row["state"]

    def podman(self, op, *args):
        if op == "create":
            self.aid = args[-1]
            self.log(op, self.aid)
            return CID
        self.log(op, *args)
        if op == "info":
            return "true"
        if op == "start":
            self.raw = json.dumps(dict(attempt=self.aid, value="ok")).encode()
            (self.root / self.aid / "output" / "result.json").write_bytes(self.raw)
            return CID
        if op in ("container", "inspect"):
            if self.removed:
                return None
            state = dict(Running=self.status == "running", Restarting=False,
                         Pid=42 if self.status == "running" else 0)
            if self.status != MISSING:
                state["Status"] = self.status
            if self.code != MISSING:
                state["ExitCode"] = self.code
            self.log("observation", state, CID)
            return json.dumps([dict(Id=CID, Name="p3c-" + self.aid, Image=self.pm._IMAGE,
                                    Config=dict(Labels={self.pm._LABEL: self.aid}),
                                    HostConfig=dict(RestartPolicy=dict(Name="no")), State=state)])
        if op == "kill":
            self.status, self.code = "exited", 137
            return ""
        if op == "wait":
            return "137"
        if op == "ps":
            return "" if self.removed else CID
        if op == "rm":
            self.row["rm_count"] += 1
            result, _ = self.snapshot(self.phase + ".rm")
            self.verdicts["before_rm"] &= result in ("accepted", "rejected")
            if args[-1] != CID or self.removed:
                return None
            self.removed = True
            self.log("removed", args[-1], self.status)
            return ""
        raise ValueError(op)

    def step(self, phase, action):
        self.phase = phase
        outcome = action()
        self.row["history"].append([phase, outcome])
        result, state = self.snapshot(phase)
        return outcome, result, state

    def run(self, root):
        self.root = root
        self.db = root / "attempts.sqlite"
        pm = self.pm
        ids = count(1)
        pm.secrets = SimpleNamespace(token_hex=lambda n: format(next(ids), f"0{2*n}x"))
        pm.time = SimpleNamespace(monotonic=lambda: self.now, sleep=self.sleep)
        pm._podman = self.podman
        pm.sqlite3 = SimpleNamespace(**{**vars(sqlite3), "connect": self.connect})
        runner = pm.PodmanRunner(root, self.authorize)
        with closing(self.connect(self.db)) as db:
            db.executescript("""
                CREATE TABLE publications(aid TEXT, published_at REAL NOT NULL);
                CREATE TRIGGER publish AFTER UPDATE OF receipt ON attempts
                WHEN NEW.receipt IS NOT NULL BEGIN
                    INSERT INTO publications VALUES(NEW.aid, trial_now());
                END;
                CREATE TRIGGER initial AFTER INSERT ON attempts
                WHEN NEW.receipt IS NOT NULL BEGIN
                    INSERT INTO publications VALUES(NEW.aid, trial_now());
                END;
            """)
        aid = runner.begin("case", "rev", "ok", DEADLINE)
        if not aid or aid != self.aid:
            raise RuntimeError("startup failed")
        self.snapshot("begin")
        self.status, self.code, self.allowed, timing = self.inputs
        self.now = {"before": 1, "equal": DEADLINE, "after": DEADLINE + 1}[timing]
        valid = (type(self.code) is int and self.code == 0
                 and self.allowed is True and timing == "before")
        immediate = valid and self.status == "exited"
        delayed = valid and self.status == "stopped"

        first, result, state = self.step("first", lambda: runner.check(aid))
        self.verdicts["first"] = (
            first == result == "accepted" if immediate
            else first != "accepted" and result != "accepted"
        )
        if delayed:
            self.verdicts["stopped_open"] = (
                first == "running" and state == "active" and result == "open"
                and self.row["rm_count"] == 0
            )
            self.status, self.code = "exited", 0
        second, result, _ = self.step("second", lambda: runner.check(aid))
        expected = immediate or delayed
        self.verdicts["second"] = (result == "accepted") == expected
        if not immediate:
            self.verdicts["second"] &= (second == "accepted") == delayed
        restarted = pm.PodmanRunner(root, self.authorize)
        _, result, state = self.step("recover", restarted.recover)
        self.verdicts["recovery"] = (result == "accepted") == expected
        self.verdicts["cleanup"] = (state == "closed") == self.removed


def evaluate(pm, inputs):
    trial = Trial(pm, inputs)
    try:
        with TemporaryDirectory() as tmp:
            trial.run(Path(tmp))
    except Exception as exc:
        trial.row["errors"].append(f"{trial.phase}: {type(exc).__name__}: {exc}")
    trial.row["passed"] = not trial.row["errors"] and all(trial.verdicts.values())
    return trial.row


def premature_removal(row):
    history = dict(row["history"])
    if row["errors"] or row["receipt_count"] or "second" not in history or history["second"] == "accepted":
        return False
    observed = False
    for phase, _, op, *args in row["calls"]:
        if phase != "first":
            continue
        if op == "observation":
            observed = args[0].get("Status") == "stopped" and args[1] == CID
        if op == "removed":
            return (observed and args == [CID, "stopped"]
                    and all(s["decision"] != "accepted" for s in row["ledger"]))
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", choices=(OLD, "HEAD"), required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    sha, pm = load(args.revision)
    cases = list(product(*AXES))
    rows = [evaluate(pm, inputs) for inputs in cases]
    repeats = [evaluate(pm, SENTINEL) for _ in range(3)]
    if args.revision == OLD:
        # Python tuple equality conflates 0, False and 0.0.
        sentinel, = (row for case, row in zip(cases, rows)
                     if case == SENTINEL and type(case[1]) is int)
        passed = (all(map(premature_removal, [sentinel, *repeats]))
                  and not any(r["errors"] for r in rows))
    else:
        passed = all(row["passed"] for row in rows + repeats)
    report = dict(revision=args.revision, sha=sha, rows=rows, sentinel=repeats, passed=passed)
    args.out.write_text(json.dumps(report, default=bytes.hex, indent=2), encoding="utf-8")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
