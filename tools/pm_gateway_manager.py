"""Private management host for the Desktop Gateway. See pm_skill_dispatch.md."""

from contextlib import closing, contextmanager
from copy import deepcopy
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import threading
import time
from types import SimpleNamespace
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path[:0] = [str(ROOT), str(ROOT / "packages/xrefkit-skills-project-management/src")]

from tools import pm_chat as chat, pm_fixed_review as fixed, pm_formal_runner as formal
from tools import pm_gateway as gateway, pm_gateway_auto as auto, pm_gateway_work as work
from tools import pm_runner_entry as entry, pm_isolation, pm_review_cleanup
from tools.pm_chat import _require as require
from xrefkit_skills_project_management import desktop_continuity as desktop, process


@contextmanager
def _journal(home):
    chat._directory(home, private=True)
    path = home / ".management.sqlite3"
    _database_files(path)
    with closing(sqlite3.connect(path, timeout=15)) as db, db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA synchronous=EXTRA")
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS claims(
            id TEXT PRIMARY KEY, run TEXT UNIQUE NOT NULL, session TEXT, turn TEXT,
            binding TEXT NOT NULL, ticket TEXT, summary TEXT, UNIQUE(session,turn))""")
        db.execute("""CREATE TABLE IF NOT EXISTS projects(
            case_id TEXT PRIMARY KEY, logical TEXT NOT NULL, native TEXT UNIQUE NOT NULL)""")
        yield db


def _database_files(path):
    for suffix in ("", "-journal", "-wal", "-shm"):
        try:
            chat._file(path.with_name(path.name + suffix))
        except FileNotFoundError:
            pass


def _canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _grants(home):
    chat._directory(home, private=True)
    path = home / "management.json"
    chat._file(path)
    policy = fixed._json(path.read_text(encoding="utf-8"))
    fixed._exact(policy, ["grants"])
    require(type(policy["grants"]) is list)
    grants = {}
    for g in policy["grants"]:
        fields = "id session after action case project repo revision rules_sha256 expires enabled plan"
        if g["action"] in ("new", "continue"):
            fields += " turn prompt_sha256"
            require(type(g["turn"]) is str and g["turn"].strip()
                    and re.fullmatch("[a-f0-9]{64}", g["prompt_sha256"]))
        else:
            require(g["action"] in gateway._REVIEW_ROUTES)
        fixed._exact(g, fields.split())
        require(chat._uuid(g["id"]) not in grants)
        chat._uuid(g["session"])
        if g["action"] == "continue":
            chat._uuid(g["case"])
        else:
            require(g["case"] == "")
        fixed._revision(g["revision"])
        require(type(g["after"]) is int and g["after"] >= 0 and type(g["enabled"]) is bool
                and re.fullmatch("[a-f0-9]{64}", g["rules_sha256"])
                and type(g["expires"]) in (int, float) and 0 < g["expires"] < float("inf")
                and fixed._TOKEN.fullmatch(g["project"]) and not g["project"].endswith(".")
                and type(g["repo"]) is str and Path(g["repo"]).is_absolute()
                and type(g["plan"]) is dict)
        grants[g["id"]] = g
    return grants


def _target(db, grant):
    """Match in submission order, even if an earlier matching receipt was consumed."""
    if not grant["enabled"] or grant["expires"] <= time.time():
        return None
    rows = db.execute("""SELECT turn_id,decision,result FROM turns
                         WHERE session_id=? AND rowid>? ORDER BY rowid""",
                      (grant["session"], grant["after"]))
    for turn, decision, result in rows:
        if decision is None:
            return None  # An earlier turn can still become the next matching request.
        if json.loads(decision)["action"] != grant["action"]:
            continue
        if "turn" in grant:
            if not result:
                return None
            reply = json.loads(result)
            if reply["status"] != "routed" or (grant["case"] and reply["case"] != grant["case"]):
                continue
        return grant["session"], turn


def _targets(home):
    matches = {}
    with gateway._transaction(home) as db:
        for grant in _grants(home).values():
            key = _target(db, grant)
            if key:
                matches.setdefault(key, []).append(grant)
    return {key: values[0] for key, values in matches.items() if len(values) == 1}


def _environment(home):
    path = home / "isolation.json"
    try:
        chat._file(path)
        return fixed._json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None  # The runner records unavailable settings as a hold.


def _order(grant, response, state):
    view, project = response["view"], response["run"]
    plan = grant["plan"]
    options = None
    files = {}
    attempt = "audit-" + project
    conditions = {"T10": "collection"}
    if view == "D":
        isolated = "isolation" in plan
        fixed._exact(plan, ("files", "options", "isolation") if isolated else ("files", "options"))
        files, settings = plan["files"], plan["options"]
        fixed._exact(files, fixed._DESIGN_ROLES)
        repo = Path(grant["repo"])
        if settings is not None or not isolated:
            fixed._exact(settings, ("model", "root", "probe", "auth", "cli_dir"))
            require(settings["probe"] is False and fixed._TOKEN.fullmatch(settings["model"]))
            fixed._check_names([settings["root"]])
            auth, cli = Path(settings["auth"]), Path(settings["cli_dir"])
            chat._directory(auth.parent)
            chat._file(auth)
            chat._directory(cli / "bin")
            chat._file(cli / "bin/codex")
            require(not auth.is_relative_to(repo) and not cli.is_relative_to(repo)
                    and not repo.is_relative_to(cli) and not state.is_relative_to(cli))
            options = SimpleNamespace(model=settings["model"], root=settings["root"], probe=False,
                                      cli_dir=cli, auth=auth, output=state / attempt, test_id=view,
                                      revision=grant["revision"], project=project)
        conditions = fixed._DESIGN
        for item in files.values():
            fixed._exact(item, ("path", "sha256"))
            data = work.blob(repo, grant["revision"], item["path"])
            require(work.digest(data) == item["sha256"])
    else:
        fixed._exact(plan, ())
    artifacts = {role: dict(item, id=role, version=grant["revision"],
                            stage="submitted" if role == "design" else "approved")
                 for role, item in files.items()}
    order = dict(plan=dict(project=project, revision=grant["revision"], attempt_id=attempt,
                           version="9.11", view=view, files=files),
                 artifacts=artifacts, expires_at=grant["expires"], runner="pm_fixed_review",
                 checklist_sha256=work.digest(_canonical(conditions).encode()))
    if "isolation" in plan:
        order["isolation"] = deepcopy(plan["isolation"])
    entry._validate(order, Path(grant["repo"]), options, None)
    return order, options


# The fixed runner constructs its own child environment. Narrow only this
# transport's factory calls, without clearing process-wide os.environ.
_audit_lock = threading.Lock()


@contextmanager
def _audit_environment(home, repo):
    with _audit_lock:
        original = fixed._audit_env
        owner = threading.get_ident()

        def environment():
            if owner != threading.get_ident():
                return original()
            env = work.environment()
            base = str(work.temp_root(home, repo))
            env.update(TEMP=base, TMP=base, TMPDIR=base)
            return env

        fixed._audit_env = environment
        try:
            yield
        finally:
            fixed._audit_env = original


class Assignment:
    def __init__(self, home, key, grant, run=None):
        self.home, self.key, self.grant = home, key, grant
        self.repo = Path(grant["repo"])
        self.state = home / "runner"
        self.case = None
        self.ticket = None
        self.snapshot = None
        self.isolation = None
        with gateway._transaction(home) as db:
            if "turn" in grant:
                body, decision, response, receipt = gateway._case_receipt(db, key)
                require(decision["classification"] == "PM_REQUIRED" and key[1] == grant["turn"]
                        and work.digest(body.encode()) == grant["prompt_sha256"])
                self.case = response["case"]
                self.run = run or str(uuid4())
            else:
                response, _, _, receipt, body, semantic = gateway._receipt(db, key, True)
                require(semantic and (response["skill"], response["view"]) ==
                        gateway._REVIEW_ROUTES[grant["action"]])
                self.run = response["run"]
        self.body, self.response, self.receipt = body, response, receipt
        self.binding = gateway._digest(_canonical(grant), receipt, self.run)

    def check(self, *, preflight=False):
        g, home = self.grant, self.home
        repo, revision, rights, raw = chat._policy(home, self.key[0])
        require(str(repo) == g["repo"] and revision == g["revision"])
        if g["action"] == "review_collection" or g["plan"].get("kind") in ("test", "edit_test"):
            work.temp_root(home, repo)
        work.checkout(repo, revision)
        chat._directory(home / "pm", private=True)
        if os.path.lexists(home / "pm/work"):
            chat._directory(home / "pm/work")
        rules = home / "pm/rules.txt"
        chat._file(rules)
        require(work.digest(rules.read_bytes()) == g["rules_sha256"])
        if self.case:
            with chat._state(home) as db:
                require(self.case in chat._linked(db, self.key[0], repo, revision, rights))
                owner, scope = db.execute("SELECT owner,scope FROM cases WHERE id=?",
                                          (self.case,)).fetchone()
                require(scope == self.response["scope"] and
                        (g["action"] != "new" or owner == self.key[0]))
            data = work.validate(home, g, self.body, preflight=preflight)
            if g["plan"]["kind"] == "investigate":
                current = [metadata for metadata, _ in data]
                require(self.snapshot is None or self.snapshot == current)
                self.snapshot = current
        else:
            order, _ = _order(g, self.response, self.state)
            if "isolation" in order and self.isolation is None:
                self.isolation = pm_isolation.evidence(order["plan"], order["isolation"],
                                                        "no confirmed runner outcome")
        chat._unchanged(home, raw)
        with gateway._transaction(home) as db:
            if self.case:
                require(gateway._case_receipt(db, self.key)[3] == self.receipt)
            else:
                require(gateway._receipt(db, self.key, True)[3] == self.receipt)
        require(_canonical(_targets(home).get(self.key)) == _canonical(g))
        return True

    def claim(self):
        with _journal(self.home) as db:
            if db.execute("SELECT 1 FROM claims WHERE id=? OR run=? OR (session=? AND turn=?)",
                          (self.grant["id"], self.run, *self.key)).fetchone():
                return False
            db.execute("INSERT INTO claims(id,run,session,turn,binding) VALUES(?,?,?,?,?)",
                       (self.grant["id"], self.run, *self.key, self.binding))
            return True

    def submit(self):
        g = self.grant
        self.check()
        with _journal(self.home) as db:
            project = None
            if self.case:
                previous = db.execute("SELECT logical,native FROM projects WHERE case_id=?",
                                      (self.case,)).fetchone()
                if previous:
                    require(g["action"] == "continue" and previous[0] == g["project"])
                    project = previous[1]
                else:
                    db.execute("INSERT INTO projects VALUES(?,?,?)",
                               (self.case, g["project"], self.run))
            route = dict(action="extend", index=0) if project else dict(action="new", index=None)
            task = g["plan"]["kind"] if self.case else self.response["view"]
            # Only typed host routing reaches continuity's routing parser.
            self.ticket = desktop.submit(
                self.home / "pm", db, session=self.key[0], run=self.run, pm_ref=g["id"],
                prompt="", scope=f"{g['project']} {task} {g['revision']}", project_id=project,
                rules_ref="rules.txt", rules_sha256=g["rules_sha256"],
                ask=lambda _: json.dumps(route))
            require(self.ticket["project"] == (project or self.run))
            require(db.execute("UPDATE claims SET ticket=? WHERE run=? AND ticket IS NULL",
                               (_canonical(self.ticket), self.run)).rowcount == 1)
        self.active()

    def active(self):
        desktop.active(self.home / "pm", self.ticket)
        return self.check()

    def check_snapshot(self, evidence):
        if self.grant["plan"]["kind"] == "investigate":
            require(evidence["revision"] == self.grant["revision"])
            recorded = [{key: row[key] for key in ("path", "blob", "sha256", "changed")}
                        for row in evidence["files"]]
            require(recorded == self.snapshot)

    def policy(self, sid, turn, body, response):
        return ((sid, turn) == self.key and body == self.body and response == self.response
                and self.check())

    def prepare(self, sid, turn, body, response):
        require(self.policy(sid, turn, body, response))
        order, _ = _order(self.grant, response, self.state)
        self.submit()
        return dict(ticket=deepcopy(self.ticket), order=deepcopy(order),
                    state=self.state, workspace=self.repo)

    def permission(self, sid, turn, ticket, skill, view, order):
        expected, _ = _order(self.grant, self.response, self.state)
        return ((sid, turn) == self.key and ticket == self.ticket and
                (skill, view) == (self.response["skill"], self.response["view"]) and
                _canonical(order) == _canonical(expected) and self.active())

    def transport(self, state, order, root, *, authorize, options=None):
        expected, settings = _order(self.grant, self.response, self.state)
        require(state == self.state and root == self.repo and order == expected)
        if "isolation" in order:
            environment = _environment(self.home)

            def approved(candidate):
                return authorize(candidate) is True and _environment(self.home) == environment

            result = entry.execute(state, order, root, authorize=approved, options=settings,
                                   environment=environment)
            self.isolation = result["isolation"]
            return result
        if settings is not None:
            return entry.execute(state, order, root, authorize=authorize, options=settings)
        with _audit_environment(self.home, root):
            return entry.execute(state, order, root, authorize=authorize)

    def execute(self):
        if not self.case:
            waiting = auto._waiting(self.home, self.key)
            require(waiting[2] == self.receipt)
            summary = auto._consume(self.home, self.key, waiting, self.policy, self.prepare,
                                    self.permission, self.transport)
            if self.isolation:
                summary["isolation"] = self.isolation
            return summary
        self.submit()
        verdict, evidence = work.execute(self.home, self.grant, self.body, self.active)
        require(verdict in ("pass", "fail") and evidence and self.active())
        self.check_snapshot(evidence)
        summary = dict(run=self.run, status="completed", verdict=verdict, evidence=evidence)
        desktop.finish(self.home / "pm", self.ticket, self.reference(summary),
                       blocked=None if verdict == "pass" else "Selected tests failed")
        return summary

    def reference(self, summary):
        if self.case:
            return f"work/{self.run}/{gateway._digest(_canonical(summary))}"
        return "{skill}/{view}/audit-{run}/{verdict}".format(**summary)

    def verify(self, summary):
        require(summary["run"] == self.run and summary["status"] == "completed"
                and summary["verdict"] in ("pass", "fail"))
        ticket = self.ticket
        require(ticket["run"] == self.run and ticket["pm"] == self.grant["id"]
                and ticket["rules_sha256"] == self.grant["rules_sha256"])
        root = self.home / "pm/work" / ("desktop-pm-" + chat._uuid(ticket["project"]))
        chat._directory(root)
        for file in ("process-history.json", "gantt-history.json"):
            chat._file(root / file)
        current = process.current(root)
        claim = current["executions"].get(ticket["dispatch"])
        if self.case and claim is None:
            # An extension advances the plan and removes old tasks from current().
            claim = process._replay(process._events(root))[3][ticket["dispatch"]]
        require(claim["plan_hash"] == ticket["plan"] and claim["task"] == ticket["task"]
                and claim["status"] == ("done" if summary["verdict"] == "pass" else "blocked")
                and claim["evidence_refs"] == [self.reference(summary)])
        if self.case:
            with _journal(self.home) as db:
                require(db.execute("SELECT logical,native FROM projects WHERE case_id=?",
                                   (self.case,)).fetchone() == (self.grant["project"], ticket["project"]))
            work.verify_output(self.home, self.grant["plan"])
        else:
            with gateway._transaction(self.home) as db:
                response, state, raw, receipt, _, _ = gateway._receipt(db, self.key)
                require(state == "done" and json.loads(raw) == ticket and self.receipt == receipt
                        and summary["dispatch"] == ticket["dispatch"]
                        and summary["skill"] == response["skill"] and summary["view"] == response["view"])
            order, options = _order(self.grant, response, self.state)
            mode = entry._validate(order, self.repo, options, None)
            attempt = order["plan"]["attempt_id"]
            chat._directory(self.state, private=True)
            path = self.state / ".orders"
            _database_files(path)
            chat._file(path)
            with closing(sqlite3.connect(path)) as db:
                require(db.execute("SELECT frozen,mode,denied FROM orders WHERE id=?", (attempt,)
                                   ).fetchone() == (json.dumps(order, sort_keys=True), mode, 0))
            recovered = formal.recover(self.state, attempt)
            if "isolation" in order:
                require(recovered["isolation"] == summary["isolation"]
                        and entry._bound(order, summary["isolation"], recovered["provenance"])
                        and pm_isolation.permits(order["isolation"], _environment(self.home),
                                                 recovered["isolation"]["selected"]))
                mode = recovered["provenance"]
            require(recovered["status"] == "completed" and recovered["verdict"] == summary["verdict"]
                    and recovered["provenance"] == mode and recovered["result_sha256"]
                    and all(recovered[k] == order["plan"][k]
                            for k in ("attempt_id", "revision", "project", "view")))
        self.check()
        if self.case:
            self.check_snapshot(summary["evidence"])


def _hold(run, isolation=None):
    row = dict(run=run, status="hold", verdict=None)
    if isolation:
        row["isolation"] = deepcopy(isolation)
        reasons = row["isolation"]["reasons"]
        if "managed publication withheld" not in reasons:
            reasons.append("managed publication withheld")
    return row


def once(home):
    """Claim each approved receipt durably before any native assignment or work."""
    home = Path(home)
    results = []
    try:
        chat._directory(home, private=True)
        if not pm_review_cleanup.recover(home / "runner"):
            return results
        targets = _targets(home)
    except Exception:
        return results
    for key, grant in targets.items():
        try:
            if results and not pm_review_cleanup.recover(home / "runner"):
                break
            with _journal(home) as db:
                if db.execute("SELECT 1 FROM claims WHERE id=? OR (session=? AND turn=?)",
                              (grant["id"], *key)).fetchone():
                    continue
            job = Assignment(home, key, grant)
            job.check(preflight=True)
            if not job.claim():
                continue
        except Exception:
            continue
        try:
            summary = job.execute()
            job.verify(summary)
        except Exception:
            summary = _hold(job.run, job.isolation)
        try:
            with _journal(home) as db:
                require(db.execute("""UPDATE claims SET summary=?
                    WHERE run=? AND binding=? AND summary IS NULL""",
                    (_canonical(summary), job.run, job.binding)).rowcount == 1)
        except Exception:
            summary = _hold(job.run, job.isolation)
        results.append(summary)
    return results


def status(home, run):
    """Recover only previously published results, never a runner-only outcome."""
    home = Path(home)
    isolation = None
    try:
        chat._uuid(run)
        with _journal(home) as db:
            row = db.execute("SELECT id,session,turn,binding,ticket,summary FROM claims WHERE run=?",
                             (run,)).fetchone()
        if not row:
            return None
        identifier, sid, turn, binding, ticket, raw = row
        summary = json.loads(raw) if raw else {}
        isolation = summary.get("isolation")
        if summary.get("status") != "completed":
            return _hold(run, isolation)
        grant = _grants(home).get(identifier)
        if (not grant or not grant["enabled"] or grant["expires"] <= time.time()
                or _targets(home).get((sid, turn)) != grant):
            # Observed revocation is terminal even if the file is later restored.
            with _journal(home) as db:
                db.execute("UPDATE claims SET summary=? WHERE run=? AND summary=?",
                           (_canonical(_hold(run, isolation)), run, raw))
            return _hold(run, isolation)
        job = Assignment(home, (sid, turn), grant, run)
        require(job.run == run and job.binding == binding)
        job.ticket = json.loads(ticket)
        job.verify(summary)
        return summary
    except Exception:
        return _hold(run, isolation)


def result(home, identifier):
    """Resolve an existing claim without submitting or consuming any work."""
    try:
        chat._uuid(identifier)
        with _journal(Path(home)) as db:
            row = db.execute("SELECT run FROM claims WHERE id=?", (identifier,)).fetchone()
        if row:
            return status(home, chat._uuid(row[0]))
    except Exception:
        return None


def serve(home, stop):
    while not stop.is_set():
        once(home)
        if stop.wait(0.5):
            break


class _Stop:
    def __init__(self, home):
        self.path = home / ".management.stop"

    def is_set(self):
        return os.path.lexists(self.path)

    def wait(self, seconds):
        time.sleep(seconds)
        return self.is_set()


def main(args):
    if (len(args) not in (2, 3) or not Path(args[0]).is_absolute()
            or args[1] not in ("once", "serve", "stop", "status", "result")
            or (args[1] in ("status", "result")) != (len(args) == 3)):
        raise SystemExit("expected ABS_HOME once|serve|stop|status RUN|result GRANT_UUID")
    home, command = Path(args[0]), args[1]
    chat._directory(home, private=True)
    stop = _Stop(home)
    if command == "serve":
        if stop.is_set():
            chat._file(stop.path)
            stop.path.unlink()
        serve(home, stop)
    elif command == "stop":
        if not stop.is_set():
            stop.path.touch(mode=0o600, exist_ok=False)
    elif command == "result":
        print(json.dumps(result(home, args[2])))
    else:
        print(json.dumps(once(home) if command == "once" else status(home, args[2])))


if __name__ == "__main__":
    main(sys.argv[1:])
