"""Offline W7 revision, admission and read-evidence boundaries."""

from contextlib import closing, suppress
from dataclasses import replace
import sqlite3

import pytest

from xrefkit_skills_project_management import process_blocks, request_ledger as ledger
from .test_w7_intake import NEW, SCOPE, case, history, pending, request
from .test_w7_recovery import Job, X, Y, assert_completed, offline, seed, test_reservations as jobs


def test_t2_peer_revision_before_send(tmp_path, monkeypatch, offline):
    a, b = jobs.request("A", X), jobs.request("B", Y)
    ac = seed(tmp_path, a, jobs.request("C", ledger.Resource("file", "third")))
    ar, cr = ac.pair
    with jobs.connect(tmp_path) as db:
        br = ledger.save(db, "R", b, expected=0).ref
        ab1 = ledger.analyze(db, "R", ar, br)
        ledger.deliver(db, "R", ab1)

    job = Job(tmp_path, a)
    original = process_blocks._run
    snapshots, denials = [], []

    def run(root, request, task, source, available, runner, context):
        held, = job.rows()
        assert held["binding"]["request"] == ar and held["scopes"] == (X,)
        assert held["state"] == "before_send" and not job.sent()
        with jobs.connect(tmp_path) as db:
            b2 = ledger.save(db, "R", jobs.request("B", X), expected=1).ref
            bc = ledger.analyze(db, "R", b2, cr)
            ledger.deliver(db, "R", bc)
            snapshots.append((held, bc, ledger.analyze(db, "R", ar, b2)))

        # Capture the denial before _run converts it to an unknown outcome.
        def send(message):
            try:
                return runner(message)
            except PermissionError as exc:
                denials.append(str(exc))
                raise

        return original(root, request, task, source, available, send, context)

    monkeypatch.setattr(process_blocks, "_run", run)
    with suppress(*jobs.DENIED):
        job.start()
    (held, bc, ab2), = snapshots
    assert denials == ["stale admission evidence"]
    assert not job.sent() and job.rows() == [held]
    with jobs.connect(tmp_path) as db:
        assert ledger.inbox(db, "R", a.owner) == (ac, ab1, ab2)
        assert ledger.inbox(db, "R", b.owner) == (ab1, bc, ab2)


def test_t5_t7_string_reads(tmp_path, offline):
    req = jobs.request("one", X)
    seed(tmp_path, req)
    job = Job(tmp_path, req, desktop=True)
    job.current["observed_reads"] = None
    assert job.desktop() == "executed"
    saved = job.row()
    proof = dict(notifications=tuple(saved["notifications"]))
    job.current.update(rechecked=True, observed_reads=("shared",))
    with pytest.raises(PermissionError, match="unverified reads"):
        job.reconcile(**proof)
    row = job.row()
    for key in ("reservationID", "executionID", "dispatch_id"):
        assert row[key] == saved[key]
    assert row["state"] == "recheck_required" and row["read_status"] == "unverified"
    assert row["scopes"] == (X,) and job.sent() == [job.dispatch()]
    job.current["observed_reads"] = ()
    job.reconcile(**proof)
    assert_completed(job)


def correct(c, turn, rev, **changes):
    ref = (rev.question, rev.version)
    item = replace(rev.candidate, kind="correct", question=ref[0], expected=ref[1], **changes)
    result, = c.api.receive(turn, (item,), selected=ref)
    assert result.status == "corrected"
    return result.revision


def test_t9_revision_budget(pending):
    c = pending
    c.host.required_items = ("A", "B")
    old = c.ref
    for seconds in (11, 12, 13):
        c.host.duration = seconds
        last = c.collect(information=f"detail {seconds}")
    usage = c.store.usage(old, SCOPE, "A")
    assert (usage.attempts_used, usage.execution_seconds) == (3, 36)
    assert c.api.investigation_summary(old, SCOPE, "A")["stop_reason"] == "attempt_limit"
    rev = correct(c, "revise", history(c, old[0])[-1], present="updated scope")
    c.ref = (rev.question, rev.version)
    assert c.ref == (old[0], 2)
    c.reopen()
    fresh = c.store.usage(c.ref, SCOPE, "A")
    assert (fresh.attempts_used, fresh.execution_seconds) == (0, 0)
    assert c.store.reports(c.ref, SCOPE) == ()
    assert c.api.investigation_summary(c.ref, SCOPE, "A") == dict(
        attempts=(), stop_reason=None, outstanding=("A", "B"))

    c.host.duration = 7
    report = c.collect(information="revised")
    assert (report.assignment.revision, report.assignment.attempt) == (2, 1)
    attempt = dict(attempt=1, information="revised", seconds=7,
                   evidence=report.evidence, completed_at=report.completed_at)
    assert c.api.investigation_summary(c.ref, SCOPE, "A") == dict(
        attempts=(attempt,), stop_reason=None, outstanding=("B",))
    assert c.store.reports(c.ref, SCOPE) == (report,)
    assert c.store.usage(old, SCOPE, "A") == usage
    assert c.store.reports(old, SCOPE) == (last,)
    with pytest.raises(PermissionError):
        c.api.investigation_summary(old, SCOPE, "A")


def test_t31_pinned_link(case):
    c = case
    repo = str(c.repo)
    link = request(c, "R", "original")
    first = ledger.get(c.db, repo, link)
    a, b = c.api.receive("open", (replace(NEW, links=(link,)),
                                  replace(NEW, segment="two", goal="other")), selected=None)
    second = ledger.save(c.db, repo, replace(first.request, criteria=("changed",)), expected=1)
    reason = "belongs to B"
    correct(c, "remove", a.revision, links=(), reason=reason)
    correct(c, "attach", b.revision, links=(link,), reason=reason)
    c.reopen()
    original, current = history(c, a.revision.question)
    moved = history(c, b.revision.question)[-1]
    assert current.candidate.links == ()
    assert current.candidate.reason == moved.candidate.reason == reason
    for rev in (original, moved):
        assert rev.candidate.links == (link,)
        assert ledger.get(c.db, repo, rev.candidate.links[0]) == first
    assert ledger.get(c.db, repo, ("R", 2)) == second
    assert second.request.criteria == ("changed",)


def test_legacy_read_only(tmp_path, offline):
    a, b = jobs.request("A", X), jobs.request("B", Y)
    evidence = seed(tmp_path, a, b)
    with jobs.connect(tmp_path) as db:
        db.execute("DROP TABLE pm_request_notices")
        db.commit()
    path = tmp_path / "host.db"
    before = path.read_bytes()
    uri = path.as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        for req in (a, b):
            ref = (req.id, 1)
            assert ledger.get(db, "R", ref) == ledger.Version(ref, None, req)
            assert ledger.inbox(db, "R", req.owner) == (evidence,)
    assert path.read_bytes() == before
    with closing(sqlite3.connect(uri, uri=True)) as db:
        query = "SELECT 1 FROM sqlite_master WHERE name='pm_request_notices'"
        assert db.execute(query).fetchone() is None
