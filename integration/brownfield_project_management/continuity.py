"""Sealed Brownfield inputs and a project-scoped, append-only PM journal."""

import json
import os
import re
import socket
import sqlite3
from contextlib import closing, contextmanager
from copy import deepcopy
from datetime import date
from graphlib import TopologicalSorter
from hashlib import sha256
from pathlib import Path
from uuid import uuid4


_FIELDS = {
    "confirmed": ("value", "evidence"),
    "tentative": ("value", "scope", "recheck"),
    "undecided": ("issue", "affected"),
    "waiting": ("owner", "question", "version", "affected"),
    "na": ("reason",),
}
_BOUNDARIES = ("test_design", "brownfield", "pm", "distribution")


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _version(value):
    return isinstance(value, str) and bool(re.fullmatch("[0-9a-f]{64}", value))


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False)


def _hash(value):
    return sha256(_json(value).encode()).hexdigest()


def _verify(value):
    _require(value["digest"] == _hash({k: v for k, v in value.items() if k != "digest"}),
             "Digest mismatch")


def _refs(value):
    return isinstance(value, dict) and all(_text(k) and _version(v) for k, v in value.items())


def _subset(ids, known):
    return (isinstance(ids, list) and all(_text(k) and k in known for k in ids)
            and len(set(ids)) == len(ids))


def _order(stages):
    return tuple(TopologicalSorter({k: s["depends"] for k, s in stages.items()}).static_order())


def _validate(plan, previous, conditions, inputs):
    _verify(plan)
    _require(previous is None or _version(previous), "Invalid previous digest")
    _require(_text(plan["context"]["request"]["project"]), "Missing project")
    stages = plan["stages"]
    _require(stages and stages.keys() == inputs.keys(), "Stage inputs mismatch")
    for name, condition in conditions.items():
        state = condition["state"]
        _require(_text(name) and state in _FIELDS, "Invalid condition")
        fields = _FIELDS[state]
        _require(set(condition) == {"state", *fields}, f"Invalid fields for {name}")
        for field in fields:
            value = condition[field]
            if field in ("scope", "affected"):
                valid = value and _subset(value, stages)
            elif field == "version":
                valid = _version(value)
            else:
                valid = _text(value)
            _require(valid, f"Invalid {name}.{field}")

    for key, stage in stages.items():
        _require(_text(key) and _subset(stage["depends"], stages), "Invalid dependency")
        _require(_text(stage["purpose"]) and _text(stage["background"]), f"Invalid stage {key}")
        goals = stage["goals"]
        _require(goals and all(_text(k) and _text(v) for k, v in goals.items()), "Invalid goals")
        row = inputs[key]
        _require(set(row) == {"conditions", "required", "sent", "approval", "desired", "deadline"},
                 f"Invalid inputs for {key}")
        _require(row["approval"] in ("plan", "human"), "Invalid approval")
        _require(_refs(row["required"]) and _refs(row["sent"]), "Invalid references")
        for field in ("desired", "deadline"):
            day = row[field]
            _require(day is None or date.fromisoformat(day).isoformat() == day, field)
        _require(_subset(row["conditions"], conditions), f"Invalid conditions for {key}")
        for name in row["conditions"]:
            c = conditions[name]
            _require(key in c.get("scope", c.get("affected", stages)), f"Out of scope: {name}")
    _order(stages)


def handoff(plan, previous, conditions, inputs):
    """Snapshot the whole build, including domain-specific stage extensions."""
    try:
        _validate(plan, previous, conditions, inputs)
        data = dict(plan=plan, previous=previous, conditions=conditions, inputs=inputs)
        raw = _json(data)
        snapshot = json.loads(raw)
        _require(snapshot == data, "Expected JSON data")
        return dict(snapshot, digest=sha256(raw.encode()).hexdigest())
    except (KeyError, AttributeError, TypeError, RecursionError) as exc:
        raise ValueError("Malformed handoff") from exc


def _gap(required, *maps):
    _require(_refs(required), "Invalid required references")
    for boundary, actual in zip(_BOUNDARIES, maps):
        if not isinstance(actual, dict):
            return boundary, ["missing map", *sorted(required)]
        if actual != required:
            problems = []
            for ref, version in required.items():
                if ref not in actual:
                    problems.append(f"missing {ref} (expected {version})")
                elif actual[ref] != version:
                    problems.append(f"wrong version for {ref} (expected {version})")
            problems.extend(f"unexpected {ref}" for ref in actual.keys() - required.keys())
            return boundary, sorted(problems)
    return "ready", []


def trace(required, prepared, sent, received, visible):
    return _gap(required, prepared, sent, received, visible)[0]


def _dead(record):
    """Only positive local evidence permits taking over an outstanding review."""
    if record["host"] != socket.gethostname():
        return False
    pid = record["pid"]
    if os.name == "nt":
        # os.kill(pid, 0) can terminate the target on Windows.
        import ctypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = ctypes.c_void_p
        handle = kernel.OpenProcess(0x100000, False, pid)  # SYNCHRONIZE
        if not handle:
            return ctypes.get_last_error() == 87  # ERROR_INVALID_PARAMETER
        try:
            return kernel.WaitForSingleObject(ctypes.c_void_p(handle), 0) == 0
        finally:
            kernel.CloseHandle(ctypes.c_void_p(handle))
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except OSError:
        pass
    return False


def _valid_checks(checks, goals):
    return (isinstance(checks, dict) and checks.keys() == goals.keys()
            and all(isinstance(c, dict) and set(c) == {"verdict", "evidence"}
                    and c["verdict"] in ("pass", "fail", "unknown")
                    and _text(c["evidence"]) for c in checks.values()))


def _body(record):
    try:
        path = Path(record["artifact"])
        if not record.get("sha256") or path.is_symlink():
            return None
        body = path.read_bytes()
        if body and sha256(body).hexdigest() == record["sha256"]:
            return body
    except OSError:
        pass
    return None


def _context(item, key):
    row = item["inputs"][key]
    stage = item["plan"]["stages"][key]
    return deepcopy(dict(stage, inputs=row,
                         conditions={n: item["conditions"][n] for n in row["conditions"]}))


def _reason(item, key, observations, record, decisions):
    row = item["inputs"][key]
    for name, c in item["conditions"].items():
        if key in c.get("affected", []):
            return f"{c['state']} {name}: {c.get('question', c.get('issue'))}"
    if observations is not None:
        prepared, received, visible = (m.get(key, {}) for m in observations)
        boundary, refs = _gap(row["required"], prepared, row["sent"], received, visible)
        if boundary != "ready":
            return f"{boundary}: {', '.join(refs)}"
    elif record:
        return "missing input history"
    if row["deadline"]:
        day = (record or {}).get("completed", date.today().isoformat())
        if day > row["deadline"]:
            return "deadline expired: replan"
    if not record:
        return "create"
    if record["input_digest"] != _hash([item["digest"], key, _context(item, key)]):
        return "invalid input"
    phase = record["phase"]
    if phase in ("started", "unknown"):
        return "generation unknown"
    if _body(record) is None:
        return "invalid artifact"
    if phase == "reviewing":
        return "review" if _dead(record) else "reviewing"
    if phase == "generated":
        return "review"
    checks = record["checks"]
    if (phase != "checked" or not _valid_checks(checks, item["plan"]["stages"][key]["goals"])
            or record["check_digest"] != _hash([record["run_id"], record["sha256"], checks])):
        return "invalid checks"
    verdicts = {c["verdict"] for c in checks.values()}
    if "unknown" in verdicts:
        return "unknown verdict"
    accepted = {action for action, audit in decisions.items()
                if audit["run_id"] == record["run_id"]
                and audit["check_digest"] == record["check_digest"]}
    if "fail" in verdicts and "exception" not in accepted:
        return "failed check"
    if row["approval"] == "human" and "release" not in accepted:
        return "human release"
    return "done"


def _report(item, observations, records, decisions):
    stages = item["plan"]["stages"]
    done, blocked, ready, requests = [], {}, [], []
    for key in _order(stages):
        missing = [k for k in stages[key]["depends"] if k not in done]
        if missing:
            blocked[key] = "depends on " + ", ".join(missing)
            continue
        reason = _reason(item, key, observations, records.get(key), decisions.get(key, {}))
        if reason == "done":
            done.append(key)
        elif reason in ("create", "review"):
            ready.append(key)
        else:
            blocked[key] = reason
            if reason != "reviewing":
                request = dict(key=key, reason=reason)
                request["conditions"] = {n: c for n, c in item["conditions"].items()
                                         if key in c.get("affected", [])}
                requests.append(request)
    replan = [k for k, reason in blocked.items() if reason == "deadline expired: replan"]
    return dict(digest=item["digest"], done=done, blocked=blocked, next=ready, replan=replan,
                requests=requests, records=records, reused=[], decisions=decisions)


class Store:
    """Serialize claims, never callbacks. Each approval starts a fresh run namespace."""

    def __init__(self, root, project):
        _require(_text(project), "Invalid project")
        self.project = project
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        with self._transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS journal(
                id INTEGER PRIMARY KEY, project TEXT, digest TEXT, event TEXT,
                stage TEXT, data TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP)""")
            db.execute("CREATE INDEX IF NOT EXISTS history ON journal(project, digest, id)")

    @contextmanager
    def _transaction(self):
        with closing(sqlite3.connect(self.root / "continuity.sqlite", timeout=30)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def _save(self, db, digest, event, data, key=None):
        db.execute("INSERT INTO journal(project,digest,event,stage,data) VALUES(?,?,?,?,?)",
                   (self.project, digest, event, key, _json(data)))

    def _latest(self, db, event):
        return db.execute("SELECT digest,data FROM journal WHERE project=? AND event=? "
                          "ORDER BY id DESC LIMIT 1", (self.project, event)).fetchone() or (None, None)

    def _current(self, db):
        return self._latest(db, "approved")[0]

    def submit(self, handoff):
        _require(isinstance(handoff, dict) and
                 set(handoff) == {"digest", "plan", "conditions", "inputs", "previous"},
                 "Invalid handoff")
        item = deepcopy(handoff)
        _verify(item)
        _validate_item(item, self.project)
        with self._transaction() as db:
            _require(item["previous"] == self._current(db), "Stale proposal")
            self._save(db, item["digest"], "proposed", item)

    def approve(self, digest, actor, reason):
        _require(_text(actor) and _text(reason), "Missing approval details")
        with self._transaction() as db:
            latest, raw = self._latest(db, "proposed")
            _require(latest and digest == latest, "Not latest proposal")
            item = json.loads(raw)
            _verify(item)
            _require(item["digest"] == digest and item["previous"] == self._current(db),
                     "Stale proposal")
            self._save(db, digest, "approved", dict(actor=actor, reason=reason))

    def _load(self, db, digest):
        _require(digest, "No approved handoff")
        records, decisions, observations, item = {}, {}, None, None
        rows = db.execute("""SELECT event,stage,data FROM journal WHERE id IN (
            SELECT max(id) FROM journal WHERE project=? AND digest=? GROUP BY event,stage
        )""", (self.project, digest))
        for event, key, raw in rows:
            data = json.loads(raw)
            if event == "proposed":
                item = data
                _verify(item)
                _verify(item["plan"])
                _require(item["digest"] == digest, "Wrong handoff")
            elif event == "observed":
                observations = data["maps"]
            elif event == "run":
                records[key] = data
            elif event in ("exception", "release"):
                decisions.setdefault(key, {})[event] = data
        _require(item is not None, "Missing approved proposal")
        return item, _report(item, observations, records, decisions), observations

    def status(self):
        with self._transaction() as db:
            return self._load(db, self._current(db))[1]

    def _decision(self, event, expected, digest, key, actor, reason):
        _require(_text(actor) and _text(reason), "Missing decision details")
        with self._transaction() as db:
            _require(digest == self._current(db), "Stale approval")
            _, report, _ = self._load(db, digest)
            _require(report["blocked"].get(key) == expected, "Decision unavailable")
            record = report["records"][key]
            self._save(db, digest, event, dict(actor=actor, reason=reason,
                       run_id=record["run_id"], check_digest=record["check_digest"]), key)

    def exception(self, digest, key, actor, reason):
        self._decision("exception", "failed check", digest, key, actor, reason)

    def release(self, digest, key, actor, reason):
        self._decision("release", "human release", digest, key, actor, reason)

    def _claim(self, db, item, report, key, session):
        digest = item["digest"]
        stage = _context(item, key)
        record = report["records"].get(key)
        body = None
        if record is None:
            run = uuid4().hex
            record = dict(run_id=run, session=session, attempt=1, checks={},
                          artifact=str(self.root / (run + ".bin")), phase="started",
                          input_digest=_hash([digest, key, stage]), review_attempt=0)
        else:
            body = _body(record)
            if body is None:
                return None
            record.update(phase="reviewing", review_attempt=record["review_attempt"] + 1,
                          review_session=session)
        record.update(pid=os.getpid(), host=socket.gethostname(), reason=record["phase"])
        self._save(db, digest, "run", record, key)
        return stage, body, record

    def _invoke(self, digest, key, claim, create, review):
        stage, body, record = claim
        run = record["run_id"]
        try:
            if body is None:
                result = create(run, key, stage)
                if not isinstance(result, bytes) or not result:
                    record.update(phase="invalid", reason="invalid artifact")
                else:
                    with open(record["artifact"], "xb") as stream:
                        stream.write(result)
                        stream.flush()
                        os.fsync(stream.fileno())
                    record.update(phase="generated", reason="artifact saved",
                                  sha256=sha256(result).hexdigest())
            else:
                goals = stage["goals"].copy()
                checks = deepcopy(review(run, key, stage, body))
                if _valid_checks(checks, goals):
                    record.update(phase="checked", reason="review complete", checks=checks,
                                  completed=date.today().isoformat(),
                                  check_digest=_hash([run, record["sha256"], checks]))
                else:
                    record.update(phase="invalid", reason="invalid checks")
        except BaseException as exc:
            record.update(phase="unknown" if body is None else "generated",
                          reason=f"interrupted: {type(exc).__name__}")
            raise
        finally:
            # Even a late result belongs to the digest that issued this claim.
            with self._transaction() as db:
                self._save(db, digest, "run", record, key)

    def resume(self, session, prepared, received, visible, create, review):
        _require(_text(session), "Missing session")
        maps = deepcopy([prepared, received, visible])
        _require(all(isinstance(m, dict) for m in maps), "Expected stage maps")
        with self._transaction() as db:
            digest = self._current(db)
            _require(digest, "No approved handoff")
            self._save(db, digest, "observed", dict(session=session, maps=maps))
        reused = None
        while True:
            with self._transaction() as db:
                current = self._current(db)
                item, report, observed = self._load(db, current)
                if current != digest or observed != maps:
                    return report
                if reused is None:
                    reused = set(report["done"])
                if not report["next"]:
                    report["reused"] = [k for k in report["done"] if k in reused]
                    return report
                key = report["next"][0]
                claim = self._claim(db, item, report, key, session)
            if claim:
                self._invoke(digest, key, claim, create, review)


def _validate_item(item, project):
    try:
        _validate(item["plan"], item["previous"], item["conditions"], item["inputs"])
        _require(item["plan"]["context"]["request"]["project"] == project, "Wrong project")
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("Invalid proposal") from exc
