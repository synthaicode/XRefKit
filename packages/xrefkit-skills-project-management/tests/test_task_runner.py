"""Exercise the built-in task workers through the real PM controller, offline."""
import json
from pathlib import Path

import pytest

from xrefkit import responses
from xrefkit_skills_project_management import confirmation_interpreter, process
from .test_process import approve, plan_fixture, review


@pytest.fixture
def assignment(tmp_path, monkeypatch, capsys):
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


@pytest.mark.parametrize("backend", ["codex", "responses"])
@pytest.mark.parametrize("status", ["done", "blocked"])
def test_task_worker_routes_only_after_confirmation(assignment, monkeypatch, backend, status):
    if backend == "codex":
        import sys

        monkeypatch.delenv("XREFKIT_PM_RUNNER", raising=False)
        monkeypatch.setitem(sys.modules, "xrefkit_openai_runtime", None)
        monkeypatch.setitem(sys.modules, "xrefkit_openai_runtime.direct", None)
    root, digest, advance = assignment
    calls = []
    result = ({"status": "done", "content": "Upgrade summary 休日"}
              if status == "done" else {"status": "blocked", "reason": "Missing brief"})

    def codex(prompt, *, ephemeral=False, schema=None):
        assert ephemeral and backend == "codex"
        calls.append(prompt)
        return result if len(calls) == 1 else {"status": "pass", "reason": "Summary present"}

    def api(prompt, dest, *, shared_context=None):
        assert backend == "responses"
        assert Path(dest).resolve().is_relative_to(root)
        calls.append((shared_context or "") + prompt)
        return json.dumps(result if len(calls) == 1 else {"status": "pass", "reason": "Summary present"})

    monkeypatch.setattr(confirmation_interpreter, "run_json_prompt", codex)
    monkeypatch.setattr(responses, "respond", api)
    if backend == "responses":
        monkeypatch.setenv("XREFKIT_PM_RUNNER", "responses")
    assert not advance()["results"]
    assert not calls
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
    prompt = calls[0]
    assert "draft an upgrade summary" in prompt
    assert "offline-credential" not in prompt


def test_invalid_api_output_cannot_complete_or_retry(assignment, monkeypatch):
    root, digest, advance = assignment
    review(root, digest, "design")
    monkeypatch.setenv("XREFKIT_PM_RUNNER", "responses")
    calls = []

    def api(*args, **kwargs):
        calls.append(1)
        return '{"status":"done","content":"","evidence_refs":["invented"]}'

    monkeypatch.setattr(responses, "respond", api)
    monkeypatch.setattr(confirmation_interpreter, "run_json_prompt",
                        lambda *a, **kw: pytest.fail("Unexpected fallback to Codex"))
    first = advance()
    assert first["stop"] == "reconciliation_required"
    assert not first["results"]
    assert advance()["dispatch_id"] == first["dispatch_id"]
    assert calls == [1]

def test_no_response_credentials_before_dispatch(assignment, monkeypatch):
    root, digest, advance = assignment
    review(root, digest, "design")
    monkeypatch.setenv("XREFKIT_PM_RUNNER", "responses")
    monkeypatch.delenv("OPENAI_API_KEY")
    with pytest.raises(SystemExit):
        advance()
    assert not process.current(root)["executions"]


@pytest.mark.parametrize("backend,verdict", [
    ("codex", "pass"), ("responses", "pass"), ("responses", "blocked"), ("codex", "malformed")
])
def test_skill_products_are_verified_and_handed_off(tmp_path, monkeypatch, backend, verdict):
    from importlib.metadata import version
    from xrefkit_skills_project_management import task_runner, process_blocks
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

    def model(data):
        if "candidate" in data:
            calls.append("review")
            return {"status": verdict, "reason": "Review outcome"}
        key, = data["work"]["outputs"]
        calls.append(key)
        if key == "publish":
            assert data["input_content"] == {"assemble": "draft assemble", "build": "draft build"}
        return {"status": "done", "products": {key: "draft " + key}}

    def codex(prompt, *, ephemeral):
        assert backend == "codex" and ephemeral
        return model(json.loads(prompt.splitlines()[-1]))

    def api(prompt, dest, *, shared_context):
        assert backend == "responses" and shared_context
        return json.dumps(model(json.loads(prompt)))

    monkeypatch.setattr(confirmation_interpreter, "run_json_prompt", codex)
    monkeypatch.setattr(responses, "respond", api)
    worker = task_runner.configured_worker(tmp_path, backend)
    result = process.advance(tmp_path, "2026-12-03", worker)
    if verdict != "pass":
        assert result["stop"] == ("requirements_analysis" if verdict == "blocked" else "reconciliation_required")
        assert all(receipt["status"] == "blocked" for receipt in result["results"])
        assert "publish" not in calls and not list(tmp_path.rglob("product-*.txt"))
        return
    assert result["stop"] == "no_eligible_task", result["results"]
    assert len(result["results"]) == 3 and calls.count("review") == 3
    for receipt in result["results"]:
        assert receipt["status"] == "done"
        key, = receipt["products"]
        task = next(t for t in tasks if t["id"] == key)
        process_blocks.verify_run(tmp_path, receipt["dispatch_id"], task, receipt)
    assert not process.advance(tmp_path, "2026-12-03", worker)["results"]


def test_direct_http_client_and_usage(assignment, monkeypatch):
    import http.client

    runtime_src = Path(__file__).resolve().parents[2] / "xrefkit-openai-runtime" / "src"
    if runtime_src.exists():
        monkeypatch.syspath_prepend(str(runtime_src))

    root, digest, advance = assignment
    review(root, digest, "design")
    monkeypatch.setenv("XREFKIT_PM_RUNNER", "responses")
    monkeypatch.setattr(confirmation_interpreter, "run_json_prompt",
                        lambda *a, **kw: pytest.fail("Codex must not run"))
    calls = []

    class Connection:
        status = 200

        def __init__(self, host, timeout):
            assert host == "api.openai.com"

        def request(self, method, path, body, headers):
            assert (method, path) == ("POST", "/v1/responses")
            assert headers["Authorization"] == "Bearer offline-credential"
            assert b"offline-credential" not in body
            data = json.loads(body)
            assert data["model"] == "gpt-6.2-sol" and not data["store"]
            calls.append(path)

        def getresponse(self):
            return self

        def getheader(self, name):
            return "offline-id"

        def read(self):
            result = json.dumps({"status": "done", "content": "Summary"} if len(calls) == 1 else
                                {"status": "pass", "reason": "Summary present"})
            return json.dumps({"status": "completed", "model": responses.MODEL,
                               "usage": {"input_tokens": 123},
                               "output": [{"content": [{"type": "output_text", "text": result}]}]}).encode()

        def close(self):
            pass

    monkeypatch.setattr(http.client, "HTTPSConnection", Connection)
    receipt, = advance()["results"]
    assert receipt["status"] == "done" and len(calls) == 2
    assert len(list(root.rglob("*.usage.json"))) == 2
    usage, = root.rglob("execution.usage.json")
    assert json.loads(usage.read_text())["usage"]["input_tokens"] == 123
    assert "offline-credential" not in usage.read_text()


@pytest.mark.parametrize("setting", ["", "response", "null"])
def test_invalid_setting_stops_before_dispatch(assignment, monkeypatch, setting):
    root, digest, advance = assignment
    review(root, digest, "design")
    monkeypatch.setenv("XREFKIT_PM_RUNNER", setting)
    with pytest.raises(SystemExit):
        advance()
    assert not process.current(root)["executions"]


def test_codex_worker_configures_without_openai_runtime():
    import subprocess
    import sys
    from pathlib import Path

    import xrefkit
    import xrefkit_skills_project_management

    roots = [
        str(Path(pkg.__file__).resolve().parents[1])
        for pkg in (xrefkit, xrefkit_skills_project_management)
    ]
    script = """
import sys
from pathlib import Path

sys.path[:0] = sys.argv[1:-1]
sys.modules['xrefkit_openai_runtime'] = None
sys.modules['xrefkit_openai_runtime.direct'] = None

import pytest

raise SystemExit(pytest.main(['-q', sys.argv[-1], '-k', 'routes_only_after_confirmation and codex']))
"""
    result = subprocess.run(
        [sys.executable, "-I", "-c", script, *roots, str(Path(__file__).resolve())],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr


def test_missing_codex_does_not_start_api(assignment, monkeypatch):
    root, digest, advance = assignment
    monkeypatch.setattr(confirmation_interpreter.shutil, "which", lambda _: None)
    monkeypatch.setattr(responses, "respond", lambda *a, **kw: pytest.fail("unexpected API call"))
    assert advance()["results"] == []
    review(root, digest, "design")
    receipt, = advance()["results"]
    assert receipt["status"] == "blocked" and "Codex CLI" in receipt["reason"]


def test_review_rejects_unperformed_work(assignment, monkeypatch):
    root, digest, advance = assignment
    review(root, digest, "design")
    replies = iter([{"status": "done", "content": "I cannot run the tests."},
                    {"status": "blocked", "reason": "Expected output missing"}])
    monkeypatch.setattr(confirmation_interpreter, "run_json_prompt", lambda *a, **kw: next(replies))
    receipt, = advance()["results"]
    assert receipt["status"] == "blocked"
    assert not list(root.rglob("result.txt"))
