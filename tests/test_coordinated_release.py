"""Offline checks for the coordinated Core and official Skill release.

See docs/guides/112_core_skill_release_compatibility.md#xid-0C41A7D389B2.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import runpy
import socket
import sys
import tarfile
import time
import urllib.error
import urllib.request
import zipfile
from fnmatch import fnmatchcase
from pathlib import Path

import pytest
import yaml

from tools import check_skill_compatibility as gate

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "tools/coordinated_release.py"
SHA = "abc123de" * 5
NAMES = (
    "xrefkit",
    "xrefkit-skills-project-management",
    "xrefkit-skills-brownfield",
    "xrefkit-skills-csharp",
    "xrefkit-skills-batch-regression",
)
WHEEL = "-py3-none-any.whl"
SDIST = ".tar.gz"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def deny(*args, **kwargs):
        pytest.fail("unexpected network access")

    monkeypatch.setattr(socket, "getaddrinfo", deny)
    monkeypatch.setattr(socket.socket, "connect", deny)


@pytest.fixture
def release():
    from tools import coordinated_release
    return coordinated_release


def artifact(root, name, suffix, *, identity=None, version="0.8.0", requirement=">=0.8,<0.9"):
    stem = name.replace("-", "_") + "-0.8.0"
    path = root / name / (stem + suffix)
    path.parent.mkdir(parents=True, exist_ok=True)
    headers = f"Metadata-Version: 2.1\nName: {identity or name}\nVersion: {version}\n"
    if name != "xrefkit":
        headers += f"Requires-Dist: xrefkit{requirement}\n"
    data = (headers + "\n").encode()
    if suffix == WHEEL:
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr(stem + ".dist-info/METADATA", data)
    else:
        with tarfile.open(path, "w:gz") as archive:
            info = tarfile.TarInfo(stem + "/PKG-INFO")
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return path


@pytest.fixture
def train(tmp_path):
    root = tmp_path / "train"
    for name in NAMES:
        for suffix in (WHEEL, SDIST):
            artifact(root, name, suffix)
    return root


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_manifest_binds_commit_and_all_ten_files(train, release):
    files = list(train.glob("*/*"))
    expected = {path: digest(path) for path in files}
    release.seal(train, SHA)
    manifest = train / "manifest.json"
    record = json.loads(manifest.read_text(encoding="utf-8"))
    serialized = json.dumps(record)
    assert SHA in serialized
    for path, checksum in expected.items():
        assert path.name in serialized and checksum in serialized
    release.verify(train, SHA)
    with pytest.raises(ValueError):
        release.verify(train, "f" * 40)
    for path in files:
        original = path.read_bytes()
        path.write_bytes(original + b"changed")
        with pytest.raises(ValueError):
            release.verify(train, SHA)
        path.write_bytes(original)
    release.verify(train, SHA)
    record["unrecorded"] = True
    manifest.write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(ValueError):
        release.verify(train, SHA)


def test_manifest_digest_tampering(train, release):
    release.seal(train, SHA)
    path = train / "manifest.json"
    checksum = digest(next((train / NAMES[-1]).glob("*.tar.gz")))
    text = path.read_text(encoding="utf-8")
    assert checksum in text
    path.write_text(text.replace(checksum, "0" * 64), encoding="utf-8")
    with pytest.raises(ValueError):
        release.verify(train, SHA)


@pytest.mark.parametrize("suffix", [WHEEL, SDIST])
@pytest.mark.parametrize("change", ["name", "version", "missing", "duplicate", "filename", "directory"])
def test_seal_rejects_invalid_pair(train, release, suffix, change):
    name = NAMES[2]
    path = next((train / name).glob("*" + suffix))
    if change == "name":
        artifact(train, name, suffix, identity=NAMES[1])
    elif change == "version":
        artifact(train, name, suffix, version="0.7.9")
    elif change == "missing":
        path.unlink()
    elif change == "duplicate":
        path.with_name("extra" + path.name).write_bytes(path.read_bytes())
    elif change == "filename":
        path.rename(path.with_name(path.name.replace("_", "-")))
    else:
        path.unlink()
        path.mkdir()
    with pytest.raises(ValueError):
        release.seal(train, SHA)


@pytest.mark.parametrize("change", ["missing-project", "extra-project", "extra-file", "missing-file"])
@pytest.mark.parametrize("sealed", [False, True])
def test_inventory_is_closed(train, release, change, sealed):
    if sealed:
        release.seal(train, SHA)
    directory = train / NAMES[-1]
    if change == "missing-project":
        for path in directory.iterdir():
            path.unlink()
        directory.rmdir()
    elif change == "extra-project":
        (train / "other").mkdir()
    elif change == "extra-file":
        (directory / "notes").touch()
    else:
        next(directory.glob("*.whl")).unlink()
    with pytest.raises(ValueError):
        (release.verify if sealed else release.seal)(train, SHA)


def pypi(directory, fault=None):
    files = [{"filename": p.name, "digests": {"sha256": digest(p)}}
             for p in sorted(directory.iterdir(), reverse=True)]
    if fault == "missing":
        files.pop()
    elif fault == "extra":
        files.append(dict(files[0], filename="foreign.whl"))
    elif fault == "duplicate":
        files.append(files[0])
    elif fault == "renamed":
        files[0]["filename"] = "wrong.tar.gz"
    elif fault in (WHEEL, SDIST):
        for entry in files:
            if entry["filename"].endswith(fault):
                entry["digests"]["sha256"] = "0" * 64
    return {"urls": files}


@pytest.mark.parametrize("fault", ["missing", "extra", "duplicate", "renamed", WHEEL, SDIST])
def test_remote_requires_exact_pairs(train, release, fault):
    directory = train / NAMES[3]
    release.check_remote(directory, pypi(directory))
    with pytest.raises(ValueError):
        release.check_remote(directory, pypi(directory, fault))


def cli(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), *map(str, args)])
    try:
        runpy.run_path(str(SCRIPT), run_name="__main__")
    except SystemExit as exc:
        return 0 if exc.code is None else exc.code
    return 0


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("fault", ["transient", "partial", "local", "wrong-sha", "tampered",
                                   "timeout", "404", "json", "missing", "extra", WHEEL, SDIST])
def test_confirm(monkeypatch, train, release, name, fault):
    release.seal(train, SHA)
    sha = SHA
    if fault == "local":
        next((train / "xrefkit").glob("*.whl")).unlink()
    elif fault == "wrong-sha":
        sha = "f" * 40
    elif fault == "tampered":
        other = NAMES[-1] if name != NAMES[-1] else NAMES[0]
        with zipfile.ZipFile(next((train / other).glob("*.whl")), "a") as wheel:
            wheel.comment = b"changed after sealing"
    calls = []
    now = 0.0

    def sleep(delay):
        nonlocal now
        now += delay

    def fetch(url, data=None, timeout=None, **kwargs):
        calls.append(getattr(url, "full_url", url))
        assert calls[-1] == f"https://pypi.org/pypi/{name}/0.8.0/json"
        assert timeout is not None and 0 < timeout < float("inf")
        if len(calls) > 1000:
            pytest.fail("polling did not terminate")
        if fault == "404" or (fault == "transient" and len(calls) == 1):
            raise urllib.error.HTTPError(calls[-1], 404, "pending", {}, None)
        if fault == "timeout":
            raise TimeoutError
        if fault == "json":
            return io.BytesIO(b"{")
        response_fault = fault
        if fault == "partial":
            response_fault = "missing" if len(calls) == 1 else None
        return io.BytesIO(json.dumps(pypi(train / name, response_fault)).encode())

    monkeypatch.setattr(urllib.request, "urlopen", fetch)
    monkeypatch.setattr(time, "monotonic", lambda: now)
    monkeypatch.setattr(time, "time", lambda: now)
    monkeypatch.setattr(time, "sleep", sleep)
    status = cli(monkeypatch, "confirm", train, sha, name)
    if fault in ("transient", "partial"):
        assert status == 0 and len(calls) == 2
    elif fault in ("local", "wrong-sha", "tampered"):
        assert status != 0
        assert calls == []
    else:
        assert status != 0
        assert calls


def test_cli_handoff(monkeypatch, train):
    assert cli(monkeypatch, "seal", train, SHA) == 0
    assert cli(monkeypatch, "verify", train, SHA) == 0
    (train / "manifest.json").unlink()
    assert cli(monkeypatch, "verify", train, SHA) != 0


@pytest.mark.parametrize("scope,fault", [
    ("candidate", None), ("candidate", "dependency"), ("candidate", "skipped"),
    ("candidate", "collision"), ("all", "published"), ("published", "published"),
])
def test_compatibility_uses_exact_candidates(tmp_path, train, monkeypatch, scope, fault):
    (tmp_path / "pyproject.toml").write_text('[project]\nversion="0.8.0"\n', encoding="utf-8")
    core = next((train / "xrefkit").glob("*.whl"))
    packages = json.loads((REPO / "tools/official_skill_packages.json").read_text(
        encoding="utf-8"))["packages"]
    assert {p["name"] for p in packages} == set(NAMES[1:])
    monkeypatch.setattr(gate, "inventory", lambda repo: packages)
    if fault == "dependency":
        artifact(train, NAMES[1], WHEEL, requirement="<0.8")
    built = {}
    individual = {}
    combinations = []

    def build(command, cwd, log, **kwargs):
        name = Path(command[-1]).name
        source = next((train / name).glob("*.whl"))
        destination = Path(command[command.index("--outdir") + 1]) / source.name
        destination.parent.mkdir(exist_ok=True)
        destination.write_bytes(source.read_bytes())
        built[name] = destination

    def published(name, dist):
        assert scope != "candidate", "unexpected fallback to published Skills"
        return artifact(tmp_path / "public", name, WHEEL, requirement="<0.8")

    def probe(repo, package, wheel, core_wheel, version, work, log):
        assert core_wheel == core and version == "0.8.0"
        assert wheel == built[package["name"]]
        individual[package["name"]] = wheel
        if fault == "skipped" and package["name"] == NAMES[1]:
            xml = work / "result.xml"
            xml.write_text('<testsuites><testsuite tests="2" skipped="1"/></testsuites>')
            return gate.regression_result(xml)
        return {"executed_tests": 2}

    def combined(repo, selected, wheels, core_wheel, version, work):
        assert core_wheel == core and version == "0.8.0"
        assert wheels == [individual[p["name"]] for p in selected]
        combinations.append({p["name"] for p in selected})
        if fault == "collision":
            raise gate.GateError("incompatible", "duplicate XID")

    monkeypatch.setattr(gate, "run", build)
    monkeypatch.setattr(gate, "published_wheel", published)
    monkeypatch.setattr(gate, "probe", probe)
    monkeypatch.setattr(gate, "probe_combined", combined)
    report = gate.check(tmp_path, core, scope, tmp_path / "evidence")
    assert report["ok"] is (fault is None)
    if scope != "published" and fault not in ("dependency", "skipped"):
        assert set(individual) == set(NAMES[1:])
        assert combinations == [set(NAMES[1:])]
    if fault == "published":
        assert any(row["scope"] == "published" and row["status"] == "incompatible"
                   for row in report["results"])


REPOSITORY = "owner/repo"
CORE_ID = "7351"
CORE_JOB = {"name": "Core / Publish package to PyPI", "status": "completed", "conclusion": "success"}
BAD_IDENTITY = [
    {"repository": {"full_name": "fork/repo"}},
    {"head_sha": "f" * 40},
    {"head_branch": "main"},
    {"path": ".github/workflows/other.yml"},
]


def skill_file(name):
    return "python-skill-" + name.removeprefix("xrefkit-skills-") + "-package.yml"


def run_record(filename, event, status="completed"):
    return {
        "repository": {"full_name": REPOSITORY}, "path": ".github/workflows/" + filename,
        "head_sha": SHA, "head_branch": "v0.8.0", "event": event,
        "status": status, "conclusion": "success" if status == "completed" else None,
    }


@pytest.fixture
def dispatcher():
    from tools import skill_release_dispatch
    return skill_release_dispatch


def write_project_versions(root, versions):
    for name in NAMES:
        directory = root if name == NAMES[0] else root / "packages" / name
        directory.mkdir(parents=True, exist_ok=True)
        version = versions.get(name, "0.8.0")
        (directory / "pyproject.toml").write_text(
            f'[project]\nname = "{name}"\nversion = "{version}"\n', encoding="utf-8"
        )


@pytest.mark.parametrize("ref", ["refs/pull/42/merge", "refs/tags/v0.8.0"])
def test_mode_initial_release(tmp_path, dispatcher, ref):
    write_project_versions(tmp_path, {})
    assert dispatcher.mode(tmp_path, ref) == "0.8.0"


@pytest.mark.parametrize("name", NAMES)
def test_mode_independent_patch_on_pr(tmp_path, dispatcher, name):
    write_project_versions(tmp_path, {name: "0.8.1"})
    assert dispatcher.mode(tmp_path, "refs/pull/42/merge") == "independent"


def test_mode_matching_later_versions_are_independent(tmp_path, dispatcher):
    write_project_versions(tmp_path, dict.fromkeys(NAMES, "0.8.1"))
    assert dispatcher.mode(tmp_path, "refs/tags/v0.8.1") == "independent"


@pytest.mark.parametrize("name", NAMES)
def test_mode_standalone_patch_tag(tmp_path, dispatcher, name):
    write_project_versions(tmp_path, {name: "0.8.1"})
    tag = "v0.8.1" if name == NAMES[0] else f"{name}-v0.8.1"
    assert dispatcher.mode(tmp_path, f"refs/tags/{tag}") == "independent"


@pytest.mark.parametrize("name", NAMES)
def test_mode_rejects_mixed_versions_on_initial_core_tag(tmp_path, dispatcher, name):
    write_project_versions(tmp_path, {name: "0.8.1"})
    with pytest.raises(ValueError):
        dispatcher.mode(tmp_path, "refs/tags/v0.8.0")


def test_dispatch_waits_for_each_returned_run(dispatcher):
    expected = []
    payload = {"ref": "v0.8.0", "inputs": {"core_run_id": CORE_ID}}
    for name, child in zip(NAMES[1:], (905, 817, 941, 883), strict=True):
        filename = skill_file(name)
        expected.append((f"actions/workflows/{filename}/dispatches", payload, {"workflow_run_id": child}))
        for status in ("in_progress", "completed"):
            expected.append((f"actions/runs/{child}", None, run_record(filename, "workflow_dispatch", status)))

    def api(path, data=None):
        target, body, response = expected.pop(0)
        assert (path, data) == (target, body)
        return response

    dispatcher.dispatch(REPOSITORY, SHA, CORE_ID, api, lambda delay: None)
    assert not expected


@pytest.mark.parametrize("change", [
    *BAD_IDENTITY, {"event": "push"}, {"conclusion": "failure"}, {"conclusion": "cancelled"},
    {"conclusion": None}, {"repository": {}}, {"status": "in_progress", "conclusion": None},
])
def test_dispatch_stops_on_invalid_failed_or_timed_out_run(dispatcher, monkeypatch, change):
    child = run_record(skill_file(NAMES[1]), "workflow_dispatch") | change
    now = 0
    calls = []

    def sleep(delay):
        nonlocal now
        now += delay

    def api(path, data=None):
        calls.append(path)
        if len(calls) == 1:
            return {"workflow_run_id": 905}
        assert path == "actions/runs/905" and data is None
        if len(calls) > 10000:
            pytest.fail("polling did not terminate")
        return child

    monkeypatch.setattr(time, "monotonic", lambda: now)
    monkeypatch.setattr(time, "time", lambda: now)
    with pytest.raises(ValueError):
        dispatcher.dispatch(REPOSITORY, SHA, CORE_ID, api, sleep)
    assert len(calls) >= 2


@pytest.mark.parametrize("response", [{}, {"workflow_run_id": "invalid"}, {"message": "Forbidden"}])
def test_dispatch_requires_returned_run_id(dispatcher, response):
    calls = []

    def api(path, data=None):
        calls.append(path)
        assert len(calls) == 1
        return response

    with pytest.raises(ValueError):
        dispatcher.dispatch(REPOSITORY, SHA, CORE_ID, api, lambda delay: None)
    assert calls


@pytest.mark.parametrize("sha,run_id", [(SHA, "123x"), (SHA, ""), (SHA[:8], CORE_ID), ("z" * 40, CORE_ID)])
def test_invalid_source_arguments(dispatcher, sha, run_id):
    def unexpected(path, data=None):
        pytest.fail("invalid source passed to GitHub")

    with pytest.raises(ValueError):
        dispatcher.validate(REPOSITORY, sha, run_id, unexpected)
    with pytest.raises(ValueError):
        dispatcher.dispatch(REPOSITORY, sha, run_id, unexpected, lambda delay: None)


@pytest.mark.parametrize("change,jobs", [
    ({}, [CORE_JOB]),
    *((change, [CORE_JOB]) for change in [*BAD_IDENTITY, {"event": "workflow_dispatch"}, {"repository": {}}]),
    ({}, []),
    ({}, [dict(CORE_JOB, name="Core / Build")]),
    ({}, [dict(CORE_JOB, status="in_progress")]),
    ({}, [dict(CORE_JOB, conclusion="failure")]),
])
def test_validate_requires_matching_push_and_completed_core_publish(dispatcher, change, jobs):
    parent = run_record("python-package.yml", "push", "in_progress") | change
    source = f"actions/runs/{CORE_ID}"
    calls = []

    def api(path, data=None):
        assert data is None
        calls.append(path)
        return {source: parent, source + "/jobs?per_page=100": {"jobs": jobs}}[path]

    if change or jobs != [CORE_JOB]:
        with pytest.raises(ValueError):
            dispatcher.validate(REPOSITORY, SHA, CORE_ID, api)
    else:
        dispatcher.validate(REPOSITORY, SHA, CORE_ID, api)
        assert calls == [source, source + "/jobs?per_page=100"]


WORKFLOWS = REPO / ".github/workflows"


def workflow(filename):
    if not WORKFLOWS.exists():
        pytest.skip("workflow directory excluded from reviewed snapshot")
    return yaml.load((WORKFLOWS / filename).read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


def runs(steps):
    return "\n".join(step.get("run", "") for step in steps)


def blocking(step):
    assert step.get("continue-on-error", "false") == "false"
    assert not re.search(r"(always|failure|cancelled)\(", step.get("if", ""))
    assert "|| true" not in step.get("run", "")


def test_core_tag_routing_and_candidate_gate():
    core = workflow("python-package.yml")
    assert "pull_request" in core["on"]
    assert any(fnmatchcase("v0.8.0", tag) for tag in core["on"]["push"]["tags"])
    verifiers = {(path.name, key) for path in WORKFLOWS.glob("*.y*ml")
                 for key, job in workflow(path.name).get("jobs", {}).items()
                 if "coordinated_release.py verify" in runs(job.get("steps", []))}
    assert verifiers == {
        ("python-package.yml", "publish-to-pypi"),
        ("python-package.yml", "github-release"),
    } | {(skill_file(name), "publish-coordinated") for name in NAMES[1:]}
    publish = core["jobs"]["publish-to-pypi"]
    assert "skill-compatibility" in publish["needs"]
    assert publish["if"] == "github.event_name == 'push' && startsWith(github.ref, 'refs/tags/v')"
    tag_checks = [step for job in core["jobs"].values() for step in job.get("steps", [])
                  if "pyproject.toml" in step.get("run", "")
                  and re.search(r"GITHUB_REF|github\.ref|\btag\b", step["run"], re.I)]
    assert any("!=" in step["run"] and re.search(r"raise |exit[ (]1|assert ", step["run"])
               for step in tag_checks)
    compatibility = core["jobs"]["skill-compatibility"]
    for item in [compatibility, publish, *publish["steps"]]:
        blocking(item)
    steps = compatibility["steps"]
    script = runs(steps)
    for step in steps:
        if "--scope" in step.get("run", "") or "coordinated_release.py" in step.get("run", ""):
            blocking(step)
    mode, = [s for s in steps if s.get("id") == "mode"]
    blocking(mode)
    assert "if" not in mode
    assert mode["run"].strip() == 'python tools/skill_release_dispatch.py mode >> "$GITHUB_OUTPUT"'
    assert '--scope candidate' in script and '--scope all' in script
    assert "--scope published" not in script
    assert re.search(r'coordinated_release\.py seal train "?\$\{?GITHUB_SHA\}?"?', script)
    assert script.index("--scope candidate") < script.index("coordinated_release.py seal")
    candidate, = [s for s in steps if "--scope candidate" in s.get("run", "")]
    legacy, = [s for s in steps if "--scope all" in s.get("run", "")]
    assert steps.index(mode) < min(steps.index(candidate), steps.index(legacy))
    assert candidate["if"] == "steps.mode.outputs.version == '0.8.0'"
    assert legacy["if"] == "steps.mode.outputs.version != '0.8.0'"
    gate = '"${RUNNER_TEMP}/xrefkit-skill-compatibility"'
    assert f"--scope all --output {gate}" in legacy["run"]
    mcp, = [s for s in steps if s.get("if") == legacy["if"]
            and "check_combined_package_mcp.py" in s.get("run", "")]
    blocking(mcp)
    assert steps.index(legacy) < steps.index(mcp)
    lines = [line.strip() for line in mcp["run"].splitlines()]
    install = '"$venv/bin/python" -m pip install "${wheel}[mcp]" "$gate"/published/*/dist/*.whl'
    check = '"$venv/bin/python" -I "${GITHUB_WORKSPACE}/tools/check_combined_package_mcp.py" "$gate/report.json"'
    assert lines.index(f"gate={gate}") < lines.index(install) < lines.index(check)


def train_condition(step, legacy=False):
    operator = "!=" if legacy else "=="
    assert step["if"] == f"github.ref {operator} 'refs/tags/v0.8.0'"


def test_publish_only_verified_pairs_in_order():
    steps = workflow("python-package.yml")["jobs"]["publish-to-pypi"]["steps"]
    script = runs(steps)
    assert not re.search(r"\s-m\s+build\b", script)
    verify, = [i for i, step in enumerate(steps)
               if 'coordinated_release.py verify train "${GITHUB_SHA}"' in step.get("run", "")]
    train_condition(steps[verify])
    gate_steps = workflow("python-package.yml")["jobs"]["skill-compatibility"]["steps"]
    store, = [step for step in gate_steps
              if step.get("uses", "").startswith("actions/upload-artifact@")
              and step["with"]["name"] == "coordinated-0.8.0"]
    blocking(store)
    assert "train" in store["with"]["path"]
    assert "coordinated_release.py seal" in runs(gate_steps[:gate_steps.index(store)])
    restore, = [step for step in steps[:verify]
                if step.get("uses", "").startswith("actions/download-artifact@")
                and step.get("with", {}).get("name") == "coordinated-0.8.0"]
    train_condition(restore)
    fresh, = [i for i, step in enumerate(steps) if "--scope published" in step.get("run", "")]
    train_condition(steps[fresh], legacy=True)
    uploads = [i for i, step in enumerate(steps)
               if step.get("uses", "").startswith("pypa/gh-action-pypi-publish@")]
    assert len(uploads) == 2
    legacy, = [i for i in uploads if steps[i].get("with", {}).get("packages-dir", "dist/") == "dist/"]
    assert fresh < legacy
    train_condition(steps[legacy], legacy=True)
    coordinated, = [i for i in uploads if i != legacy]
    assert verify < coordinated
    train_condition(steps[coordinated])
    assert steps[coordinated]["with"]["packages-dir"] == "train/xrefkit/"
    confirm, = [i for i, step in enumerate(steps) if "coordinated_release.py confirm" in step.get("run", "")]
    assert coordinated < confirm
    train_condition(steps[confirm])
    assert steps[confirm]["run"].strip().endswith('coordinated_release.py confirm train "${GITHUB_SHA}" xrefkit')


def test_core_dispatch_and_final_release():
    jobs = workflow("python-package.yml")["jobs"]
    dispatch = jobs["dispatch-skills"]
    assert dispatch["needs"] in ("publish-to-pypi", ["publish-to-pypi"])
    train_condition(dispatch)
    assert dispatch["permissions"] == {"contents": "read", "actions": "write"}
    blocking(dispatch)
    command, = [s for s in dispatch["steps"] if "skill_release_dispatch.py dispatch" in s.get("run", "")]
    blocking(command)
    assert "if" not in command
    assert "python tools/skill_release_dispatch.py dispatch" in command["run"]
    release = jobs["github-release"]
    assert set(release["needs"]) == {"publish-to-pypi", "dispatch-skills"}
    condition = " ".join(release["if"].split())
    assert condition == (
        "!cancelled() && needs.publish-to-pypi.result == 'success' && "
        "((github.ref == 'refs/tags/v0.8.0' && needs.dispatch-skills.result == 'success') || "
        "(github.ref != 'refs/tags/v0.8.0' && needs.dispatch-skills.result == 'skipped'))"
    )
    assert [key for key, job in jobs.items() for step in job.get("steps", [])
            if "gh release create" in step.get("run", "")] == ["github-release"]


@pytest.mark.parametrize("name", NAMES[1:])
def test_skill_checks_parent_and_every_predecessor_before_own_upload(name):
    job = workflow(skill_file(name))["jobs"]["publish-coordinated"]
    blocking(job)
    steps = job["steps"]
    assert not re.search(r"\s-m\s+build\b", runs(steps))
    events = []
    for step in steps:
        blocking(step)
        assert "if" not in step
        action = step.get("uses", "")
        if action.startswith("actions/download-artifact@"):
            inputs = step["with"]
            assert inputs["name"] == "coordinated-0.8.0"
            assert inputs["run-id"] == "${{ inputs.core_run_id }}"
            assert inputs["github-token"] == "${{ github.token }}"
            events.append("download")
        if action.startswith("pypa/gh-action-pypi-publish@"):
            events.append("upload " + step["with"]["packages-dir"])
        for line in step.get("run", "").splitlines():
            if "skill_release_dispatch.py validate" in line:
                env = job.get("env", {}) | step.get("env", {})
                assert env["CORE_RUN_ID"] == "${{ inputs.core_run_id }}"
                events.append(line.strip())
            if "coordinated_release.py" in line:
                events.append(line.strip())
    confirm = 'python tools/coordinated_release.py confirm train "${GITHUB_SHA}" '
    assert events == [
        "python tools/skill_release_dispatch.py validate",
        "download",
        'python tools/coordinated_release.py verify train "${GITHUB_SHA}"',
        *(confirm + predecessor for predecessor in NAMES[:NAMES.index(name)]),
        f"upload train/{name}/",
        confirm + name,
    ]


@pytest.mark.parametrize("name", NAMES[1:])
def test_standalone_tag_rejects_coordinated_version(name):
    data = workflow(skill_file(name))
    assert data["on"]["push"]["tags"] == [name + "-v*.*.*"]
    build = data["jobs"]["build-distribution"]
    publish = data["jobs"]["publish-to-pypi"]
    blocking(build)
    blocking(publish)
    needs = publish["needs"]
    assert "build-distribution" in ([needs] if isinstance(needs, str) else needs)
    check, = [step for step in build["steps"] if step.get("name") == "Verify package tag and version"]
    blocking(check)
    assert check["if"] == "startsWith(github.ref, 'refs/tags/')"
    assert re.search(r'if expected == "0\.8\.0":\s+(?:raise |sys\.exit\()', check["run"])
