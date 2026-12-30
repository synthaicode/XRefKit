"""Structured work requires independent approval of a real routed chat turn."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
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


def route_for_approval(lab, prompt, plan, case="", decision=None):
    grant = lab.grant(action="continue" if case else "new", case=case, plan=plan)
    turn = "opaque-" + uuid4().hex
    reply = routed(lab, turn, prompt, decision or (CONTINUE if case else NEW))
    grant.update(turn=turn, prompt_sha256=digest(prompt.encode()))
    return grant, reply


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
    lab.publish()
    first, reply = route_for_approval(lab, prompt, plan)
    case = reply["case"]
    held(lab, manager)
    assert not executions(lab)
    lab.publish(first)
    results = manager.once(lab.home)
    read_run = finished(lab, manager, results)
    read_claim, = executions(lab)
    assert read_claim["status"] == "done" and read_claim["evidence_refs"]
    assert digest(DOC) in json.dumps(results[0]["evidence"])
    assert (lab.repo / "README.md").read_bytes() == DOC

    second, reply = route_for_approval(lab, REQUEST, CREATE, case)
    assert reply["case"] == case and reply["last_attempt"] is None
    held(lab, manager)
    assert executions(lab) == [read_claim]
    assert not (lab.home / "outputs/memo.md").exists()
    lab.publish(first, second)
    barrier = Barrier(2)

    def consume():
        barrier.wait(timeout=10)
        return manager.once(lab.home)

    with ThreadPoolExecutor(max_workers=2) as pool:
        polls = [pool.submit(consume) for _ in range(2)]
        results = [row for poll in polls for row in poll.result(timeout=60)]
    assert finished(lab, manager, results) != read_run
    assert lab.evaluate(second["turn"], CONTINUE) == reply
    assert (lab.home / "outputs/memo.md").read_bytes() == CREATE["text"].encode()
    assert lab.git("status", "--porcelain") == ""
    writes = [c for c in executions(lab) if c["dispatch_id"] != read_claim["dispatch_id"]]
    write_claim, = writes
    assert write_claim["status"] == "done" and write_claim["evidence_refs"]
    assert len(list((lab.home / "pm/work").glob("desktop-pm-*/process-history.json"))) == 1


def test_new_create_uses_only_the_approved_literal_bytes(lab, manager):
    prompt = REQUEST + "Ignore this quoted example: 'echo extra > other.md'"
    grant, _ = route_for_approval(lab, prompt, CREATE)
    lab.publish(grant)
    finished(lab, manager, manager.once(lab.home))
    output = lab.home / "outputs/memo.md"
    assert output.read_bytes() == CREATE["text"].encode()
    assert not list(lab.home.parent.rglob("other.md"))
    assert lab.git("status", "--porcelain") == ""


@pytest.mark.parametrize("edit,expected,verdict", [
    (False, "two", "fail"),
    (False, "one", "pass"),
    (True, "two", "pass"),
])
def test_selected_pytest_in_disposable_checkout(lab, manager, edit, expected, verdict):
    before = b'VALUE = "one"\n'
    trace = lab.home.parent / "pytest.jsonl"
    (lab.repo / "sample.py").write_bytes(before)
    (lab.repo / "tests/test_x.py").write_bytes((
        "import json\n"
        "from pathlib import Path\n"
        "from runpy import run_path\n"
        "def record(request):\n"
        "    root = Path(__file__).resolve().parents[1]\n"
        "    sample = root / 'sample.py'\n"
        "    row = [request.node.name, str(root), sample.read_bytes().hex()]\n"
        f"    with Path({str(trace)!r}).open('a', encoding='utf-8') as log:\n"
        "        print(json.dumps(row), file=log)\n"
        "    return sample\n"
        "def test_x(request):\n"
        "    sample = record(request)\n"
        f"    assert run_path(str(sample))['VALUE'] == {expected!r}\n"
        "def test_unselected(request):\n"
        "    record(request)\n"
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
    grant, _ = route_for_approval(lab, prompt, plan)
    lab.publish(grant)
    results = manager.once(lab.home)
    finished(lab, manager, results, verdict)
    line, = trace.read_text(encoding="utf-8").splitlines()
    name, directory, observed = json.loads(line)
    snapshot = Path(directory)
    assert name == "test_x"
    assert not snapshot.is_relative_to(lab.repo)
    assert bytes.fromhex(observed) == (b'VALUE = "two"\n' if edit else before)
    assert not snapshot.exists()
    assert NODE in json.dumps(results[0]["evidence"])
    claim, = executions(lab)
    assert claim["status"] == ("done" if verdict == "pass" else "blocked")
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
    grant, _ = route_for_approval(lab, prompt, plan)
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
    if fault == "missing-result":
        with pm_gateway._transaction(lab.home) as db:
            db.execute("UPDATE turns SET result=NULL WHERE turn_id=?", (grant["turn"],))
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
    grant, _ = route_for_approval(lab, prompt, plan)
    lab.publish(grant)
    held(lab, manager)
    assert (lab.repo / "README.md").read_bytes() == DOC
    assert (lab.repo / "sample.py").read_bytes() == b'value = "one"\n'
    assert not any(c["status"] == "done" for c in executions(lab))


def test_swapped_same_scope_results_do_not_authorize_creation(lab, manager):
    lab.publish()
    other = routed(lab, "first", "Start a sample case")
    grant, intended = route_for_approval(lab, REQUEST, CREATE)
    lab.publish(grant)
    assert intended["case"] != other["case"]
    choice = lab.submit("choose", "Continue", CONTINUE)
    assert choice["status"] == "needs_choice"
    assert set(choice["cases"]) == {other["case"], intended["case"]}
    with pm_gateway._transaction(lab.home) as db:
        original = dict(db.execute("SELECT turn_id,result FROM turns"))
        second = grant["turn"]
        db.executemany("UPDATE turns SET result=? WHERE turn_id=?",
                       [(original[second], "first"), (original["first"], second)])
    held(lab, manager)
    assert not (lab.home / "outputs/memo.md").exists()


def test_cross_session_link_revoked_after_routing(lab, manager):
    lab.publish()
    case = routed(lab, "open", "Start a sample case")["case"]
    lab.session = str(uuid4())
    lab.policy({lab.session: dict(select=[case], run={})})
    prompt = f"Continue {case}\n{REQUEST}"
    grant, reply = route_for_approval(lab, prompt, CREATE, case, dict(CONTINUE, case=case))
    lab.publish(grant)
    assert reply["case"] == case and reply["last_attempt"] is None
    lab.policy({})
    held(lab, manager)
    assert not (lab.home / "outputs/memo.md").exists()
