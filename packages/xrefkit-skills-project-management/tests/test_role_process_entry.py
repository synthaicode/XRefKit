"""W3 authority at direct PM entry points and after a successful task."""

from copy import deepcopy
from pathlib import Path

import pytest

from xrefkit_skills_project_management import process, process_blocks
from .test_dependency_gate import receipt
from .test_process import approve, disable_browser_during_process_tests, review
from .test_role_process import (
    DAY, Host, approved, events, forbidden, no_dispatch, offline, proposal, ref,
)


def assert_refused(root, client, operation, *args):
    def files():
        return {path.resolve(): path.read_bytes() for path in root.rglob("*") if path.is_file()}

    history = process._events(root)
    before = files()
    assert Path(client.journal_path).resolve() in before
    try:
        outcome = operation(root, *args)
    except ValueError:
        pass
    else:
        assert isinstance(outcome, dict)
        assert isinstance(outcome.get("stop"), str) and outcome["stop"].strip()
        assert not outcome.get("results") and not outcome.get("dispatch_ids")
    assert process._events(root) == history
    assert files() == before
    no_dispatch(root)


def test_direct_approval_cannot_approve_managed_proposal(tmp_path, offline):
    h = Host(tmp_path)
    client, issue = proposal(h)
    assert_refused(tmp_path, client, approve, issue.plan_hash)
    assert not events(tmp_path, "approve")
    assert not offline.calls


@pytest.mark.parametrize("advance", [process.advance, process_blocks.advance],
                         ids=["process", "process_blocks"])
def test_direct_advance_requires_start_grant(tmp_path, offline, advance):
    h = Host(tmp_path)
    client, issue = approved(h)
    assert process.current(tmp_path)["plan_hash"] == issue.plan_hash
    assert_refused(tmp_path, client, advance, DAY, forbidden)
    assert not offline.calls


def test_done_receipt_does_not_authorize_another_task(tmp_path, offline):
    h = Host(tmp_path)
    client, issue = approved(h)
    key = h.grant(issue, "start", "s1")
    requests, receipts = [], []

    def runner(request):
        requests.append(deepcopy(request))
        result = receipt(tmp_path, request)
        receipts.append(deepcopy(result))
        return result

    client.start(issue, ref(), key, DAY, runner)
    request, = requests
    dispatch, = events(tmp_path, "dispatch")
    for row in (request, dispatch):
        assert (row["detail_plan"], row["task"]) == ("delivery", "assemble")
        assert row["plan_hash"] == issue.plan_hash
    done, = receipts
    assert done["status"] == "done"
    assert done["dispatch_id"] == request["dispatch_id"] == process._hash(process._bytes(dispatch))
    assert events(tmp_path, "task_result") == [done]
    assert not offline.calls


def test_external_replacement_invalidates_old_start(tmp_path, offline):
    h = Host(tmp_path)
    client, issue = approved(h)
    key = h.grant(issue, "start", "s1")
    changed = process.current(tmp_path)["plan"]
    changed["goal"] = "Replacement approved outside this coordinator"
    new_hash = process.record(tmp_path, "propose", changed)["plan_hash"]
    assert new_hash != issue.plan_hash
    approve(tmp_path, new_hash, issue.plan_hash)
    review(tmp_path, new_hash, "design")
    assert process.current(tmp_path)["plan_hash"] == new_hash
    with pytest.raises(ValueError):
        client.start(issue, ref(), key, DAY, forbidden)
    with pytest.raises(ValueError):
        h.connect()[0].load(issue.issue_id)
    no_dispatch(tmp_path)
    assert not offline.calls
