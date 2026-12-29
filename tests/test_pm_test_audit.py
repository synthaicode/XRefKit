"""T10 acceptance tests. Every nested pytest runs in a synthetic Git checkout."""

import json
import os
import platform
from pathlib import Path
import subprocess
import sys
import textwrap

import pytest

from tools import pm_collection_audit as audit


ROOT = Path(__file__).resolve().parents[1]
A = "tests/mcp_a.py"
B = "tests/mcp_b.py"
NODE = A + "::test_ok"
OTHER = B + "::test_ok"
FULL = "[pytest]\npython_files = test_*.py mcp_*.py\n"
OK = """
def test_ok(request):
    with open("bodies", "a", encoding="utf-8") as stream:
        print(request.node.nodeid, file=stream)
"""


def test_compare_exact_nodeids():
    prefix = A + "::TestAPI::test_call"
    ids = [prefix + suffix for suffix in ("[z !]", "[a,b]", "[a b]")]
    default = ["tests/test_other.py::test_call", ids[1], prefix + "[a-b]"]
    assert audit.compare(default, ids) == [ids[2], ids[0]]
    assert audit.compare(ids[::-1], ids) == []
    assert audit.compare([], ids) == sorted(ids)


@pytest.mark.parametrize("default,explicit", [
    ([NODE, NODE], [OTHER]), ([], [NODE, NODE]), ([NODE], []),
])
def test_compare_rejects_invalid_input(default, explicit):
    with pytest.raises(ValueError):
        audit.compare(default, explicit)


def write(path, source):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(source), encoding="utf-8")


def git(*args):
    return subprocess.check_output(
        ["git", "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
         "-c", "commit.gpgsign=false", *args], text=True,
    ).strip()


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for key, value in list(os.environ.items()):
        if key == "GIT_CONFIG_COUNT" or key.startswith(("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")):
            continue
        if value and key.startswith(("GIT_", "PYTEST_")):
            monkeypatch.delenv(key)
    # Windows cannot reliably restore empty indexed values after deletion.
    monkeypatch.setenv("GIT_CONFIG_COUNT", "0")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.setenv("PYTHONPATH", str(ROOT))
    monkeypatch.setenv("PYTHONUTF8", "1")
    git("init", "-q")

    def commit(files=None):
        for path, source in {A: OK, **(files or {})}.items():
            write(path, source)
        git("add", "-f", ".")
        git("commit", "-qm", "fixture")
        return git("rev-parse", "HEAD")

    return commit


def cli(status, *args, out="result"):
    proc = subprocess.run(
        [sys.executable, "-m", "tools.pm_collection_audit", *args, "--output", out],
        capture_output=True, encoding="utf-8", errors="replace", timeout=90,
    )
    allowed = status if isinstance(status, tuple) else (status,)
    assert proc.returncode in allowed, (proc.returncode, proc.stdout, proc.stderr)
    return proc.stdout + proc.stderr


def report(out="result"):
    return json.loads((Path(out) / "report.json").read_text(encoding="utf-8"))


def test_main_arguments_and_output_reuse(checkout, monkeypatch):
    checkout()
    args = ["--output", "result"]
    monkeypatch.setenv("GIT_TRACE", str(Path("git.trace").resolve()))
    assert audit.main(args) == 1  # default pytest exits 5
    trace = Path("git.trace").read_text(encoding="utf-8", errors="replace")
    assert any("ls-files" in line and "-z" in line for line in trace.splitlines())
    assert report()["missing"] == [NODE]
    write("result/keep", "sentinel")

    def snapshot():
        return {p: p.read_bytes() for p in Path("result").rglob("*") if p.is_file()}

    before = snapshot()
    monkeypatch.setattr(sys, "argv", ["pm_collection_audit", *args])
    assert audit.main() == 2
    assert snapshot() == before


def test_inventory(checkout):
    special = "tests/mcp_猫 case.py"
    sha = checkout({special: OK, "tests/sub/mcp_nested.py": OK,
                    "tests/mcpx.py": OK, "tests/mcp_old.py.bak": OK})
    write("tests/mcp_untracked.py", OK)
    cli(1, "--run")
    data = report()
    assert data["sha"] == sha
    assert data["python"] == platform.python_version()
    assert data["pytest"] == pytest.__version__
    assert data["files"] == [A, special]
    ids = [NODE, special + "::test_ok"]
    assert data["missing"] == ids
    assert data["outcomes"] == dict.fromkeys(ids, "passed")
    assert sorted(Path("bodies").read_text(encoding="utf-8").splitlines()) == ids


def reject(path, *args):
    evidence = cli((1, 2), *args)
    if Path("result/report.json").exists():
        data = report()
        data.pop("files", None)  # inventory alone does not explain rejection
        evidence += json.dumps(data, ensure_ascii=False)
    assert path in evidence.replace("\\\\", "/").replace("\\", "/")


@pytest.mark.parametrize("link", [False, True])
def test_invalid_tracked_path(checkout, link):
    checkout({B: OK, "pytest.ini": FULL})
    Path(B).unlink()
    if link:
        write("target.py", "from pathlib import Path\nPath('imported').touch()\n" + OK)
        try:
            Path(B).symlink_to(Path("target.py").resolve())
        except OSError as exc:
            pytest.skip(f"symlinks unavailable: {exc}")
    reject(B, "--run")
    assert not Path("imported").exists()


TRACE = """
import json, os, sys

def pytest_configure(config):
    with open("trace", "a") as stream:
        print(json.dumps([sys.executable, sys.orig_argv, config.option.collectonly]), file=stream)

def pytest_sessionfinish(session):
    os.write(1, b"tests/mcp_a.py::test_ok\\n999 passed\\n")
"""


@pytest.mark.parametrize("run", [False, True])
def test_collection_subprocesses_and_logs(checkout, run):
    checkout({B: OK, "tests/test_regular.py": OK, "tests/conftest.py": TRACE})
    cli(1, *(["--run"] if run else []))
    assert report()["missing"] == [NODE, OTHER]
    if not run:
        assert not Path("bodies").exists()
    calls = [json.loads(line) for line in Path("trace").read_text().splitlines()]
    assert [call[2] for call in calls] == ([True, True, False] if run else [True, True])
    for (exe, argv, _), targets in zip(calls, [["tests"], [A, B], [A, B]]):
        assert Path(exe).samefile(sys.executable)
        assert argv[argv.index("-m") + 1] == "pytest"
        paths = [Path(arg).absolute() for arg in argv[1:] if not arg.startswith("-")]
        for target in targets:
            assert Path(target).resolve() in paths
    logs = [p for p in Path("result").rglob("*") if p.is_file()
            and p.name != "report.json" and b"999 passed" in p.read_bytes()]
    assert len(logs) >= len(calls)


@pytest.mark.parametrize("pattern,missing", [
    ("", [NODE, B + "::test_pair[a]", B + "::test_pair[z]"]),
    ("mcp_a.py", [B + "::test_pair[a]", B + "::test_pair[z]"]),
    ("mcp_*.py", []),
])
def test_coverage(checkout, pattern, missing):
    checkout({"tests/test_regular.py": OK,
              "pytest.ini": f"[pytest]\npython_files = test_*.py {pattern}\n",
              B: """
                  import pytest
                  @pytest.mark.parametrize("value", ["z", "a"])
                  def test_pair(value):
                      pass
              """})
    for out in ("first", "second"):
        cli(int(bool(missing)), out=out)
        assert report(out)["missing"] == missing
    assert not Path("bodies").exists()


@pytest.mark.parametrize("source", [
    "# no tests",
    "import pytest\npytest.skip('module skip', allow_module_level=True)",
    "raise ImportError('fixture error')",
])
def test_invalid_collection(checkout, source):
    checkout({"pytest.ini": FULL, B: source})
    reject(B)


def test_empty_explicit(checkout):
    checkout({A: "# no items", "tests/test_regular.py": OK})
    reject(A)


@pytest.mark.parametrize("default", [True, False])
@pytest.mark.parametrize("problem", ["duplicate", "error"])
def test_one_invalid_collection(checkout, default, problem):
    hook = f"""
        from pathlib import Path
        def pytest_collection_modifyitems(config, items):
            directory = any(Path(a).name == "tests" for a in config.invocation_params.args)
            if directory == {default}:
                items.append(next(i for i in items if i.nodeid == "{NODE}"))
    """
    source = f"""
        import sys
        from pathlib import Path
        if any(Path(a).name == "tests" for a in sys.argv[1:]) == {default}:
            raise ImportError("invalid collection")
    """
    checkout({"pytest.ini": FULL, B: OK,
              "tests/conftest.py": hook if problem == "duplicate" else "",
              A: textwrap.dedent(source) + OK if problem == "error" else OK})
    reject(A)


@pytest.mark.parametrize("pattern,status", [("mcp_a.py", 1), ("mcp_*.py", 0)])
def test_run_all_mcp_once(checkout, pattern, status):
    checkout({B: OK, "tests/test_regular.py": OK,
              "pytest.ini": f"[pytest]\npython_files = test_*.py {pattern}\n"})
    cli(status, "--run")
    assert sorted(Path("bodies").read_text().splitlines()) == [NODE, OTHER]
    assert report()["missing"] == ([OTHER] if status else [])
    assert report()["outcomes"] == {NODE: "passed", OTHER: "passed"}


@pytest.mark.parametrize("outcome,body", [
    ("failed", "assert False"),
    ("error", "pass"),
    ("skipped", "pytest.skip('skip')"),
    ("xfail", "pytest.xfail('expected')"),
    ("xpass", "pass"),
    ("deselected", "pass"),
    ("missing", "pass"),
    ("teardown", "pass"),
])
def test_run_outcomes(checkout, outcome, body):
    source = f"""
        import pytest
        @pytest.fixture
        def resource():
            if {outcome!r} == "error":
                raise RuntimeError("setup")
            yield
            if {outcome!r} == "teardown":
                raise RuntimeError("teardown")

        @pytest.mark.xfail({outcome == "xpass"}, reason="unexpected pass", strict=False)
        def test_case(resource):
            {body}
    """
    hook = f"""
        def pytest_collection_modifyitems(config, items):
            if not config.option.collectonly:
                item = next(i for i in items if i.name == "test_case")
                items.remove(item)
                if {outcome!r} == "deselected":
                    config.hook.pytest_deselected(items=[item])
    """
    checkout({"pytest.ini": FULL, B: source,
              "tests/conftest.py": hook if outcome in ("missing", "deselected") else ""})
    cli((0, 1) if outcome == "xpass" else 1, "--run")
    assert report()["missing"] == []
    expected = "error" if outcome == "teardown" else outcome
    assert report()["outcomes"] == {NODE: "passed", B + "::test_case": expected}


@pytest.mark.parametrize("fault", ["git", "launch", "lost"])
def test_infrastructure_overrides_gap(checkout, monkeypatch, fault):
    checkout()
    if fault == "git":
        monkeypatch.setenv("GIT_DIR", str(Path("absent").resolve()))
    else:
        popen = subprocess.Popen
        calls = []

        def intercept(args, *rest, **kwargs):
            if "pytest" in args:
                calls.append(args)
                if len(calls) == 3:
                    if fault == "launch":
                        raise OSError("pytest unavailable")
                    args = [sys.executable, "-c", "pass"]  # success without plugin data
            return popen(args, *rest, **kwargs)

        monkeypatch.setattr(subprocess, "Popen", intercept)
    assert audit.main(["--run", "--output", "result"]) == 2
    if fault != "git":
        assert len(calls) == 3


def assert_collection_event(path, event):
    cli((1, 2))
    data = report()
    assert data["files"] == [A]
    assert data["missing"] == []
    # Inventory and outcomes alone cannot diagnose a collection event.
    standard = {"sha", "python", "pytest", "files", "missing", "outcomes"}
    diagnostics = {k: v for k, v in data.items() if k not in standard and v}
    evidence = json.dumps(diagnostics).replace("\\\\", "/")
    assert path in evidence
    assert event in evidence.lower()


@pytest.mark.parametrize("event,source", [
    ("error", "raise ImportError('fixture unavailable')"),
    ("skip", "import pytest\npytest.skip('fixture unavailable', allow_module_level=True)"),
])
def test_default_only_collection_event(checkout, event, source):
    regular = "tests/test_regular.py"
    checkout({"pytest.ini": FULL, regular: source})
    assert_collection_event(regular, event)


def test_collection_skip_with_valid_sibling(checkout):
    source = """
        import pytest

        class TestUnavailable:
            def pytest_generate_tests(self, metafunc):
                pytest.skip("fixture unavailable", allow_module_level=True)

            def test_case(self):
                pass
    """
    checkout({"pytest.ini": FULL, A: OK + textwrap.dedent(source)})
    assert_collection_event(A, "skip")
