"""Offline contracts for independent T01–T09 coverage audits."""

import hashlib
import json
import re
import subprocess
import sys
from copy import deepcopy
from functools import partial
from pathlib import Path
from unittest.mock import Mock

import pytest

from test_pm_review_runner import hostile_git, isolated_git, verify_repo
from tools import pm_audit_views as audit


SHARED = "tests/test_x.py"
BLOBS = {
    SHARED: b"def test_x():\r\n    assert 'SOURCE_TEST'\r\n",
    "xrefkit/a.py": b"value = 'SOURCE_LIBRARY'\n",
    "other/a.py": b"value = 'SOURCE_OTHER'\n",
    "root.py": b"# SOURCE_ROOT\n",
    "xrefkit/private.py": b"# SOURCE_UNAPPROVED\n",
    "notes.txt": b"SOURCE_TEXT",
}
CRITERIA = {
    "T01": ("quot|escap", "code|syntax|inject", "data|literal|inert"),
    "T02": ("equival|partition|class", "bound|edge|limit", "combin|interact|pair"),
    "T03": (r"\bid|identif", "version|revision", "cache", "stale|fresh|invalidat"),
    "T04": ("actor|principal|user|role", "author|permission", "approv|consent", "scope|limit"),
    "T05": ("transition|state", "order|sequence", "race|concurr|interleav"),
    "T06": ("partial|midway|interrupt", "atomic|all.or.nothing", "recover|rollback|retry"),
    "T07": ("calcul|comput|arithmet|numeric", "independent|oracle", "invariant|propert"),
    "T08": ("display|render|shown", "diagnos|error|message", "source|origin|trace|provenance"),
    "T09": ("real|actual|native", "platform|integrat|system", "mock|fake|stub|double"),
}


def git(repo, *args, data=b""):
    return subprocess.check_output(
        ["git", "-C", str(repo), "-c", "user.name=Test", "-c", "user.email=t@example.invalid",
         "-c", "core.autocrlf=false", "-c", "commit.gpgsign=false", *args],
        input=data,
    ).decode().strip()


@pytest.fixture(scope="module")
def pinned(tmp_path_factory):
    workspace = tmp_path_factory.mktemp("audit repo")
    with isolated_git(workspace):
        yield make_pinned(workspace)


@pytest.mark.parametrize("mode", ["worktree", "index"])
def test_inherited_git(tmp_path, mode):
    with hostile_git(mode), isolated_git(tmp_path):
        pinned = make_pinned(tmp_path)
        plan = batch("T01")
        files = audit.prepare(*pinned, plan)["T01"]["files"]
        assert files == {name: BLOBS[name] for name in plan["T01"]["files"]}


def make_pinned(workspace):
    repo = workspace / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    verify_repo(repo, partial(git, repo))
    for name, body in BLOBS.items():
        path = repo / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(body)
    git(repo, "add", "-f", ".")
    for name, target in [("link.py", b"root.py"), ("alias", b"xrefkit")]:
        oid = git(repo, "hash-object", "-w", "--stdin", data=target)
        git(repo, "update-index", "--add", "--cacheinfo", f"120000,{oid},{name}")
    git(repo, "commit", "-qm", "pinned")
    revision = git(repo, "rev-parse", "HEAD")
    (repo / SHARED).write_bytes(b"# SOURCE_HEAD\n")
    git(repo, "add", SHARED)
    git(repo, "commit", "-qm", "advance")
    (repo / SHARED).write_bytes(b"# SOURCE_DIRTY\n")
    (repo / "xrefkit/a.py").unlink()
    (repo / "untracked.py").write_bytes(b"# SOURCE_UNTRACKED\n")
    return repo, revision


def batch(*views):
    return {
        view: {
            "requirement": f"要件番号【{int(view[1:])}】",
            "files": (["xrefkit/a.py", SHARED, "other/a.py"] if int(view[1:]) % 2
                      else [SHARED, "root.py"]),
        }
        for view in reversed(views)
    }


def test_pinned_selection_and_independent_questions(pinned):
    plan = batch(*CRITERIA)
    prepared = audit.prepare(*pinned, plan)
    assert isinstance(prepared, dict)
    assert list(prepared) == sorted(CRITERIA)
    for view, item in prepared.items():
        assert set(item) == {"files", "question"}
        expected = [(name, BLOBS[name]) for name in sorted(plan[view]["files"])]
        assert list(item["files"].items()) == expected
        question = item["question"]
        assert isinstance(question, str)
        assert "SOURCE_" not in question
        assert set(re.findall(r"T[0-9]{2}", question)) == {view}
        assert [v for v in plan if plan[v]["requirement"] in question] == [view]
        for pattern in (*CRITERIA[view], "test", "assert|expect|check",
                        "cite|evidence|line|reference", "cover|gap|verif|prov|demonstrat"):
            assert re.search(pattern, question, re.I), (view, pattern, question)

    for views in [("T02",), ("T01", "T04", "T09")]:
        subset = audit.prepare(*pinned, batch(*views))
        assert list(subset.items()) == [(v, prepared[v]) for v in views]
    changed = batch("T01", "T04", "T09")
    changed["T04"] = {"requirement": "別の要件", "files": ["other/a.py"]}
    again = audit.prepare(*pinned, changed)
    assert again["T01"] == prepared["T01"]
    assert again["T09"] == prepared["T09"]
    assert "別の要件" in again["T04"]["question"]
    assert again["T04"]["files"] == {"other/a.py": BLOBS["other/a.py"]}


GOOD = batch("T02")["T02"]


@pytest.mark.parametrize("bad", [
    None, [], {}, {"files": [SHARED]}, {"requirement": "x"}, dict(GOOD, extra=True),
    dict(GOOD, requirement=1), dict(GOOD, requirement=" \t\n"), dict(GOOD, files=[]),
    dict(GOOD, files=SHARED), dict(GOOD, files=[SHARED, SHARED]),
    *[dict(GOOD, files=[SHARED, path]) for path in (
        42, "", "/root.py", "C:/root.py", r"xrefkit\a.py", "./root.py", "xrefkit//a.py",
        "xrefkit/./a.py", "tests/../root.py", "../root.py", "ROOT.py", "Xrefkit/a.py",
        "xrefkit", "missing.py", "untracked.py", "notes.txt", "link.py", "alias/a.py",
    )],
])
def test_bad_second_view_rejects_whole_batch(pinned, bad):
    with pytest.raises(ValueError):
        audit.prepare(*pinned, {**batch("T01"), "T02": bad})


@pytest.mark.parametrize("plan", [None, [], {}, {"T01": GOOD, "T10": GOOD},
                                  {"T01": GOOD, "unknown": GOOD}])
def test_invalid_plan(pinned, plan):
    with pytest.raises(ValueError):
        audit.prepare(*pinned, plan)


def test_only_full_commit_allowed(pinned):
    repo, revision = pinned
    blob = git(repo, "rev-parse", f"{revision}:root.py")
    for invalid in ("HEAD", revision[:10], "f" * 40, blob):
        with pytest.raises(ValueError):
            audit.prepare(repo, invalid, batch("T01"))


def test_tracked_directory_case_collision(pinned):
    # Build the conflicting tree without relying on a case-sensitive checkout.
    repo, revision = pinned
    tree = git(repo, "rev-parse", f"{revision}^{{tree}}")
    entries = git(repo, "ls-tree", tree)
    other = git(repo, "rev-parse", f"{revision}:other")
    extra = f"040000 tree {other}\tXrefkit\n"
    root = git(repo, "mktree", data=(extra + entries + "\n").encode())
    commit = git(repo, "commit-tree", root, "-m", "case collision")
    plan = batch("T02", "T03")
    plan["T03"]["files"] = ["xrefkit/private.py", "Xrefkit/a.py"]
    with pytest.raises(ValueError):
        audit.prepare(repo, commit, plan)


def plan_only(pinned, tmp_path, raw, output, omit=None):
    repo, revision = pinned
    path = tmp_path / "plan.json"
    path.write_bytes(raw)
    args = ["--repo", repo, "--revision", revision, "--plan", path, "--output", output,
            "--plan-only"]
    if omit:
        index = args.index(omit)
        del args[index:index + 2]
    return subprocess.run(
        [sys.executable, "-m", "tools.pm_audit_views", *args],
        cwd=Path(__file__).resolve().parents[1], capture_output=True,
    )


@pytest.mark.parametrize("omit", ["--repo", "--revision", "--plan", "--output", "--plan-only"])
def test_cli_requires_all_inputs_and_explicit_mode(pinned, tmp_path, omit):
    raw = json.dumps(batch("T01")).encode()
    result = plan_only(pinned, tmp_path, raw, tmp_path / "out", omit=omit)
    assert result.returncode != 0


def test_plan_only_manifests(pinned, tmp_path):
    plan = batch("T01", "T08")
    prepared = audit.prepare(*pinned, plan)
    for output in (tmp_path / "first", tmp_path / "second"):
        result = plan_only(pinned, tmp_path, json.dumps(plan, ensure_ascii=False).encode(), output)
        assert result.returncode == 0, result.stderr
        assert {p.name for p in output.iterdir() if p.is_dir()} == set(plan)
        for view, spec in plan.items():
            folder = output / view
            manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
            assert manifest["revision"] == pinned[1]
            assert manifest["question"] == prepared[view]["question"]
            assert manifest["files"] == {
                name: hashlib.sha256(BLOBS[name]).hexdigest() for name in spec["files"]
            }
            assert not (folder / "candidate.json").exists()
            assert not list(folder.glob("step-*.json"))


@pytest.mark.parametrize("tail", [
    b'}', b'"T02":{"requirement":"\xff","files":["root.py"]}}',
    b'"T01":{"requirement":"again","files":["root.py"]}}',
    b'"T02":{"requirement":"a","requirement":"b","files":["root.py"]}}',
    b'"T02":{"requirement":"a","files":["root.py"],"files":["other/a.py"]}}',
    b'"T02":{"requirement":"a","files":["missing.py"]}}',
])
def test_cli_rejects_invalid_batch(pinned, tmp_path, tail):
    raw = json.dumps(batch("T01")).encode()[:-1] + b"," + tail
    output = tmp_path / "rejected"
    assert plan_only(pinned, tmp_path, raw, output).returncode != 0
    assert not (output / "T01" / "manifest.json").exists()


@pytest.mark.parametrize("options,bad_second", [
    ([], False),
    (["--plan-only", "--probe", "--cli-dir", "cli"], False),
    (["--plan-only", "--auth", "unused", "--model", "test", "--cli-dir", "cli"], False),
    (["--probe", "--auth", "unused", "--model", "test", "--cli-dir", "cli"], False),
    (["--probe"], False),
    (["--auth", "unused"], False),
    (["--auth", "unused", "--cli-dir", "cli"], False),
    (["--auth", "unused", "--model", "test"], False),
    (["--probe", "--cli-dir", "cli"], True),
])
def test_cli_rejects_before_dispatch(pinned, tmp_path, monkeypatch, options, bad_second):
    repo, revision = pinned
    monkeypatch.chdir(tmp_path)
    Path("cli").mkdir()
    plan = batch("T02", "T01")  # batch reverses its arguments, so T01 comes first.
    if bad_second:
        plan["T02"]["files"] = ["missing.py"]
    Path("plan.json").write_text(json.dumps(plan), encoding="utf-8")
    dispatch = Mock(return_value=None)
    monkeypatch.setattr(audit, "execute", dispatch)
    args = ["--repo", str(repo), "--revision", revision, "--plan", "plan.json",
            "--output", "out", *options]
    try:
        status = audit.main(args)
    except ValueError:
        pass
    except SystemExit as exc:
        assert exc.code not in (None, 0)
    else:
        assert isinstance(status, int) and status != 0
    dispatch.assert_not_called()


@pytest.mark.parametrize("fail", [False, True])
def test_execute_once_in_order_and_stop_on_error(pinned, tmp_path, fail):
    views = ["T01", "T04", "T09"]
    prepared = audit.prepare(*pinned, batch(*views))
    approved = deepcopy(prepared)
    output = tmp_path / "results"
    events = []

    def launch(view, files, question, destination):
        events.append(("start", view))
        assert output.is_dir() and destination == output / view
        assert approved[view] == {"files": files, "question": question}
        destination.mkdir()
        if fail and view == "T04":
            raise RuntimeError("launch failed")
        (destination / "evidence").write_bytes(view.encode())
        events.append(("end", view))

    if fail:
        with pytest.raises(RuntimeError, match="launch failed"):
            audit.execute(prepared, output, launch)
        assert events == [("start", "T01"), ("end", "T01"), ("start", "T04")]
        assert not (output / "T09").exists()
    else:
        audit.execute(prepared, output, launch)
        assert events == [(event, view) for view in views for event in ("start", "end")]
    assert (output / "T01/evidence").read_bytes() == b"T01"


@pytest.mark.parametrize("populated", [False, True])
def test_execute_never_reuses_output(pinned, tmp_path, populated):
    prepared = audit.prepare(*pinned, batch("T01"))
    if populated:
        (tmp_path / "keep").write_bytes(b"original")
    with pytest.raises((FileExistsError, ValueError)):
        audit.execute(prepared, tmp_path, lambda *args: pytest.fail("unexpected launch"))
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == (
        {"keep": b"original"} if populated else {}
    )
