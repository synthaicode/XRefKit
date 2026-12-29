"""Offline contract tests for the coordinator's single-suggestion handoff."""

import json
import os
import runpy
import subprocess
import sys
import unittest
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from tools.pm_suggestion_handoff import execute, from_audit


PATH = "tests/test_sample.py"
REPORT = "role-result.md"
ROLES = ["test-design", "test-author", "test-review"]
SOURCE = b'def test_literal():\n    assert repr("abc") == "\'abc\'"\n\n'
ASSERTION = r'''    assert repr("a\nb") == "'a\\nb'"'''
UPDATED = (SOURCE + ASSERTION.encode() + b'\n\nraise AssertionError("must not import")\n').replace(
    b"\n", b"\r\n"
)
DESIGN = b"Private design marker 371"
DIRTY = b"# local change only\n"


def digest(data):
    return sha256(data).hexdigest()


def ticket():
    return dict(
        view="T01", question="Are line breaks escaped?",
        suggestion=dict(related_id="literal", path=PATH, line=2,
                        proposal="Check repr on a newline literal."),
        source_sha256=digest(SOURCE),
        controls=[dict(fault=f, extra=e, tests=3 if e else 2, failures=int(f and e), skipped=0)
                  for e in (False, True) for f in (False, True)],
    )


def audit():
    t = ticket()
    return {"T01": dict(manifest=dict(question=t["question"], files={PATH: digest(SOURCE)},
                                      view_id="T01", probe=False),
                        candidate=dict(suggestions=[t["suggestion"]]),
                        trace=dict(status="complete"))}


class AuditTests(unittest.TestCase):
    def test_select_one(self):
        data = audit()
        data["T01"]["candidate"]["suggestions"].insert(0, dict(ticket()["suggestion"], line=1))
        rows = ticket()["controls"]
        self.assertEqual(from_audit(data, "T01", 1, rows), ticket())
        for index in (-1, False, True, 2, "0"):
            with self.subTest(index=index), self.assertRaises(ValueError):
                from_audit(data, "T01", index, rows)

    def test_invalid_audit(self):
        for section, changes in [
            ("manifest", dict(probe=True)), ("manifest", dict(view_id="T02")),
            ("manifest", dict(files={})), ("trace", dict(status="partial")),
            ("candidate", dict(suggestions=[])),
        ]:
            data = audit()
            data["T01"][section].update(changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                from_audit(data, "T01", 0, ticket()["controls"])
        with self.assertRaises(ValueError):
            from_audit({}, "T01", 0, ticket()["controls"])


class HandoffTests(unittest.TestCase):
    def git(self, *args):
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        return subprocess.check_output(["git", "-C", str(self.repo), *args], env=env).decode().strip()

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "repo"
        self.file = self.repo / PATH
        self.file.parent.mkdir(parents=True)
        self.git("init", "-q")
        self.git("config", "core.autocrlf", "false")
        for name in (PATH, "tests/sample.py", "test_sample.py"):
            (self.repo / name).write_bytes(SOURCE)
        self.git("add", ".")
        blob = self.git("rev-parse", ":" + PATH)
        self.git("update-index", "--add", "--cacheinfo", "120000", blob, "tests/test_link.py")
        self.git("-c", "user.name=Fixture", "-c", "user.email=test@example.org",
                 "commit", "-qm", "fixture", "--no-gpg-sign")
        self.rev = self.git("rev-parse", "HEAD")
        self.file.write_bytes(DIRTY)
        self.number = 0

    def fresh(self):
        self.number += 1
        return self.root / str(self.number)

    def reject(self, revision=None, output=None, **changes):
        launch = Mock(side_effect=AssertionError("unexpected dispatch"))
        with self.assertRaises(ValueError):
            execute(self.repo, revision or self.rev, dict(ticket(), **changes),
                    output or self.fresh(), launch)
        launch.assert_not_called()

    def test_revision_and_output(self):
        for rev in (self.rev[:12], self.rev.upper(), self.git("rev-parse", "HEAD:" + PATH),
                    "0" * 40, self.rev + "\n"):
            with self.subTest(rev=rev):
                self.reject(revision=rev)
        used = self.fresh()
        used.mkdir()
        self.reject(output=used)

    def test_ticket_and_citation(self):
        for key in ticket():
            incomplete = ticket()
            del incomplete[key]
            launch = Mock()
            with self.subTest(missing=key), self.assertRaises(ValueError):
                execute(self.repo, self.rev, incomplete, self.fresh(), launch)
            launch.assert_not_called()
        for changes in [dict(other=1), dict(view="T00"), dict(view="T02"),
                        dict(question=" \t"), dict(question=1), dict(source_sha256="0" * 64)]:
            with self.subTest(changes=changes):
                self.reject(**changes)
        paths = ["tests/test_missing.py", "tests/sample.py", "test_sample.py",
                 "tests/../" + PATH, "./" + PATH, "tests//test_sample.py",
                 "tests/./test_sample.py", r"tests\test_sample.py", "tests/test_link.py"]
        for changes in [dict(other=1), dict(proposal=" "), dict(proposal=False),
                        dict(related_id="classes"), *(dict(path=p) for p in paths),
                        *(dict(line=n) for n in (True, 0, 3, 4, "2"))]:
            with self.subTest(changes=changes):
                self.reject(suggestion=dict(ticket()["suggestion"], **changes))

    def test_controls(self):
        rows = ticket()["controls"]
        self.reject(controls=rows[:-1])
        self.reject(controls=rows[:3] + [rows[2]])
        del rows[0]["skipped"]
        self.reject(controls=rows)
        rows = ticket()["controls"]
        for indices, changes in [
            ([0], dict(other=0)), ([0], dict(fault=0)), ([1], dict(extra=0)),
            ([0, 1], dict(tests=True)), ([0, 1], dict(tests=0)),
            ([0], dict(skipped=False)), ([3], dict(failures=True)),
            ([2], dict(skipped=1)), ([1], dict(failures=1)), ([3], dict(failures=0)),
            ([1], dict(tests=3)), ([2, 3], dict(tests=1)),
        ]:
            with self.subTest(indices=indices, changes=changes):
                self.reject(controls=[dict(row, **changes) if i in indices else row
                                      for i, row in enumerate(rows)])

    def dispatch(self, outputs, link=None):
        self.calls = []
        self.prompts = {}
        destinations = set()

        def launch(role, paths, prompt, destination):
            i = len(self.calls)
            self.calls.append(role)
            self.assertEqual(role, ROLES[i])
            self.assertEqual(paths, [PATH if role == "test-author" else REPORT])
            self.assertIsInstance(prompt, str)
            self.prompts[role] = prompt
            self.assertIsInstance(destination, Path)
            self.assertFalse(destination.exists())
            self.assertNotIn(destination.resolve(), destinations)
            destinations.add(destination.resolve())
            target = destination / paths[0]
            target.parent.mkdir(parents=True)
            data = outputs[i]
            if i == link:
                source = self.fresh()
                source.write_bytes(data)
                try:
                    target.symlink_to(source)
                except OSError as exc:
                    self.skipTest(str(exc))
            elif data is not None:
                target.write_bytes(data)

        self.out = self.fresh()
        self.input = ticket()
        return execute(self.repo, self.rev, self.input, self.out, launch)

    def test_bound_review(self):
        for verdict, status in [("PASS", "reviewed_candidate"), ("BLOCKED", "blocked")]:
            with self.subTest(verdict=verdict):
                review = json.dumps(dict(verdict=verdict, sha256=digest(UPDATED),
                                         reason="Independent finding")).encode()
                result = self.dispatch([DESIGN, UPDATED, review])
                self.assertEqual(self.calls, ROLES)
                self.assertIn(DESIGN.decode(), self.prompts["test-author"])
                prompt = self.prompts["test-review"]
                self.assertNotIn(DESIGN.decode(), prompt)
                for part in (ticket()["question"], ticket()["suggestion"]["proposal"],
                             "--- ", "+++ ", "@@", "+" + ASSERTION, digest(UPDATED)):
                    self.assertIn(part, prompt)
                self.assertNotIn("\r", prompt)
                self.assertNotIn(DIRTY.decode().strip(), prompt)
                self.input["controls"][0]["tests"] = 99
                self.input["suggestion"].clear()
                self.assertEqual(result, json.loads((self.out / "result.json").read_bytes()))
                self.assertEqual(result["status"], status)
                self.assertEqual(result["sha256"], digest(UPDATED))
                record = json.dumps(result)
                for value in (self.rev, digest(DESIGN), digest(review), digest(SOURCE),
                              ticket()["question"], ticket()["suggestion"]["proposal"], PATH):
                    self.assertIn(value, record)
                self.assertEqual(self.file.read_bytes(), DIRTY)
                self.assertEqual(self.git("rev-parse", "HEAD"), self.rev)

    def invalid_output(self, stage, data, link=None):
        outputs = [DESIGN, UPDATED, None]
        outputs[stage] = data
        with self.assertRaises(ValueError):
            self.dispatch(outputs, link)
        self.assertEqual(self.calls, ROLES[:stage + 1])

    def test_invalid_outputs(self):
        for stage in range(3):
            with self.subTest(missing=stage):
                self.invalid_output(stage, None)
        self.invalid_output(0, b" \n")
        for data in (SOURCE, SOURCE.replace(b"\n", b"\r\n"), SOURCE + b"  \n",
                     SOURCE.replace(b"abc", b"xyz"), SOURCE.splitlines(True)[0] + b"    pass\n",
                     SOURCE[:-1], SOURCE + b"def (\n"):
            with self.subTest(data=data):
                self.invalid_output(1, data)

    def test_symlink_outputs(self):
        review = json.dumps(dict(verdict="PASS", sha256=digest(UPDATED), reason="ok")).encode()
        for stage, data in enumerate([DESIGN, UPDATED, review]):
            with self.subTest(stage=stage):
                self.invalid_output(stage, data, link=stage)

    def test_invalid_review(self):
        good = dict(verdict="PASS", sha256=digest(UPDATED), reason="ok")
        encoded = json.dumps(good)
        bad = ["{", "[]", '{"verdict":"PASS",' + encoded[1:], encoded + " trailing"]
        bad.extend(json.dumps(dict(good, **change)) for change in [
            dict(verdict="APPROVED"), dict(reason=" "), dict(extra=1),
            dict(sha256=digest(UPDATED.replace(b"\r\n", b"\n")))])
        for key in good:
            bad.append(json.dumps({k: v for k, v in good.items() if k != key}))
        for raw in bad:
            with self.subTest(raw=raw):
                self.invalid_output(2, raw.encode())

    def test_cli_rejects_changed_audit_before_dispatch(self):
        audit_file = self.root / "live.json"
        controls = self.root / "controls.json"
        original = json.dumps(audit()).encode()
        audit_file.write_bytes(original + b"\n")
        controls.write_bytes(json.dumps(dict(audit_sha256=digest(original), view="T01",
                                             index=0, rows=ticket()["controls"])).encode())
        argv = ["pm_suggestion_handoff", "--repo", str(self.repo), "--revision", self.rev,
                "--audit", str(audit_file), "--view", "T01", "--index", "0",
                "--controls", str(controls), "--output", str(self.fresh()), "--codex", sys.executable]
        popen = subprocess.Popen
        launches = []

        def git_only(args, *rest, **kwargs):
            if Path(args[0]).stem.lower() != "git":
                launches.append(args)
                self.fail("unexpected worker")
            return popen(args, *rest, **kwargs)

        with patch.object(sys, "argv", argv), patch.object(subprocess, "Popen", git_only):
            with self.assertRaises((ValueError, SystemExit)) as caught:
                runpy.run_module("tools.pm_suggestion_handoff", run_name="__main__")
        if isinstance(caught.exception, SystemExit):
            self.assertNotIn(caught.exception.code, (None, 0))
        self.assertEqual(launches, [])
