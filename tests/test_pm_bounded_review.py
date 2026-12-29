"""Offline launch histories through run_selected and both real review runners."""

from contextlib import nullcontext
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tools import pm_coverage, pm_review_podman as pod


SEARCH = '{"op":"search","query":"flag"}'
READ = '{"op":"read","path":"a.py","start":1,"end":1}'
VIEWS = (None, "T03")  # T03 requires explicit reads, like regular review.


def finish(view, verdict="pass", line=1):
    citation = dict(path="a.py", line=line, reason="flag assignment")
    if view is None:
        return json.dumps(dict(op="finish", verdict=verdict, **citation))
    status = {"pass": "covered", "fail": "gap", "unknown": "unknown"}[verdict]
    checks = [dict(id=key, status=status, **citation) for key in pm_coverage.conditions(view)]
    return json.dumps(dict(op="finish", checks=checks))


class BoundedReviewTests(unittest.TestCase):
    def review(self, view, script, statuses, verdict=None, *, notify=False,
               adapter=False, cleanup=None):
        if adapter and os.name == "nt":
            self.skipTest("Linux bind mounts reject Windows drive letters")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            cli = root / "cli"
            (cli / "bin").mkdir(parents=True)
            (cli / "bin/codex").write_bytes(b"fixture")
            out = root / "review"
            args = SimpleNamespace(probe=False, auth=root / "private/auth", cli_dir=cli,
                                   output=out, revision="a" * 40, root="src", model="offline",
                                   question="Is flag assigned?")
            now = 5000
            prompts = []

            def step(args, sources, prompt, record, hashes):
                nonlocal now
                prompts.append(prompt)
                n = len(prompts)
                self.assertLessEqual(n, len(script), "unexpected launch")
                record.update(stage="start", container_id=f"{n:064x}", cleanup_confirmed=True)
                action = script[n - 1]
                if isinstance(action, tuple):
                    seconds, action = action
                    now += seconds
                if action in ("timeout", "cleanup", "unconfirmed"):
                    now += 1200
                    if action != "timeout":
                        record["cleanup_confirmed"] = False
                    if action == "cleanup":
                        record["cleanup_failed"] = True
                    raise subprocess.TimeoutExpired(["podman", "start", "-a"], 1200)
                if action in ("exit", "unknown"):
                    if action == "exit":
                        record.update(exit_code=17, exit_status="exited")
                    raise pod._StartFailed("Podman start failed")
                if action in ("identity", "mounts", "auth", "unsafe result"):
                    record["stage"] = {"auth": "setup", "unsafe result": "result"}.get(
                        action, "mounts")
                    raise ValueError(action)
                return action

            outputs, lifecycle, inspected = [], [], []
            mounts = []
            cid = action = None

            def run(cmd, **kwargs):
                nonlocal now, cid, action, mounts
                self.assertEqual(cmd[0], "podman")
                args = cmd[2:] if cmd[1] == "--remote=false" else cmd[1:]
                code, stdout = 0, ""
                if args[0] == "info":
                    stdout = "true"
                elif args[0] == "create":
                    lifecycle.append("create")
                    cid = f"{len(outputs) + 1:064x}"
                    mounts = []
                    for i, arg in enumerate(args):
                        if arg == "--volume":
                            src, dest, mode = args[i + 1].split(":")
                            mounts.append(dict(Type="bind", Source=src, Destination=dest, RW=mode == "rw"))
                            if dest == "/output":
                                outputs.append(Path(src).resolve())
                            if dest == "/input/request":
                                prompts.append(Path(src).read_bytes().decode())
                    action = None
                    now += 3
                    stdout = cid
                elif args == ["container", "inspect", cid]:
                    if action is None:
                        now += 2
                    else:
                        inspected.append(action)
                    if action == "inspect_error":
                        code = 125
                    state = dict(Status="running" if action == "running" else "exited",
                                 ExitCode=17 if action in ("running", "exit") else 0)
                    stdout = json.dumps([dict(Id=cid, Image=pod.IMAGE, Mounts=mounts, State=state)])
                elif args == ["start", "-a", cid]:
                    lifecycle.append("start")
                    self.assertEqual(kwargs.get("timeout"), pod.HARD_SECONDS - 5)
                    action = script[len(outputs) - 1]
                    if action == "timeout":
                        now += kwargs["timeout"]
                        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
                    if action in ("exit", "running", "inspect_error"):
                        code = 17
                    else:
                        (outputs[-1] / "result.json").write_bytes(action.encode())
                        stdout = "\n".join(map(json.dumps, [
                            dict(type="thread.started"), dict(type="turn.started"),
                            dict(type="item.completed", item=dict(type="agent_message", text=action)),
                            dict(type="turn.completed"),
                        ]))
                elif args == ["rm", "-f", cid]:
                    lifecycle.append("rm")
                    if len(outputs) == len(script) and cleanup == "rm":
                        code = 125
                elif args == ["container", "exists", cid]:
                    lifecycle.append("exists")
                    code = cleanup if len(outputs) == len(script) and cleanup in (0, 125) else 1
                else:
                    lifecycle.append(args)
                    self.fail(f"unexpected Podman arguments {args}")
                result = subprocess.CompletedProcess(cmd, code, stdout.encode())
                if kwargs.get("check"):
                    result.check_returncode()
                return result

            # Keep the Linux adapter's /tmp and UID checks local to this fixture.
            with (
                patch.object(pod, "sys", SimpleNamespace(platform="linux")),
                patch.object(pod.os, "getuid", return_value=1003, create=True),
                patch.object(pod.os, "geteuid", return_value=1003, create=True),
                patch.object(pod, "CLI_SHA", hashlib.sha256(b"fixture").hexdigest()),
                patch.object(pod, "_auth", return_value=args.auth),
                patch.object(pod.socket, "gethostbyname", return_value="192.0.2.1"),
                patch.object(subprocess, "run", side_effect=run),
                nullcontext() if adapter else patch.object(pod, "_podman", return_value="true"),
                patch.object(pod, "tempfile") as temp,
                patch.object(pod.time, "monotonic", side_effect=lambda: now),
                nullcontext() if adapter else patch.object(pod, "_step", step),
            ):
                temp.TemporaryDirectory.side_effect = lambda **kw: tempfile.TemporaryDirectory(dir=root)
                try:
                    pod.run_selected(args, {"a.py": b"flag = True\nother = False\n"}, view)
                except (ValueError, RuntimeError, subprocess.TimeoutExpired):
                    if verdict is not None:
                        raise

            if adapter:
                expected = ["create", "start", "rm", "exists"] * len(script)
                if cleanup == "rm" and lifecycle[-1:] == ["rm"]:
                    expected.pop()
                self.assertEqual(lifecycle, expected)
                self.assertEqual(len(set(outputs)), len(script))
                for action in script:
                    if action in ("exit", "running", "inspect_error"):
                        self.assertIn(action, inspected)
            self.assertEqual(len(prompts), len(script))
            paths = [out / f"step-{i}.json" for i in range(1, len(script) + 1)]
            self.assertCountEqual(out.glob("step-*.json"), paths)
            rows = [json.loads(path.read_text()) for path in paths]
            expected = statuses.split()
            self.assertEqual(len(rows), len(expected))
            self.assertEqual(len({r["attempt_id"] for r in rows}), len(rows))
            for n, (row, prompt) in enumerate(zip(rows, prompts), 1):
                self.assertIn(row["status"], expected[n - 1].split("|"))
                self.assertTrue(row["attempt_id"])
                self.assertIs(type(row["soft_wait"]), bool)
                self.assertTrue(row["started"] and row["ended"])
                self.assertEqual(row["model"], args.model)
                self.assertEqual(row["container_id"], f"{n:064x}")
                self.assertEqual(row["prompt_sha256"], hashlib.sha256(prompt.encode()).hexdigest())
                if row["status"] == "completed":
                    raw = script[n - 1]
                    response = raw[1] if isinstance(raw, tuple) else raw
                    self.assertEqual(row["response_sha256"], hashlib.sha256(response.encode()).hexdigest())
            candidate = out / "candidate.json"
            if verdict is None:
                self.assertFalse(candidate.exists())
            else:
                self.assertEqual(json.loads(candidate.read_text())["verdict"], verdict)
                self.assertFalse((out / "notification.json").exists())
            if notify:
                self.assertTrue(json.loads((out / "notification.json").read_text()))
            return rows

    def test_defaults(self):
        self.assertEqual((pod.SOFT_SECONDS, pod.HARD_SECONDS), (600, 1200))

    def test_adapter_remaining_deadline_and_confirmed_retries(self):
        for view in VIEWS:
            for hard in (1200, 12):
                with (self.subTest(view=view, hard=hard), patch.object(pod, "HARD_SECONDS", hard),
                      patch.object(pod, "SOFT_SECONDS", hard // 2)):
                    rows = self.review(view, ["timeout", "exit", READ, finish(view)],
                                       "timeout abnormal_exit completed completed", "pass", adapter=True)
                    self.assertEqual(rows[1]["exit_code"], 17)

    def test_adapter_unconfirmed_exit_stops(self):
        for view in VIEWS:
            for action in ("running", "inspect_error"):
                with self.subTest(view=view, action=action):
                    self.review(view, [action], "failed", adapter=True)

    def test_adapter_cleanup_failure_blocks_retry_and_publication(self):
        for view in VIEWS:
            for cleanup in ("rm", 0, 125):
                for script, statuses in ((["timeout"], "timeout|failed"),
                                         ([READ, finish(view)], "completed failed")):
                    with self.subTest(view=view, cleanup=cleanup, statuses=statuses):
                        self.review(view, script, statuses, adapter=True, cleanup=cleanup, notify=True)

    def test_navigation_and_final_verdicts(self):
        for view in VIEWS:
            for verdict in (("pass", "fail", "unknown") if view else ("pass", "fail")):
                with self.subTest(view=view, verdict=verdict):
                    rows = self.review(view, [SEARCH, (601, READ), (1199, finish(view, verdict))],
                                       "completed completed completed", verdict)
                    self.assertEqual([r["soft_wait"] for r in rows], [False, True, True])

    def test_expired_pass_cannot_be_published(self):
        for view in VIEWS:
            with self.subTest(view=view):
                rows = self.review(view, [READ, (1200, finish(view)), (1201, finish(view)),
                                          finish(view, "fail")],
                                   "completed timeout timeout completed", "fail")
                self.assertEqual([r["soft_wait"] for r in rows], [False, True, True, False])

    def test_expired_read_grants_no_evidence(self):
        with patch.object(pod, "SOFT_SECONDS", 2), patch.object(pod, "HARD_SECONDS", 4):
            for view in VIEWS:
                with self.subTest(view=view):
                    rows = self.review(view, [(4, READ), finish(view)], "timeout completed|failed")
                    self.assertTrue(rows[0]["soft_wait"])

    def test_transient_failures_recover_across_navigation(self):
        for view in VIEWS:
            with self.subTest(view=view):
                rows = self.review(view, ["timeout", SEARCH, READ, "exit", finish(view)],
                                   "timeout completed completed abnormal_exit completed", "pass")
                self.assertEqual(rows[3]["exit_code"], 17)

    def test_malformed_finish_recovers_after_read(self):
        coverage = json.loads(finish("T03"))
        del coverage["checks"][0]["reason"]
        for view, malformed in ((None, finish(None, line="1")), ("T03", json.dumps(coverage))):
            with self.subTest(view=view):
                self.review(view, [READ, malformed, finish(view)],
                            "completed malformed completed", "pass")

    def test_format_retries_leave_all_five_navigation_and_finish_calls(self):
        for view in VIEWS:
            with self.subTest(view=view):
                self.review(view, ["{", SEARCH, READ, '{"op":"finish"}', SEARCH, READ, finish(view)],
                            "malformed completed completed malformed completed completed completed", "pass")

    def test_strict_json_and_field_types(self):
        duplicate = '{"op":"search","op":"search","query":"flag"}'
        for view in VIEWS:
            with self.subTest(view=view):
                self.review(view, [duplicate, '{"op":"search","query":17}', READ, finish(view)],
                            "malformed malformed completed completed", "pass")

    def test_one_shared_retry_budget(self):
        for view in VIEWS:
            for script, statuses in (
                (["timeout", READ, "exit", "{"], "timeout completed abnormal_exit malformed"),
                (["{", SEARCH, "timeout", READ, "exit"], "malformed completed timeout completed abnormal_exit"),
                (["exit", "{}", "timeout"], "abnormal_exit malformed timeout"),
                (["{"] * 3, "malformed malformed malformed"),
                ([READ] + [(1200, finish(view))] * 3, "completed timeout timeout timeout"),
            ):
                with self.subTest(view=view, statuses=statuses):
                    self.review(view, script, statuses, notify=True)

    def test_cleanup_blocks_retry(self):
        for view in VIEWS:
            for action in ("cleanup", "unconfirmed"):
                with self.subTest(view=view, action=action):
                    self.review(view, [action], "failed|timeout", notify=True)

    def test_untrusted_failures_are_terminal(self):
        for view in VIEWS:
            for action in ("identity", "mounts", "auth", "unsafe result", "unknown"):
                with self.subTest(view=view, action=action):
                    self.review(view, [action], "failed")

    def test_search_and_unread_lines_cannot_authorize_citations(self):
        for view in VIEWS:
            for operation, line in ((SEARCH, 1), (READ, 2)):
                with self.subTest(view=view, operation=operation):
                    self.review(view, [operation, finish(view, line=line)], "completed completed|failed")
