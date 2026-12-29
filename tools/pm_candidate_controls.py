"""Measure reviewed T06/T08 tests in disposable Python processes.

Only for locally trusted code. Process isolation is not a security sandbox.
"""

from contextlib import redirect_stdout
from io import BytesIO
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile


TARGETS = {
    "T06": ("tests/test_plan_markdown.py", "PlanMarkdownTests"),
    "T08": ("tests/test_plan_observation.py", "PlanObservationTests"),
}
_FIELDS = {"fault", "extra", "ids", "injected", "failures", "errors", "skipped"}


def evaluate(view, rows) -> bool:
    """Require one injected assertion failure and three clean controls."""
    if type(view) is not str or view not in TARGETS or type(rows) is not list or len(rows) != 4:
        return False
    suites = {}
    for row in rows:
        if type(row) is not dict or row.keys() != _FIELDS:
            return False
        fault, extra = row["fault"], row["extra"]
        if type(fault) is not bool or type(extra) is not bool or (fault, extra) in suites:
            return False
        if any(type(row[k]) is not int or row[k] != 0 for k in ("errors", "skipped")):
            return False
        for key in ("ids", "injected", "failures"):
            values = row[key]
            if type(values) is not list or any(type(v) is not str or not v.strip() for v in values):
                return False
        ids = set(row["ids"])
        injected, failures = row["injected"], row["failures"]
        if not ids or len(ids) != len(row["ids"]) or not ids.issuperset(injected):
            return False
        if injected and not fault:
            return False
        if fault and extra:
            if len(failures) != 1 or failures[0] not in injected:
                return False
        elif failures:
            return False
        suites[fault, extra] = ids
    return (suites[False, False] == suites[True, False]
            and suites[False, True] == suites[True, True]
            and suites[False, False] <= suites[False, True])


class _Result(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.ids = []
        self.active = None
        self.injected = set()
        self.assertions = []
        self.successes = 0

    def startTest(self, test):
        super().startTest(test)
        self.active = test.id()
        self.ids.append(self.active)

    def stopTest(self, test):
        self.active = None
        super().stopTest(test)

    def addSuccess(self, test):
        self.successes += 1
        super().addSuccess(test)

    def addFailure(self, test, err):
        if not isinstance(err[1], AssertionError):
            self.addError(test, err)
            return
        self.assertions.append(test.id())
        super().addFailure(test, err)

    def addSubTest(self, test, subtest, err):
        if err is not None:
            if isinstance(err[1], AssertionError):
                self.addFailure(test, err)
            else:
                self.addError(test, err)

    def summary(self, expected):
        errors = len(self.errors) + len(self.unexpectedSuccesses) + len(self.expectedFailures)
        if self.testsRun != expected or self.active is not None:
            errors += 1
        if not errors and not self.skipped and self.successes + len(self.assertions) != expected:
            errors += 1
        return dict(ids=self.ids, injected=sorted(self.injected), failures=self.assertions,
                    errors=errors, skipped=len(self.skipped))


def _stale_projection(cls, result):
    original = cls.save

    def save(self, *args, **kwargs):
        response = original(self, *args, **kwargs)
        projection = response["projection"]
        if projection["status"] == "failed":
            self._projection_failed = True
        elif projection["status"] == "generated":
            failed = getattr(self, "_projection_failed", False)
            self._projection_failed = False
            target = Path(projection["output"]).resolve(strict=True)
            if self.root.resolve() in target.parents:
                current = target.read_bytes()
                old = vars(self).setdefault("_first_projection", current)
                if failed and current != old:
                    target.write_bytes(old)
                    result.injected.add(result.active)
        return response

    cls.save = save


def _missing_url(cls, result):
    namespace = cls.setUp.__globals__
    original = namespace["load_plans"]

    def load_plans(*args, **kwargs):
        rows = original(*args, **kwargs)
        for row in rows:
            for step in (row.get("plan") or {}).get("steps", []):
                observations = step.get("run_observations", [])
                if any("重複" in item["reason"] for item in observations):
                    for item in observations:
                        if item.get("monitor_url"):
                            item["monitor_url"] = None
                            result.injected.add(result.active)
        return rows

    namespace["load_plans"] = load_plans


def _worker(view, fault):
    path, name = TARGETS[view]
    sys.path.insert(0, str(Path.cwd()))
    cls = runpy.run_path(path)[name]
    result = _Result()
    if fault:
        (_stale_projection if view == "T06" else _missing_url)(cls, result)
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(cls)
    expected = suite.countTestCases()
    suite.run(result)
    return result.summary(expected)


def run_controls(view, archive, baseline, candidate):
    """Yield fresh observations from four independent copies of the pinned tree."""
    with ZipFile(BytesIO(archive)) as snapshot:
        for extra, source in ((False, baseline), (True, candidate)):
            for fault in (False, True):
                with TemporaryDirectory() as cwd:
                    snapshot.extractall(cwd)
                    if not (Path(cwd) / "xrefkit/__init__.py").is_file():
                        raise ValueError("missing pinned xrefkit package")
                    test = Path(cwd) / TARGETS[view][0]
                    test.parent.mkdir()
                    test.write_bytes(source)
                    env = dict(TMPDIR=cwd, TEMP=cwd, TMP=cwd, NO_PROXY="127.0.0.1,localhost")
                    if os.name == "nt":
                        env["SystemRoot"] = os.environ["SystemRoot"]
                    raw = subprocess.check_output(
                        [sys.executable, "-I", "-B", str(Path(__file__).resolve()),
                         view, "fault" if fault else "normal"],
                        cwd=cwd, env=env, timeout=120, stdin=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    row = json.loads(raw)
                    if type(row) is not dict or row.keys() != _FIELDS - {"fault", "extra"}:
                        raise ValueError("invalid worker result")
                    yield dict(row, fault=fault, extra=extra)


if __name__ == "__main__":
    with redirect_stdout(sys.stderr):
        summary = _worker(sys.argv[1], sys.argv[2] == "fault")
    print(json.dumps(summary))
