from .desktop_compat import PUBLISHED_LEGACY


if not PUBLISHED_LEGACY:
    """Offline contract for the standalone desktop Codex helper."""

    import hashlib
    import json
    import os
    from pathlib import Path
    import shutil
    import subprocess
    from unittest.mock import Mock, patch

    import pytest

    from xrefkit_skills_project_management import pm_codex


    EXE = "XREFKIT_PM_CODEX_EXE"
    USAGE = {"input_tokens": 12, "output_tokens": 3}


    def executable(path):
        path.touch()
        path.chmod(0o755)
        return path


    @pytest.fixture
    def offline(tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        executable(bin_dir / "codex")
        executable(bin_dir / "codex.exe")
        exe = executable(tmp_path / "desktop codex.exe")
        run = Mock(side_effect=AssertionError("unexpected launch"))
        monkeypatch.setattr(subprocess, "run", run)
        monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("unexpected Popen"))
        monkeypatch.setattr(shutil, "which", lambda *a, **kw: pytest.fail("PATH lookup"))
        with patch.dict(os.environ, {"PATH": str(bin_dir), EXE: str(exe)}, clear=True):
            yield run


    def reply(answer, *, tool=False, exit_code=0):
        def launch(cmd, **kwargs):
            events = [
                {"type": "thread.started", "thread_id": "12345678-1234-4321-8765-123456789abc"},
                {"type": "turn.started"},
            ]
            if tool:
                events.append({"type": "item.started", "item": {"type": "command_execution"}})
            events.extend([
                {"type": "item.completed", "item": {"type": "agent_message", "text": answer}},
                {"type": "turn.completed", "usage": USAGE},
            ])
            Path(cmd[cmd.index("-o") + 1]).write_bytes(answer.encode())
            stdout = "".join(json.dumps(event) + "\n" for event in events).encode()
            return subprocess.CompletedProcess(cmd, exit_code, stdout, b"")

        return launch


    def receipt(dest):
        return json.loads(dest.with_suffix(".usage.json").read_text(encoding="utf8"))


    @pytest.mark.parametrize(
        "case", ["unset", "empty", "relative", "missing", "directory", "non-executable"]
    )
    def test_invalid_configuration_never_launches(case, offline, tmp_path, monkeypatch):
        if case == "unset":
            del os.environ[EXE]
        elif case == "empty":
            os.environ[EXE] = ""
        elif case == "relative":
            os.environ[EXE] = Path(os.environ[EXE]).name
        elif case == "missing":
            os.environ[EXE] = str(tmp_path / "missing.exe")
        elif case == "directory":
            os.environ[EXE] = str(tmp_path)
        else:
            file = tmp_path / "plain.txt"
            file.touch()
            file.chmod(0o644)
            os.environ[EXE] = str(file)
            if os.name == "nt":
                # Windows chmod cannot clear an execute bit.
                access = os.access

                def denied(path, mode, **kwargs):
                    if Path(path) == file and mode & os.X_OK:
                        return False
                    return access(path, mode, **kwargs)

                monkeypatch.setattr(os, "access", denied)

        assert pm_codex.available() is False
        assert issubclass(pm_codex.CodexUnavailable, OSError)
        assert not issubclass(pm_codex.CodexUnavailable, ValueError)
        with pytest.raises(pm_codex.CodexUnavailable):
            pm_codex.respond("request", tmp_path / "answer.json")
        offline.assert_not_called()


    def test_explicit_executable_and_wire_content(offline, tmp_path):
        dest = tmp_path / "answer.json"
        context, prompt, answer = "project A\n", "status?", "完了"
        os.environ.update(OPENAI_API_KEY="dummy", AZURE_OPENAI_API_KEY="azure", CODEX_API_KEY="token")
        offline.side_effect = reply(answer)
        assert pm_codex.available() is True
        assert pm_codex.respond(prompt, dest, shared_context=context) == answer
        offline.assert_called_once()
        cmd = offline.call_args.args[0]
        assert {"OPENAI_API_KEY", "AZURE_OPENAI_API_KEY", "CODEX_API_KEY"}.isdisjoint(
            offline.call_args.kwargs["env"]
        )
        assert Path(cmd[0]) == tmp_path / "desktop codex.exe"
        assert offline.call_args.kwargs["input"] == (pm_codex.GUARD + context + prompt).encode()
        audit = receipt(dest)
        assert audit["status"] == "completed"
        assert audit["usage"] == USAGE
        assert audit["output_sha256"] == hashlib.sha256(answer.encode()).hexdigest()


    @pytest.fixture
    def stages(monkeypatch):
        seen = []
        original = pm_codex.managed_prompt

        def spy(stage, invoke):
            seen.append(stage)
            return original(stage, invoke)

        monkeypatch.setattr(pm_codex, "managed_prompt", spy)
        return seen


    def test_checked_forwards_stage_and_parses(offline, stages, tmp_path):
        offline.side_effect = reply("42")
        assert pm_codex.checked("first", tmp_path / "first.json", int) == 42
        assert stages == ["desktop_intake"]
        offline.side_effect = reply("17")
        assert pm_codex.checked("second", tmp_path / "second.json", int, stage="review") == 17
        assert stages == ["desktop_intake", "review"]
        assert offline.call_count == 2


    @pytest.mark.parametrize("failure", ["tool", "exit", "timeout"])
    def test_uncertain_result_never_parsed_or_repeated(failure, offline, tmp_path):
        dest = tmp_path / "answer.json"
        parse = Mock()
        offline.side_effect = {
            "tool": reply("42", tool=True),
            "exit": reply("42", exit_code=1),
            "timeout": subprocess.TimeoutExpired("codex", 180),
        }[failure]
        with pytest.raises(pm_codex.Incomplete):
            pm_codex.checked("request", dest, parse)
        assert receipt(dest)["status"] == "unknown"
        offline.assert_called_once()
        parse.assert_not_called()


    def test_existing_receipt_prevents_repeat(offline, tmp_path):
        audit = tmp_path / "answer.usage.json"
        original = b'{"status": "unknown"}\n'
        audit.write_bytes(original)
        with pytest.raises(pm_codex.Incomplete):
            pm_codex.checked("request", tmp_path / "answer.json", int)
        assert audit.read_bytes() == original
        offline.assert_not_called()


    @pytest.mark.parametrize("second", ["42", "still malformed"])
    def test_only_one_managed_retry_for_malformed_answer(second, offline, stages, tmp_path):
        dest = tmp_path / "answer.json"
        answers = iter(["malformed", second])
        offline.side_effect = lambda cmd, **kw: reply(next(answers))(cmd, **kw)
        parse = Mock(side_effect=int)
        if second == "42":
            assert pm_codex.checked("request", dest, parse) == 42
        else:
            with pytest.raises(ValueError):
                pm_codex.checked("request", dest, parse)
        assert offline.call_count == 2
        assert stages == ["desktop_intake", "desktop_intake"]
        assert [call.args[0] for call in parse.call_args_list] == ["malformed", second]
        for path, answer in [(dest, "malformed"), (tmp_path / "answer-retry.json", second)]:
            audit = receipt(path)
            assert audit["status"] == "completed"
            assert audit["output_sha256"] == hashlib.sha256(answer.encode()).hexdigest()
