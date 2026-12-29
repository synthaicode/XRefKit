from .desktop_compat import PUBLISHED_LEGACY


if not PUBLISHED_LEGACY:
    import json
    from contextlib import contextmanager
    from unittest.mock import patch

    import pytest

    from xrefkit_skills_project_management import pm_codex, task_runner
    from xrefkit_skills_project_management.runtime_bridge import PMBridge

    KEY = ["C1", "a" * 64]

    @contextmanager
    def managed_calls(folder, stage, replies):
        ids = []
        events = []
        answers = iter(replies)

        class Control:
            def reserve(self, key, call):
                assert key == KEY
                assert call["stage"] == stage
                ids.append(call["call_id"])
                events.append(("reserve", ids[-1]))
                return dict(status="allowed", generation="g1")

            def start(self, cid, generation):
                events.append(("start", cid))
                return dict(status="running", external_id="ext-" + cid)

            def record_result(self, cid, generation, receipt):
                assert receipt["outcome"] == "success"
                events.append(("result", cid))
                return dict(status="succeeded")

        def respond(prompt, dest, **kwargs):
            events.append(("model", ids[-1]))
            return next(answers)

        with (
            patch.object(pm_codex, "available", return_value=True),
            patch.object(pm_codex, "respond", respond),
            patch("subprocess.run", side_effect=AssertionError("unexpected CLI")),
            PMBridge(Control(), folder).bind(KEY),
        ):
            yield ids
        assert len(ids) == len(set(ids)) == len(replies)
        assert events == [
            (step, cid) for cid in ids for step in ("reserve", "start", "model", "result")
        ]

    def test_checked_retry_has_stable_identity_and_refuses_replay(tmp_path):
        def create():
            return pm_codex.checked("text", tmp_path / "execution.json", json.loads, stage="create")

        def run():
            with managed_calls(tmp_path, "create", ["malformed", '{"ok": true}']) as ids:
                assert create() == {"ok": True}
                assert len(ids) == 2
                with pytest.raises(OSError):
                    create()
            return ids

        assert run() == run()

    def test_review_calls_distinguish_rechecks_and_returns(tmp_path):
        payload = {"assignment": {"project_id": "P"}, "_wire": {"x": "y"}}
        second = tmp_path / "attempt-2"
        second.mkdir()
        with managed_calls(tmp_path, "review", ["approved"] * 4):
            for folder in (tmp_path, second):
                for name in ("quality", "quality-recheck"):
                    reply = task_runner._ask("codex", folder, name, "text", payload)
                    assert reply == {"raw": "approved"}
