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


QUESTION = "  この変更の影響はどこにありますか？\r\n  "
MIB = 1024 * 1024


def investigate(lab, sources, symbol=""):
    for name, data in sources.items():
        (lab.repo / name).write_bytes(data)
    lab.commit()
    return dict(kind="investigate", symbol=symbol,
                files={name: digest(data) for name, data in sources.items()})


def investigate_once(lab, manager, plan):
    grant, _ = route_for_approval(lab, QUESTION, plan)
    lab.publish(grant)
    results = manager.once(lab.home)
    finished(lab, manager, results)
    return results[0]["evidence"]


def test_investigate_once_per_authorized_turn(lab, manager):
    plan = investigate(lab, {"README.md": DOC})
    grants, runs = [], []
    case = ""
    for prompt in (QUESTION, "もう少し詳しく調べてください"):
        grant, reply = route_for_approval(lab, prompt, plan, case)
        if case:
            assert reply["case"] == case
        case = reply["case"]
        lab.publish(*grants)
        before = executions(lab)
        held(lab, manager)
        assert executions(lab) == before
        grants.append(grant)
        lab.publish(*grants)
        barrier = Barrier(2)

        def poll():
            barrier.wait(timeout=10)
            return manager.once(lab.home)

        with ThreadPoolExecutor(max_workers=2) as pool:
            polls = [pool.submit(poll) for _ in range(2)]
            results = [row for future in polls for row in future.result(timeout=60)]
        runs.append(finished(lab, manager, results))
        new, = [c for c in executions(lab) if c not in before]
        assert new["status"] == "done" and new["evidence_refs"]
    assert runs[0] != runs[1]
    assert len(list((lab.home / "pm/work").glob("desktop-pm-*/process-history.json"))) == 1

    # Reusing the grant ID cannot redirect it even to another valid tracked file.
    other = "tests/mcp_sample.py"
    changed = dict(plan, files={other: digest((lab.repo / other).read_bytes())})
    lab.publish(grants[0], dict(grant, plan=changed))
    previous = executions(lab)
    held(lab, manager)
    assert executions(lab) == previous
    summary = manager.status(lab.home, runs[1])
    assert summary is not None
    no_verdict(summary)


@pytest.mark.parametrize("fault", ["turn", "trim", "lf", "command", "expression", "digit"])
def test_investigate_requires_exact_authority(lab, manager, fault):
    plan = investigate(lab, {"README.md": DOC}, "foo")
    grant, _ = route_for_approval(lab, QUESTION, plan)
    if fault == "turn":
        other, _ = route_for_approval(lab, QUESTION, plan)
        grant["turn"] = other["turn"]
    elif fault in ("trim", "lf"):
        normalized = QUESTION.strip() if fault == "trim" else QUESTION.replace("\r\n", "\n")
        grant["prompt_sha256"] = digest(normalized.encode())
    elif fault == "command":
        plan["command"] = "echo unexpected"
    else:
        plan["symbol"] = "foo.*" if fault == "expression" else "1foo"
    lab.publish(grant)
    held(lab, manager)
    assert not any(c["status"] == "done" for c in executions(lab))


def test_investigate_twelve_files_at_limit(lab, manager):
    sources = {f"doc{i}.md": b"x" * MIB for i in range(12)}
    evidence = investigate_once(lab, manager, investigate(lab, sources))
    assert sorted(row["path"] for row in evidence["files"]) == sorted(sources)


@pytest.mark.parametrize("fault", [
    "empty", "thirteen", "alias", "traversal", "extension", "untracked", "missing",
    "hardlink", "symlink", "parent", "large-blob", "large-local", "local-pin",
])
def test_investigate_rejects_invalid_selection(lab, manager, fault):
    name = "tests/doc.txt" if fault == "extension" else "tests/doc.md"
    path = lab.repo / name
    sources = {name: b"x" * (MIB + 1) if fault == "large-blob" else DOC}
    if fault == "thirteen":
        sources.update({f"doc{i}.md": DOC for i in range(12)})
    plan = investigate(lab, sources)
    files = plan["files"]
    if fault == "empty":
        files.clear()
    elif fault == "alias":
        files["tests/./doc.md"] = digest(DOC)
    elif fault == "traversal":
        files["tests/../tests/doc.md"] = files.pop(name)
    elif fault == "untracked":
        (lab.repo / "other.md").write_bytes(DOC)
        files["other.md"] = digest(DOC)
    elif fault == "missing":
        path.unlink()
    elif fault == "hardlink":
        (lab.repo.parent / "copy.md").hardlink_to(path)
    elif fault in ("symlink", "parent"):
        link = path.parent if fault == "parent" else path
        target = link.rename(lab.repo.parent / "original")
        try:
            link.symlink_to(target, target_is_directory=fault == "parent")
        except OSError as exc:
            pytest.skip(f"symlinks unavailable: {exc}")
    elif fault == "large-blob":
        path.write_bytes(DOC)
    elif fault == "large-local":
        path.write_bytes(b"x" * (MIB + 1))
    elif fault == "local-pin":
        path.write_bytes(b"dirty")
        files[name] = digest(path.read_bytes())
    grant, _ = route_for_approval(lab, QUESTION, plan)
    lab.publish(grant)
    held(lab, manager)
    assert not any(c["status"] == "done" for c in executions(lab))


def test_investigate_reports_current_bytes_without_importing(lab, manager):
    marker = lab.repo.parent / "imported"
    sources = {
        "README.md": DOC,
        "page.html": b"<h1>Intro</h1>\n<p>body</p>\n<h2>Details</h2>\n",
        "config.toml": b"[app]\nport = 3\n[app.logging]\n",
        "tests/code.py": (
            "from pathlib import Path\n"
            f"Path({str(marker)!r}).touch()\n"
            'example = """\n'
            "def fake(): pass\n"
            '"""\n'
            "def foo():\n"
            "    def hidden(): pass\n"
            "class Widget:\n"
            '    """Example:\n'
            "    def pretend(self): pass\n"
            '    """\n'
            "    def render(self): pass\n"
        ).encode(),
    }
    plan = investigate(lab, sources)
    current = {**sources, "README.md": "# 最新\r\nfoo\n## More".encode()}
    (lab.repo / "README.md").write_bytes(current["README.md"])
    outlines = {
        "README.md": [[1, "最新"], [3, "More"]],
        "page.html": [[1, "Intro"], [3, "Details"]],
        "config.toml": [[1, "app"], [3, "app.logging"]],
        "tests/code.py": [[6, "foo"], [8, "Widget"], [12, "Widget.render"]],
    }
    tree = lab.git("write-tree")
    status = lab.git("status", "--porcelain", "--ignored")
    evidence = investigate_once(lab, manager, plan)
    assert not marker.exists()
    assert lab.git("rev-parse", "HEAD") == evidence["revision"] == lab.revision
    assert lab.git("write-tree") == tree
    assert lab.git("status", "--porcelain", "--ignored") == status
    assert sorted(row["path"] for row in evidence["files"]) == sorted(sources)
    for row in evidence["files"]:
        name = row["path"]
        data = current[name]
        assert (lab.repo / name).read_bytes() == data
        oid = lab.git("rev-parse", f"{lab.revision}:{name}")
        assert row.get("blob", row.get("oid", row.get("blob_oid"))) == oid
        assert row["sha256"] == digest(data)
        assert row["changed"] is (data != sources[name])
        assert row["lines"] == len(data.splitlines())
        expected = outlines[name]
        if name == "tests/code.py":
            assert row["outline"] in (expected, [*expected[:2], [12, "render"]])
        else:
            assert row["outline"] == expected
        assert row["line_numbers"] == []
        assert row["matched_lines"] == row["omitted_matches"] == row["omitted"] == 0


def test_investigate_caps_outline_and_counts_matching_lines(lab, manager):
    headings = [f"Item {i}" for i in range(61)]
    text = "".join(f"# {name}\n" for name in headings)
    text += "Foo foobar foo_bar\n" + "foo foo!\n" * 121
    plan = investigate(lab, {"README.md": b"# Original\nfoo\n"}, "foo")
    (lab.repo / "README.md").write_bytes(text.encode())
    row, = investigate_once(lab, manager, plan)["files"]
    assert row["changed"] is True
    assert row["outline"] == [[i, name] for i, name in enumerate(headings[:60], 1)]
    assert row["line_numbers"] == list(range(63, 183))
    assert row["matched_lines"] == 121
    assert row["omitted"] == row["omitted_matches"] == 1


def test_investigate_rechecks_before_publication(lab, manager, monkeypatch):
    from tools import pm_gateway_work

    plan = investigate(lab, {"README.md": DOC, "second.md": b"before"})
    grant, _ = route_for_approval(lab, QUESTION, plan)
    lab.publish(grant)
    execute = pm_gateway_work.execute
    target = lab.repo / "second.md"

    def drift(*args, **kwargs):
        result = execute(*args, **kwargs)
        target.write_bytes(b"after!")
        return result

    monkeypatch.setattr(pm_gateway_work, "execute", drift)
    summary, = manager.once(lab.home)
    assert target.read_bytes() == b"after!"
    claim, = executions(lab)
    assert claim["status"] != "done" and not claim.get("evidence_refs")
    assert summary == dict(run=str(UUID(summary["run"])), status="hold", verdict=None)
    assert manager.status(lab.home, summary["run"]) == summary


def test_inspect_preview_preserves_newlines_and_counts_characters(lab, manager):
    text = "本文\r\n" + "界" * 1995 + "終extra"
    (lab.repo / "README.md").write_bytes(text.encode())
    lab.commit()
    (lab.repo / "README.md").write_bytes(b"unapproved local preview\n")
    plan = dict(kind="inspect", path="README.md", sha256=digest(text.encode()))
    grant, _ = route_for_approval(lab, "Inspect README.md", plan)
    lab.publish(grant)
    results = manager.once(lab.home)
    finished(lab, manager, results)
    assert results[0]["evidence"]["preview"] == text[:2000]


@pytest.mark.parametrize("fault", ["revoked", "tampered", "drift", "retarget"])
def test_result_by_grant_after_serve(lab, manager, fault):
    import os
    import subprocess
    import sys
    import time

    from test_pm_gateway_manager import MANAGER, child_env

    plan = investigate(lab, {"README.md": DOC, "second.md": b"before"})
    first, _ = route_for_approval(lab, QUESTION, plan)
    second, _ = route_for_approval(lab, "Read the introduction",
                                   dict(kind="inspect", path="README.md", sha256=digest(DOC)))
    lab.publish(first, second)
    argv = [sys.executable, "-I", "-B", "-X", "utf8", str(MANAGER), str(lab.home)]
    env = child_env()

    def cli(*args):
        result = subprocess.run([*argv, *args], env=env, capture_output=True, timeout=30)
        for private in (lab.session, lab.rules.read_text(), first["rules_sha256"],
                        first["prompt_sha256"], lab.repo.as_posix(), str(lab.repo)):
            assert json.dumps(private)[1:-1].encode() not in result.stdout + result.stderr
        return result

    def lookup(grant):
        result = cli("result", grant["id"])
        result.check_returncode()
        summary = json.loads(result.stdout)
        assert summary == manager.status(lab.home, summary["run"])
        return summary

    host = subprocess.Popen([*argv, "serve"], env=env)
    work = lab.home / "pm/work"
    try:
        deadline = time.monotonic() + 60
        # Stop drains the current poll, which already has both published grants.
        while not any(work.glob("desktop-pm-*/process-history.json")):
            assert host.poll() is None and time.monotonic() < deadline
            time.sleep(0.1)
        cli("stop").check_returncode()
        assert host.wait(timeout=30) == 0
    finally:
        if host.poll() is None:
            host.kill()
            host.wait()

    claims = executions(lab)
    assert len(claims) == 2
    pending, _ = route_for_approval(lab, "Check again", plan)
    lab.publish(first, second, pending)

    def histories():
        return {p: p.read_bytes() for p in work.glob("*/process-history.json")}

    before = histories()
    one = lookup(first)
    assert histories() == before
    two = lookup(second)
    assert histories() == before
    assert one["run"] != two["run"]
    assert one["status"] == two["status"] == "completed"
    assert one["evidence"]["files"][0]["path"] == "README.md"
    assert one["evidence"]["files"][1]["path"] == "second.md"
    assert two["evidence"]["preview"] == DOC.decode()
    for identifier in (str(uuid4()), pending["id"]):
        missing = cli("result", identifier)
        if missing.stdout.strip():
            assert json.loads(missing.stdout) is None
        else:
            assert missing.returncode != 0
        assert histories() == before
    assert executions(lab) == claims

    results = manager.once(lab.home)
    run = finished(lab, manager, results)
    assert run not in (one["run"], two["run"])
    before = histories()
    assert lookup(pending) == results[0]
    assert histories() == before
    new, = [c for c in executions(lab) if c not in claims]
    assert new["status"] == "done" and new["evidence_refs"]

    if fault == "revoked":
        lab.publish(dict(first, enabled=False), second, pending)
    elif fault == "retarget":
        changed = dict(plan, files={"README.md": digest(DOC)})
        lab.publish(dict(first, plan=changed), second, pending)
    elif fault == "drift":
        target = lab.repo / "second.md"
        original = target.stat()
        target.write_bytes(b"after!")
        os.utime(target, ns=(original.st_atime_ns, original.st_mtime_ns))
        assert target.stat().st_size == original.st_size
        assert target.stat().st_mtime_ns == original.st_mtime_ns
    else:
        ref, = next(c["evidence_refs"] for c in claims if one["run"] in c["evidence_refs"][0])
        history, = [p for p in work.glob("*/process-history.json") if ref.encode() in p.read_bytes()]
        history.write_bytes(history.read_bytes().replace(ref.encode(), b"invalid"))
    before = histories()
    expected = dict(run=one["run"], status="hold", verdict=None)
    assert lookup(first) == expected
    assert manager.status(lab.home, one["run"]) == expected
    assert histories() == before
