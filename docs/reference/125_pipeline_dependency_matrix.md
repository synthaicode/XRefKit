<!-- xid: 7E4B19C2A860 -->
<a id="xid-7E4B19C2A860"></a>

# Pipeline Dependency Reference

GitHub Actions triggers follow the inputs actually consumed by each workflow.
A product dependency alone does not mean that every workflow tests the checked-out
version of that dependency. Path filters apply to PR and branch events; tag
publication remains independent of changed paths.

## Event And Dependency Matrix

| Workflow | Events | Checked inputs and behavior |
| --- | --- | --- |
| `python-package.yml` | PR; filtered `main` push; `v*.*.*` tag | Repository Core, full root pytest suite, governance validation, package build/security/install gates, and official Skill compatibility against the exact built Core wheel. |
| `python-skill-project-management-package.yml` | Filtered PR and `xrefkit-skills-project-management-v*.*.*` tag, `workflow_dispatch` on `v0.8.0` or pinned recovery on `main` | Project Management package and workflow. Standalone publication excludes 0.8.0. |
| `python-skill-brownfield-package.yml` | Filtered PR; `xrefkit-skills-brownfield-v*.*.*` tag, `workflow_dispatch` on `v0.8.0` or pinned recovery on `main` | Brownfield package tree including XDDP Design, its workflow, artifact inspection and import-smoke tools. The release check installs public Core and the optional Project Management extra. |
| `python-skill-csharp-package.yml` | Filtered PR; `xrefkit-skills-csharp-v*.*.*` tag, `workflow_dispatch` on `v0.8.0` or pinned recovery on `main` | CSharp package tree, its workflow, artifact inspection tool. Package tests run against an installed public Core dependency. |
| `python-skill-batch-regression-package.yml` | Filtered PR; `xrefkit-skills-batch-regression-v*.*.*` tag, `workflow_dispatch` on `v0.8.0` or pinned recovery on `main` | Batch regression package tree, its workflow, artifact inspection and import-smoke tools. Package tests run against an installed public Core dependency. |
| `xref-check.yml` (`slides-app-quality`) | Filtered PR and `main` push | `projects/slides-app/**`, `tools/run_quality_gate.py`, `requirements.txt`, and its workflow. Runs the Slides npm check, not the Core governance gate. |
| `pages.yml` | Filtered `main` push; release lifecycle events; manual dispatch; completion of `python-package` | `site/**`, site build/release tools, its workflow, and the asset/video source trees listed in `site/source_manifest.json`. A workflow completion deploys only after a successful same-repository version-tag push, not a main-branch build. Release and manual events remain independent of path filters. |
| `skill-bundle-release.yml` | `xrefkit-skills-*-v*.*.*` tag; manual dispatch | Selected Skill package assets, manifest, and workflow; builds bundle release assets. No PR or branch CI. |
| `structure-graph-nuget-publish.yml` | `structure-graph-v*.*.*` tag | `tools/structure_graph` project and workflow; publishes stable NuGet tool versions, rejects RC-like tags at the job gate. No PR or branch CI. |
| `structure-graph-publish-github-packages.yml` | `structure-graph-v*.*.*-rc.*` tag; manual dispatch | `tools/structure_graph` project and workflow; publishes RC tool packages. No PR or branch CI. |
| `sync-main-without-mp4.yml` | Every `main` push; manual dispatch | The complete tracked main tree, excluding MP4/site assets from the generated branch. README changes must propagate, so no changed-path filter. |

## Core Gate Inputs

The Core workflow also owns repository-wide validation. Its branch/PR paths
therefore include more than the Core Python module:

- `xrefkit/**` (including packaged resources), `tests/**`, and `tools/**` cover
  runtime code, all root tests, tool contracts, artifact/import scripts, and
  `tools/check_skill_compatibility.py` plus `tools/check_installed_skill_contract.py`.
- `agent/**`, `docs/**`, `skills/**`, `knowledge/**`, and `capabilities/**` are
  governance/XID validation inputs. Adoption records and referenced governance,
  observation records remain covered: `skills/repository_adoption.json` binds
  `governance/skills/planning_flow.json` and an observation basis; repository
  adoption/readiness tests verify those receipts. `flows/**` and
  `work/retrospectives/**` are scanned by the public/private boundary validation
  in `xrefkit/skillmeta.py`; `packs/**` is enumerated by pack lint and the
  ownership-aware content resolver in `xrefkit/ownership.py`.
- `packages/**` supplies candidate packages and regression tests. The compatibility
  inventory in `tools/official_skill_packages.json` is reconciled against all
  Skill package projects. Brownfield owns `xddp.design.change_design` and
  its separate `evaluation/xddp/manifest.yaml` within the same package.
- All workflow YAML is included because root pytest checks workflow invariants.
  `work/sessions/**` supplies tracked runtime logs to the audit, and
  `work/retrospectives/**` participates in public-content validation.
- `site/**` supplies templates inspected by root site tests. Node project
  `package.json`, `package-lock.json`, and `README.md` are baseline inputs for
  `tools/check_project_quality_baseline.py`; Attention Pet schemas are read by
  Python regression tests. Application source files do not invoke Core solely
  because they belong to a Node project.
- Root build/runtime/ownership/startup files and checkout controls remain covered:
  `pyproject.toml`, `requirements.txt`, `LICENSE`, `ownership.yaml`, `xrefkit.toml`,
  `AGENTS.md`, `CLAUDE.md`, `CHATGPT.md`, `.gitattributes`, and `.gitignore`.

Root `README.md` is an intentional branch/PR exception requested for editorial
updates. It is still package metadata consumed by tag builds. Mixed changes run
all workflows whose paths match any changed file. Other human-facing prose and
unconsumed operational records do not start Core CI merely because they changed.

## Checked-Out Core Versus Public Core

On PRs and standalone tags, individual Skill workflows install their package
from checkout and run compatibility tests outside the checkout against
installed packages. They resolve the Core dependency from PyPI. Changing
`xrefkit/**`, root `pyproject.toml`, or root `requirements.txt` does not replace
that installed dependency. These files consequently do not start those package
workflows. Changing a package's own dependency declaration does.

## Core publication gates

PR and `main` runs of `python-package.yml` validate only. The
`publish-to-pypi` job requires a Core version tag push and a successful
`skill-compatibility` job.

The token-free `tools/skill_release_dispatch.py mode` reads all five project
versions. A mismatch on `refs/tags/v0.8.0` stops publication before upload.

| Repository versions | Compatibility evidence | Tag publication |
| --- | --- | --- |
| All five at `0.8.0` | `--scope candidate` checks each Skill wheel and their combined install against the exact Core wheel. Keep the candidate report and logs. | Only the Core tag `v0.8.0` starts the coordinated sequence. Standalone Skill tags reject `0.8.0`. |
| Independent upgrades, including Skill-only PRs with Core still at `0.8.0` | `--scope all` checks published and candidate Skills. Combined MCP checks use downloaded published wheels and the published rows in `report.json`. | Each project keeps its own later tags. Core repeats `--scope published`, uploads from `dist/` and skips dispatch. |

Each project retains its own PyPI Trusted Publisher for `synthaicode/XRefKit`
in environment `pypi`. Core uses `python-package.yml`. Each Skill uses its
corresponding workflow in the event matrix. The coordinated tag path in
the current workflow definitions has the following dependencies.

1. Core seals the commit and ten SHA256 digests in `train/manifest.json`
   with the checked wheels and separately built sdists in `coordinated-0.8.0`.
   `publish-to-pypi` verifies the artifact and stages the Core pair in a
   fresh `upload/`. The publisher writes attestations there. Confirmation
   checks both PyPI files against the unchanged `train/`.
2. On successful Core publication for `v0.8.0`, `dispatch-skills` has
   contents read and actions write without OIDC. It passes `core_run_id`
   to Project Management, Brownfield, CSharp and Batch Regression in order.
   Each exact returned run ID must match the repository, workflow path,
   SHA, tag and dispatch event and complete successfully before advancing.
3. Dispatch skips `quality` and `build-distribution`. Each Skill's
   `publish-coordinated` requires `workflow_dispatch` on `refs/tags/v0.8.0`.
   GitHub API origin checks require a same-repository, same-SHA tag push
   from `python-package.yml` and a successful `Core / Publish package to PyPI`
   job. Download the artifact from that exact run, verify the manifest
   and confirm every predecessor's filenames and hashes on PyPI with
   `tools/coordinated_release.py`. Stage only the Skill's own pair in
   `upload/` without rebuilding, publish and confirm against `train/`.
4. `github-release` requires successful Core publication and successful
   dispatch of all four Skills. Independent Core tags allow skipped dispatch.

Keep `skip-existing: false`. On failure or timeout, stop for manual
reconciliation of run IDs and PyPI files against the original manifest.
Uploads can remain public. Never blindly reuse a failed run or retry dispatch.

XDDP Design ships only with Brownfield and has no separate release.
Run the 26 XDDP cases only for versions that include the Skill. Exclude
them from the historical Brownfield `0.4.1` job.

## Skill recovery for 0.8.0

The local operator runs `tools/recover_skills.py dispatch HEAD_SHA` with
`GH_TOKEN`. Before each Skill dispatch it checks `main` at that SHA and
`v0.8.0` at `379ec8688a53a42083caaa4292bf4103f3a037f4`. It waits for
the exact child run on `main` to succeed before advancing in publication
order. Recovery leaves Core, the tag and the GitHub Release gate untouched.

| Dependency | Required condition for each Skill |
| --- | --- |
| `recover-skill` | `workflow_dispatch` in `synthaicode/XRefKit` on `refs/heads/main` with `core_run_id` equal to `52739411050`. Independent of build jobs, with per-Skill concurrency and environment `pypi`. |
| Artifact access | Contents and Actions read. Restore `coordinated-0.8.0` from run `52739411050` into `train/` without rebuilding. |
| `recover_skills.py prepare NAME` | Require manifest SHA256 `9cc531e6d9c5688c6147272ffa9bf25e12171668fc329e5708fc439e99dcb363`, all ten files at the original tag SHA, exact PyPI pairs for Core and all earlier Skills, then HTTP 404 for the target version. |
| Trusted publication | OIDC write. Publish only the verified copy in `upload/` with the same action as the tag job. Confirm against `train/` at the original tag SHA. |

Stop and reconcile before any explicit `--start NAME` resume. Follow the
[operator procedure](../guides/112_core_skill_release_compatibility.md#xid-0C41A7D389B2).

## Maintaining Coverage

When a workflow, tool, or test starts consuming another repository input, update
its event paths and the scenarios in `tests/test_ci_workflow_invariants.py` together.
Keep package release tag patterns, publication prerequisites, manual events, and
main synchronization intact. The YAML files are the executable trigger source;
this matrix explains their input ownership.

Local tests parse all workflows and exercise positive, negative, mixed-change,
shared-tool, manifest-source, and release-gate scenarios. They simulate changed
path selection; actual GitHub event dispatch requires remote run evidence.

## Related

- [Core Release Compatibility With Official Skill Packages](../guides/112_core_skill_release_compatibility.md#xid-0C41A7D389B2)
- [Project Quality Baseline](056_project_quality_baseline.md#xid-1C4B72D5E901)
