import http.client
import json
import re
from unittest.mock import Mock

import pytest

from xrefkit.responses import build_request, pm_prompt, respond, validate_result


def user_blocks(body):
    return [block for message in body["input"] if message["role"] == "user"
            for block in message["content"] if block["type"] == "input_text"]


@pytest.fixture
def runtime_source(monkeypatch):
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    source = root / "packages" / "xrefkit-openai-runtime" / "src"
    assert (source / "xrefkit_openai_runtime" / "direct.py").is_file(), (
        "Optional runtime source is missing from the checkout"
    )
    monkeypatch.syspath_prepend(str(source))


def test_build_request_single_use(runtime_source):
    body = build_request("one-off task")
    assert body["model"] == "gpt-6.2-sol"
    assert body["store"] is False
    assert [block["text"] for block in user_blocks(body)] == ["one-off task"]
    assert "prompt_cache_breakpoint" not in json.dumps(body)
    assert "prompt_cache_key" not in body


def test_build_request_shared_context(runtime_source):
    first = build_request("first task", shared_context="stable prefix")
    second = build_request("second task", shared_context="stable prefix")
    changed = build_request("first task", shared_context="changed prefix")
    for body, task in [(first, "first task"), (second, "second task")]:
        prefix, tail = user_blocks(body)
        assert prefix["text"] == "stable prefix"
        marker = prefix["prompt_cache_breakpoint"]
        assert (marker["mode"], marker["ttl"]) == ("explicit", "30m")
        assert tail["text"] == task
        assert "prompt_cache_breakpoint" not in tail
    key = first["prompt_cache_key"]
    assert isinstance(key, str) and key and "stable prefix" not in key
    assert key == second["prompt_cache_key"] != changed["prompt_cache_key"]
    with pytest.raises(ValueError):
        build_request("task", shared_context="")


@pytest.fixture
def api(monkeypatch, runtime_source):
    monkeypatch.setenv("OPENAI_API_KEY", "private-api-token")
    payload = {
        "id": "resp_test", "model": "gpt-6.2-sol", "status": "completed",
        "output": [{"type": "message", "role": "assistant", "status": "completed",
                    "content": [{"type": "output_text", "text": "offline answer",
                                 "annotations": []}]}],
        "usage": {"input_tokens": 7, "output_tokens": 2, "total_tokens": 9},
    }
    response = Mock(status=200)
    response.read.side_effect = lambda: json.dumps(payload).encode("utf-8")
    response.getheader.side_effect = lambda name, default=None: (
        "req_test" if name.lower() == "x-request-id" else default
    )
    connection = Mock()
    connection.getresponse.return_value = response
    monkeypatch.setattr(http.client, "HTTPSConnection", Mock(return_value=connection))
    return connection, response, payload


def assert_one_post(connection):
    connection.request.assert_called_once()
    args, kwargs = connection.request.call_args
    assert (args[:2] if len(args) >= 2 else (kwargs["method"], kwargs["url"])) == (
        "POST", "/v1/responses"
    )


def test_respond_writes_usage(api, tmp_path):
    connection, _, payload = api
    dest = tmp_path / "answer.txt"
    assert respond("private task text", dest, shared_context="stable prefix") == "offline answer"
    assert_one_post(connection)
    raw = dest.with_suffix(".usage.json").read_text()
    usage = json.loads(raw)
    for key, value in payload["usage"].items():
        assert usage["usage"][key] == value
    assert (usage["request_id"], usage["status"], usage["model"]) == (
        "req_test", "completed", "gpt-6.2-sol"
    )
    assert re.fullmatch(r"[0-9a-f]{64}", usage["input_sha256"])
    for private in ("private task text", "stable prefix", "private-api-token", "prompt_cache_key"):
        assert private not in raw


@pytest.mark.parametrize("status, changes", [
    (200, {"status": "incomplete"}), (200, {"model": "unexpected-model"}),
    (401, {"error": {"message": "private-api-token private task text"}}),
])
def test_respond_rejects_bad_responses(api, tmp_path, status, changes):
    connection, response, payload = api
    response.status = status
    payload.update(changes)
    with pytest.raises(ValueError) as caught:
        respond("private task text", tmp_path / "answer.txt")
    assert_one_post(connection)
    assert all(secret not in str(caught.value) for secret in ("private-api-token", "private task text"))
    usage_path = tmp_path / "answer.usage.json"
    assert usage_path.is_file()
    usage_text = usage_path.read_text(encoding="utf8")
    assert json.loads(usage_text)["http_status"] == status
    assert all(secret not in usage_text for secret in ("private-api-token", "private task text"))


def test_progress_review_prompt():
    current = {"progress": "STATUS_VALUE", "plan": "APPROVED_PLAN_VALUE"}
    request = {"stage": "progress_review", "current": current, "item": {"evidence": "ITEM_VALUE"}}
    prefix, task = pm_prompt(request)
    assert prefix and "ITEM_VALUE" not in prefix and "ITEM_VALUE" in task
    assert prefix.index("APPROVED_PLAN_VALUE") < prefix.index("STATUS_VALUE")
    assert pm_prompt(dict(request, current=dict(reversed(list(current.items()))))) == (prefix, task)


def test_unsupported_stage_and_planning_approval():
    with pytest.raises(ValueError):
        pm_prompt({"stage": "unsupported"})
    with pytest.raises(ValueError):
        validate_result({"stage": "planning"}, {"status": "ready", "operation": "approve", "record": {}})


@pytest.mark.parametrize("stage", ["planning", "replanning"])
def test_validate_result_plan_operations(stage):
    request = {"stage": stage}
    proposal = {"status": "ready", "operation": "propose", "record": {"plan": "Draft plan"}}
    validate_result(request, proposal)
    with pytest.raises(ValueError):
        validate_result(request, dict(proposal, operation="approve"))
    with pytest.raises(ValueError):
        validate_result(request, dict(proposal, record={}))


def test_requirements_analysis_prompt_and_result():
    request = {"stage": "requirements_analysis", "trigger": "request"}
    prefix, task = pm_prompt(request)
    assert prefix is None or isinstance(prefix, str) and prefix
    assert "request" in task
    validate_result(request, {"status": "analyzed", "findings": "Clarify scope."})
    with pytest.raises(ValueError):
        validate_result(request, {"status": "analyzed", "findings": ["Clarify scope."]})


@pytest.mark.parametrize("findings, expected_code", [
    ("Clarify scope.", 0),
    (["Clarify scope."], 1),
])
def test_main_pm_requirements_analysis(monkeypatch, capsys, tmp_path, findings, expected_code):
    import io
    import sys

    from xrefkit import responses

    request = {"stage": "requirements_analysis", "trigger": "request"}
    result = {"status": "analyzed", "findings": findings}
    fake_respond = Mock(return_value=json.dumps(result))
    monkeypatch.setattr(responses, "respond", fake_respond)
    with io.TextIOWrapper(io.BytesIO(json.dumps(request).encode("utf-8"))) as stdin:
        monkeypatch.setattr(sys, "stdin", stdin)
        assert responses.main(["--pm", "--usage-dir", str(tmp_path)]) == expected_code
    fake_respond.assert_called_once()
    stdout = capsys.readouterr().out
    if expected_code == 0:
        assert json.loads(stdout) == result
    else:
        assert stdout == ""


def test_respond_post_body_and_digests(api, tmp_path):
    from hashlib import sha256

    connection, _, _ = api
    shared, task = "stable café prefix", "private task text"
    dest = tmp_path / "answer.txt"
    expected = build_request(task, shared_context=shared)
    assert expected["prompt_cache_key"] == (
        "xrefkit-v1-" + sha256(shared.encode("utf-8")).hexdigest()[:40]
    )

    respond(task, dest, shared_context=shared)

    connection.request.assert_called_once()
    args, kwargs = connection.request.call_args
    values = dict(zip(("method", "url", "body", "headers"), args))
    values.update(kwargs)
    method, url, body, headers = (values[k] for k in ("method", "url", "body", "headers"))
    assert (method, url) == ("POST", "/v1/responses")
    assert json.loads(body) == expected
    assert headers["Authorization"] == "Bearer private-api-token"
    usage = json.loads(dest.with_suffix(".usage.json").read_text())
    assert usage["input_sha256"] == sha256((shared + task).encode("utf-8")).hexdigest()


def test_respond_requires_openai_api_key(api, monkeypatch, tmp_path):
    connection, _, _ = api
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("CODEX_API_KEY", "fake-codex-key")

    with pytest.raises((KeyError, ValueError)):
        respond("task", tmp_path / "dest.txt")

    connection.request.assert_not_called()


def test_pm_module_entrypoint(api, monkeypatch, tmp_path, capsys):
    import io
    import runpy
    import sys
    import warnings

    _, response, payload = api
    expected = {"status": "analyzed", "findings": "scope"}
    payload["output"][0]["content"][0]["text"] = json.dumps(expected)
    response.read.return_value = json.dumps(payload).encode("utf-8")

    monkeypatch.setattr(sys, "argv", ["xrefkit.responses", "--pm", "--usage-dir", str(tmp_path)])
    request = b'{"stage":"requirements_analysis","trigger":"request"}'
    with io.TextIOWrapper(io.BytesIO(request), encoding="utf-8") as stdin:
        monkeypatch.setattr(sys, "stdin", stdin)
        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore", message=r"'xrefkit\.responses' found in sys\.modules",
                category=RuntimeWarning,
            )
            with pytest.raises(SystemExit) as exc:
                runpy.run_module("xrefkit.responses", run_name="__main__", alter_sys=True)

    assert exc.value.code == 0
    assert json.loads(capsys.readouterr().out) == expected
    receipt, = tmp_path.glob("*.usage.json")
    assert json.loads(receipt.read_text())["request_id"] == "req_test"


def run_isolated_core(tmp_path, script):
    import subprocess
    import sys
    from pathlib import Path

    from xrefkit import responses

    core_source = Path(responses.__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "-I", "-c",
         "import sys\nsys.path[:0] = sys.argv[1:]\n" + script,
         str(tmp_path), str(core_source)],
        cwd=tmp_path, capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_direct_api_without_runtime(tmp_path):
    run_isolated_core(tmp_path, """
import http.client
import io
import os
import subprocess
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import Mock

# Block both names even if the optional distribution is installed.
sys.modules['xrefkit_openai_runtime'] = None
sys.modules['xrefkit_openai_runtime.direct'] = None
os.environ['OPENAI_API_KEY'] = 'offline-test-key'
connection = Mock(side_effect=AssertionError('unexpected HTTP connection'))
fallback = Mock(side_effect=AssertionError('unexpected subprocess fallback'))
http.client.HTTPConnection = http.client.HTTPSConnection = connection
subprocess.Popen = fallback

from xrefkit import responses
from xrefkit.responses import build_request, respond

dest = Path('answer.txt')
for call in (lambda: responses.MODEL,
             lambda: build_request('task'),
             lambda: respond('task', dest)):
    try:
        call()
    except ImportError as exc:
        assert 'xrefkit-openai-runtime' in str(exc), str(exc)
    else:
        raise AssertionError('expected an optional-runtime ImportError')

sys.argv = ['xrefkit.responses', '--pm', '--usage-dir', str(Path.cwd())]
request = b'{"stage":"requirements_analysis","trigger":"request"}'
stderr = io.StringIO()
with io.TextIOWrapper(io.BytesIO(request), encoding='utf-8') as stdin:
    sys.stdin = stdin
    with redirect_stderr(stderr):
        import runpy

        try:
            runpy.run_module('xrefkit.responses', run_name='__main__')
        except SystemExit as exc:
            exit_code = exc.code
        else:
            raise AssertionError('expected exit')
assert exit_code == 1, exit_code
assert 'xrefkit-openai-runtime' in stderr.getvalue(), stderr.getvalue()

connection.assert_not_called()
fallback.assert_not_called()
assert not dest.exists()
assert not list(Path('.').rglob('*.usage.json'))
""")


def test_direct_api_lazily_delegates_to_runtime(tmp_path):
    package = tmp_path / "xrefkit_openai_runtime"
    package.mkdir()
    (package / "__init__.py").touch()
    (package / "direct.py").write_text(
        "from unittest.mock import Mock\n"
        "MODEL = 'fake-runtime-model'\n"
        "build_request = Mock(return_value=object())\n"
        "respond = Mock(return_value=object())\n",
        encoding="utf-8",
    )
    run_isolated_core(tmp_path, """
from pathlib import Path
from unittest.mock import call

from xrefkit import responses
from xrefkit.responses import build_request, respond

name = 'xrefkit_openai_runtime.direct'
assert name not in sys.modules
assert responses.MODEL == 'fake-runtime-model'
runtime = sys.modules[name]

for wrapper, delegate, args in (
    (build_request, runtime.build_request, ('task',)),
    (respond, runtime.respond, ('task', Path('answer.txt'))),
):
    assert wrapper(*args) is delegate.return_value
    assert wrapper(*args, shared_context='prefix') is delegate.return_value
    first, second = delegate.call_args_list
    assert first in (call(*args), call(*args, shared_context=None))
    assert second == call(*args, shared_context='prefix')
    if wrapper is build_request:
        assert wrapper(prompt=args[0]) is delegate.return_value
    else:
        assert wrapper(prompt=args[0], dest=args[1]) is delegate.return_value
    error = RuntimeError('fake runtime failure')
    delegate.side_effect = error
    try:
        wrapper(*args)
    except RuntimeError as exc:
        assert exc is error
    else:
        raise AssertionError('runtime exception did not propagate')
""")
