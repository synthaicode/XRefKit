"""Coordinate the four Skill publishers for the initial Core release."""

import argparse
import json
import os
import re
import time
import tomllib
from http.client import HTTPSConnection, HTTPException
from pathlib import Path

VERSION = "0.8.0"
TAG = f"v{VERSION}"
REF = f"refs/tags/{TAG}"
SKILLS = ("project-management", "brownfield", "csharp", "batch-regression")
CORE_JOB = "Core / Publish package to PyPI"
MAX_POLLS = 120
ACTIVE_STATUSES = ("queued", "requested", "waiting", "pending", "in_progress")


def mode(root: Path, ref: str) -> str:
    projects = [root, *(root / "packages" / f"xrefkit-skills-{skill}" for skill in SKILLS)]
    versions = []
    for project in projects:
        with (project / "pyproject.toml").open("rb") as stream:
            metadata = tomllib.load(stream).get("project")
        version = metadata.get("version") if isinstance(metadata, dict) else None
        if not isinstance(version, str) or not version.strip():
            raise ValueError(f"Missing project version in {project}")
        versions.append(version)
    if all(version == VERSION for version in versions):
        return VERSION
    if ref == REF:
        raise ValueError(f"{TAG} requires all five projects at {VERSION}")
    return "independent"


def _check_source(repo, sha, run_id):
    if not isinstance(repo, str) or not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", repo):
        raise ValueError("Invalid repository")
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-fA-F]{40}", sha):
        raise ValueError("Expected a full commit SHA")
    if not isinstance(run_id, str) or not re.fullmatch(r"[1-9][0-9]*", run_id):
        raise ValueError("Invalid Core run ID")


def _run(api, run_id, repo, sha, filename, event, *, ref=TAG):
    run = api(f"actions/runs/{run_id}")
    if (
        not isinstance(run, dict)
        or not isinstance(run.get("repository"), dict)
        or run["repository"].get("full_name") != repo
        or run.get("path") != f".github/workflows/{filename}"
        or run.get("head_sha") != sha
        or run.get("head_branch") != ref
        or (ref == "main" and (type(run.get("id")) is not int or run["id"] != run_id))
        or run.get("event") != event
        or ("id" in run and str(run["id"]) != str(run_id))
    ):
        raise ValueError(f"Unexpected origin for {filename} run {run_id}")
    return run


def validate(repo, sha, run_id, api):
    _check_source(repo, sha, run_id)
    _run(api, run_id, repo, sha, "python-package.yml", "push")
    response = api(f"actions/runs/{run_id}/jobs?per_page=100")
    jobs = response.get("jobs") if isinstance(response, dict) else None
    if not isinstance(jobs, list) or not all(isinstance(job, dict) for job in jobs):
        raise ValueError("Malformed Core jobs response")
    publish = [job for job in jobs if job.get("name") == CORE_JOB]
    if (
        len(publish) != 1
        or publish[0].get("status") != "completed"
        or publish[0].get("conclusion") != "success"
    ):
        raise ValueError(f"Cannot confirm Core publication for run {run_id}")


def dispatch(repo, sha, run_id, api, sleep):
    _check_source(repo, sha, run_id)
    for skill in SKILLS:
        _dispatch_skill(repo, sha, run_id, skill, api, sleep)


def _dispatch_skill(repo, sha, run_id, skill, api, sleep, *, recovery=False):
    ref = "main" if recovery else TAG
    filename = f"python-skill-{skill}-package.yml"
    response = api(
        f"actions/workflows/{filename}/dispatches",
        {"ref": ref, "inputs": {"core_run_id": run_id}},
    )
    child = response.get("workflow_run_id") if isinstance(response, dict) else None
    if type(child) is not int or child <= 0:
        raise ValueError(f"No valid run ID returned for {filename}")
    print(f"Waiting for {filename} run {child}", flush=True)
    for attempt in range(MAX_POLLS):
        if attempt:
            sleep(15)
        run = _run(api, child, repo, sha, filename, "workflow_dispatch", ref=ref)
        status = run.get("status")
        if status == "completed" and run.get("conclusion") == "success":
            break
        if status not in ACTIVE_STATUSES or run.get("conclusion") is not None:
            raise ValueError(f"{filename} run {child} failed or returned invalid status")
    else:
        raise ValueError(f"Timed out waiting for {filename} run {child}")


def _github(repo, token):
    def api(path, data=None):
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2026-03-10",
            "User-Agent": "XRefKit-release",
            "Content-Type": "application/json",
        }
        connection = HTTPSConnection("api.github.com", timeout=30)
        try:
            connection.request(
                "GET" if data is None else "POST",
                f"/repos/{repo}/{path}",
                body=None if data is None else json.dumps(data),
                headers=headers,
            )
            response = connection.getresponse()
            if not 200 <= response.status < 300:
                raise ValueError(f"GitHub returned HTTP {response.status}")
            return json.load(response)
        except (OSError, HTTPException, ValueError) as exc:
            raise ValueError(f"GitHub request failed for {path}") from exc
        finally:
            connection.close()

    return api


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("mode", "dispatch", "validate"))
    command = parser.parse_args().command
    ref = os.getenv("GITHUB_REF", "")
    if command == "mode":
        print(f"version={mode(Path(__file__).resolve().parents[1], ref)}")
        return

    parent = command == "dispatch"
    event = "push" if parent else "workflow_dispatch"
    repo = os.getenv("GITHUB_REPOSITORY")
    sha = os.getenv("GITHUB_SHA")
    run_id = os.getenv("GITHUB_RUN_ID" if parent else "CORE_RUN_ID")
    token = os.getenv("GH_TOKEN")
    if repo != "synthaicode/XRefKit" or ref != REF or os.getenv("GITHUB_EVENT_NAME") != event:
        raise ValueError("Unexpected release repository, ref or event")
    if not token:
        raise ValueError("GH_TOKEN is required")
    api = _github(repo, token)
    if parent:
        dispatch(repo, sha, run_id, api, time.sleep)
    else:
        validate(repo, sha, run_id, api)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        raise SystemExit(str(error)) from None
