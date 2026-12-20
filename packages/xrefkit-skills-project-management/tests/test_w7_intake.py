"""Offline W7 acceptance at the trusted candidate boundary, without text inference."""

from dataclasses import replace
from uuid import uuid4

import pytest

from xrefkit_skills_project_management import process, question_intake, request_ledger
from xrefkit_skills_project_management.question_intake import Candidate, Result
from . import test_role_process as roles
from .test_desktop_intake import NEW, PROJECT, SCOPE, case, pending, reads


def history(c, q):
    return question_intake.history(c.db, str(c.repo), q, project=PROJECT,
                                   allowed=c.host.allowed_projects)


def switch(c):
    c.host.context = replace(c.host.context, session=str(uuid4()))


def resume(c, turn, rev):
    ref = (rev.question, rev.version)
    item = Candidate("one", "resume", PROJECT, *ref)
    before = history(c, rev.question)
    assert c.api.receive(turn, (item,), selected=ref) == (Result("one", "resumed", rev),)
    assert history(c, rev.question) == before


@pytest.mark.parametrize("durations,reason", [
    ((11, 12, 13), "attempt_limit"),
    ((600, 300), "execution_time_limit"),
])
def test_t9_stop_and_present(pending, durations, reason):
    c = pending
    c.host.required_items = ("A", "B", "C")
    rev, = history(c, c.ref[0])
    expected = []
    for number, seconds in enumerate(durations, 1):
        if number > 1:
            c.reopen()
            c.clock.seconds += 86400
            switch(c)
            resume(c, f"select-{number}", rev)
        c.host.duration = seconds
        detail = f"影響範囲の追加情報 {number}"
        report = c.collect(information=detail)
        assert report.assignment.attempt == number
        expected.append(dict(attempt=number, information=detail, seconds=seconds,
                             evidence=report.evidence, completed_at=report.completed_at))

    usage = c.store.usage(c.ref, SCOPE, "A")
    assert (usage.attempts_used, usage.execution_seconds) == (len(durations), sum(durations))
    assert c.store.reports(c.ref, SCOPE) == (report,)
    before = c.db.total_changes
    with pytest.raises(PermissionError):
        c.issue(information="上限到達後の新情報")
    assert c.db.total_changes == before
    assert len(reads(c)) == len(durations)
    # Proposed read-only DesktopIntake contract. Keep assignment tokens private.
    # History and stop reason are item-specific, missing reports are scope-wide.
    summary = dict(attempts=tuple(expected), stop_reason=reason, outstanding=("B", "C"))
    assert c.api.investigation_summary(c.ref, SCOPE, "A") == summary
    assert c.db.total_changes == before
    c.host.duration = 1
    other = c.collect("B", "保管期限を確認済み")
    assert other.assignment.attempt == 1
    c.reopen()
    assert c.store.usage(c.ref, SCOPE, "A") == usage
    assert c.store.reports(c.ref, SCOPE) == (report, other)

    before = c.db.total_changes
    for _ in range(2):
        assert c.api.investigation_summary(c.ref, SCOPE, "A") == dict(summary, outstanding=("C",))
    assert c.db.total_changes == before
    assert len(reads(c)) == len(durations) + 1
    c.host.execute.assert_not_called()
    c.host.allowed_projects = frozenset()
    with pytest.raises(PermissionError):
        c.api.investigation_summary(c.ref, SCOPE, "A")


def request(c, key, goal):
    row = request_ledger.Request(key, PROJECT, (goal,), (), ())
    return request_ledger.save(c.db, str(c.repo), row, expected=0).ref


def work(c):
    versions = c.db.execute("SELECT count(*) FROM pm_request_versions").fetchone()[0]
    plans = roles.events(c.repo, "propose")
    tasks = sum(len(group["tasks"]) for plan in plans for group in plan["work_groups"])
    return versions, tasks, len(plans), len(reads(c)), len(roles.events(c.repo, "dispatch"))


@pytest.mark.parametrize("cuts", range(8))
def test_t23_t24_partitions(case, cuts):
    """Every partition must match the same ordered trace, including no cuts."""
    c = case
    goal = "請求書の保存期限と保管先を決めたい"
    link = request(c, "invoice", goal)
    opening = replace(NEW, goal=goal, missing=("保存期限", "保管先"), links=(link,))
    first, = c.api.receive("t1", (opening,), selected=None)
    parent = first.revision
    q = parent.question
    assert first.status == "created" and parent.candidate == opening
    ref = (q, 1)

    def boundary(bit, current):
        if cuts & bit:
            switch(c)
            resume(c, f"select-{bit}", current)

    boundary(1, parent)
    resume(c, "t2", parent)  # いつまで保管する？
    boundary(2, parent)
    # 保存期限は年度末。保存ボタンの配置も決めたい。
    confirmed = replace(opening, kind="correct", question=q, expected=1,
                        present="保存期限は年度末", missing=("保管先",))
    layout = Candidate("two", "child", PROJECT, *ref, goal="保存ボタンの配置を決める")
    update, branch = c.api.receive("t3", (confirmed, layout), selected=ref)
    assert [(r.segment, r.status) for r in (update, branch)] == [
        ("one", "corrected"), ("two", "created")]
    latest, child = update.revision, branch.revision
    assert latest == replace(parent, version=2, prior=1, label="design", candidate=confirmed)
    assert child.question != q and child.candidate == layout
    assert (child.parent, child.derived_from, child.waits_for) == (q, q, ())
    boundary(4, latest)
    assert work(c) == (1, 0, 0, 0, 0)
    ack = Candidate("one", "ack", None, None, 0)  # なるほど
    assert c.api.receive("t4", (ack,), selected=None) == (Result("one", "ack", None),)
    c.reopen()
    assert history(c, q) == (parent, latest)
    assert history(c, child.question) == (child,)
    assert list(c.db.execute("""
        SELECT utterance, segment, question, version FROM question_receipts
        WHERE utterance IN ('t1','t2','t3','t4') ORDER BY utterance, segment
    """)) == [
        ("t1", "one", q, 1), ("t2", "one", q, 1), ("t3", "one", q, 2),
        ("t3", "two", child.question, 1), ("t4", "one", None, None),
    ]
    assert c.db.execute("SELECT count(*) FROM question_revisions").fetchone() == (3,)
    assert work(c) == (1, 0, 0, 0, 0)
    c.host.execute.assert_not_called()


@pytest.mark.parametrize("present,goal,procedure,missing,label", [
    (None, None, False, (), "explore"),
    ("下書き", None, False, (), "explore_goals"),
    (None, "出力", False, (), "investigate"),
    ("下書き", "出力", False, (), "design"),
    ("下書き", "出力", True, ("approval",), "wait"),
    ("下書き", "出力", True, (), "ready"),
])
def test_t26_progress(case, present, goal, procedure, missing, label):
    c = case
    item = replace(NEW, present=present, goal=goal, procedure=procedure, missing=missing)
    result, = c.api.receive("initial", (item,), selected=None)
    rev = result.revision
    assert rev.label == label
    if label == "wait":
        c.ref = (rev.question, rev.version)
        for turn in ("wait-1", "wait-2"):  # 承認待ちです
            resume(c, turn, rev)
            assert history(c, rev.question) == (rev,)
            assert not c.ready().planning
            assert not process._events(c.repo) and not reads(c)
            assert c.db.execute("SELECT count(*) FROM desktop_reads").fetchone() == (0,)
            c.host.confirm.assert_not_called()
            c.host.execute.assert_not_called()


def interrupt(host, client, issue):
    calls = []

    def external(action):
        calls.append(action["dispatch_id"])
        raise roles.Interrupted()

    key = host.grant(issue, "start", "s1")
    with pytest.raises(roles.Interrupted):
        client.start(issue, roles.ref(), key, roles.DAY, external)
    dispatch, = roles.events(host.root, "dispatch")
    assert calls == [process._hash(process._bytes(dispatch))]
    assert dispatch["plan_hash"] == issue.plan_hash
    return calls


def require_reconciliation(host, issue, calls):
    client, restored = roles.reopen(host, issue)
    retry = host.grant(issue, "start", "retry")
    result = client.start(restored, roles.ref(), retry, roles.DAY, roles.forbidden)
    assert result["stop"] == "reconciliation_required" and result["dispatch_ids"] == calls
    assert len(roles.events(host.root, "dispatch")) == 1
    assert not roles.events(host.root, "task_result")


def test_t25_hold_and_resume(case):
    c = case
    host = roles.Host(c.repo)
    client, issue = roles.approved(host)
    link = request(c, issue.issue_id, "保管先を確認")
    a, b = c.api.receive("pair", (replace(NEW, links=(link,)),
                                  replace(NEW, segment="two", goal="期限")), selected=None)
    calls = interrupt(host, client, issue)
    allowed = c.host.allowed_projects
    c.host.allowed_projects = allowed | {"private"}
    secret, = c.api.receive("seed", (replace(NEW, project="private", goal="非公開"),),
                            selected=None)
    c.host.allowed_projects = allowed
    switch(c)
    before = list(c.db.iterdump())
    ambiguous = Candidate("one", "resume", PROJECT, None, 1)  # 続きお願い
    denied = replace(ambiguous, project="private", question=secret.revision.question)
    for turn, item, selection in [("hold", ambiguous, None), ("denied", denied, (denied.question, 1))]:
        assert c.api.receive(turn, (item,), selected=selection) == (Result("one", "unavailable", None),)
    assert list(c.db.iterdump()) == before
    assert question_intake.history(c.db, str(c.repo), denied.question,
                                   project="private", allowed=allowed) == ()
    for rev in (a.revision, b.revision):
        assert history(c, rev.question) == (rev,)
    for turn in ("select", "again"):
        resume(c, turn, a.revision)
        assert len(roles.events(c.repo, "dispatch")) == 1
        assert process.current(c.repo)["executions"][calls[0]]["status"] == "running"
        assert not roles.events(c.repo, "task_result")
        c.host.execute.assert_not_called()
    require_reconciliation(host, issue, calls)


def test_t31_replay_reassign_and_reconcile(case):
    c = case
    host = roles.Host(c.repo)
    client, issue = roles.approved(host)
    link = request(c, issue.issue_id, "保管先を確認")
    a, b = c.api.receive("open", (NEW, replace(NEW, segment="two", goal="保管先")), selected=None)
    qa, qb = a.revision.question, b.revision.question

    def edit(turn, rev, **changes):
        ref = (rev.question, rev.version)
        item = replace(rev.candidate, kind="correct", question=ref[0], expected=ref[1], **changes)
        result, = c.api.receive(turn, (item,), selected=ref)
        return result

    original = edit("link", a.revision, links=(link,))
    assert original.status == "corrected"
    before = c.db.total_changes
    assert edit("link", a.revision, links=(link,)) == original
    assert c.db.total_changes == before
    switch(c)
    advanced = edit("advance", original.revision, present="調査中").revision
    assert advanced.version == 3
    switch(c)
    assert edit("late", original.revision, links=()) == Result("one", "stale", None)
    assert history(c, qa)[-1] == advanced
    calls = interrupt(host, client, issue)
    reason = "Bの話でした"
    removed = edit("remove", advanced, links=(), reason=reason)
    moved = edit("attach", b.revision, links=(link,), reason=reason)
    assert removed.status == moved.status == "corrected"
    c.reopen()
    before = c.db.total_changes
    assert edit("remove", advanced, links=(), reason=reason) == removed
    assert edit("attach", b.revision, links=(link,), reason=reason) == moved
    assert c.db.total_changes == before
    resume(c, "resume", moved.revision)
    assert history(c, qa) == (a.revision, original.revision, advanced, removed.revision)
    assert history(c, qb) == (b.revision, moved.revision)
    assert original.revision.candidate.links == moved.revision.candidate.links == (link,)
    assert removed.revision.candidate.links == () and removed.revision.candidate.present == "調査中"
    assert removed.revision.candidate.reason == moved.revision.candidate.reason == reason
    saved = request_ledger.get(c.db, str(c.repo), moved.revision.candidate.links[0])
    assert saved.request.id == issue.issue_id
    require_reconciliation(host, issue, calls)
    assert work(c) == (1, 3, 1, 0, 1)
