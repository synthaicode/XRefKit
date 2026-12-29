"""Exercise the built-in task workers through the real PM controller, offline."""
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from textwrap import dedent

import pytest

from .desktop_compat import PUBLISHED_LEGACY


if not PUBLISHED_LEGACY:
    from xrefkit_skills_project_management import pm_codex, runtime_bridge, task_runner, task_skill
    from xrefkit_skills_project_management import confirmation_interpreter, process
    from .test_process import approve, plan_fixture, review


    @pytest.fixture
    def offline(monkeypatch):
        from xrefkit import responses

        def unexpected(*args, **kwargs):
            pytest.fail("unexpected API or subprocess fallback")

        monkeypatch.setattr(responses, "respond", unexpected)
        monkeypatch.setattr(subprocess, "run", unexpected)
        monkeypatch.setenv("XREFKIT_PM_OPEN_PROGRESS", "0")
        monkeypatch.setenv("XREFKIT_PM_CODEX_EXE", sys.executable)


    @pytest.fixture
    def stages(offline, monkeypatch):
        stages = []
        original = runtime_bridge.managed_prompt

        def spy(stage, invoke):
            stages.append(stage)
            return original(stage, invoke)

        for module in (runtime_bridge, pm_codex, task_runner, confirmation_interpreter):
            if getattr(module, "managed_prompt", None) is original:
                monkeypatch.setattr(module, "managed_prompt", spy)
        return stages


    @pytest.fixture
    def managed(stages, monkeypatch):
        # Only tests replacing respond may bypass executable validation.
        monkeypatch.setattr(pm_codex, "available", lambda: True)
        return stages


    @pytest.fixture
    def assignment(tmp_path, monkeypatch, capsys, offline):
        monkeypatch.delenv("XREFKIT_PM_RUNNER", raising=False)
        monkeypatch.delenv("XREFKIT_PM_ANALYZER", raising=False)
        monkeypatch.setenv("OPENAI_API_KEY", "offline-credential")
        root = tmp_path / "project A"
        root.mkdir()
        plan = plan_fixture(root)
        plan["work_groups"][0]["tasks"][0].update(
            capability="draft an upgrade summary", completion="summary ready",
            verification="nonempty summary",
        )
        digest = process.record(root, "propose", plan)["plan_hash"]
        approve(root, digest)
        monkeypatch.chdir(tmp_path)

        def advance():
            assert process.main(["advance", root.name, "2026-12-03"]) == 0
            return json.loads(capsys.readouterr().out)

        return root, digest, advance


    def test_proposal_cannot_dispatch_without_approval(tmp_path, offline):
        worker = task_runner.configured_worker(tmp_path, "codex")
        outcome = process.receive(tmp_path, "propose", plan_fixture(tmp_path), "2026-12-03", worker)
        assert outcome["stop"] == "awaiting_plan_approval"
        assert outcome["results"] == []
        assert [event["operation"] for event in process._events(tmp_path)] == ["propose"]


    @pytest.mark.parametrize("status", ["done", "blocked"])
    @pytest.mark.parametrize("mode", [None, "codex"])
    def test_codex_routes_only_after_confirmation(assignment, monkeypatch, status, mode, managed):
        if mode:
            monkeypatch.setenv("XREFKIT_PM_RUNNER", mode)
        root, digest, advance = assignment
        calls = []
        result = ({"status": "done", "content": "Upgrade summary 休日"}
                  if status == "done" else {"status": "blocked", "reason": "Missing brief"})

        def respond(prompt, dest, *, shared_context=None):
            assert Path(dest).resolve().is_relative_to(root)
            calls.append(prompt)
            return json.dumps(result if len(calls) == 1 else {"status": "pass", "reason": "Summary present"})

        monkeypatch.setattr(pm_codex, "respond", respond)
        assert not advance()["results"]
        assert not calls and not managed
        review(root, digest, "design")
        receipt, = advance()["results"]
        assert receipt["status"] == status
        assert receipt["dispatch_id"] in process.current(root)["executions"]
        assert receipt["evidence_refs"]
        if status == "done":
            assert receipt["finished_on"] == "2026-12-03"
            files = [(root / ref).resolve() for ref in receipt["evidence_refs"]]
            assert any(path.is_relative_to(root) and path.is_file()
                       and "Upgrade summary" in path.read_text(encoding="utf-8") for path in files)
        else:
            assert receipt["reason"] == "Missing brief"
            assert "finished_on" not in receipt
        assert not advance()["results"]
        assert len(calls) == (2 if status == "done" else 1)
        assert managed == (["create", "review"] if status == "done" else ["create"])
        prompt = calls[0]
        assert "draft an upgrade summary" in prompt
        assert "offline-credential" not in prompt


    def test_invalid_output_stops_after_one_return(assignment, monkeypatch, managed):
        root, digest, advance = assignment
        review(root, digest, "design")
        calls = []

        def malformed(*args, **kwargs):
            calls.append(1)
            return '{"status":"done","content":"","evidence_refs":["invented"]}'

        monkeypatch.setattr(pm_codex, "respond", malformed)
        monkeypatch.setattr(confirmation_interpreter, "run_json_prompt",
                            lambda *a, **kw: pytest.fail("Unexpected fallback to Codex"))
        first = advance()
        assert first["stop"] == "reconciliation_required"
        assert not first["results"]
        assert advance()["dispatch_id"] == first["dispatch_id"]
        assert calls == [1, 1]
        assert managed == ["create", "create"]


    def test_removed_backend_stops_before_dispatch(assignment, monkeypatch):
        root, digest, advance = assignment
        review(root, digest, "design")
        history = root / "process-history.json"
        before = history.read_bytes()
        monkeypatch.setenv("XREFKIT_PM_RUNNER", "responses")

        with pytest.raises(SystemExit):
            advance()
        assert history.read_bytes() == before
        assert not process.current(root)["executions"]


    @pytest.mark.parametrize("verdict", ["pass", "blocked", "malformed"])
    def test_skill_products_are_verified_and_handed_off(tmp_path, monkeypatch, verdict, managed):
        from importlib.metadata import version
        from xrefkit_skills_project_management import process_blocks
        from .test_process import block_plan

        plan = block_plan(tmp_path)
        tasks = plan["work_groups"][0]["tasks"]
        for task in tasks:
            task.update(skill="work_progress_coordination", skill_version=version("xrefkit-skills-project-management"))
        digest = process.record(tmp_path, "propose", plan)["plan_hash"]
        approve(tmp_path, digest)
        review(tmp_path, digest, "design")
        monkeypatch.setenv("OPENAI_API_KEY", "offline-credential")
        calls = []
        events = []
        original = runtime_bridge.managed_prompt

        def observe(stage, invoke):
            def tracked():
                events.append(("enter", stage))
                try:
                    return invoke()
                finally:
                    events.append(("exit", stage))

            return original(stage, tracked)

        for module in (runtime_bridge, pm_codex, task_runner, confirmation_interpreter, task_skill):
            if getattr(module, "managed_prompt", None) is original:
                monkeypatch.setattr(module, "managed_prompt", observe)

        created_key = None

        def model(data):
            nonlocal created_key
            if "candidate" in data:
                assert created_key is not None
                assert data["assignment"]["work"]["outputs"] == [created_key]
                assert data["candidate"] == {created_key: "draft " + created_key}
                calls.append("review")
                return {"status": verdict, "reason": "Review outcome"}
            key, = data["work"]["outputs"]
            created_key = key
            calls.append(key)
            if key == "publish":
                assert data["input_content"] == {"assemble": "draft assemble", "build": "draft build"}
            return {"status": "done", "products": {key: "draft " + key}}

        def respond(prompt, dest, *, shared_context=None):
            data = json.loads(prompt.splitlines()[-1])
            events.append(("model", "review" if "candidate" in data else "create"))
            return json.dumps(model(data))

        monkeypatch.setattr(pm_codex, "respond", respond)
        worker = task_runner.configured_worker(tmp_path, "codex")
        result = process.advance(tmp_path, "2026-12-03", worker)
        expected = ["review" if call == "review" else "create" for call in calls]
        assert managed == expected
        assert events == [(event, stage) for stage in expected for event in ("enter", "model", "exit")]
        if verdict != "pass":
            assert result["stop"] == ("requirements_analysis" if verdict == "blocked" else "reconciliation_required")
            assert all(receipt["status"] == "blocked" for receipt in result["results"])
            assert "publish" not in calls and not list(tmp_path.rglob("product-*.txt"))
            return
        assert result["stop"] == "no_eligible_task", result["results"]
        assert len(result["results"]) == 3
        assert managed == ["create", "review"] * 3
        for receipt in result["results"]:
            assert receipt["status"] == "done"
            key, = receipt["products"]
            task = next(t for t in tasks if t["id"] == key)
            ref = receipt["products"][key]
            assert hashlib.sha256((tmp_path / ref["path"]).read_bytes()).hexdigest() == ref["sha256"]
            assert process.current(tmp_path)["executions"][receipt["dispatch_id"]]["status"] == "done"
            process_blocks.verify_run(tmp_path, receipt["dispatch_id"], task, receipt)
        assert not process.advance(tmp_path, "2026-12-03", worker)["results"]


    @pytest.mark.parametrize("setting", ["", "response", "null"])
    def test_invalid_setting_stops_before_dispatch(assignment, monkeypatch, setting):
        root, digest, advance = assignment
        review(root, digest, "design")
        monkeypatch.setenv("XREFKIT_PM_RUNNER", setting)
        with pytest.raises(SystemExit):
            advance()
        assert not process.current(root)["executions"]


    def test_codex_worker_configures_without_openai_runtime():
        import xrefkit
        import xrefkit_skills_project_management

        roots = [
            str(Path(pkg.__file__).resolve().parents[1])
            for pkg in (xrefkit, xrefkit_skills_project_management)
        ]
        script = dedent("""
            import sys

            sys.path[:0] = sys.argv[1:-1]
            sys.modules['xrefkit_openai_runtime'] = None
            sys.modules['xrefkit_openai_runtime.direct'] = None

            import pytest

            raise SystemExit(pytest.main(['-q', sys.argv[-1], '-k', 'routes_only_after_confirmation and codex']))
        """)
        result = subprocess.run(
            [sys.executable, "-I", "-c", script, *roots, str(Path(__file__).resolve())],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert result.returncode == 0, result.stdout + result.stderr


    def test_missing_codex_does_not_start_api(assignment, monkeypatch):
        root, digest, advance = assignment
        review(root, digest, "design")
        monkeypatch.setenv("XREFKIT_PM_CODEX_EXE", str(root / "missing.exe"))
        history = root / "process-history.json"
        before = history.read_bytes()
        with pytest.raises(OSError) as error:
            task_runner.configured_worker(root, "codex")
        assert not isinstance(error.value, ValueError)
        with pytest.raises(SystemExit):
            advance()
        assert history.read_bytes() == before
        assert not process.current(root)["executions"]


    def test_review_rejects_unperformed_work(assignment, monkeypatch, managed):
        root, digest, advance = assignment
        review(root, digest, "design")
        replies = iter([{"status": "done", "content": "I cannot run the tests."},
                        {"status": "blocked", "reason": "Expected output missing"}])
        monkeypatch.setattr(pm_codex, "respond", lambda *a, **kw: json.dumps(next(replies)))
        receipt, = advance()["results"]
        assert receipt["status"] == "blocked"
        assert managed == ["create", "review"]
        assert not list(root.rglob("result.txt"))


    @pytest.mark.parametrize("entry", ["configured", "direct"])
    @pytest.mark.parametrize("mode", ["codex", "responses", "other"])
    def test_builtin_modes(tmp_path, monkeypatch, managed, entry, mode):
        monkeypatch.setenv("OPENAI_API_KEY", "offline-credential")
        request = dict(dispatch_id="a" * 64, as_of="2026-12-03")
        replies = iter([dict(status="done", content="report"), dict(status="pass", reason="checked")])
        monkeypatch.setattr(pm_codex, "respond", lambda *a, **kw: json.dumps(next(replies)))

        if mode != "codex":
            if entry == "configured":
                with pytest.raises(ValueError):
                    task_runner.configured_worker(tmp_path, mode)
            else:
                with pytest.raises(ValueError):
                    task_runner.run(tmp_path, mode, request)
            assert not managed
            assert not (tmp_path / "work" / "pm-tasks").exists()
            return
        if entry == "configured":
            result = task_runner.configured_worker(tmp_path, mode)(request)
        else:
            result = task_runner.run(tmp_path, mode, request)
        assert result["status"] == "done"
        assert managed == ["create", "review"]


    def test_custom_command_is_separate(assignment, monkeypatch):
        root, digest, advance = assignment
        review(root, digest, "design")
        command = [sys.executable, "custom runner.py"]
        monkeypatch.setenv("XREFKIT_PM_RUNNER", json.dumps(command))
        monkeypatch.delenv("XREFKIT_PM_CODEX_EXE")
        calls = []

        def custom(argv, **kwargs):
            assert argv == command and Path(kwargs["cwd"]).resolve() == root.resolve()
            dispatch = json.loads(kwargs["input"])["dispatch_id"]
            calls.append(dispatch)
            result = dict(dispatch_id=dispatch, status="done", finished_on="2026-12-03",
                          evidence_refs=["custom/report"])
            return subprocess.CompletedProcess(argv, 0, json.dumps(result).encode())

        monkeypatch.setattr(subprocess, "run", custom)
        receipt, = advance()["results"]
        assert receipt["status"] == "done"
        assert calls == [receipt["dispatch_id"]]


    def test_fixed_cli_after_preflight(assignment, monkeypatch, stages):
        from .test_desktop_codex import reply

        root, digest, _ = assignment
        review(root, digest, "design")
        worker = task_runner.configured_worker(root, "codex")
        assert not process.current(root)["executions"]
        alternate = root / "different-bin"
        alternate.mkdir()
        for name in ("codex", "codex.exe"):
            (alternate / name).touch(mode=0o755)
        monkeypatch.setenv("PATH", str(alternate))
        monkeypatch.setenv("XREFKIT_PM_CODEX_EXE", str((alternate / "codex.exe").resolve()))
        monkeypatch.setenv("AZURE_OPENAI_API_KEY", "azure-secret")
        monkeypatch.setenv("CODEX_API_KEY", "codex-secret")
        answers = iter(["malformed", '{"status":"done","content":"report"}',
                        '{"status":"pass","reason":"checked"}'])
        calls = []

        def launch(argv, **kwargs):
            dispatch, = process.current(root)["executions"].keys()
            calls.append(dispatch)
            assert Path(argv[0]) == Path(sys.executable).resolve()
            assert {"OPENAI_API_KEY", "AZURE_OPENAI_API_KEY", "CODEX_API_KEY"}.isdisjoint(kwargs["env"])
            for secret in ("offline-credential", "azure-secret", "codex-secret"):
                assert secret not in str(argv) and secret.encode() not in kwargs["input"]
            return reply(next(answers))(argv, **kwargs)

        monkeypatch.setattr(subprocess, "run", launch)
        receipt, = process.advance(root, "2026-12-03", worker)["results"]
        assert receipt["status"] == "done"
        assert calls == [receipt["dispatch_id"]] * 3
        assert stages == ["create", "create", "review"]
        assert len(list(root.rglob("*.usage.json"))) == 3


    def test_uncertain_dispatch_accepts_late_completion_once(assignment, monkeypatch, managed):
        root, digest, advance = assignment
        review(root, digest, "design")

        def uncertain(*args, **kwargs):
            raise pm_codex.Incomplete("lost reply")

        monkeypatch.setattr(pm_codex, "respond", uncertain)
        first = advance()
        assert first["stop"] == "reconciliation_required"
        dispatch = first["dispatch_id"]
        assert advance()["dispatch_id"] == dispatch
        assert process.current(root)["executions"][dispatch]["status"] == "running"
        (root / "late.txt").write_bytes(b"report")
        late = dict(dispatch_id=dispatch, status="done", evidence_refs=["late.txt"], finished_on="2026-12-03")
        assert process.reconcile(root, late) == late
        assert not advance()["results"]
        assert managed == ["create"]
        assert [e["value"] for e in process._events(root) if e["operation"] == "task_result"] == [late]


    @pytest.mark.parametrize("second", ["pass", "format", "quality", "saved", "uncertain"])
    def test_managed_document_returns(tmp_path, monkeypatch, managed, second):
        """MAX_RETURNS=1 is shared by format, saved-file and quality failures."""
        assert task_runner.MAX_RETURNS == 1
        request = dict(dispatch_id="d" * 64, plan_hash="b" * 64, project_id="p",
                       as_of="2026-12-20", stage="skill_run", work={"outputs": ["answer"]})
        finished = []
        monkeypatch.setattr(task_skill, "open_task", lambda *a: (None, "procedure"))
        monkeypatch.setattr(task_skill, "inputs", lambda *a: {})
        monkeypatch.setattr(task_skill, "finish", lambda *a: finished.append(1) or {"path": "log"})
        save = task_runner._save

        def persist(root, path, text):
            ref = save(root, path, text)
            if second == "saved" and path.name == "product-0.txt":
                path.write_bytes(b"changed")
            return ref

        def respond(prompt, dest, *, shared_context):
            if dest.stem == "execution":
                if dest.parent.name == request["dispatch_id"] or second == "format":
                    return "invalid"
                return "DOCUMENT\nreport"
            assert json.loads(prompt)["candidate"] == {"answer": "report"}
            if second == "uncertain":
                raise pm_codex.Incomplete("review reply lost")
            return "PASS\nchecked" if second == "pass" else "BLOCKED\ncontent missing evidence"

        monkeypatch.setattr(task_runner, "_save", persist)
        monkeypatch.setattr(pm_codex, "respond", respond)
        folder = tmp_path / "work" / "pm-tasks" / request["dispatch_id"]
        if second == "uncertain":
            with pytest.raises(OSError):
                task_runner.run(tmp_path, "codex", request)
            assert managed == ["create", "create", "review"] and not finished
            held = json.loads((folder / "attempt-2" / "attempt.json").read_bytes())
            assert held["action"] == "hold" and held["calls"][-1]["state"] == "unknown"
            return
        result = task_runner.run(tmp_path, "codex", request)
        assert result["dispatch_id"] == request["dispatch_id"]
        assert managed == ["create", "create"] + (["review"] if second in ("pass", "quality") else [])
        first, last = [json.loads((p / "attempt.json").read_bytes()) for p in (folder, folder / "attempt-2")]
        assert first["action"] == "return_to_executor"
        assert [first["returns"], last["returns"]] == [0, 1]
        assert first["dispatch_id"] == last["dispatch_id"] == result["dispatch_id"]
        assert not (folder / "attempt-3").exists()
        if second == "pass":
            assert result["status"] == "done" and finished == [1]
            assert last["checker"] == last["reviewer"] == "pass"
            ref = result["products"]["answer"]
            assert (tmp_path / ref["path"]).read_bytes() == b"report"
            assert ref["sha256"] == hashlib.sha256(b"report").hexdigest()
        else:
            assert result["status"] == "blocked" and not finished
            assert last["action"] == "limit"


    def test_explicit_document_retry_keeps_prior_receipts(tmp_path, monkeypatch, stages):
        from .test_desktop_codex import reply
        from .test_desktop_documents import Host, allowed
        from xrefkit_skills_project_management.desktop_documents import Assignment, authorize_retry

        host = Host(tmp_path)
        proposal = host.turn("new", document=host.doc)
        host.decide(proposal)
        revision = proposal["plan_hash"]
        monkeypatch.setattr(task_skill, "open_task", lambda *a: (None, "procedure"))
        monkeypatch.setattr(task_skill, "inputs", lambda *a: {})
        monkeypatch.setattr(subprocess, "run", reply("malformed"))
        worker = Assignment(host.project, revision, allowed, task_runner.configured_worker(host.root, "codex"))

        def advance():
            return process.advance(host.root, "2026-12-21", worker)["results"]

        first, = advance()
        prior = first["dispatch_id"]
        assert first["status"] == "blocked" and stages == ["create", "create"]
        assert not advance() and stages == ["create", "create"]
        folder = host.root / "work" / "pm-tasks" / prior
        saved = {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()}
        assert folder / "attempt.json" in saved
        assert len(list(folder.rglob("*.usage.json"))) == 2
        authorization = authorize_retry(host.root, revision, prior, "owner/retry",
                                        {"sections": ["format clarified"]}, allowed)
        second, = advance()
        retry = second["dispatch_id"]
        assert retry != prior and second["status"] == "blocked"
        assert stages == ["create", "create", "create"]
        assert len(list((folder.parent / retry).rglob("*.usage.json"))) == 1
        assert process.current(host.root)["executions"][retry]["retry"] == authorization
        assert authorization["prior"] == prior
        assert [e["value"] for e in process._events(host.root)
                if e["operation"] == "task_result"] == [first, second]
        assert {p: p.read_bytes() for p in saved} == saved
        assert not advance() and len(stages) == 3
