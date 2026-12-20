"""W5 — versioned requests, pair evidence and local delivery."""

import sqlite3
from contextlib import closing
from dataclasses import replace

import pytest

from xrefkit_skills_project_management.request_ledger import (
    Cause, Change, Evidence, Request, Resource, Version, analyze, deliver, get,
    inbox, save,
)

A, B = ("A", 1), ("B", 1)
EXPORT = Resource("capability", "export")
IMPORT = Resource("capability", "import")
FILE = Resource("file", "export")
SHARED = Resource("file", "shared")
REMOVE = Change(EXPORT, "remove")
LEFT = Request("A", "P", ("export retired",), (), (REMOVE,))
RIGHT = Request("B", "Q", ("consume export",), (EXPORT,), ())
LOSS = Cause(A, B, EXPORT, "remove", "read")
REVERSE = Cause(B, A, IMPORT, "remove", "read")


@pytest.fixture
def call(tmp_path):
    def invoke(operation, *args, repo="R", **kwargs):
        with closing(sqlite3.connect(tmp_path / "ledger.db")) as db, db:
            return operation(db, repo, *args, **kwargs)
    return invoke


def pair(call, left=LEFT, right=RIGHT, repo="R"):
    for request in (left, right):
        version = call(save, request, expected=0, repo=repo)
        assert version == Version((request.id, 1), None, request)
    return both_ways(call, A, B, repo)


def both_ways(call, a, b, repo="R"):
    evidence = call(analyze, a, b, repo=repo)
    assert evidence == call(analyze, b, a, repo=repo)
    assert evidence.repo == repo
    assert evidence.pair == tuple(sorted((a, b)))
    return evidence


def test_immutable_versions_and_repository_scope(call):
    first = Version(A, None, LEFT)
    assert call(save, LEFT, expected=0) == first
    revised = replace(LEFT, criteria=("export retired safely",))
    second = Version(("A", 2), 1, revised)
    assert call(save, revised, expected=1) == second
    for request, expected in [(LEFT, 0), (LEFT, 1), (replace(LEFT, owner="Q"), 2)]:
        with pytest.raises(ValueError):
            call(save, request, expected=expected)
    other = replace(LEFT, owner="Q")
    assert call(save, other, expected=0, repo="S") == Version(A, None, other)
    assert call(get, A, repo="S").request == other
    assert call(get, A) == first
    assert call(get, second.ref) == second
    assert call(save, LEFT, expected=2) == Version(("A", 3), 2, LEFT)


@pytest.mark.parametrize("target,effect,order", [
    (EXPORT, "remove", (B, A)),
    (EXPORT, "add", (A, B)),
    (FILE, "write", (A, B)),
])
def test_single_consumer_order(call, target, effect, order):
    left = replace(LEFT, changes=(Change(target, effect),
                                  Change(Resource("file", "a"), "write")))
    right = replace(RIGHT, reads=(target,), changes=(Change(Resource("file", "b"), "write"),))
    cause = Cause(A, B, target, effect, "read")
    assert pair(call, left, right) == Evidence(
        "R", (A, B), (cause,), (), "allowed", "dependent", order
    )


def test_reverse_loss_alone(call):
    left = replace(LEFT, reads=(IMPORT,), changes=())
    right = replace(RIGHT, reads=(), changes=(Change(IMPORT, "remove"),))
    assert pair(call, left, right) == Evidence(
        "R", (A, B), (REVERSE,), (), "allowed", "dependent", (A, B)
    )


@pytest.mark.parametrize("losses,files", [
    (True, ()), (False, (SHARED,)), (True, (SHARED, FILE)),
])
def test_conflicts_preserve_all_causes_once(call, losses, files):
    writes = tuple(Change(f, "write") for f in files)
    left = replace(LEFT, reads=(IMPORT,) if losses else (),
                   changes=((REMOVE,) if losses else ()) + writes)
    right = replace(RIGHT, reads=(EXPORT,) if losses else (),
                    changes=((Change(IMPORT, "remove"),) if losses else ()) + writes)
    evidence = pair(call, left, right)
    expected = [LOSS, REVERSE] if losses else []
    expected.extend(Cause(A, B, f, "write", "write") for f in files)
    assert len(evidence.causes) == len(expected)
    assert set(evidence.causes) == set(expected)
    assert evidence.missing == ()
    assert (evidence.draft, evidence.publish, evidence.order) == ("hold", "hold", ())


@pytest.mark.parametrize("effect", ["write", "add", "remove"])
def test_disjoint_kinds_allow_parallel_work(call, effect):
    left = replace(LEFT, changes=(Change(FILE, effect),))
    assert pair(call, left) == Evidence("R", (A, B), (), (), "parallel", "parallel", ())


@pytest.mark.parametrize("side", ["A", "B"])
@pytest.mark.parametrize("unresolved", [False, True])
def test_incomplete_new_requests_hold_even_without_overlap(call, side, unresolved):
    left = replace(LEFT, changes=(Change(FILE, "write"),))
    right = replace(RIGHT, reads=())
    gap = (dict(changes=(Change(SHARED, "unresolved"),)) if unresolved
           else dict(missing=("reads",)))
    if side == "A":
        left = replace(left, **gap)
    else:
        right = replace(right, **gap)
    evidence = pair(call, left, right)
    assert (evidence.draft, evidence.publish, evidence.order) == ("hold", "hold", ())
    assert any(g.startswith(f"{side}:") for g in evidence.missing)
    if not unresolved:
        assert f"{side}:reads" in evidence.missing


def test_known_dependency_does_not_clear_missing_coverage(call):
    evidence = pair(call, replace(LEFT, missing=("reads",)),
                    replace(RIGHT, missing=("changes",)))
    assert evidence.causes == (LOSS,)
    assert set(evidence.missing) == {"A:reads", "B:changes"}
    assert (evidence.draft, evidence.publish, evidence.order) == ("hold", "hold", ())


def boxes(call, repo="R"):
    return tuple(call(inbox, owner, repo=repo) for owner in ("P", "Q"))


def test_reject_altered_and_foreign_evidence_before_delivery(call):
    evidence = pair(call)
    pair(call, repo="S")
    for altered in (replace(evidence, order=(A, B)), replace(evidence, causes=()),
                    replace(evidence, publish="parallel")):
        with pytest.raises(ValueError):
            call(deliver, altered)
    with pytest.raises(ValueError):
        call(deliver, evidence, repo="S")
    assert boxes(call) == boxes(call, "S") == ((), ())


@pytest.mark.parametrize("request_to_advance", [LEFT, RIGHT])
@pytest.mark.parametrize("delivered", [False, True])
def test_delivery_and_stale_evidence(call, request_to_advance, delivered):
    evidence = pair(call)
    assert evidence.causes == (LOSS,)
    if delivered:
        assert call(deliver, evidence) == 2
        assert call(deliver, call(analyze, B, A)) == 0
    expected = ((evidence,), (evidence,)) if delivered else ((), ())
    assert boxes(call) == expected

    updated = replace(request_to_advance, criteria=("updated",))
    latest = call(save, updated, expected=1)
    assert latest == Version((updated.id, 2), 1, updated)
    with pytest.raises(ValueError):
        call(analyze, A, B)
    with pytest.raises(ValueError):
        call(deliver, evidence)
    assert boxes(call) == expected
    a, b = (latest.ref, B) if updated.id == "A" else (A, latest.ref)
    fresh = both_ways(call, a, b)
    assert fresh.causes == (replace(LOSS, source=a, affected=b),)
    assert call(deliver, fresh) == 2
