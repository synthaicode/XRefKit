"""Regression for publishing test fixtures or stale build output with the Runtime."""
import configparser
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tomllib
from zipfile import ZipFile

import pytest


PROJECT = Path(__file__).resolve().parents[1]
PUBLIC_MODULES = {
    "__init__", "_windows_job", "acquisition", "contracts", "desktop_admission",
    "desktop_dispatch", "desktop_handoff", "desktop_host", "desktop_launcher",
    "desktop_policy", "desktop_reconcile", "desktop_responses", "desktop_setup",
    "desktop_stop_watch", "direct", "distribution",
    "runtime_bridge",
}
PUBLIC_ASSETS = {
    "windows_profile/core-lock.json", "windows_profile/startup-contract.md",
    "codex_skills/xrefkit-runtime-assignment/SKILL.md",
}


def build(source, mode, out):
    env = dict(os.environ, PIP_NO_INDEX="1", PIP_DISABLE_PIP_VERSION_CHECK="1")
    result = subprocess.run(
        [sys.executable, "-m", "build", "--no-isolation", mode,
         "--outdir", str(out), str(source)],
        cwd=out.parent, env=env, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    artifact, = out.iterdir()
    return artifact


@pytest.fixture(scope="module")
def candidate_wheel(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("candidate")
    checkout = tmp_path / "checkout"
    shutil.copytree(PROJECT, checkout, ignore=shutil.ignore_patterns(
        ".git", "__pycache__", "*.egg-info", "dist", "build",
    ))
    package = Path("xrefkit_openai_runtime")
    stale = checkout / "build/lib" / package / "obsolete.py"
    stale.parent.mkdir(parents=True)
    stale.write_text("raise RuntimeError('unexpected stale artifact')", encoding="utf-8")
    (checkout / "src" / package / "experimental.py").write_text("", encoding="utf-8")

    return checkout, build(checkout, "--wheel", tmp_path / "direct")


def test_production_archive_and_wheel_from_sdist(tmp_path, candidate_wheel):
    checkout, direct = candidate_wheel
    archive = build(checkout, "--sdist", tmp_path / "source")
    expected = PUBLIC_ASSETS | {name + ".py" for name in PUBLIC_MODULES}
    with tarfile.open(archive) as tar:
        names = {item.name.split("/", 1)[1] for item in tar if item.isfile()}
        prefix = "src/xrefkit_openai_runtime/"
        assert {name[len(prefix):] for name in names if name.startswith(prefix)} == expected
        assert not any(name.startswith("tests/") for name in names)
        tar.extractall(tmp_path / "unpacked", filter="data")
    rebuilt = build(next((tmp_path / "unpacked").iterdir()), "--wheel", tmp_path / "rebuilt")
    for wheel in (direct, rebuilt):
        with ZipFile(wheel) as contents:
            payload = {name.split("/", 1)[1] for name in contents.namelist()
                       if name.startswith("xrefkit_openai_runtime/")}
            assert payload == expected
            assert all(name.startswith("xrefkit_openai_runtime/") or
                       ".dist-info/" in name for name in contents.namelist())
            entry_file = next(name for name in contents.namelist() if name.endswith("/entry_points.txt"))
            entries = configparser.ConfigParser()
            entries.read_string(contents.read(entry_file).decode("utf-8"))
            assert dict(entries["console_scripts"]) == {
                "xrefkit-openai-runtime-desktop": "xrefkit_openai_runtime.desktop_launcher:main",
                "xrefkit-openai-runtime-core": "xrefkit_openai_runtime.acquisition:main",
                "xrefkit-openai-runtime-setup": "xrefkit_openai_runtime.desktop_setup:main",
            }


@pytest.mark.parametrize("scenario", ["same_digest", "mismatched_digest", "unavailable"])
def test_offline_wheel_handoff(tmp_path, candidate_wheel, scenario):
    checkout, original = candidate_wheel
    project = tomllib.loads((checkout / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    digest = hashlib.sha256(original.read_bytes()).hexdigest()
    pinned = tmp_path / "candidate.txt"
    pinned.write_text(
        f"{project['name']}=={project['version']} --hash=sha256:{digest}\n", encoding="utf-8",
    )
    source = tmp_path / "download-source"
    source.mkdir()
    if scenario != "unavailable":
        candidate = source / original.name
        shutil.copyfile(original, candidate)
        if scenario == "mismatched_digest":
            # Same project, version and filename, different bytes.
            with candidate.open("ab") as stream:
                stream.write(b"changed since candidate verification")

    # Fail before the first network access, including DNS, even if pip would
    # otherwise recover from it. No test operation may choose a remote source.
    guard = """
import os, runpy, sys
def offline(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.gethostbyname",
                 "socket.gethostbyaddr", "socket.sendto"}:
        print("network attempted: " + event, file=sys.stderr, flush=True)
        os._exit(87)
sys.addaudithook(offline)
runpy.run_module("pip", run_name="__main__")
"""
    accepted = tmp_path / "accepted"
    accepted.mkdir()
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("PIP_")}
    env["PIP_CONFIG_FILE"] = os.devnull
    result = subprocess.run(
        [sys.executable, "-I", "-c", guard, "--disable-pip-version-check", "--no-cache-dir",
         "download", "--no-index", "--find-links", str(source), "--only-binary=:all:",
         "--no-deps", "--require-hashes", "-r", str(pinned), "--dest", str(accepted)],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60,
    )
    if scenario == "same_digest":
        assert result.returncode == 0, result.stderr
        retrieved, = accepted.iterdir()
        assert retrieved.name == original.name
        assert hashlib.sha256(retrieved.read_bytes()).hexdigest() == digest
    else:
        assert result.returncode == 1, result.stderr
        expected = "do not match the hashes" if scenario == "mismatched_digest" else "no matching distribution"
        assert expected in result.stderr.lower()
        assert not list(accepted.iterdir())
