"""Validate PR test integrity using GitHub's current PR and file metadata."""

import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys


COORDINATOR = "codex/xref-check-pilot-ci"
APPROVALS = ".github/brownfield-test-approvals.json"
REVIEWED_BRANCHES = {"main", "codex/brownfield-auto-pilot"}
TEST_DIRECTORIES = {
    "test", "tests", "testing", "__tests__", "fixture", "fixtures", "__fixtures__",
    "snapshot", "snapshots", "__snapshots__", "eval", "evaluation",
}
TEST_INPUT_NAMES = {
    ".coveragerc", ".gitattributes", ".gitmodules", ".npmrc", ".pytest.ini", ".pytest.toml",
    "agents.md", "conftest.py", "coverage.xml", "package.json", "package-lock.json",
    "pipfile", "pipfile.lock", "pnpm-lock.yaml", "poetry.lock", "pyproject.toml", "pytest.ini",
    "pytest.toml", "setup.cfg", "setup.py", "sitecustomize.py", "usercustomize.py",
    "tox.ini", "uv.lock", "yarn.lock",
}
QA_TOOLS = {
    "check_project_quality_baseline.py", "check_skill_compatibility.py",
    "run_import_smoke.py", "run_quality_gate.py",
}


class Rejection(Exception):
    """The required check cannot accept this PR."""


def api(endpoint, *, paginate=False, optional=False):
    command = ["gh", "api", "--method", "GET", endpoint]
    if paginate:
        command.extend(["--paginate", "--slurp"])
    response = subprocess.run(command, check=False, capture_output=True, text=True, encoding="utf-8")
    if response.returncode:
        if optional and "(HTTP 404)" in response.stderr:
            return None
        raise Rejection(f"Could not read GitHub API endpoint {endpoint}")
    return json.loads(response.stdout)


def exact_identity(pr, expected, repository):
    return (
        pr["state"] == "open"
        and pr["number"] == expected["number"]
        and pr["base"]["ref"] in REVIEWED_BRANCHES
        and pr["base"]["ref"] == expected["base"]["ref"]
        and pr["base"]["sha"] == expected["base"]["sha"]
        and pr["base"]["repo"]["full_name"] == repository
        and pr["head"]["sha"] == expected["head"]["sha"]
        and pr["head"]["repo"]["full_name"] == expected["head"]["repo"]["full_name"]
    )


def protected(filename):
    path = PurePosixPath(filename.casefold())
    name = path.name
    return (
        bool(TEST_DIRECTORIES.intersection(path.parts[:-1]))
        or name in TEST_INPUT_NAMES
        or name.startswith(("requirements", "constraints", "pytest", "vitest.config", "jest.config",
                            "playwright.config", "cypress.config"))
        or re.search(r"^(?:test|spec)[_.-]|[_.-](?:test|spec)[_.-]", name) is not None
        or name.endswith((".test", ".spec", "tests.cs", ".tests.csproj"))
        or path.parts[:1] in {(".github",), (".codex",)}
        or (path.parts[:1] == ("tools",) and
            (name.startswith("brownfield_") or name in QA_TOOLS))
    )


def changed_paths(pages, count):
    if not isinstance(pages, list) or not all(isinstance(page, list) for page in pages):
        raise Rejection("The GitHub PR file list is not a paginated list")
    entries = [entry for page in pages for entry in page]
    if type(count) is not int or not 1 <= count <= 3000 or len(entries) != count:
        raise Rejection("The GitHub PR file list is incomplete")
    filenames = set()
    paths = []
    for entry in entries:
        filename = entry["filename"]
        if not isinstance(filename, str) or not filename or filename in filenames:
            raise Rejection("The GitHub PR file list contains an invalid or duplicate path")
        filenames.add(filename)
        paths.append(filename)
        if entry["status"] == "renamed" and not entry.get("previous_filename"):
            raise Rejection("The GitHub PR rename has no original path")
        if "previous_filename" in entry:
            previous = entry["previous_filename"]
            if not isinstance(previous, str) or not previous:
                raise Rejection("The GitHub PR rename has an invalid original path")
            paths.append(previous)
    return paths


def has_approval(repository, event):
    approval = {"number": event["number"], "base": event["base"]["sha"], "head": event["head"]["sha"]}
    branch = api(f"repos/{repository}/git/ref/heads/{COORDINATOR}")
    ref = branch["object"]["sha"]
    if not re.fullmatch(r"[0-9a-f]{40}", ref):
        raise Rejection("The review coordinator ref is invalid")
    contents = api(f"repos/{repository}/contents/{APPROVALS}?ref={ref}", optional=True)
    if contents is None:
        return False
    if contents.get("type") != "file" or contents.get("encoding") != "base64":
        raise Rejection("The approved changes file is not a regular Base64 file")
    import base64

    record = json.loads(base64.b64decode("".join(contents["content"].split()), validate=True))
    approvals = record.get("approvals")
    if not isinstance(approvals, list):
        raise Rejection("The approved changes file has an invalid format")
    return approval in approvals


def verify(repository, event):
    endpoint = f"repos/{repository}/pulls/{event['number']}"
    initial = api(endpoint)
    if not exact_identity(initial, event, repository):
        raise Rejection("GitHub PR identity changed before validation")
    paths = changed_paths(api(f"{endpoint}/files?per_page=100", paginate=True), initial["changed_files"])
    covered = sorted(set(filter(protected, paths)))
    approved = not covered or has_approval(repository, event)
    final = api(endpoint)
    if not exact_identity(final, event, repository) or final["changed_files"] != initial["changed_files"]:
        raise Rejection("GitHub PR identity or file count changed during validation")
    if not approved:
        print(json.dumps({"unapproved_protected_files": covered}, ensure_ascii=True), file=sys.stderr)
        raise Rejection("Reviewed test inputs changed without exact approval for this PR, base and head")
    print("Reviewed test inputs are unchanged or explicitly approved for this exact revision.")


def main():
    try:
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))["pull_request"]
        verify(os.environ["GITHUB_REPOSITORY"], event)
    except (KeyError, OSError, Rejection, TypeError, ValueError) as error:
        print(f"Brownfield integrity check rejected: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
