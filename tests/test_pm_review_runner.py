import json
import os
import re
import shlex
import subprocess
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from tools.pm_review_podman import read_result, validate_mounts
from tools.pm_review_runner import run, select


def clean_environment():
    return {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}


@contextmanager
def isolated_git(workspace):
    workspace = workspace.resolve()
    hooks, template = workspace / "hooks", workspace / "template"
    hooks.mkdir()
    template.mkdir()
    env = dict(clean_environment(), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_CEILING_DIRECTORIES=str(workspace.parent), GIT_TEMPLATE_DIR=str(template),
               GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="core.hooksPath",
               GIT_CONFIG_VALUE_0=hooks.as_posix())
    with patch.dict(os.environ, env, clear=True):
        yield


def verify_repo(repo, git):
    root = repo.resolve(strict=True)
    metadata = root / ".git"
    index = metadata / "index"
    for args, expected in [
        (("--show-toplevel",), root),
        (("--absolute-git-dir",), metadata),
        (("--git-path", "index"), index),
    ]:
        actual = (root / git("rev-parse", *args)).resolve()
        if actual != expected:
            raise AssertionError(f"Git resolved {actual}, expected {expected}")


@contextmanager
def hostile_git(mode):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        repo, empty = root / "sentinel", root / "empty"
        repo.mkdir()
        empty.mkdir()
        env = dict(clean_environment(), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_TEMPLATE_DIR=str(empty), GIT_CEILING_DIRECTORIES=str(root))

        def git(*args):
            return subprocess.check_output(
                ["git", "-c", "user.name=Sentinel", "-c", "user.email=test@example.invalid",
                 "-c", f"core.hooksPath={empty.as_posix()}", *args], cwd=repo, env=env,
            ).decode().strip()

        git("init", "-q")
        verify_repo(repo, git)
        tracked, extra = repo / "tracked", repo / "untracked"
        tracked.write_bytes(b"original")
        git("add", "tracked")
        git("commit", "-qm", "sentinel")
        tracked.write_bytes(b"staged")
        git("add", "tracked")
        tracked.write_bytes(b"dirty")
        extra.write_bytes(b"untracked")
        index = repo / ".git/index"

        def snapshot():
            return (git("symbolic-ref", "HEAD"), git("rev-parse", "HEAD"),
                    index.read_bytes(), tracked.read_bytes(), extra.read_bytes())

        before = snapshot()
        config, marker = root / "config", root / "marker"
        hooks = root / "hostile-hooks"
        hooks.mkdir()
        for name in ("pre-commit", "post-index-change", "reference-transaction"):
            hook = hooks / name
            hook.write_bytes(f"#!/bin/sh\n: > {shlex.quote(marker.as_posix())}\n".encode())
            hook.chmod(0o755)
        git("config", "--file", str(config), "core.hooksPath", hooks.as_posix())
        inherited = dict(clean_environment(), GIT_CONFIG_GLOBAL=str(config))
        if mode == "index":
            inherited["GIT_INDEX_FILE"] = str(index)
        else:
            inherited.update(GIT_DIR=str(repo / ".git"), GIT_WORK_TREE=str(repo))
        try:
            with patch.dict(os.environ, inherited, clear=True):
                yield
        finally:
            assert snapshot() == before
            assert not marker.exists()


class SelectionIsolationTests(unittest.TestCase):
    def check_selection(self, mode):
        self.enterContext(hostile_git(mode))
        case = SelectionTests()
        self.addCleanup(lambda: self.assertTrue(case.doCleanups()))
        case.setUp()
        case.test_pinned_blobs()

    def test_inherited_worktree(self):
        self.check_selection("worktree")

    def test_inherited_index(self):
        self.check_selection("index")


class SelectionTests(unittest.TestCase):
    def git(self, *args, data=b""):
        return subprocess.run(
            ["git", "-C", str(self.repo), "-c", "user.name=Test",
             "-c", "user.email=test@example.invalid", *args],
            input=data, stdout=subprocess.PIPE, check=True,
        ).stdout.decode().strip()

    def tree(self, *entries):
        return self.git("mktree", "-z", data=("\0".join(entries) + "\0").encode())

    def commit(self, *entries):
        return self.git("commit-tree", self.tree(*entries), "-m", "fixture")

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        workspace = Path(temp.name).resolve()
        self.enterContext(isolated_git(workspace))
        self.repo = workspace / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        verify_repo(self.repo, self.git)
        self.a = b"raise AssertionError('executed')\r\nflag = True"
        self.z = b"value = 42\r\n"
        a, z, self.link = [
            self.git("hash-object", "-w", "--stdin", data=data)
            for data in (self.a, self.z, b"R-extra")
        ]
        self.entry = f"100644 blob {a}\ta.py"
        self.top = f"100644 blob {z}\tz.py"
        self.pkg = "040000 tree " + self.tree(self.entry) + "\tpkg"
        root = self.tree(self.pkg, self.top, f"100644 blob {z}\tnotes.txt")
        self.sibling = "040000 tree " + self.tree(f"100644 blob {a}\tout.py") + "\tR-extra"
        self.sha = self.commit(f"040000 tree {root}\tR", self.sibling)
        verify_repo(self.repo, self.git)
        self.git("reset", "--hard", self.sha)

    def test_pinned_blobs(self):
        z = self.repo / "R/z.py"
        z.write_bytes(b"changed")
        self.git("commit", "-qm", "change", "--", "R/z.py")
        z.write_bytes(b"dirty")
        (z.parent / "new.py").write_bytes(b"untracked")
        for _ in range(2):
            files = select(self.repo, self.sha, "R")
            self.assertEqual(list(files.items()), [("pkg/a.py", self.a), ("z.py", self.z)])
        replies = iter([read(), dict(PASS, reason="flag is True")])
        result = run(files, "Is flag true?", lambda prompt: json.dumps(next(replies)))
        self.assertEqual(result, dict(PASS, reason="flag is True"))

    def test_revision_and_root(self):
        for revision in ("HEAD", self.sha[:10], "f" * 40):
            with self.subTest(revision=revision), self.assertRaises(ValueError):
                select(self.repo, revision, "R")
        for root in ("", ".", "missing", "/R", "../R", "./R", "R//pkg",
                     "R\\pkg", "R*", ":(glob)R"):
            with self.subTest(root=root), self.assertRaises(ValueError):
                select(self.repo, self.sha, root)

    def test_reject_entire_tree(self):
        collision = self.tree(self.entry, self.entry.replace("a.py", "A.py"))
        for entry in (f"120000 blob {self.link}\tlinked.py",
                      f"160000 commit {self.sha}\tmodule",
                      self.entry.replace("a.py", "..\\escape.py"),
                      f"040000 tree {collision}\tpkg"):
            tree = self.tree(self.top, entry)
            revision = self.commit(f"040000 tree {tree}\tR")
            with self.subTest(entry=entry), self.assertRaises(ValueError):
                select(self.repo, revision, "R")
        linked = self.commit(f"120000 blob {self.link}\tR", self.sibling)
        with self.assertRaises(ValueError):
            select(self.repo, linked, "R")


PATH = "pkg/a.py"
QUESTION = "Is flag set to a.b?"
LINES = [f"marker_{i:03} = None" for i in range(1, 83)]
LINES[1] = "flag = 'a.b'"
FILES = {"z.py": b"decoy = 'axb'\nprivate_sentinel = True", PATH: "\n".join(LINES).encode()}
SEARCH = {"op": "search", "query": "a.b"}
PASS = {"op": "finish", "verdict": "pass", "path": PATH, "line": 2,
        "reason": "flag is set to 'a.b'"}
FAIL = dict(PASS, verdict="fail", reason="flag contains 'a.b'")


def read(start=2, end=2, path=PATH):
    return {"op": "read", "path": path, "start": start, "end": end}


class RunnerTests(unittest.TestCase):
    def replay(self, *replies, files=FILES, question=QUESTION, rejects=False, **kwargs):
        prompts = []

        def invoke(prompt):
            self.assertIsInstance(prompt, str)
            self.assertLessEqual(len(prompt.encode()), 65536)
            self.assertLess(len(prompts), len(replies), "unexpected invocation")
            reply = replies[len(prompts)]
            prompts.append(prompt)
            return reply if isinstance(reply, str) else json.dumps(reply)

        if rejects:
            with self.assertRaises(ValueError):
                run(files, question, invoke, **kwargs)
        else:
            self.assertEqual(run(files, question, invoke, **kwargs), replies[-1])
        self.assertEqual(len(prompts), len(replies))
        return prompts

    def test_literal_search_and_inclusive_read(self):
        script = SEARCH, read(2, 81), PASS
        prompts = self.replay(*script)
        self.assertEqual(prompts, self.replay(*script, files=dict(reversed(list(FILES.items())))))
        initial, hit, evidence = prompts
        self.assertIn(QUESTION, initial)
        self.assertLess(initial.index(PATH), initial.index("z.py"))
        self.assertNotIn("flag =", initial)
        self.assertIn(PATH, hit)
        self.assertIn("flag =", hit)
        self.assertRegex(hit, r"\b2\b")
        for prompt in prompts:
            for hidden in ("axb", "private_sentinel", "marker_001", "marker_082"):
                self.assertNotIn(hidden, prompt)
        for i in range(2, 82):
            marker = "flag =" if i == 2 else f"marker_{i:03}"
            if i > 2:
                self.assertNotIn(marker, initial + hit)
            self.assertRegex(evidence, rf"(?<!\d){i}\b.*?{re.escape(marker)}")
        self.replay(SEARCH, read(2, 81), FAIL, question="Is flag empty?")

    def test_last_line(self):
        prompts = self.replay(read(82, 82), dict(PASS, line=82, reason=LINES[-1]))
        self.assertIn(LINES[-1], prompts[-1])

    def test_immediate_rejections(self):
        for start, end in ((1, 81), (0, 1), (3, 2), (82, 83), (True, 2),
                           (1, True), (1.5, 2), (1, 2.5)):
            with self.subTest(start=start, end=end):
                self.replay(read(start, end), rejects=True)
        for request in (read(path="../z.py"), read(path="/z.py"), read(path="missing.py"),
                        {"op": "execute"}, dict(read(), extra=1), dict(SEARCH, query=""),
                        dict(SEARCH, query="x" * 121)):
            with self.subTest(request=request):
                self.replay(request, rejects=True)
        self.replay(read(), dict(PASS, verdict="maybe"), rejects=True)

    def test_evidence_is_local_to_path_range_and_run(self):
        for finish in (PASS, FAIL):
            self.replay(read(), finish)
            self.replay(finish, rejects=True)
            self.replay(SEARCH, finish, rejects=True)
            self.replay(read(), dict(finish, path="z.py"), rejects=True)
            self.replay(read(1, 1), read(3, 3), finish, rejects=True)

    def test_finish_can_cite_an_earlier_read(self):
        self.replay(read(2, 2), read(3, 3), PASS)

    def test_trailing_and_fenced_json_retries_after_read(self):
        valid = json.dumps(PASS)
        for bad in (valid + " {}", "```json\n" + valid + "\n```"):
            with self.subTest(bad=bad):
                self.replay(read(), bad, PASS)
                self.replay(read(), bad, bad, PASS)
                self.replay(read(), bad, bad, bad, rejects=True)

    def test_format_retries(self):
        self.replay("{", "oops", read(), PASS)
        self.replay("{", "{", "{", rejects=True)
        valid = json.dumps(PASS)
        for bad in ('{"line":1,' + valid[1:], valid + " {}", "```json\n" + valid + "\n```",
                    "[" + valid + "]", valid.replace('"line": 2', '"line": NaN'),
                    json.dumps({k: v for k, v in PASS.items() if k != "reason"})):
            with self.subTest(bad=bad):
                calls = []

                def invalid(prompt):
                    calls.append(prompt)
                    self.assertLessEqual(len(calls), 4)
                    return json.dumps(read()) if len(calls) == 1 else bad

                with self.assertRaises(ValueError):
                    run(FILES, QUESTION, invalid)
                self.assertGreaterEqual(len(calls), 2)

    def test_budget(self):
        self.replay(*(read(i, i) for i in range(1, 6)), rejects=True)
        self.replay(read(), PASS, limit=2)
        self.replay(read(), read(3, 3), limit=2, rejects=True)
        self.replay("{", read(), limit=2, rejects=True)

    def test_search_bounds(self):
        query = "x" * 120
        search = dict(SEARCH, query=query)
        lines = [f"{query}_{i:03} = True" for i in range(101)]
        files = {PATH: "\n".join(lines[:100]).encode()}
        prompts = self.replay(search, read(), dict(PASS, reason=lines[1]), files=files)
        for line in lines[:100]:
            self.assertIn(line, prompts[1])
        self.replay(search, files={PATH: "\n".join(lines).encode()}, rejects=True)

    def test_prompt_byte_overflow(self):
        self.replay(read(1, 1), files={PATH: ("#" + "界" * 22000).encode()}, rejects=True)
        self.replay(files={f"{i:05}_module.py": b"x" for i in range(5000)}, rejects=True)

    def test_zero_hit_suggestions(self):
        files = {PATH: b"def calculate_total():\n    return 'hidden_body'",
                 "z.py": b"# calculate_totals\n"}
        script = (dict(SEARCH, query="calculate_totl"), read(1, 1),
                  dict(PASS, line=1, reason="defines calculate_total"))
        prompts = self.replay(*script, files=files)
        self.assertEqual(prompts, self.replay(*script, files=files))
        self.assertNotIn("calculate_total", prompts[0])
        self.assertRegex(prompts[1], r"\bcalculate_total\b")
        self.assertNotIn("calculate_totals", prompts[1])
        self.assertNotIn("hidden_body", "".join(prompts))


class AdapterTests(unittest.TestCase):
    def test_exact_binds(self):
        expected = {"/auth": ("/dummy/auth.json", False), "/out": ("/step/output", True)}
        auth, output = [
            dict(Type="bind", Destination=dest, Source=src, RW=rw)
            for dest, (src, rw) in expected.items()
        ]
        self.assertIsNone(validate_mounts([output, auth], expected))
        for mounts in ([], [output], [auth, output, dict(auth, Destination="/home", Source="/home")],
                       [dict(auth, RW=True), output], [auth, dict(output, RW=False)],
                       [dict(auth, Source="/other"), output], [dict(auth, Destination="/other"), output],
                       [{k: v for k, v in auth.items() if k != "RW"}, output]):
            with self.subTest(mounts=mounts), self.assertRaises(ValueError):
                validate_mounts(mounts, expected)

    def test_result_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "step"
            folder.mkdir()
            result = folder / "result.json"
            with self.assertRaises(ValueError):
                read_result(folder)
            full = ('"' + "é" * 8191 + '"').encode()
            for data in (b"0", full):
                result.write_bytes(data)
                self.assertEqual(read_result(folder), data.decode())
            for data in (b"", b"\xff", full + b" "):
                result.write_bytes(data)
                with self.assertRaises(ValueError):
                    read_result(folder)
            result.write_bytes(b"{}")
            stale = folder / "old.json"
            stale.write_bytes(b"{}")
            with self.assertRaises(ValueError):
                read_result(folder)
            stale.unlink()
            result.unlink()
            result.mkdir()
            with self.assertRaises(ValueError):
                read_result(folder)
            result.rmdir()
            target = Path(tmp) / "outside"
            target.write_bytes(b"{}")
            result.symlink_to(target)
            with self.assertRaises(ValueError):
                read_result(folder)


if __name__ == "__main__":
    unittest.main()
