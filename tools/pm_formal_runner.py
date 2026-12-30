"""Durable single-slot dispatch for private coordinators. No PM acceptance."""

from contextlib import closing, contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import stat

from . import pm_fixed_review as fixed, pm_isolation, pm_review_cleanup


def _require(ok, message="invalid review evidence"):
    if not ok:
        raise ValueError(message)


def _token(key):
    _require(isinstance(key, str) and fixed._TOKEN.fullmatch(key)
             and not key.endswith(".") and not re.fullmatch(
                 r"CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]", key.split(".")[0], re.I),
             "unsafe attempt id")


def _regular(path):
    info = fixed._plain(path).lstat()
    _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "unsafe file")


@contextmanager
def _store(state):
    # A reservation surviving exclusive lock reacquisition has lost its owner.
    state = fixed._plain(state)
    lock, database = state / ".lock", state / ".jobs"
    try:
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
        for path in (lock, database, *(state / (".jobs-" + s) for s in ("journal", "wal", "shm"))):
            if os.path.lexists(path):
                _regular(path)
        stream = lock.open("a+b")
    except OSError as exc:
        raise ValueError("unsafe runner state") from exc
    with stream:
        try:
            if os.name == "nt":
                import msvcrt
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError("runner busy") from exc
        _require(pm_review_cleanup.recover(state), "review cleanup busy or unresolved")
        with closing(sqlite3.connect(database, isolation_level=None)) as db:
            db.row_factory = sqlite3.Row
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                attempt_id TEXT PRIMARY KEY, plan TEXT, record TEXT, hashes TEXT,
                blocked INTEGER DEFAULT 1, reason TEXT)""")
            for job in db.execute("SELECT * FROM jobs WHERE hashes IS NULL").fetchall():
                row = json.loads(job["record"])
                hashes = {}
                try:
                    _read(state / job["attempt_id"], row, hashes)
                except Exception:
                    pass  # Partial evidence cannot establish cleanup after interruption.
                _save(db, row, hashes, True, "interrupted reservation")
            yield db


def _save(db, row, hashes, blocked, reason):
    record = row.get("isolation")
    if record:
        if reason and reason not in record["reasons"]:
            record["reasons"].append(reason)
        if row["status"] == "completed":
            record["collection"] = "verified"
        elif record["collection"] in ("read", "verified"):
            record["collection"] = "rejected"
        if record["selected"] == "podman" and row["steps"]:
            steps = row["steps"]
            if all(isinstance(s, dict) for s in steps):
                last = steps[-1]
                code = last.get("exit_code")
                record["exit"] = (code if last.get("exit_status") == "exited"
                                  and type(code) is int else "unknown")
                record["cleanup"] = "confirmed" if all(
                    s.get("cleanup_confirmed") is True or s.get("cleanup_required") is False
                    for s in steps) else "unknown"
    db.execute("""UPDATE jobs SET record=?, hashes=?, blocked=?, reason=?
                  WHERE attempt_id=?""", (json.dumps(row), json.dumps(hashes),
                                          blocked, reason, row["attempt_id"]))
    return row


def _read(out, row, hashes):
    def read(name):
        path = out / name
        _regular(path)
        raw = path.read_bytes()
        hashes[name] = sha256(raw).hexdigest()
        if name == "result.json":
            row["result_sha256"] = hashes[name]
        return fixed._json(raw.decode())

    fixed._plain(out)
    names = sorted(p.name for p in out.iterdir() if p.name.startswith("step-"))
    row["steps"] = []
    for i, name in enumerate(names, 1):
        _require(name == f"step-{i}.json" and i <= 3)
        row["steps"].append(read(name))
    manifest = read("manifest.json")
    if row["view"] == "T10":
        report = read("audit/report.json")
        result = read("result.json")
        _require(report == result and not names)
        return manifest, result
    result = read("result.json") if os.path.lexists(out / "result.json") else None
    return manifest, result


def _steps(steps, manifest, success):
    _require(1 <= len(steps) <= 3 and (success or len(steps) == 3))
    ids, containers = set(), set()
    for i, step in enumerate(steps, 1):
        key, status = step["attempt_id"], step["status"]
        _require(re.fullmatch("[a-f0-9]{32}", key) and key not in ids
                 and step["model"] == manifest["model"]
                 and step["prompt_sha256"] == manifest["prompt_sha256"]
                 and not step.get("cleanup_failed"))
        ids.add(key)
        if step["cleanup_required"] is False:
            _require(status == "startup_failed" and not step.get("container_id")
                     and (step["stage"] == "info" or step["error_class"] == "create_not_spawned"))
        else:
            cid = step["container_id"]
            _require(step["cleanup_required"] is True and step["cleanup_confirmed"] is True
                     and type(step.get("cleanup_code", 1)) is int
                     and step.get("cleanup_code", 1) == 1
                     and re.fullmatch("[a-f0-9]{64}", cid) and cid not in containers)
            containers.add(cid)
        code = step.get("exit_code")
        if success and i == len(steps):
            _require(status == "completed" and step["stage"] == "validation"
                     and step["error_class"] is None
                     and re.fullmatch("[a-f0-9]{64}", step["response_sha256"]))
        else:
            _require(status in ("timeout", "malformed", "abnormal_exit", "startup_failed")
                     and "response_sha256" not in step)
        if status == "startup_failed" and step["cleanup_required"]:
            _require(step.get("never_started") is True and step["exit_status"] == "created"
                     and code == 0 and step["error_class"] == "container_never_started")
        elif status == "timeout":
            _require(step["stage"] in ("start", "inspect", "result", "cleanup")
                     and (code is None or type(code) is int))
        elif status == "malformed":
            _require(step["stage"] == "validation")
        if status in ("completed", "malformed", "abnormal_exit"):
            _require(step["exit_status"] == "exited" and type(code) is int
                     and (1 <= code <= 255 and code not in (125, 126, 127)
                          if status == "abnormal_exit" else code == 0))


def _verify(out, plan, row, hashes, live, returned):
    manifest, result = _read(out, row, hashes)
    view = plan["view"]
    if view == "T10":
        fixed._exact(manifest, ("revision", "files"))
        files = manifest["files"]
        _require(result == returned and manifest["revision"] == plan["revision"]
                 and isinstance(files, dict) and files and all(
                     re.fullmatch(r"tests/mcp_[^/]*\.py", name)
                     and re.fullmatch("[a-f0-9]{64}", digest) for name, digest in files.items()))
        failed = bool(result["missing"]) or not result["execution_success"]
        fixed._verify_audit(result, plan["revision"], files, int(failed))
        return "fail" if failed else "pass"

    _, lines = fixed._inputs(plan, out / "sources")
    design = view == "D"
    conditions = fixed._DESIGN if design else fixed.pm_coverage.conditions(view)
    task = fixed._TASK if design else fixed._TASK + fixed._TEST_TASK
    prompt = json.dumps(dict(task=task, view=view, conditions=conditions, files=lines),
                        ensure_ascii=False, separators=(",", ":"))
    files = {v["path"]: v["sha256"] for v in plan["files"].values()}
    binding = dict(plan=plan, provenance=row["provenance"])
    _require(manifest == dict(**binding, conditions=conditions, files=files,
                              prompt_sha256=sha256(prompt.encode()).hexdigest(),
                              runner_sha256=sha256(Path(fixed.__file__).read_bytes()).hexdigest(),
                              **live))
    if live:
        _steps(row["steps"], manifest, result is not None)
        if result is None:
            return None
    else:
        _require(not row["steps"])
    candidate = result["candidate"]
    _require(result == returned == dict(**binding, candidate=candidate)
             and candidate["op"] == "finish"
             and set(candidate) <= {"op", "checks", "suggestions", "verdict"})
    evidence = {(name, n) for name, rows in lines.items()
                if design or name == plan["files"]["tests"]["path"]
                for n, line in enumerate(rows, 1) if line.strip()}
    fixed.pm_coverage._validate_suggestions(candidate.get("suggestions", []), conditions,
                                            evidence, lines)
    verdict = fixed.pm_coverage._finish(candidate, conditions, evidence)["verdict"]
    _require(candidate["verdict"] == verdict)
    return verdict


def _recover(state, db, job):
    _require(job is not None, "unknown attempt")
    row = json.loads(job["record"])
    if job["reason"] and (job["blocked"] or row["provenance"] == "unavailable"):
        return row
    hashes = {}
    out = state / job["attempt_id"]
    try:
        _read(out, dict(row), hashes)
        _require(hashes == json.loads(job["hashes"]))
        if row["view"] != "T10":
            fixed._inputs(json.loads(job["plan"]), out / "sources")
    except Exception:
        row.update(status="hold", verdict=None)
        return _save(db, row, json.loads(job["hashes"]), job["blocked"],
                     job["reason"] or "changed or missing evidence")
    return row


def recover(state: Path, attempt_id: str) -> dict:
    _token(attempt_id)
    with _store(state) as db:
        job = db.execute("SELECT * FROM jobs WHERE attempt_id=?", (attempt_id,)).fetchone()
        return _recover(state, db, job)


def incidents(state: Path) -> list[dict]:
    with _store(state) as db:
        return [dict(r) for r in db.execute(
            "SELECT attempt_id, reason FROM jobs WHERE reason IS NOT NULL ORDER BY rowid")]


def dispatch(state: Path, plan, root: Path, *, options=None, invoke=None,
             policy=None, environment=None) -> dict:
    fixed._exact(plan, "attempt_id project revision version view files".split())
    key = plan["attempt_id"]
    _token(key)
    fixed._revision(plan["revision"])
    audit = plan["view"] == "T10"
    if policy is not None:
        _require(not audit and invoke is None and pm_isolation.valid(policy))
    if audit:
        _require(plan["files"] == {} and options is None and invoke is None
                 and plan["version"] == "9.11" and isinstance(plan["project"], str)
                 and plan["project"].strip(), "invalid audit envelope")
    source = root.resolve()
    state_path = fixed._plain(state)
    _require(source != state_path and source not in state_path.parents
             and state_path not in source.parents, "overlapping state and input")
    encoded = json.dumps(plan, sort_keys=True)
    out = state / key
    with _store(state) as db:
        job = db.execute("SELECT * FROM jobs WHERE attempt_id=?", (key,)).fetchone()
        if job:
            _require(job["plan"] == encoded, "attempt plan changed")
            previous = json.loads(job["record"]).get("isolation")
            _require((previous is None) == (policy is None)
                     and (not previous or all(previous[k] == v for k, v in policy.items())),
                     "attempt isolation changed")
            return _recover(state, db, job)
        _require(not db.execute("SELECT 1 FROM jobs WHERE blocked").fetchone(), "slot held")
        _require(not os.path.lexists(fixed._plain(out)), "existing attempt output")
        live = {}
        record = None
        workspace = None
        if not audit:
            fixed._inputs(plan, root)
            if policy is not None:
                def podman_ready():
                    try:
                        fixed._live(options, plan, state_path / key)
                        if "executor_hidden" in policy["requires"]:
                            cli = options.cli_dir
                            if any(cli.is_relative_to(p) or p.is_relative_to(cli)
                                   or options.auth.resolve().is_relative_to(p)
                                   for p in (source, state_path)):
                                return False
                        return fixed.podman._rootless() is True
                    except Exception:
                        return False

                record = pm_isolation.decide(plan, policy, environment, podman_ready)
                if record["selected"] == "workspace":
                    workspace = environment, record
            if invoke is None and (not record or record["selected"] == "podman"):
                live = dict(model=getattr(options, "model", None), image=fixed.podman.IMAGE,
                            cli_sha256=fixed.podman.CLI_SHA)
        provenance = "deterministic" if audit else "live-podman" if live else "offline-injected"
        row = {k: plan[k] for k in ("attempt_id", "project", "revision", "view")}
        if record:
            row["isolation"] = record
            provenance = "live-" + record["selected"] if record["selected"] else "unavailable"
            if record["selected"]:
                record.update(exit="unknown", cleanup="unknown")
        row.update(status="hold", verdict=None, provenance=provenance, steps=[], result_sha256=None)
        db.execute("INSERT INTO jobs(attempt_id,plan,record) VALUES(?,?,?)",
                   (key, encoded, json.dumps(row)))
        if record and not record["selected"]:
            return _save(db, row, {}, False, "isolation requirements unmet")
        returned = None
        try:
            if audit:
                returned = fixed.run_t10(root, plan["revision"], out)
            elif workspace:
                record.update(exit="not started", cleanup="not required")
                returned = fixed.execute(plan, root, out, workspace=workspace)
            elif live:
                token = fixed.podman._formal_state.set(state_path)
                try:
                    returned = fixed.execute(plan, root, out, options=options, invoke=invoke)
                finally:
                    fixed.podman._formal_state.reset(token)
            else:
                returned = fixed.execute(plan, root, out, options=options, invoke=invoke)
        except Exception:
            pass  # Persist failed steps, never exception text or invocation options.
        hashes = {}
        try:
            verdict = _verify(out, json.loads(encoded), row, hashes, live, returned)
            if workspace:
                _require(record["exit"] == 0 and record["cleanup"] == "removed"
                         and record["collection"] == "read")
        except Exception:
            blocked = bool(live or workspace and (record["exit"] == "unknown"
                           or record["cleanup"] == "pending"))
            return _save(db, row, hashes, blocked, "execution or evidence verification failed")
        if verdict is None:
            return _save(db, row, hashes, False, "review retries exhausted")
        row.update(status="completed", verdict=verdict)
        return _save(db, row, hashes, False, None)
