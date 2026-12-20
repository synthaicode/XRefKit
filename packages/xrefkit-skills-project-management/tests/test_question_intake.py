"""W1b — typed intake, replay and question history."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import asdict, replace
from threading import Barrier
from unittest.mock import patch

import pytest

from xrefkit_skills_project_management.question_intake import (
    Candidate, Result, Revision, history, intake,
)

P = frozenset({"P"})
NEW = Candidate("1", "new", "P", None, 0, goal="export")
LINKS = (("A", 1), ("B", 2))


@pytest.fixture
def path(tmp_path):
    return tmp_path / "questions.db"


def submit(path, *items, repo="R", session="S", turn="U", allowed=P, gate=None):
    with closing(sqlite3.connect(path)) as db, db:
        if gate:
            gate.wait(timeout=10)
        return intake(db, repo, session, turn, items, allowed=allowed)


def revisions(path, q, *, allowed=P, repo="R"):
    with closing(sqlite3.connect(path)) as db:
        return history(db, repo, q, project="P", allowed=allowed)


def rows(path):
    with closing(sqlite3.connect(path)) as db:
        return sorted(line for line in db.iterdump() if line.startswith("INSERT "))


def created(result, item=NEW):
    q = result.revision.question
    assert isinstance(q, str) and q
    first = Revision(q, "P", 1, None, None, None, (), "investigate", item)
    assert result == Result(item.segment, "created", first)
    return first


def correction(q):
    return Candidate("1", "correct", "P", q, 1, goal="print",
                     reason="wrong output", links=LINKS)


def test_order_and_key_dimensions(path):
    ack = Candidate("2", "ack", None, None, 0)
    first, second = submit(path, NEW, ack)
    original = created(first)
    assert second == Result("2", "ack", None)
    assert revisions(path, original.question) == (original,)

    other = replace(NEW, segment="2")
    left, right = submit(path, NEW, other, turn="U2")
    ids = {original.question, created(left).question, created(right, other).question}
    assert len(ids) == 3
    different = replace(NEW, goal="print")
    for scope in ({"session": "S2"}, {"repo": "R2"}):
        result, = submit(path, different, **scope)
        rev = created(result, different)
        assert revisions(path, rev.question, repo=scope.get("repo", "R")) == (rev,)
        if "session" in scope:
            assert rev.question not in ids
    assert submit(path, NEW, ack) == (first, second)


def test_reject_transcripts(path):
    submit(path, NEW)
    marker = "REJECTED_SYNTHETIC_TEXT"
    extra = {**asdict(NEW), "transcript": marker}
    with pytest.raises(TypeError):
        Candidate(**extra)
    for invalid in (marker, extra):
        with closing(sqlite3.connect(path)) as db, db:
            with pytest.raises((TypeError, ValueError)):
                intake(db, "R", "S", "bad", (invalid,), allowed=P)
    assert all(marker not in row and marker.encode().hex() not in row.lower()
               for row in rows(path))


def race(path, calls):
    gate = Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(submit, path, item, turn=turn, gate=gate)
                   for turn, item in calls]
        results = []
        for future in futures:
            result, = future.result()
            results.append(result)
        return results


def test_concurrent_replay_and_correction(path):
    first, duplicate = race(path, [("U", NEW)] * 2)
    assert first == duplicate
    v1 = created(first)
    q = v1.question
    assert revisions(path, q) == (v1,)
    edit = correction(q)
    calls = [("V", edit), ("W", replace(edit, goal="preview"))]
    results = race(path, calls)
    assert sorted(r.status for r in results) == ["corrected", "stale"]
    winner = next(i for i, r in enumerate(results) if r.status == "corrected")
    v2 = replace(v1, version=2, prior=1, candidate=calls[winner][1])
    assert results[winner] == Result("1", "corrected", v2)
    assert results[1 - winner] == Result("1", "stale", None)
    assert submit(path, NEW) == (first,)
    resume = Candidate("1", "resume", None, q, 2)
    assert submit(path, resume, turn="resume") == (Result("1", "resumed", v2),)
    assert revisions(path, q) == (v1, v2)


def test_entire_candidate_controls_replay(path):
    first, other = submit(path, NEW, replace(NEW, segment="2"))
    q = first.revision.question
    item = correction(q)
    result, = submit(path, item, turn="edit")
    assert result.status == "corrected"
    changes = dict(kind="child", project="P2", question=other.revision.question,
                   expected=2, present="draft", goal="preview", procedure=True,
                   missing=("approval",), links=(("A", 2), ("B", 2)), reason="typo")
    for key, value in changes.items():
        changed = replace(item, **{key: value})
        assert submit(path, changed, turn="edit", allowed=P | {"P2"}) == (
            Result("1", "conflict", None),
        ), key
    assert submit(path, item, turn="edit") == (result,)
    assert revisions(path, q) == (first.revision, result.revision)


def test_failed_commit_rolls_back_receipt_and_revision(path):
    v1 = created(submit(path, NEW)[0])
    edit = correction(v1.question)
    before = rows(path)
    blocked = False

    def deny_commit(action, arg, *_):
        nonlocal blocked
        if action == sqlite3.SQLITE_TRANSACTION and arg == "COMMIT":
            blocked = True
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    with closing(sqlite3.connect(path, cached_statements=0)) as db:
        db.set_authorizer(deny_commit)
        with pytest.raises(sqlite3.DatabaseError), db:
            intake(db, "R", "S", "edit", (edit,), allowed=P)
    assert blocked
    assert rows(path) == before
    v2 = replace(v1, version=2, prior=1, candidate=edit)
    assert submit(path, edit, turn="edit") == (Result("1", "corrected", v2),)
    assert revisions(path, v1.question) == (v1, v2)


@pytest.mark.parametrize("links", [(), LINKS])
def test_resume_is_read_only_for_question(path, links):
    item = replace(NEW, links=links)
    rev = created(submit(path, item)[0], item)
    q = rev.question
    local = Candidate("1", "resume", None, q, 1, goal="export")
    remote = replace(local, project="P")
    expected = (Result("1", "resumed", rev),)
    assert submit(path, local, turn="local") == expected
    assert submit(path, remote, session="S2") == expected
    assert revisions(path, q) == (rev,)


@pytest.mark.parametrize("kind", ["ack", "resume"])
def test_ack_and_linked_resume_do_not_schedule_work(path, kind):
    linked = replace(NEW, links=LINKS)
    rev = created(submit(path, linked)[0], linked)
    if kind == "ack":
        item = Candidate("1", "ack", None, None, 0)
        expected = Result("1", "ack", None)
    else:
        item = Candidate("1", "resume", "P", rev.question, 1)
        expected = Result("1", "resumed", rev)

    # Observe even transient writes to work queues while permitting intake receipts.
    writes = []

    def observe(action, table, *_):
        if action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE):
            name = table.lower()
            if "task" in name or "dispatch" in name:
                writes.append((action, table))
        return sqlite3.SQLITE_OK

    with patch("xrefkit_skills_project_management.task_runner.run") as run:
        with closing(sqlite3.connect(path)) as db, db:
            db.set_authorizer(observe)
            assert intake(db, "R", "S", kind, (item,), allowed=P) == (expected,)
        run.assert_not_called()
    assert writes == []
    assert revisions(path, rev.question) == (rev,)


@pytest.mark.parametrize("kind", ["correct", "child"])
@pytest.mark.parametrize("scope", ["revoked", "new_session"])
def test_unavailable_change_preserves_rows_and_history(path, kind, scope):
    original = created(submit(path, NEW)[0])
    q = original.question
    item = (correction(q) if kind == "correct" else
            Candidate("1", "child", "P", q, 1, goal="export"))
    if scope == "revoked":
        session, allowed = "S", frozenset()
    else:
        session, allowed = "S2", P
        item = replace(item, project=None)

    assert revisions(path, q) == (original,)
    before = rows(path)
    assert submit(path, item, session=session, turn="change", allowed=allowed) == (
        Result("1", "unavailable", None),
    )
    assert rows(path) == before
    assert revisions(path, q) == (original,)


def test_unavailable_is_opaque_and_does_not_write(path):
    first, _ = submit(path, NEW, replace(NEW, segment="2"))
    q = first.revision.question
    resume = Candidate("1", "resume", "P", q, 1)
    assert submit(path, resume, turn="known") == (Result("1", "resumed", first.revision),)
    denied = frozenset()
    before = rows(path)
    for item, scope in [
        (replace(resume, project=None), dict(session="S2")),
        (replace(resume, question=None), dict(turn="ambiguous")),
        (resume, dict(repo="R2", turn="wrong")),
        (resume, dict(turn="denied", allowed=denied)),
        (resume, dict(turn="known", allowed=denied)),
        (NEW, dict(allowed=denied)),
    ]:
        assert submit(path, item, **scope) == (Result("1", "unavailable", None),)
    assert revisions(path, q, allowed=denied) == ()
    assert rows(path) == before


def test_child_has_ancestry_without_blocking(path):
    parent = created(submit(path, NEW)[0])
    q = parent.question
    item = Candidate("1", "child", "P", q, 1, goal="export")
    assert submit(path, replace(item, kind="resume"), turn="resume") == (
        Result("1", "resumed", parent),
    )
    result, = submit(path, item, turn="child")
    child = result.revision
    assert child.question and child.question != q
    assert child == Revision(child.question, "P", 1, None, q, q, (), "investigate", item)
    assert revisions(path, child.question) == (child,)
    assert revisions(path, q) == (parent,)


@pytest.mark.parametrize("present,goal,procedure,missing,label", [
    (None, None, False, (), "explore"),
    (None, "export", False, (), "investigate"),
    ("draft", None, False, (), "explore_goals"),
    ("draft", "export", False, (), "design"),
    ("draft", "export", True, ("approval",), "wait"),
    ("draft", "export", True, (), "ready"),
])
def test_labels(path, present, goal, procedure, missing, label):
    item = replace(NEW, present=present, goal=goal, procedure=procedure, missing=missing)
    assert submit(path, item)[0].revision.label == label
