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

Core `0.8.0` requires `--scope candidate` for all four official Skills listed
below. Other Core versions retain `--scope all` for both
candidate and published checks. PRs and pushes to `main` validate only.
Only a matching Core version tag push can publish.

The **published** scope retrieves the current non-yanked wheel directly from
official PyPI, verifies its SHA256, and checks its actual `Requires-Dist`.
It installs that wheel and the exact candidate Core wheel in an isolated venv.
It never substitutes the repository's repaired Skill project for the public
wheel. For Core versions other than `0.8.0`, the workflow repeats
`--scope published` before the first external release action to detect
registry changes since the earlier compatibility job.
After the individual checks pass, a further clean environment installs all
published official Skills together and loads them with all their package IDs
enabled, catching shared dependency and registry/XID conflicts. Source-only
rows are confirmed by a PyPI 404; an outage blocks the check, and a newly
published source-only row requires an inventory update.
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

Before pushing the single Core tag `v0.8.0`, confirm that **all five PyPI
projects** trust the GitHub Actions publisher for repository
`synthaicode/XRefKit`, workflow `python-package.yml`, environment `pypi`.
Standalone Skill tag checks reject `0.8.0`. XDDP Design ships within Brownfield.

1. `skill-compatibility` checks the built Core wheel against the four candidate
   wheels individually and together. Review the candidate `report.json` for
   versions, SHA256 digests and probe results. Keep those exact five wheels
   and build the five source distributions separately.
2. Stage one wheel and one sdist per `train/NAME/`. Run
   `python tools/coordinated_release.py seal train "${GITHUB_SHA}"` on the fresh
   tree. The tool checks filenames and embedded names and versions, then
   records the commit and SHA256 of every file in `train/manifest.json`.
3. `publish-to-pypi` restores the same-run artifact and runs
   `python tools/coordinated_release.py verify train "${GITHUB_SHA}"` before
   uploading anything. It uses the verified files without rebuilding.
4. Upload each pair in the order below. Immediately after each upload, run
   `python tools/coordinated_release.py confirm train "${GITHUB_SHA}" NAME`.
   This rechecks the entire train and polls PyPI for both exact filenames
   and SHA256 digests. A single matching file can appear first. A conflicting
   digest, unexpected file or exhausted retry limit stops publication.

| Order | PyPI project and directory name |
| --- | --- |
| 1 | `xrefkit` |
| 2 | `xrefkit-skills-project-management` |
| 3 | `xrefkit-skills-brownfield` |
| 4 | `xrefkit-skills-csharp` |
| 5 | `xrefkit-skills-batch-regression` |

**Publication is not atomic.** Keep `skip-existing: false`. After a partial
failure, stop and manually reconcile every visible PyPI filename and digest
with the original manifest and candidate report before considering a rerun.
Earlier uploads can remain public even when confirmation fails.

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
