"""One authenticated Desktop question per turn, with no execution capability."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
import sqlite3
import time

from pm_dispatch import require
from project_route import cases, key
from xrefkit_skills_project_management.desktop_intake import (
    Assignment, Candidate, Context, DesktopIntake, Report, TrustedStore,
)
import investigation
import w0_assignment as w0


def digest(data):
    return hashlib.sha256(data).hexdigest()


class Clock:
    @staticmethod
    def now():
        return time.time()


class Reader:
    current_policy = None

    def __init__(self, repo, base, sid, turn, project, ref, scope, prompt):
        self.context = Context(repo, str(repo), str(base), 'desktop', key(sid))
        self.turn = key(turn)
        self.project = key(project)
        self.run = key(ref['run'])
        self.pm = key(ref['pm'])
        self.scope = scope
        self.prompt = prompt
        self.request_hash = digest(prompt.encode())
        self.allowed_projects = frozenset((project,))
        if project == w0.PROJECT:
            require(self.run != project and w0.requested(prompt), 'invalid W0 request')
            self.item = 'w0'
        else:
            require(investigation.select(prompt), 'unsupported investigation')
            self.item = 'ordinary'
        self.required_items = (self.item,)
        self.information = digest(json.dumps([
            sid, turn, project, self.run, self.pm, scope, self.item, self.request_hash
        ]).encode())

    def assignment_current(self, assignment):
        return (assignment == self.expected and assignment.project == self.project
                and assignment.scope == self.scope and assignment.item == self.item
                and assignment.attempt == 1)

    def permit_read(self, assignment):
        return not self.stop.exists() and Clock.now() < assignment.expires_at

    def read(self, assignment, deadline):
        def check():
            require(self.assignment_current(assignment) and self.permit_read(assignment),
                    'paused or stale investigation')
            if Clock.now() >= deadline:
                raise TimeoutError('investigation expired')

        check()
        identity = dict(project=self.project, run=self.run, pm=self.pm,
                        question=assignment.question, revision=assignment.revision,
                        item=self.item, attempt=assignment.attempt)
        reader = w0.investigate_w0 if self.item == 'w0' else investigation.investigate
        result = reader(self.context.repository, identity.copy(), self.prompt, check)
        check()
        report = result['report']
        require(report['assignment'] == identity and report['request_sha256'] == self.request_hash,
                'unbound evidence')
        if self.item == 'w0':
            folder = w0.HERE / 'w0-reports' / self.run
            raw = w0.read(folder / 'evidence.json', 32 * 1024 * 1024)
            first = w0.read(folder / 'first-report.md', 32 * 1024 * 1024)
            record = json.loads(raw)
            hashes = {'evidence.json': digest(raw), 'first-report.md': digest(first)}
            require(record['assignment'] == identity and record['request_sha256'] == self.request_hash
                    and report['files'] == hashes and report['first_report'].encode() == first
                    and report['approval'] is False and report['tests'] == record['tests']['status'],
                    'invalid W0 evidence')
            encoded = json.dumps(hashes, sort_keys=True).encode()
        else:
            encoded = json.dumps(report, sort_keys=True, ensure_ascii=False,
                                 separators=(',', ':')).encode()
        require(result['sha256'] == digest(encoded), 'invalid report digest')
        evidence = json.dumps(result, ensure_ascii=False, allow_nan=False)
        check()
        return Report(assignment, evidence, Clock.now())


def confirm_resume(repo, base, sid, turn, project, selected=None):
    """Trusted UI supplies an authenticated turn and optionally (question, revision).

    Reload session access even when the UI previously displayed this project.
    DesktopIntake checks the current head and reader context in its transaction.
    """
    unavailable = dict(status='unavailable')
    queue = base / 'queue.sqlite'
    reports = base / 'reports.sqlite'
    if project == w0.PROJECT or not queue.is_file() or not reports.is_file():
        return unavailable
    with closing(sqlite3.connect(queue, timeout=12)) as db:
        allowed = frozenset(item['id'] for item in cases(db, repo, key(sid)))
    if project not in allowed:
        return unavailable
    reader = SimpleNamespace(context=Context(repo, str(repo), str(base), 'desktop', sid),
                             allowed_projects=frozenset((key(project),)))
    with closing(sqlite3.connect(reports, timeout=12)) as db:
        intake = DesktopIntake(reader, TrustedStore(db), Clock())
        return intake.confirm_resume(key(turn), project, selected)


def issue(repo, base, sid, turn, project, ref, scope, prompt):
    host = Reader(repo, base, sid, turn, project, ref, scope, prompt)
    # DesktopIntake owns its transactions independently of queue admission.
    with closing(sqlite3.connect(base / 'reports.sqlite', timeout=12)) as db:
        intake = DesktopIntake(host, TrustedStore(db), Clock())
        candidate = Candidate(turn, 'new', project, None, 0, goal=prompt)
        result, = intake.receive(turn, (candidate,), selected=None)
        rev = result.revision
        require(result.status == 'created' and rev is not None and rev.project == project
                and rev.label == 'investigate', 'question unavailable')
        return intake.issue((rev.question, rev.version), scope, host.item, host.information)


def investigate(repo, base, stop, sid, turn, token, data):
    host = Reader(repo, base, sid, turn, data['project'], data['ref'], data['scope'], data['prompt'])
    host.stop = stop
    with closing(sqlite3.connect(base / 'reports.sqlite', timeout=12)) as db:
        store = TrustedStore(db)
        row = db.execute("""SELECT binding FROM desktop_reads
                            WHERE token=? AND information=? AND claimed=0""",
                         (token, host.information)).fetchone()
        require(row is not None, 'missing read assignment')
        fields = json.loads(row[0])
        fields['repository'] = Path(fields['repository'])
        host.expected = a = Assignment(**fields)
        require(a.token == token and host.assignment_current(a) and host.permit_read(a),
                'unavailable investigation')
        report = DesktopIntake(host, store, Clock()).investigate(a)
        require(store.reports((a.question, a.revision), a.scope) == (report,)
                and report.assignment == a and host.permit_read(a), 'unconfirmed report')
        result = json.loads(report.evidence)
        partial = result.get('outcome') == 'w0_partial' or (
            a.item == 'w0' and result['report']['tests'] != 'passed')
        result['status'] = 'blocked' if partial else 'done'
        return result
