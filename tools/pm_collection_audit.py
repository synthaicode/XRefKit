"""Audit pytest discovery of tracked MCP tests in a trusted Git checkout."""

import argparse
from collections import Counter
from fnmatch import fnmatchcase
import json
import os
from pathlib import Path
import platform
import subprocess
import sys


def compare(default: list[str], explicit: list[str]) -> list[str]:
    if not explicit:
        raise ValueError("empty explicit collection")
    for name, ids in (("default", default), ("explicit", explicit)):
        duplicates = sorted(key for key, count in Counter(ids).items() if count > 1)
        if duplicates:
            raise ValueError(f"{name} duplicate nodeids: {duplicates}")
    return sorted(set(explicit).difference(default))


# Each pytest subprocess loads this module once via -p.
_events = []
_deselected = []
_phases = {}


def pytest_collectreport(report):
    if report.failed or report.skipped:
        _events.append({"event": "error" if report.failed else "skip",
                        "path": report.nodeid.partition("::")[0],
                        "nodeid": report.nodeid, "detail": str(report.longrepr)})


def pytest_deselected(items):
    _deselected.extend(item.nodeid for item in items)


def pytest_runtest_logreport(report):
    outcome = report.outcome
    if report.failed and report.when != "call":
        outcome = "error"
    elif hasattr(report, "wasxfail"):
        outcome = "xfail" if report.skipped else "xpass"
    elif report.failed and isinstance(report.longrepr, str) and report.longrepr.startswith("[XPASS(strict)]"):
        outcome = "xpass"
    _phases.setdefault(report.nodeid, {})[report.when] = outcome


def _write(path, data):
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def pytest_sessionfinish(session):
    import pytest

    options = session.config.option
    _write(Path(os.environ["PM_AUDIT_EVIDENCE"]), {
        "python": platform.python_version(), "executable": sys.executable,
        "pytest": pytest.__version__,
        "selection": [key for key in ("keyword", "markexpr", "deselect", "lf", "stepwise")
                      if getattr(options, key, None)],
        "nodeids": [item.nodeid for item in session.items],
        "events": _events, "deselected": _deselected, "phases": _phases,
    })


def _outcome(phases):
    for result in ("error", "failed", "xfail", "skipped", "xpass"):
        if result in phases.values():
            return result
    if all(phases.get(step) == "passed" for step in ("setup", "call", "teardown")):
        return "passed"
    return "missing"


def _inventory():
    if subprocess.check_output(["git", "rev-parse", "--show-prefix"]).strip():
        raise ValueError("run from the Git root")
    raw = subprocess.check_output(["git", "ls-files", "-z", "--", "tests"])
    return sorted(p for p in raw.decode("utf-8").split("\0")
                  if p.count("/") == 1 and fnmatchcase(p, "tests/mcp_*.py"))


def _pytest(output, name, targets, report):
    evidence = output / f"{name}.json"
    env = os.environ.copy()
    env.pop("PYTEST_ADDOPTS", None)
    python = report["pytest_python"]
    env["PATH"] = os.pathsep.join([os.path.dirname(python), env.get("PATH", os.defpath)])
    env["PM_AUDIT_EVIDENCE"] = str(evidence)
    root = str(Path(__file__).resolve().parents[1])
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [root, env.get("PYTHONPATH")]))
    args = [python, "-m", "pytest", "-p", "tools.pm_collection_audit",
            "--continue-on-collection-errors"]
    if name != "run":
        args.append("--collect-only")
    args.extend(targets)
    record = report["commands"][name] = {"argv": args, "exit_code": None}
    with (output / f"{name}.log").open("wb") as log:
        code = subprocess.run(args, env=env, stdout=log, stderr=subprocess.STDOUT).returncode
    record["exit_code"] = code
    if code not in (0, 1, 5):
        raise ValueError(f"{name}: pytest exited {code}")
    data = json.loads(evidence.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not all(
        isinstance(data.get(key), kind) for key, kind in (
            ("python", str), ("executable", str), ("selection", list),
            ("pytest", str), ("nodeids", list), ("events", list),
            ("deselected", list), ("phases", dict),
        )
    ):
        raise ValueError(f"{name}: invalid plugin evidence")
    record.update(data)
    report["python"] = data["python"]
    report["pytest_executable"] = data["executable"]
    report["pytest"] = data["pytest"]
    diagnostics = report["diagnostics"]
    diagnostics.extend({"stage": name, **event} for event in data["events"])
    if data["selection"]:
        diagnostics.append({"stage": name, "selection": data["selection"]})
    if data["deselected"]:
        diagnostics.append({"stage": name, "deselected": data["deselected"]})
    if code and not (name == "default" and code == 5 and not data["nodeids"]):
        diagnostics.append(f"{name}: pytest exited {code}")
    return data


def _audit(output, run, report):
    if not Path(report["pytest_python"]).is_absolute():
        raise ValueError("--pytest-python requires an absolute path")
    report["sha"] = subprocess.check_output(["git", "rev-parse", "HEAD"]).decode().strip()
    files = report["files"] = _inventory()
    if not files:
        raise ValueError("no tracked tests/mcp_*.py files")
    invalid = [p for p in files if Path("tests").is_symlink()
               or Path(p).is_symlink() or not Path(p).is_file()]
    if invalid:
        raise ValueError(f"missing, symlink or non-file: {invalid}")

    default = _pytest(output, "default", ["tests"], report)["nodeids"]
    explicit = _pytest(output, "explicit", files, report)["nodeids"]
    diagnostics = report["diagnostics"]
    try:
        report["missing"] = compare(default, explicit)
    except ValueError as exc:
        diagnostics.append(str(exc))
        report["missing"] = sorted(set(explicit).difference(default))
    collected = {node.partition("::")[0] for node in explicit}
    for path in sorted(set(files) - collected):
        diagnostics.append(f"no explicit items: {path}")

    if run:
        before = len(diagnostics)
        data = _pytest(output, "run", files, report)
        outcomes = report["outcomes"]
        outcomes.update(dict.fromkeys(explicit, "missing"))
        outcomes.update(dict.fromkeys(data["deselected"], "deselected"))
        outcomes.update({key: _outcome(value) for key, value in data["phases"].items()})
        if Counter(data["nodeids"]) != Counter(explicit):
            diagnostics.append("run collection differs from explicit collection")
        report["execution_success"] = (
            len(diagnostics) == before and bool(explicit)
            and len(outcomes) == len(explicit) and not data["deselected"]
            and all(value == "passed" for value in outcomes.values())
        )
    if diagnostics or report["missing"] or report["execution_success"] is False:
        return 1
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true")
    parser.add_argument("--pytest-python", default=sys.executable, metavar="ABSOLUTE_PATH",
                        help="Python executable for pytest (default: controller interpreter)")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    report = {"sha": None, "python": None, "pytest": None,
              "controller_executable": sys.executable, "controller_python": platform.python_version(),
              "pytest_python": args.pytest_python, "pytest_executable": None,
              "files": [], "missing": [], "outcomes": {}, "commands": {},
              "diagnostics": [], "execution_success": False if args.run else None}
    try:
        output = args.output.absolute()
        output.mkdir(parents=True)
        try:
            status = _audit(output, args.run, report)
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as exc:
            report["diagnostics"].append(str(exc))
            status = 2
        _write(output / "report.json", report)
        return status
    except OSError as exc:
        print(exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
