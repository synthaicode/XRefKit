"""CI cleanup must retain release coverage and only cancel obsolete PR runs."""
from pathlib import Path
import shutil
import subprocess

import pytest
import yaml


WORKFLOWS = Path(__file__).resolve().parents[1] / ".github/workflows"
PACKAGES = {
    "python-package.yml": ("Core", "v*.*.*", {"sdist-install-smoke", "skill-compatibility"}),
    "python-skill-brownfield-package.yml": (
        "Brownfield", "xrefkit-skills-brownfield-v*.*.*", {"sdist-install-smoke", "cross-package-integration"}),
    "python-skill-project-management-package.yml": (
        "Project Management", "xrefkit-skills-project-management-v*.*.*", {"sdist-install-smoke", "cross-package-integration"}),
    "python-skill-csharp-package.yml": ("CSharp", "xrefkit-skills-csharp-v*.*.*", set()),
    "python-skill-batch-regression-package.yml": (
        "Batch regression", "xrefkit-skills-batch-regression-v*.*.*", {"sdist-install-smoke"}),
}


@pytest.mark.parametrize("filename", [
    "python-package.yml",
    "python-skill-project-management-package.yml",
    "python-skill-brownfield-package.yml",
    "python-skill-csharp-package.yml",
    "python-skill-batch-regression-package.yml",
])
def test_release_artifact_inspection_uses_verified_fresh_clamav(filename):
    steps = workflow(filename)["jobs"]["artifact-inspection"]["steps"]
    assert any(step.get("run") == "bash tools/scan_python_artifacts.sh dist/" for step in steps)
    script = (WORKFLOWS.parents[1] / "tools/scan_python_artifacts.sh").read_text(encoding="utf-8")
    assert "sha256sum --check" in script
    assert "--fail-if-cvd-older-than=3" in script
    assert script.index("sha256sum --check") < script.index('"${clamav_bin}/freshclam"')
    assert script.index('"${clamav_bin}/freshclam"') < script.index('"${clamav_bin}/clamscan"')


def workflow(filename):
    # BaseLoader preserves GitHub's `on` key instead of YAML 1.1's boolean True.
    return yaml.load((WORKFLOWS / filename).read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


def test_core_full_quality_gate_runs_once_and_retains_security():
    matches = []
    for path in WORKFLOWS.glob("*.yml"):
        for job_id, job in workflow(path.name).get("jobs", {}).items():
            for step in job.get("steps", []):
                if "python tools/run_quality_gate.py xrefkit" in step.get("run", ""):
                    matches.append((path.name, job_id))
    assert matches == [("python-package.yml", "quality")]
    runs = "\n".join(step.get("run", "") for step in workflow("python-package.yml")["jobs"]["quality"]["steps"])
    assert '".[test,mcp]"' in runs
    assert 'bandit -r "${PYTHON_SOURCE_ROOT}" -ll' in runs
    assert "-r requirements.txt" in runs and "--local" in runs and "--skip-editable" in runs
    slides = workflow("xref-check.yml")
    assert set(slides["jobs"]) == {"slides-app-quality"}
    assert any("run_quality_gate.py slides-app --install-node-deps" in step.get("run", "")
               for step in slides["jobs"]["slides-app-quality"]["steps"])


@pytest.mark.parametrize("filename", [*PACKAGES, "xref-check.yml"])
def test_only_superseded_pull_request_runs_are_canceled(filename):
    data = workflow(filename)
    assert data["concurrency"] == {
        "group": "${{ github.workflow }}-${{ github.event_name == 'pull_request' && github.event.pull_request.number || github.run_id }}",
        "cancel-in-progress": "${{ github.event_name == 'pull_request' }}",
    }
    assert "pull_request" in data["on"]
    if filename in {"python-package.yml", "xref-check.yml"}:
        assert data["on"]["push"]["branches"] == ["main"]
    else:
        assert "branches" not in data["on"]["push"]


@pytest.mark.parametrize("filename", PACKAGES)
def test_release_gates_and_unique_target_names_are_retained(filename):
    prefix, tag, extra_gates = PACKAGES[filename]
    data = workflow(filename)
    jobs = data["jobs"]
    gates = {"quality", "build-distribution", "artifact-inspection", "install-smoke-test"} | extra_gates
    if filename == "python-package.yml":
        extra_jobs = {"dispatch-skills", "github-release"}
        assert jobs["publish-to-pypi"]["name"] == "Core / Publish package to PyPI"
    else:
        extra_jobs = {"publish-coordinated", "recover-skill"}
        assert "core_run_id" in data["on"]["workflow_dispatch"]["inputs"]
        for job_id in ("quality", "build-distribution"):
            assert jobs[job_id]["if"] == "github.event_name != 'workflow_dispatch'"
        coordinated = jobs["publish-coordinated"]
        assert coordinated["if"] == (
            "github.event_name == 'workflow_dispatch' && github.ref == 'refs/tags/v0.8.0'")
        assert not coordinated.get("needs")
        assert coordinated["permissions"]["id-token"] == "write"
        environment = coordinated["environment"]
        assert (environment["name"] if isinstance(environment, dict) else environment) == "pypi"
    assert set(jobs) == gates | {"publish-to-pypi"} | extra_jobs
    assert set(jobs["publish-to-pypi"]["needs"]) == gates
    for job_id in gates - {"quality", "build-distribution"}:
        assert jobs[job_id]["needs"] == "build-distribution"
    assert data["on"]["push"]["tags"] == [tag]
    assert jobs["publish-to-pypi"]["if"] == (
        "github.event_name == 'push' && startsWith(github.ref, 'refs/tags/" + tag.split("*")[0] + "')")
    assert jobs["publish-to-pypi"]["permissions"]["id-token"] == "write"
    assert data["permissions"] == {"contents": "read"}
    names = [job["name"] for job in jobs.values()]
    assert len(set(names)) == len(names)
    assert all(name.startswith(prefix + " / ") for name in names)


@pytest.mark.parametrize("filename", [f for f in PACKAGES if f.startswith("python-skill-")])
def test_recovery_publishes_only_the_pinned_skill_pair(filename):
    name = PACKAGES[filename][1].removesuffix("-v*.*.*")
    jobs = workflow(filename)["jobs"]
    job = jobs["recover-skill"]
    assert job["if"] == (
        "github.event_name == 'workflow_dispatch' && github.repository == 'synthaicode/XRefKit' && "
        "github.ref == 'refs/heads/main' && inputs.core_run_id == '52739411050'"
    )
    assert not job.get("needs")
    assert job["concurrency"] == f"recover-{name}-080"
    assert job["environment"] == {"name": "pypi", "url": f"https://pypi.org/p/{name}"}
    assert job["permissions"] == {"contents": "read", "actions": "read", "id-token": "write"}
    for item in [job, *job["steps"]]:
        assert item.get("continue-on-error", "false") == "false"
    checkout, setup, download, prepare, publish, confirm = job["steps"]
    assert checkout["uses"].startswith("actions/checkout@")
    assert checkout["with"] == {"persist-credentials": "false"}
    assert setup["uses"].startswith("actions/setup-python@")
    for step in job["steps"]:
        assert "if" not in step
    assert download["uses"] == "actions/download-artifact@70fc10c6e5e1ce46ad2ea6f2b72d43f7d47b13c3"
    assert download["with"] == {
        "name": "coordinated-0.8.0", "github-token": "${{ github.token }}",
        "run-id": "52739411050", "path": "train",
    }
    assert prepare == {"run": f"python tools/recover_skills.py prepare {name}"}
    assert publish["uses"] == "pypa/gh-action-pypi-publish@cef221092ed1bacb1cc03d23a2d87d1d172e277b"
    assert publish["with"] == {
        "packages-dir": "upload/", "skip-existing": "false",
        "verify-metadata": "true", "print-hash": "true",
    }
    assert publish in jobs["publish-coordinated"]["steps"]
    source = "379ec8688a53a42083caaa4292bf4103f3a037f4"
    assert confirm == {"run": f"python tools/coordinated_release.py confirm train {source} {name}"}


def accepts_changes(filename, event, files):
    from fnmatch import fnmatchcase

    config = workflow(filename)["on"].get(event)
    if config is None:
        return False
    if not isinstance(config, dict):
        return True
    if "paths" in config:
        return any(fnmatchcase(path, pattern) for path in files for pattern in config["paths"])
    return any(not any(fnmatchcase(path, pattern) for pattern in config.get("paths-ignore", []))
               for path in files)


@pytest.mark.parametrize("filename", [*PACKAGES, "xref-check.yml", "pages.yml"])
def test_readme_only_changes_skip_unrelated_workflows(filename):
    for event in ("pull_request", "push"):
        # Tag pushes deliberately do not evaluate GitHub path filters.
        if event == "push" and "branches" not in workflow(filename)["on"].get(event, {}):
            continue
        assert not accepts_changes(filename, event, ["README.md"])


@pytest.mark.parametrize("path", ["xrefkit/cli.py", "docs/core/contracts/example.md",
                                  "skills/example/SKILL.v1.md", "knowledge/example.md",
                                  "agent/000_agent_entry.md", "tests/test_example.py"])
def test_readme_exclusion_retains_core_and_governance_checks(path):
    for event in ("pull_request", "push"):
        assert accepts_changes("python-package.yml", event, [path])
        assert accepts_changes("python-package.yml", event, ["README.md", path])
    assert workflow("python-package.yml")["on"]["pull_request"]["paths"] == workflow("python-package.yml")["on"]["push"]["paths"]
    assert "README.md" not in workflow("python-package.yml")["on"]["push"]["paths"]


@pytest.mark.parametrize("package", ["batch-regression", "brownfield", "csharp"])
def test_skill_packages_cover_own_sources_and_shared_dependencies(package):
    filename = f"python-skill-{package}-package.yml"
    for path in [f"packages/xrefkit-skills-{package}/tests/test_package.py",
                 f".github/workflows/{filename}", "tools/inspect_python_artifacts.py"]:
        assert accepts_changes(filename, "pull_request", [path])
    if package in {"brownfield", "batch-regression"}:
        assert accepts_changes(filename, "pull_request", ["tools/run_import_smoke.py"])
    for path in ["projects/slides-app/src/App.tsx", "xrefkit/workspace.py",
                 "pyproject.toml", "requirements.txt", "docs/core/contracts/example.md"]:
        assert not accepts_changes(filename, "pull_request", [path])
        assert accepts_changes(filename, "pull_request", [path, f"packages/xrefkit-skills-{package}/pyproject.toml"])


def test_slides_inputs_and_pages_manifest_inputs_are_covered():
    import json

    for event in ("pull_request", "push"):
        for path in ["projects/slides-app/package.json", "tools/run_quality_gate.py",
                     "requirements.txt", ".github/workflows/xref-check.yml"]:
            assert accepts_changes("xref-check.yml", event, [path])
        assert not accepts_changes("xref-check.yml", event, ["xrefkit/cli.py"])
    manifest = json.loads((WORKFLOWS.parents[1] / "site/source_manifest.json").read_text())
    for tree in manifest["trees"]:
        assert accepts_changes("pages.yml", "push", [tree["source"] + "/index.html"])
    for path in ["site/source_manifest.json", "site/index.html", "tools/site_build.py",
                 "tools/site_release_metadata.py", ".github/workflows/pages.yml"]:
        assert accepts_changes("pages.yml", "push", [path])
    assert not accepts_changes("pages.yml", "push", ["human-docs/ja/unrelated.md"])
    data = workflow("pages.yml")
    assert {"release", "workflow_run", "workflow_dispatch"} <= set(data["on"])
    condition = data["jobs"]["deploy"]["if"]
    assert "github.event.workflow_run.conclusion == 'success'" in condition
    assert "github.event.workflow_run.event == 'push'" in condition
    assert "startsWith(github.event.workflow_run.head_branch, 'v')" in condition
    assert "github.event.workflow_run.head_repository.full_name == github.repository" in condition


def test_all_workflows_parse_and_sync_still_includes_readme_updates():
    for path in WORKFLOWS.glob("*.yml"):
        data = workflow(path.name)
        assert isinstance(data["on"], dict)
        assert isinstance(data["jobs"], dict)
    assert accepts_changes("sync-main-without-mp4.yml", "push", ["README.md"])
    assert workflow("sync-main-without-mp4.yml")["on"]["push"] == {"branches": ["main"]}


@pytest.mark.parametrize("path", [
    "xrefkit/resources/base/current.json", "tools/check_skill_compatibility.py",
    "tools/check_installed_skill_contract.py", "tools/official_skill_packages.json",
    "packages/xrefkit-skills-brownfield/pyproject.toml", "packages/new-skill/pyproject.toml",
    "governance/skills/planning_flow.json", "observations/trial_basis.md",
    "packs/example/skills/example/SKILL.v1.md", "flows/example.yaml",
    "work/sessions/tracked_run.md", "work/retrospectives/example.md",
    "site/sources/index.html", "projects/attention-pet/schema/fit.schema.json",
    "projects/new-app/package.json", "projects/new-app/package-lock.json",
    "projects/new-app/README.md", "ownership.yaml", "xrefkit.toml", "LICENSE",
    ".gitattributes", ".gitignore", ".github/workflows/pages.yml",
])
def test_core_dependency_inputs_trigger_branch_and_pr_checks(path):
    for event in ("pull_request", "push"):
        assert accepts_changes("python-package.yml", event, [path])


@pytest.mark.parametrize("path", ["README.md", "CHANGELOG.md", "human-docs/ja/article.md",
                                  "projects/slides-app/src/App.tsx", "work/plans/example.md",
                                  "sources/unconsumed.pdf"])
def test_unconsumed_inputs_do_not_trigger_core_but_mixed_changes_do(path):
    for event in ("pull_request", "push"):
        assert not accepts_changes("python-package.yml", event, [path])
        assert accepts_changes("python-package.yml", event, [path, "xrefkit/cli.py"])


def test_shared_tools_trigger_only_consumers():
    assert accepts_changes("python-package.yml", "pull_request", ["tools/inspect_python_artifacts.py"])
    for filename in list(PACKAGES)[1:]:
        assert accepts_changes(filename, "pull_request", ["tools/inspect_python_artifacts.py"])
        assert not accepts_changes(filename, "pull_request", ["tools/run_quality_gate.py"])
    assert not accepts_changes("python-skill-csharp-package.yml", "pull_request", ["tools/run_import_smoke.py"])


def test_brownfield_workflow_covers_xddp_design():
    assert not (WORKFLOWS / "xrefkit-skills-xddp-design.yml").exists()
    root = "packages/xrefkit-skills-brownfield/src/xrefkit_skills_brownfield"
    for asset in ("skills/change_design.skill.yaml", "skills/change_design/entry.md",
                  "evaluation/xddp/manifest.yaml"):
        assert accepts_changes("python-skill-brownfield-package.yml", "pull_request", [f"{root}/{asset}"])


def test_pages_deployment_is_main_only_and_release_dispatch_has_no_environment():
    data = workflow("pages.yml")
    deploy = data["jobs"]["deploy"]
    condition = " ".join(deploy["if"].split())
    assert condition.startswith("github.ref == 'refs/heads/main' && (")
    assert deploy["environment"]["name"] == "github-pages"
    route = data["jobs"]["dispatch-release"]
    assert route["if"] == "github.event_name == 'release'"
    assert "environment" not in route
    assert route["permissions"] == {"contents": "read", "actions": "write"}
    assert data["permissions"]["pages"] == "write"
    step = route["steps"][0]
    assert step["env"]["RELEASE_REPOSITORY"] == "${{ github.repository }}"
    assert step["env"]["GH_TOKEN"] == "${{ github.token }}"
    assert "github.event.release" not in step["run"]


@pytest.mark.parametrize("dispatch_exit", [0, 37])
def test_pages_release_dispatch_executes_fixed_main_target_and_preserves_failure(dispatch_exit):
    bash = shutil.which("bash")
    if Path("C:/Program Files/Git/bin/bash.exe").is_file():
        bash = "C:/Program Files/Git/bin/bash.exe"
    if not bash:
        pytest.skip("Bash is required to execute the Pages dispatch block")
    script = workflow("pages.yml")["jobs"]["dispatch-release"]["steps"][0]["run"]
    mock = ('set -euo pipefail\nRELEASE_REPOSITORY=synthaicode/XRefKit\n'
            'gh() { printf "<%s>\\n" "$@"; return ' + str(dispatch_exit) + '; }\n')
    result = subprocess.run([bash, "-c", mock + script + "\necho dispatch-complete\n"],
                            capture_output=True, text=True)
    assert result.returncode == dispatch_exit, result.stdout + result.stderr
    assert result.stdout.splitlines()[:6] == ["<api>", "<--method>", "<POST>",
        "<repos/synthaicode/XRefKit/actions/workflows/pages.yml/dispatches>", "<-f>", "<ref=main>"]
    assert ("dispatch-complete" in result.stdout) == (dispatch_exit == 0)
