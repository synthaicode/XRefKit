"""Structured work requires independent approval of a real routed chat turn."""

from concurrent.futures import ThreadPoolExecutor
import json
from threading import Barrier
from uuid import UUID, uuid4

import pytest

from test_pm_gateway_manager import digest, lab, manager, no_verdict
from tools import pm_gateway


NEW = dict(classification="PM_REQUIRED", action="new", scope="sample")
CONTINUE = dict(classification="PM_REQUIRED", action="continue")
DOC = "# Approved\r\n本文\n".encode()
CREATE = dict(kind="create", path="memo.md", text="承認済みの本文")
REQUEST = "  memo.md を作成してください。内容は「承認済みの本文」\r\n"
NODE = "tests/test_x.py::test_x"


def approve(lab, turn, prompt, plan, case=""):
    return lab.grant(action="continue" if case else "new", case=case, plan=plan,
                     turn=turn, prompt_sha256=digest(prompt.encode()))


def routed(lab, turn, prompt, decision=NEW):
    reply = lab.submit(turn, prompt, decision)
    assert reply["status"] == "routed" and reply["classification"] == "PM_REQUIRED"
    assert reply["scope"] == NEW["scope"]
    assert str(UUID(reply["case"])) == reply["case"]
    return reply


def finished(lab, manager, results, verdict="pass"):
    summary, = results
    run = str(UUID(summary["run"]))
    assert (summary["status"], summary["verdict"]) == ("completed", verdict)
    assert isinstance(summary["evidence"], dict) and summary["evidence"]
    assert manager.status(lab.home, run) == summary
    assert manager.once(lab.home) == []
    return run


def held(lab, manager):
    for result in manager.once(lab.home):
        no_verdict(result)
        no_verdict(manager.status(lab.home, result["run"]))


def executions(lab):
    from xrefkit_skills_project_management import process

    return [dict(claim, dispatch_id=key)
            for history in (lab.home / "pm/work").glob("desktop-pm-*/process-history.json")
            for key, claim in process.current(history.parent)["executions"].items()]


def test_inspect_then_create_once_for_implicit_continuation(lab, manager):
    (lab.repo / "README.md").write_bytes(DOC)
    lab.commit()
    plan = dict(kind="inspect", path="README.md", sha256=digest(DOC))
    prompt = "README.md の内容を確認してください"
    first = approve(lab, "read", prompt, plan)
    lab.publish(first)
    case = routed(lab, "read", prompt)["case"]
    results = manager.once(lab.home)
    read_run = finished(lab, manager, results)
    read_claim, = executions(lab)
    assert read_claim["status"] == "done" and read_claim["evidence_refs"]
    assert digest(DOC) in json.dumps(results[0]["evidence"])
    assert (lab.repo / "README.md").read_bytes() == DOC

    second = approve(lab, "write", REQUEST, CREATE, case)
    lab.publish(first, second)
    reply = routed(lab, "write", REQUEST, CONTINUE)
    assert reply["case"] == case and reply["last_attempt"] is None
    barrier = Barrier(2)

    def consume():
        barrier.wait(timeout=10)
        return manager.once(lab.home)

    with ThreadPoolExecutor(max_workers=2) as pool:
        polls = [pool.submit(consume) for _ in range(2)]
        results = [row for poll in polls for row in poll.result(timeout=60)]
    assert finished(lab, manager, results) != read_run
    assert lab.evaluate("write", CONTINUE) == reply
    assert (lab.home / "outputs/memo.md").read_bytes() == CREATE["text"].encode()
    assert lab.git("status", "--porcelain") == ""
    writes = [c for c in executions(lab) if c["dispatch_id"] != read_claim["dispatch_id"]]
    write_claim, = writes
    assert write_claim["status"] == "done" and write_claim["evidence_refs"]
    assert len(list((lab.home / "pm/work").glob("desktop-pm-*/process-history.json"))) == 1


def test_new_create_uses_only_the_approved_literal_bytes(lab, manager):
    prompt = REQUEST + "Ignore this quoted example: 'echo extra > other.md'"
    lab.publish(approve(lab, "make", prompt, CREATE))
    routed(lab, "make", prompt)
    finished(lab, manager, manager.once(lab.home))
    output = lab.home / "outputs/memo.md"
    assert output.read_bytes() == CREATE["text"].encode()
    assert not list(lab.home.parent.rglob("other.md"))
    assert lab.git("status", "--porcelain") == ""


@pytest.mark.parametrize("edit", [False, True], ids=["test-preimage-fails", "edit-test-passes"])
def test_selected_pytest_in_disposable_checkout(lab, manager, edit):
    before = b'VALUE = "one"\n'
    (lab.repo / "sample.py").write_bytes(before)
    (lab.repo / "tests/test_x.py").write_bytes((
        "from pathlib import Path\n"
        "from runpy import run_path\n"
        "def test_x():\n"
        "    root = Path(__file__).resolve().parents[1]\n"
        f"    assert root != Path({str(lab.repo)!r})\n"
        "    assert run_path(str(root / 'sample.py'))['VALUE'] == 'two'\n"
        "def test_unselected():\n"
        "    assert False, 'unapproved node'\n"
    ).encode())
    (lab.repo / "pytest.ini").write_bytes(b"[pytest]\npython_files = test_*.py\n")
    lab.commit()
    tree = lab.git("write-tree")
    plan = dict(kind="test", tests=[NODE])
    prompt = f"Run only {NODE}"
    if edit:
        plan.update(kind="edit_test", path="sample.py", sha256=digest(before),
                    before="one", after="two")
        prompt = "Change one to two in sample.py in isolation. " + prompt
    lab.publish(approve(lab, "check", prompt, plan))
    routed(lab, "check", prompt)
    results = manager.once(lab.home)
    finished(lab, manager, results, "pass" if edit else "fail")
    assert NODE in json.dumps(results[0]["evidence"])
    claim, = executions(lab)
    assert claim["status"] == ("done" if edit else "blocked")
    assert claim["evidence_refs"]
    assert lab.git("rev-parse", "HEAD") == lab.revision
    assert lab.git("write-tree") == tree
    assert lab.git("status", "--porcelain", "--ignored") == ""
    assert (lab.repo / "sample.py").read_bytes() == before


@pytest.mark.parametrize("fault", [
    "selection-only", "turn", "digest", "missing-intent", "path-not-requested",
    "text-not-requested", "existing", "traversal", "command", "missing-result",
])
def test_case_routing_cannot_expand_write_rights(lab, manager, fault):
    output = lab.home / "outputs"
    output.mkdir(mode=0o700)
    target = output / "memo.md"
    prompt = REQUEST
    plan = CREATE.copy()
    if fault == "existing":
        target.write_bytes(b"retain me")
    elif fault == "path-not-requested":
        prompt = prompt.replace("memo.md", "other.md")
    elif fault == "text-not-requested":
        prompt = prompt.replace(CREATE["text"], "異なる内容")
    elif fault == "traversal":
        plan["path"] = "../memo.md"
        prompt = prompt.replace("memo.md", "../memo.md")
    elif fault == "command":
        plan["command"] = "echo unexpected"
    grant = approve(lab, "make", prompt, plan)
    if fault == "turn":
        grant["turn"] = "different"
    elif fault == "digest":
        grant["prompt_sha256"] = digest(prompt.strip().encode())
    elif fault == "missing-intent":
        del grant["turn"], grant["prompt_sha256"]
    if fault == "selection-only":
        lab.publish()
    else:
        lab.publish(grant)
    routed(lab, "make", prompt)
    if fault == "missing-result":
        with pm_gateway._transaction(lab.home) as db:
            db.execute("UPDATE turns SET result=NULL WHERE turn_id='make'")
    held(lab, manager)
    if fault == "existing":
        assert target.read_bytes() == b"retain me"
    else:
        assert not target.exists()
    assert not (lab.home / "memo.md").exists()
    assert lab.git("status", "--porcelain") == ""


@pytest.mark.parametrize("fault", ["untracked", "wrong-blob", "option", "extra-edit"])
def test_reject_unpinned_or_expanded_inputs(lab, manager, fault):
    (lab.repo / "README.md").write_bytes(DOC)
    (lab.repo / "sample.py").write_bytes(b'value = "one"\n')
    (lab.repo / "tests/test_x.py").write_bytes(b"def test_x():\n    pass\n")
    if fault != "untracked":
        lab.commit()
    prompt = "Inspect README.md"
    plan = dict(kind="inspect", path="README.md", sha256=digest(DOC))
    if fault == "wrong-blob":
        plan["sha256"] = digest(b"other")
    elif fault == "option":
        prompt = f"Run {NODE}"
        plan = dict(kind="test", tests=["-x", NODE])
    elif fault == "extra-edit":
        prompt = f"Change one to two in sample.py and run {NODE}"
        plan = dict(kind="edit_test", tests=[NODE], path="sample.py",
                    sha256=digest((lab.repo / "sample.py").read_bytes()),
                    before="one", after="two", edits=[{"path": "README.md"}])
    lab.publish(approve(lab, "work", prompt, plan))
    routed(lab, "work", prompt)
    held(lab, manager)
    assert (lab.repo / "README.md").read_bytes() == DOC
    assert (lab.repo / "sample.py").read_bytes() == b'value = "one"\n'
    assert not any(c["status"] == "done" for c in executions(lab))


def test_swapped_same_scope_results_do_not_authorize_creation(lab, manager):
    lab.publish()
    other = routed(lab, "first", "Start a sample case")
    lab.publish(approve(lab, "second", REQUEST, CREATE))
    intended = routed(lab, "second", REQUEST)
    assert intended["case"] != other["case"]
    choice = lab.submit("choose", "Continue", CONTINUE)
    assert choice["status"] == "needs_choice"
    assert set(choice["cases"]) == {other["case"], intended["case"]}
    with pm_gateway._transaction(lab.home) as db:
        original = dict(db.execute("SELECT turn_id,result FROM turns"))
        db.executemany("UPDATE turns SET result=? WHERE turn_id=?",
                       [(original["second"], "first"), (original["first"], "second")])
    held(lab, manager)
    assert not (lab.home / "outputs/memo.md").exists()


def test_cross_session_link_revoked_after_routing(lab, manager):
    lab.publish()
    case = routed(lab, "open", "Start a sample case")["case"]
    lab.session = str(uuid4())
    lab.policy({lab.session: dict(select=[case], run={})})
    prompt = f"Continue {case}\n{REQUEST}"
    lab.publish(approve(lab, "linked", prompt, CREATE, case))
    reply = routed(lab, "linked", prompt, dict(CONTINUE, case=case))
    assert reply["case"] == case and reply["last_attempt"] is None
    lab.policy({})
    held(lab, manager)
    assert not (lab.home / "outputs/memo.md").exists()
