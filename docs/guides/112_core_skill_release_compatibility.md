<!-- xid: 0C41A7D389B2 -->
<a id="xid-0C41A7D389B2"></a>

# Core release compatibility with official Skill packages

The Core release workflow tests the exact built Core wheel against official
Skill distributions before it can create a GitHub Release or publish to PyPI.
The check runs on Core pull requests, qualifying pushes to `main` and Core
release tags. The wheel version must match `pyproject.toml`. The checker
itself performs no release.

## Inventory and separate evidence

`tools/official_skill_packages.json` is the explicit official inventory.
The checker reconciles it with every `packages/**/pyproject.toml` declaring
the `xrefkit.skill_packages` entry-point group. A new unlisted package or
a mismatched path fails the inventory check.

Run `python tools/skill_release_dispatch.py mode` on any event without a token.
It reads the root and four Skill `pyproject.toml` files. The coordinated launch
uses `--scope candidate` only when all five declare `0.8.0`. Any mismatch
on `refs/tags/v0.8.0` stops the workflow before upload. Independent upgrades
use `--scope all`, including PRs changing a single Skill while Core remains
at `0.8.0`. PRs and pushes to `main` validate only. Later releases use each
project's own matching version tag and Trusted Publisher.

The **published** scope retrieves the current non-yanked wheel directly from
official PyPI, verifies its SHA256, and checks its actual `Requires-Dist`.
It installs that wheel and the exact candidate Core wheel in an isolated venv.
It never substitutes the repository's repaired Skill project for the public
wheel. In independent mode, the workflow repeats `--scope published` before
the first external release action to detect registry changes since the
earlier compatibility job.

After the individual checks pass, a clean environment installs the Core
wheel and the actual downloaded wheels from `"$gate"/published/*/dist/*.whl`.
Run `tools/check_combined_package_mcp.py "$gate/report.json"` there. The
installed Core must match `core_version`. All four published rows must pass
and match installed and discovered Skill versions. The coordinated check
takes no argument and requires all five versions to be `0.8.0`. Both checks
require resolved slots for Skills with required Knowledge.
A source-only inventory row needs a PyPI 404. An outage blocks the check,
and a newly published source-only row requires an inventory update.

After all candidate checks pass, a separate environment also installs and
enables every candidate together, including source-only packages. Individual
success cannot mask candidate dependency or XID collisions.

The **candidate** scope builds and installs each inventoried repository Skill
in a separate isolated venv with that same Core artifact. Its report covers those candidate wheels only. A source-only candidate is not silently
excluded: incompatible dependencies, loader failures, or missing regression
tests block the candidate scope and therefore Core publication.

## Checks and outcomes

Each isolated environment runs `pip check`, discovers the installed entry
point, verifies distribution/manifest identity and version, and uses the real
Core registry and resolver to inherit each legacy packaged Skill through a project
wrapper. Native v1 packages use the actual MCP catalog parser and explicit
governance binding instead; they do not claim legacy wrapper inheritance.
Their identity, declared constraints, local links and exact governance hashes
are checked, with package regressions exercising discovery and draft refusal.
Brownfield includes both native definitions and YAML Skills. Apply each
format's checks to its Skills. Enabled-package identity/XID and protocol checks
precede the format-specific checks, so combined installs retain collision gates.
Core **protocol** compatibility comes from the runtime's own
`build_registry` check, independently from Python distribution compatibility.
The probe validates actual Skill schemas, retained manifest contracts, required
Knowledge/review-axis/schema/template references, file existence and content,
workflow file handles, all YAML/JSON assets, and the package regression tests.
Tests run outside the repository with source-path injection disabled. A
declared `test` extra is installed for regression tooling; it does not change
the Skill's runtime Core constraint.
JUnit evidence must show executed tests with no failures, errors, or skips;
missing, empty, or skipped regression coverage blocks the gate.

- `passed`: all declared deterministic checks completed successfully.
- `incompatible`: dependency exclusion, schema/contract/load failure, failing
  regression test, or broken installed dependency.
- `blocked`: registry/network/build/install failure, missing test evidence,
  invalid downloaded metadata, or an unavailable command. This is not reported
  as proven incompatibility and cannot authorize release.
- `inventory_error`: an inconsistent or incomplete inventory; release stops.
- `not_published`: explicit source-only published-scope row. It does not waive
  its required candidate check.

## XDDP Design ownership in Brownfield 0.8.0

Replace the source-only package ID `xrefkit.skills.xddp.design` with
`xrefkit.skills.brownfield` in enabled packages and owner references.
Keep Skill ID `xddp.design.change_design` and all XIDs unchanged. There is
no published legacy alias, separate XDDP distribution, CI workflow or tag.
Brownfield retains its own evaluation manifest. The 26 XDDP cases use
`evaluation/xddp/manifest.yaml` and run only against Brownfield versions
that include the Skill. Historical Brownfield `0.4.1` must run its own
regressions without collecting those cases.

## Coordinated release of 0.8.0

Before pushing `v0.8.0`, verify each existing PyPI Trusted Publisher for
`synthaicode/XRefKit` and environment `pypi` against the table below.
GitHub requires each dispatchable workflow with its `workflow_dispatch`
trigger on the default branch. Include the same definitions in the tagged
commit. Standalone Skill tags reject `0.8.0`. XDDP Design ships within Brownfield.

| Order | PyPI project and directory name | Trusted workflow |
| --- | --- | --- |
| 1 | `xrefkit` | `python-package.yml` |
| 2 | `xrefkit-skills-project-management` | `python-skill-project-management-package.yml` |
| 3 | `xrefkit-skills-brownfield` | `python-skill-brownfield-package.yml` |
| 4 | `xrefkit-skills-csharp` | `python-skill-csharp-package.yml` |
| 5 | `xrefkit-skills-batch-regression` | `python-skill-batch-regression-package.yml` |

1. `skill-compatibility` checks the built Core wheel against the four candidate
   wheels individually and together. Review the candidate `report.json` for
   versions, SHA256 digests and probe results. Keep those exact five wheels
   and build the five source distributions separately.
2. Stage one wheel and one sdist per `train/NAME/`. Run
   `python tools/coordinated_release.py seal train "${GITHUB_SHA}"` on the fresh
   tree. The tool checks filenames and embedded names and versions, then
   records the commit and SHA256 of every file in `train/manifest.json`.
3. Save the sealed tree as `coordinated-0.8.0`. Core's `publish-to-pypi`
   restores that artifact, runs
   `python tools/coordinated_release.py verify train "${GITHUB_SHA}"`,
   uploads only `train/xrefkit/` and confirms Core on PyPI.
4. After success, `dispatch-skills` uses contents read and actions write
   without OIDC. It dispatches each Skill in table order on `v0.8.0` with
   the Core run ID as `core_run_id`. For each dispatch it waits for the
   exact returned run ID, checking repository, workflow path, commit SHA,
   tag and `workflow_dispatch` event. Only completed success advances.
5. Each Skill's `publish-coordinated` runs only on that tag and event.
   Before downloading, `python tools/skill_release_dispatch.py validate`
   checks the source run via GitHub REST. It must be a `python-package.yml`
   push for the same repository, SHA and tag with a completed, successful
   `Core / Publish package to PyPI` job. The parent workflow is still running.
6. Download `coordinated-0.8.0` from that exact Core run without rebuilding.
   Verify the manifest and run
   `python tools/coordinated_release.py confirm train "${GITHUB_SHA}" NAME`
   for every preceding project in order. This checks both PyPI filenames
   and SHA256 digests against the sealed files. Upload only the current
   project's pair from `train/NAME/` and confirm it the same way.
7. Core's `github-release` creates the GitHub Release after Core and all
   four dispatched runs succeed. Independent Core releases skip dispatch.

**Publication is not atomic.** Keep `skip-existing: false`. On failure,
timeout or missing dispatch ID, stop for manual reconciliation. Check the
original run IDs, manifest, candidate report and every visible PyPI filename
and digest. An upload can succeed before confirmation fails, and a timed-out
child can still be running. Never blindly reuse or rerun a failed run or
retry a dispatch.

## Local use and boundary

```powershell
python -m pip install build packaging
python -m build --outdir dist
python tools/check_skill_compatibility.py --core-wheel dist/xrefkit-0.8.0-py3-none-any.whl --scope candidate --output .tmp/skill-compatibility
```

The JSON report records scopes, exact versions and hashes, and failure reasons;
per-package command logs retain runtime and test evidence. CI preserves these
reports even on failure. The standard Core quality gate also tests rejection
fixtures for old dependency bounds, incompatible protocol, malformed Skill
schema, missing entry, lost contract, missing regression evidence, omitted
inventory entries, and registry outages.
Use a fresh empty output directory for each run. Reusing an existing evidence
directory is blocked so an earlier environment cannot mask a clean-install
failure.

The guarantee covers official inventoried distributions on the CI Python 3.12
runtime. It does not certify external third-party packages, all possible
dependency/platform combinations, transitive external Knowledge corpus links,
or AI/business judgments during a project's workflow execution.

Distribution does not promote draft SkillDefinitions or authorize execution.
