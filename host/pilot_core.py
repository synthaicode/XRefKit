"""Single-use, offline README investigation for a trusted standalone checkout."""
from contextlib import closing
from dataclasses import asdict
import json
from pathlib import Path
import re
import sqlite3
from uuid import UUID, uuid4

import execution
import investigation
import report_bridge
from report_bridge import digest
from xrefkit_skills_project_management import managed


SCOPE = "pilot-readme"
ASK = "README.md の版と構造を調査してください"
GUIDE = f"新規の調査依頼を入力してください。例「{ASK}」"
PACKAGE = Path(managed.__file__).resolve().parent


def _check(ok):
    if not ok:
        raise ValueError("invalid pilot state")


def _open(path, mode="ro"):
    _check(path.resolve(strict=True) == path and path.stat().st_nlink == 1)
    return closing(sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True, timeout=12))


def _supported(prompt):
    try:
        return type(prompt) is str and investigation.select(prompt) == ("README.md",)
    except Exception:  # The selector rejects duplicate paths by raising.
        return False


class Pilot:
    def __init__(self, repo: Path, state: Path, session: str):
        self.ready = False
        try:
            self.repo = repo.resolve(strict=True)
            self.state = state.resolve(strict=True)
            _check(self.repo != self.state and self.repo.parent == self.state.parent)
            _check(str(UUID(session, version=4)) == session)
            self.sid = session
            self.control = self.state / "pilot.sqlite"
            self.stop = self.state / "STOP"
            self.base = self.state / "private"
            self.queue = self.base / "queue.sqlite"
            self.reports = self.base / "reports.sqlite"
            self.registry = self.state / "registry.sqlite"
            self.inventory = self.state / "inventory.json"
            self.ledger = self.state / "ledger.sqlite"
            if not any(self.state.iterdir()):
                self.control.touch(exist_ok=False)
                with _open(self.control, "rw") as db, db:
                    db.execute("CREATE TABLE pilot(owner, root, pins, phase, receipt)")
                    db.execute("INSERT INTO pilot VALUES(?,?,?,'idle',NULL)",
                               (session, str(self.repo), json.dumps(self._snapshot())))
            self.ready = True
        except Exception:
            # An incomplete initialization must never provision a replacement.
            return

    def _snapshot(self):
        _check(not self.stop.exists() and not self.stop.is_symlink())
        head = investigation.git(self.repo, "rev-parse", "--verify", "HEAD").decode().strip()
        _check(re.fullmatch(r"[0-9a-f]{40,64}", head))
        sample = investigation.sample(self.repo, head, "README.md", None)
        _check(sample["comparison"] == "identical")
        _check(not self.stop.exists() and not self.stop.is_symlink())
        return [head, sample["sha256"]]

    def _startup(self, *, provision=False):
        service = managed.Managed(
            self.repo, managed.SQLiteWitness(self.state / "witness.sqlite"), None,
            anchor=managed.RecoveryAnchor(self.state / "anchor.sqlite"))
        name = str(self.repo)
        if provision:
            self.ledger.touch(exist_ok=False)
            with _open(self.ledger, "rw") as db:
                service.provision(db, name)
                identity, = db.execute("SELECT token FROM pm_reservation_identity").fetchone()
            with self.inventory.open("x", encoding="utf-8") as stream:
                json.dump(dict(package_dir=str(PACKAGE), roots=[name], repo=name,
                               database=str(self.ledger), identity=identity,
                               sha256=execution._digest(PACKAGE)), stream)

        def witness(root, repo, database, identity):
            _check((root, repo, database) == (self.repo, name, self.ledger))
            with _open(database) as db:
                service.validate(db, repo)
                return service._pair(db)[1:] == (0, identity)

        host = execution.Host(self.inventory, witness=witness, registry=self.registry)
        return host, host.startup(PACKAGE, self.repo, name, self.ledger)

    def _run(self, prompt, pins):
        def current():
            _check(self._snapshot() == pins)

        _check(set(self.state.iterdir()) == {self.control})
        self.base.mkdir()
        host, binding = self._startup(provision=True)
        turn, project, run, pm = (str(uuid4()) for _ in range(4))
        data = dict(project=project, ref=dict(run=run, pm=pm), scope=SCOPE, prompt=prompt)
        self.queue.touch(exist_ok=False)
        with _open(self.queue, "rw") as db, db:
            db.execute("""CREATE TABLE jobs(sid, turn TEXT PRIMARY KEY, ticket, payload,
                                            state, result, read_token)""")
            db.execute("CREATE TABLE job_bindings(turn TEXT PRIMARY KEY, fingerprint)")
            host.enroll_queue(db, binding)
            current()
            a = report_bridge.issue(self.repo, self.base, self.sid, turn, **data)
            ticket = json.dumps(asdict(a), default=str, sort_keys=True)
            payload = json.dumps(data)
            job = (self.sid, turn, ticket, payload)
            fingerprint = digest(json.dumps(job).encode())
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT INTO jobs VALUES(?,?,?,?,'ready',NULL,NULL)", job)
            db.execute("INSERT INTO job_bindings VALUES(?,?)", (turn, fingerprint))
            host.enqueue(db, turn, binding)

        def read():
            return report_bridge.investigate(self.repo, self.base, self.stop, self.sid,
                                             turn, a.token, data)

        host.expect(turn, binding, fingerprint, current)
        with _open(self.queue, "rw") as db:
            result = host.dispatch(db, turn, read)
            _check(result["status"] == "done")
            with db:
                changed = db.execute("""UPDATE jobs SET state='done', result=?
                                        WHERE turn=? AND state='claimed'""",
                                     (result["sha256"], turn))
                _check(changed.rowcount == 1)
        return [fingerprint, result["sha256"], self._seal()]

    def _seal(self):
        # These stores are immutable after the sole dispatch closes its connections.
        paths = (self.inventory, self.registry, self.queue, self.reports,
                 self.base / ".managed-required")
        return [digest(path.read_bytes()) for path in paths]

    def _publish(self, pins, receipt):
        fingerprint, expected, seal = receipt
        _check(self._seal() == seal)
        host, binding = self._startup()
        with _open(self.queue, "rw") as db:
            db.execute("BEGIN IMMEDIATE")
            host.verify_queue(db, binding)
            (job,) = db.execute("""SELECT sid,turn,ticket,payload FROM jobs
                                  JOIN job_bindings USING(turn)
                                  WHERE state='done' AND fingerprint=? AND result=?""",
                                (fingerprint, expected))
            sid, turn, ticket, payload = job
            _check(sid == self.sid and digest(json.dumps(job).encode()) == fingerprint)
        a, data = json.loads(ticket), json.loads(payload)
        with _open(self.reports) as db:
            (row,) = db.execute("""SELECT binding,evidence FROM desktop_reads
                                  WHERE claimed=1 AND known=1 AND token=?""", (a["token"],))
        _check(json.loads(row[0]) == a and a["session"] == sid
               and a["repository"] == str(self.repo) and a["project"] == data["project"]
               and a["scope"] == data["scope"] == SCOPE
               and a["item"] == "ordinary" and a["attempt"] == 1)
        evidence = json.loads(row[1])
        report = evidence["report"]
        encoded = json.dumps(report, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        _check(expected == evidence["sha256"] == digest(encoded.encode()))
        _check(sid not in encoded and a["token"] not in encoded)
        # README headings are the only free-form file content in a sealed report.
        for _, heading in report["files"][0]["outline"]:
            _check(not re.search(r"[A-Za-z]:[\\/]|\\\\|(?:^|\s)/|\.\.[\\/]", heading))
        identity = {k: a[k] for k in ("project", "question", "revision", "item", "attempt")}
        _check(report["assignment"] == dict(identity, **data["ref"])
               and report["request_sha256"] == digest(data["prompt"].encode())
               and report["revision"] == pins[0])
        file, = report["files"]
        _check(file["path"] == "README.md" and file["comparison"] == "identical"
               and file["sha256"] == pins[1] and self._snapshot() == pins)
        return dict(status="done", message="README.md の調査が完了しました。",
                    project=a["project"], report=report, sha256=expected)

    def _access(self, submit, prompt=None):
        stopped = dict(status="stopped", message="調査を停止しました。")
        if not self.ready:
            return stopped
        try:
            with _open(self.control, "rw") as db, db:
                db.execute("BEGIN IMMEDIATE")
                (row,) = db.execute("SELECT owner,root,pins,phase,receipt FROM pilot")
                owner, root, raw, phase, receipt = row
                if owner != self.sid or phase in ("accepted", "stopped"):
                    return stopped
                try:
                    pins = json.loads(raw)
                    _check(root == str(self.repo) and pins == self._snapshot())
                    if phase == "done":
                        result = self._publish(pins, json.loads(receipt))
                        if submit and not _supported(prompt):
                            return dict(status="hold", message=GUIDE)
                        return result
                    _check(phase == "idle" and receipt is None)
                    if not submit or not _supported(prompt):
                        return dict(status="hold" if submit else "idle",
                                    message=GUIDE if submit else "ご依頼内容を入力してください。")
                    # Commit before issuing anything. Only this call can finish the turn.
                    db.execute("UPDATE pilot SET phase='accepted'")
                    db.commit()
                    receipt = self._run(prompt, pins)
                    db.execute("BEGIN IMMEDIATE")
                    result = self._publish(pins, receipt)
                    changed = db.execute("""UPDATE pilot SET phase='done', receipt=?
                                            WHERE phase='accepted' AND owner=?""",
                                         (json.dumps(receipt), owner))
                    _check(changed.rowcount == 1)
                    return result
                except Exception:
                    db.execute("UPDATE pilot SET phase='stopped'")
                    return stopped
        except Exception:
            return stopped

    def status(self) -> dict:
        return self._access(False)

    def submit(self, prompt: str) -> dict:
        return self._access(True, prompt)
