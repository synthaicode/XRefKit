"""Offline regression tests for coverage evidence and review diagnostics."""

import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from tools import pm_coverage as coverage
from tools import pm_review_podman as pod


PATH = "tests/test_sample.py"
VIEWS = ("T01", "T02", "T04")
NAVIGATION_ONLY = ("T03", "T05", "T06", "T07", "T08", "T09")


def finish(view, line, status="covered"):
    return json.dumps(dict(op="finish", checks=[
        dict(id=key, path=PATH, line=line, status=status, reason="Check the assertion.")
        for key in coverage.conditions(view)
    ]))


class EvidenceTests(unittest.TestCase):
    def test_condition_scope(self):
        def check(view, *patterns):
            text = " ".join(coverage.conditions(view).values()).lower()
            for pattern in patterns:
                self.assertRegex(text, pattern)
            return text

        literal = check("T01", "literal", "quot", "escap", "exact|verbatim|unchanged",
                        "context|syntax", "rewrit|rewrot", "code", "protect|preserv|intact")
        self.assertNotRegex(literal, r"detect unintended interpretation or execution|"
                                     r"\bdo tests (?:also )?(?:run|execute|verify execution)\b")
        check("T02", "paramete?ri[sz]", "accept|allow", "reject|den",
              "representative|example", "class|partition", "match|paired|correspond",
              "polic", "bound|edge", "combin|interact")
        auth = check("T04", "pre[- ]?flight", "approv", "profile", "target",
                     "before|prior to|preced", "credential")
        self.assertNotRegex(auth, r"for the same actor|require[s]? (?:the )?same actor")

    def audit(self, view, files, *replies, **options):
        self.prompts = []

        def invoke(raw):
            self.prompt_bytes = len(raw.encode())
            self.assertLessEqual(self.prompt_bytes, 65536)
            self.prompts.append(json.loads(raw))
            return replies[len(self.prompts) - 1]

        return coverage.run(view, files, "Check the requirement.", invoke, **options)

    def test_complete_first_prompt(self):
        for view in VIEWS:
            for size in (1, 80, 81, 400):
                with self.subTest(view=view, size=size):
                    lines = [f'assert "雪\\n" == value  # {i}  ' for i in range(size)]
                    files = {PATH: "\n".join(lines).encode()}
                    first = []
                    for _ in range(2):
                        result = self.audit(view, files, finish(view, size), preload=True, limit=2)
                        self.assertEqual(result["verdict"], "pass")
                        prompt, = self.prompts
                        first.append(prompt)
                    self.assertEqual(*first)
                    self.assertIs(prompt["preloaded"], True)
                    self.assertEqual(prompt["calls_left"], 2)
                    start = 1
                    for entry in prompt["history"]:
                        self.assertEqual((entry["op"], entry["path"], entry["start"]),
                                         ("read", PATH, start))
                        end = entry["end"]
                        self.assertTrue(start <= end < start + 80 and end <= size)
                        self.assertEqual(entry["lines"], [[n, lines[n - 1]]
                                                          for n in range(start, end + 1)])
                        self.assertIs(entry["eof"], end == size)
                        start = end + 1
                    self.assertEqual(start, size + 1)

    def test_t04_preloads_133_lines_without_widening_explicit_reads(self):
        lines = [f"assert approved  # {n}" for n in range(1, 134)]
        files = {PATH: "\n".join(lines).encode()}
        result = self.audit("T04", files, finish("T04", 133), preload=True, limit=5)
        self.assertEqual(result["verdict"], "pass")
        prompt, = self.prompts
        self.assertIs(prompt["preloaded"], True)
        self.assertEqual(prompt["calls_left"], 5)
        numbered = [[n, line] for n, line in enumerate(lines, 1)]
        self.assertEqual(prompt["history"], [
            dict(op="read", path=PATH, start=1, end=80, lines=numbered[:80], eof=False),
            dict(op="read", path=PATH, start=81, end=133, lines=numbered[80:], eof=True),
        ])

        def read(end):
            return json.dumps(dict(op="read", path=PATH, start=1, end=end))

        result = self.audit("T04", files, read(80), finish("T04", 80), preload=True)
        self.assertEqual(result["verdict"], "pass")
        self.assertEqual(len(self.prompts), 2)
        self.assertEqual(self.prompts[1]["history"], prompt["history"] + prompt["history"][:1])
        for end in (81, 133):
            with self.subTest(end=end), self.assertRaises(ValueError):
                self.audit("T04", files, read(end), finish("T04", end), preload=True)

    def test_preload_utf8_prompt_boundary(self):
        for view in VIEWS:
            with self.subTest(view=view):
                # No definitions to index. Each ASCII padding byte adds one prompt byte.
                source = "# 雪".encode()
                self.audit(view, {PATH: source}, finish(view, 1), preload=True)
                source += b"x" * (65536 - self.prompt_bytes)
                result = self.audit(view, {PATH: source}, finish(view, 1), preload=True)
                self.assertEqual(result["verdict"], "pass")
                prompt, = self.prompts
                self.assertEqual(self.prompt_bytes, 65536)
                self.assertIs(prompt["preloaded"], True)
                self.assertEqual(prompt["history"][0]["lines"], [[1, source.decode()]])
                with self.assertRaises(ValueError):
                    self.audit(view, {PATH: source + b"x"}, finish(view, 1), preload=True)
                prompt, = self.prompts
                self.assertEqual(prompt["history"], [])
                self.assertFalse(prompt.get("preloaded", False))

    def test_optional_index_cannot_displace_complete_reads(self):
        lines = [f"def test_{'a' * 200}_{i}(): pass" for i in range(180)]
        files = {PATH: "\n".join(lines).encode()}
        for view in VIEWS:
            with self.subTest(view=view):
                self.audit(view, files, finish(view, len(lines)), preload=True)
                prompt, = self.prompts
                self.assertIs(prompt["preloaded"], True)
                self.assertEqual([pair for read in prompt["history"] for pair in read["lines"]],
                                 [[n, line] for n, line in enumerate(lines, 1)])

    def test_navigation_has_no_implicit_evidence(self):
        small = {PATH: b"assert True"}
        large = ("assert True\n# " + "雪" * 24000).encode()
        cases = [(v, small, True) for v in NAVIGATION_ONLY]
        for view in VIEWS + NAVIGATION_ONLY:
            cases.append((view, small, None))
            cases.append((view, small, False))
        for view in VIEWS:
            for files in ({PATH: b""}, {PATH: b"assert True\n" * 401},
                          {PATH: large}, {**small, "other.py": b"pass"}):
                cases.append((view, files, True))
        for view, files, enabled in cases:
            with self.subTest(view=view, size=len(files[PATH]), count=len(files), preload=enabled):
                options = {} if enabled is None else {"preload": enabled}
                with self.assertRaises(ValueError):
                    self.audit(view, files, finish(view, 1), **options)
                prompt, = self.prompts
                self.assertEqual(prompt["history"], [])
                self.assertFalse(prompt.get("preloaded", False))
                if files[PATH]:
                    read = json.dumps(dict(op="read", path=PATH, start=1, end=1))
                    result = self.audit(view, files, read, finish(view, 1), **options)
                    self.assertEqual(result["verdict"], "pass")
                    self.assertEqual(len(self.prompts), 2)

    def test_blank_lines_are_never_evidence(self):
        read = json.dumps(dict(op="read", path=PATH, start=1, end=3))
        for view in VIEWS:
            for preload in (True, False):
                for line in (2, 3):
                    for status in ("covered", "gap", "unknown"):
                        with self.subTest(view=view, preload=preload, line=line, status=status):
                            replies = [] if preload else [read]
                            files = {PATH: b"assert True\n\n \t\n"}
                            with self.assertRaises(ValueError):
                                self.audit(view, files, *replies, finish(view, line, status),
                                           preload=preload)
                            self.assertEqual(len(self.prompts), len(replies) + 1)
                            lines = {n: text for entry in self.prompts[-1]["history"]
                                     for n, text in entry["lines"]}
                            self.assertEqual(lines[line], "" if line == 2 else " \t")


THREAD = dict(type="thread.started")
START = dict(type="turn.started")
TEXT = dict(type="item.completed", item=dict(type="agent_message", text="reply"))
DONE = dict(type="turn.completed")


def error(message="Reconnecting... 1/5"):
    return dict(type="error", message=message)


def stream(*events):
    return "\n".join(map(json.dumps, events))


class EventTests(unittest.TestCase):
    def test_recovered_turn(self):
        self.assertEqual(pod._events(stream(THREAD, START, TEXT, DONE)), 0)
        self.assertEqual(pod._events(stream(THREAD, START, error(), TEXT, DONE)), 1)
        errors = [error(f"Reconnecting... {i}/5") for i in range(1, 6)]
        errors[-1] = error("Reconnecting... 5/5 connection reset")
        self.assertEqual(pod._events(stream(THREAD, START, *errors, TEXT, DONE)), 5)

    def test_reconnect_does_not_relax_turn_validation(self):
        for message in ("failure", "Reconnecting... 0/5", "Reconnecting... 6/5",
                        "Reconnecting... 01/5", "Reconnecting... 1/4", "Reconnecting... 1/50",
                        "Reconnecting... 1/5:detail", "Reconnecting... 1/5\tdetail",
                        "ReconnectingXYZ 1/5", "prefix Reconnecting... 1/5"):
            with self.subTest(message=message), self.assertRaises(ValueError):
                pod._events(stream(THREAD, START, error(message), TEXT, DONE))
        tool = dict(type="item.started", item=dict(type="command_execution"))
        for events in (
            (error(), THREAD, START, TEXT, DONE),
            (THREAD, error(), START, TEXT, DONE),
            (THREAD, START, TEXT, DONE, error()),
            (THREAD, START, error(), tool, TEXT, DONE),
            (THREAD, START, error(), TEXT, dict(type="turn.failed"), DONE),
            (THREAD, START, error(), TEXT),
            (THREAD, START, error(), DONE),
            (THREAD, START, error(), dict(type="item.completed", item=dict(type="reasoning")), DONE),
        ):
            with self.subTest(events=events), self.assertRaises(ValueError):
                pod._events(stream(*events))


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.args = SimpleNamespace(probe=False, auth=Path("auth/key"), model="model",
                                    cli_dir=Path("cli"), output=Path("out"), question="Audit")
        self.mock(pod, "_auth", return_value=self.args.auth)
        self.mock(pod.socket, "gethostbyname", return_value="192.0.2.1")
        self.mock(pod.tempfile, "TemporaryDirectory").return_value.__enter__.return_value = "tmp"
        self.mock(pod, "Path")
        self.mock(pod, "validate_mounts")
        self.command = self.mock(pod, "_podman")

    def mock(self, target, name, **kwargs):
        replacement = patch.object(target, name, **kwargs)
        self.addCleanup(replacement.stop)
        return replacement.start()

    def test_selected_coverage_opts_in(self):
        cli = self.args.cli_dir = MagicMock()
        cli.resolve.return_value = cli
        binary = cli / "bin/codex"
        binary.resolve.return_value = binary
        self.mock(pod, "sys", platform="linux")
        self.mock(pod, "os", **{"getuid.return_value": 1003, "geteuid.return_value": 1003})
        self.mock(pod, "_digest", return_value=pod.CLI_SHA)
        self.command.return_value = "true"
        self.mock(pod, "write_manifest", return_value={"files": {}})
        self.mock(pod, "_save")
        self.mock(pod, "_step", side_effect=AssertionError("unexpected review"))
        run = self.mock(coverage, "run", return_value={})
        for view in VIEWS:
            run.reset_mock()
            pod.run_selected(self.args, {PATH: b"assert True"}, view)
            run.assert_called_once()
            self.assertIs(run.call_args.kwargs["preload"], True)

    def failed_step(self, failure, secret):
        record, stages, removed = {}, {}, []
        cid = "a" * 64
        code = 17 if failure == "nonzero" else 0

        def enter(stage):
            stages[stage] = record.get("stage")
            if stage == failure:
                raise ValueError(secret)

        def command(op, *args):
            if op == "create":
                return cid
            if op == "container":
                if "start" not in stages:
                    return json.dumps([dict(Id=cid, Image=pod.IMAGE, Mounts=[])])
                enter("inspect")
                return json.dumps([dict(State=dict(Status="exited", ExitCode=code))])
            if op == "start":
                enter("start")
                return stream(THREAD, START, error("Reconnecting... 1/5 " + secret), TEXT, DONE)
            if op == "rm":
                removed.append(args[-1])
                enter("cleanup")
                return ""
            self.fail(op)

        def events(output):
            enter("events")
            return 0

        def result(folder):
            enter("result")
            return "reply"

        self.command.side_effect = command
        with patch.object(pod, "_events", side_effect=events), \
                patch.object(pod, "read_result", side_effect=result), self.assertRaises(ValueError):
            pod._step(self.args, Path("sources"), "prompt", record, {})
        self.assertEqual(removed, [cid])
        self.assertNotIn(secret, json.dumps(record))
        if failure not in ("start", "inspect"):
            self.assertEqual(record["exit_code"], code)
        if failure == "nonzero":
            self.assertNotIn("events", stages)
        else:
            self.assertEqual(record["stage"], stages[failure])
        stage = record["stage"]
        self.assertIsInstance(stage, str)
        self.assertTrue(stage.strip())
        return stage

    def test_fixed_failure_stages_and_exit_status(self):
        stages = set()
        for failure in ("start", "inspect", "events", "result", "cleanup", "nonzero"):
            with self.subTest(failure=failure):
                stage = self.failed_step(failure, "private-log-one")
                self.assertEqual(stage, self.failed_step(failure, "private-log-two"))
                if failure != "nonzero":
                    self.assertNotIn(stage, stages)
                    stages.add(stage)
