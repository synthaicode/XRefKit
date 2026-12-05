# XRefKit Project Management

Distribution: **xrefkit-skills-project-management 0.1.10**.
Package ID: `xrefkit.skills.project_management`.

Use the installed `xrefkit-pm confirm` command to submit stakeholder text to an approved process plan. See the [confirmation intake and runner contract](src/xrefkit_skills_project_management/docs/packs/project-management/process.md).

Five native SkillDefinitions form one Project Management job:

- `progress_rules_setup`: confirm project rules, record destinations, formats,
  sharing/attachment methods and completion conditions with the human owner.
- `requirements_discovery_coordination`: alternate clarification and bounded
  evidence investigation without requiring finalized requirements first.
- `work_progress_coordination`: guide contributors from confirmed prerequisite
  slices, holds and separate quality-owner decisions.
- `pm_coordination_setup`: extend confirmed progress setup with organization-aware
  decision authority, stakeholder responsibilities and trace-record settings.
- `pm_decision_coordination`: support PM handling and stakeholder agreement,
  trace internal reflection and quality results, and prepare bounded work-start
  choices from existing readiness results throughout the project.

Technical investigation, quality verification and final agreement judgments retain
their existing owners. Project Knowledge supplies actual settings. No project
values, custom UI, Azure attachment adapter or generic work tracker is bundled.

## Learn domain agreement points

Markdown input is supported by the base install. For XLSX and text-based PDF input, install the documents extra with `python -m pip install "xrefkit-skills-project-management[documents]"`. Select the domain and its source documents. Mark designated decisions and operative standards with `--rule` and illustrative material with `--artifact`.

```shell
xrefkit-pm inspect-artifacts --rule meeting-decision.md --artifact previous-form.xlsx --out passages.json
xrefkit-pm extract-agreements PROJECT passages.json --domain ledger --codex
xrefkit-pm list-agreements PROJECT --domain ledger
xrefkit-pm show-agreement PROJECT XID CONTENT_HASH --domain ledger
```

The extractor identifies the decision, applicable conditions, supported conclusion, parties where known, and verbatim source evidence. A finding based on examples is an inference. A conflict includes both citations. The analyst assesses whether a passage establishes a decision. The host checks citation identity and exact text and permits `agreed` only when all cited sources were designated as rules. Review the condition and passages before applying an agreement to another task. Each revision can be retrieved by domain, XID and content hash. To revise an existing point, include its exact reference in the input's `previous_agreements` list. The analysis adapter can also be supplied with `--host COMMAND ...`.

To use selected agreement revisions in a local Brownfield decision, save their
`xid` and `content_hash` pairs as a JSON array in `selected.json`. Generate
the receiver's evidence packet and Core catalog from the exact same revisions:

```shell
python -m xrefkit_skills_project_management.agreement_handoff PROJECT selected.json --domain ledger > skill-input.json
```

Add `--domain-knowledge-catalog skill-input.json --knowledge-input domain_agreements=XID[,XID]`
to the receiving Skill Run. Pass the packet's `agreements` to its executor.
Check each condition against the task and record the selected XID, content hash
and resulting decision in the output. The packet is project-local evidence.
Inferred or conflicting findings remain available through `show-agreement`
for clarification. Publishing to other projects uses the normal governance route.

## Human View and current Issue record

Use the shared persistence handoff to prepare a concise top-of-Issue summary
with current state, material changes, decisions and next actions. The Issue
keeps the exact current work requirements, acceptance criteria, actions and
verified record declarations. GitHub Project fields own board status. The
existing Project Management and versioned technical stores retain their
respective plans, evidence and approval records.

Use the current Issue record and its verified current references for AI
handoff. Older Issue text remains available as historical evidence. The Issue
projection API prepares the current record and summary and supports verified
archive and delivery checks. Follow its documented guarded update or review
handoff in `package_root()/docs/packs/project-management/entry.md`.

## Structured scheduling and Gantt history

The package includes the explicit Python tool
`xrefkit_skills_project_management.schedule`. It independently calculates Decision
and Execution networks, generates Mermaid Gantt from authoritative JSON, and
saves separate immutable Revision/Snapshot files. The history index retains change
reasons, requirement XIDs, evidence, judgment and recorded approval. Proposed,
approved and baseline plan references remain separate; actual observations never
replace the baseline. SHA-256 checks detect changed historical files or metadata.

Deterministic CPM supports finish-to-start dependencies, nonnegative working-day
lags, milestones, release dates, declared working weekdays and holidays. It reports
all critical branches, float and remaining-work forecasts. Unsupported constraints
and cyclic/missing dependencies refuse calculation. This is not resource leveling,
project approval or a start/quality-condition matcher.

Brownfield notifications use receiver-owned `brownfield.change_impact/v1`
validation. `assess_impact` maps requirement and task references, dependent work,
Decision activities and Holds without mutating a plan or claiming readiness.
`compare` and `compare_plans` report baseline/forecast or revision differences;
cross-plan effects remain evidence-linked decisions, not inferred CPM edges.

```console
python -m xrefkit_skills_project_management.schedule plan.json
python -m xrefkit_skills_project_management.schedule plan.json --snapshot actual.json
python -m xrefkit_skills_project_management.schedule plan.json --save management --metadata change.json
```

Use the project's confirmed destination and settings. The complete JSON/API,
calendar semantics, failure-recovery limits and authority boundary are bundled at
`package_root()/docs/packs/project-management/scheduling.md` and documented in the
[repository scheduling interface](https://github.com/synthaicode/XRefKit/blob/main/docs/packs/project-management/scheduling.md).
This explicit tool does not execute or promote the five Skills.

For a new schema 2 project using Brownfield design or test, specify the
public Brownfield release in the task's `skill_version` before proposing the
plan. Install that exact Brownfield version in the execution environment.
PM shows the pinned release in the plan overview and supplies an opened Core
Skill Run to the host. Planning and startup both require access to PyPI.

## Readiness and installation

The five coordination definitions are **trial**, following explicit user approval and a
bundled authoring/readiness bootstrap observation. Actual project operation is
not established by that observation. The stable domain agreement learning definition has a separate accepted trial and Brownfield handoff observation. Packaged governance is explicitly bound in the manifest and
checked against each definition's exact hash. This package requires Core
`>=0.7.16,<0.8.0` for native package-governance support. Publication and public
availability are verified separately from source and candidate-build validation.

Install after compatible Core and this package are published:

```console
python -m pip install xrefkit-skills-project-management==0.1.10
```

MCP discovery uses the normal `xrefkit.skill_packages` entry point and the enabled
package ID above. It exposes the five trial coordination methods and the stable domain agreement learning method.
Semantic selection needs no user-supplied Skill name. Trial runs still require
instruction-derived runtime inputs and applicable project prerequisites. Supply
the packaged `governance/skills/<skill_id>.json` to any direct CLI
readiness/run check; the CLI does not auto-discover external governance.
Native definitions use the MCP distribution path, not legacy v2 `effective-skill`
wrapper inheritance. Maturity does not grant project adoption or human authority.

The installed `package_root()` points to all bundled files. Repository handoff
links to existing technical/persistence Skills are navigation links; those Skills
are not copied into or automatically installed by this distribution. Resolve an
available applicable route, or return the missing dependency as an explicit gap.

## Development and publication checks

Canonical sources live in `skills/packs/project-management/`. Run
`python tools/materialize_project_management_package.py` after source changes;
`--check` rejects stale packaged content or bound governance. Build wheel and
sdist with `python -m build packages/xrefkit-skills-project-management`.

The existing Skill-package pipeline pattern is used: tests, build, metadata and
archive inspection, secret checks, malware scan, isolated wheel/sdist install,
then tag-gated Trusted Publishing. The official package inventory also includes this package in Core's individual
and combined candidate checks; its publication state is updated after release.
PR checks use the local candidate Core. Release install checks require compatible
Core from PyPI and fail if it is absent; publish cannot precede those checks.

Publication requires a separate authorized release and the tag matching
`xrefkit-skills-project-management-v0.1.10`. No tag or upload is created by
preparation. Configure PyPI pending Trusted Publisher with owner `synthaicode`,
repository `XRefKit`, workflow `python-skill-project-management-package.yml`,
environment `pypi`; existing OIDC publishing needs no API-token secret.
Account/project configuration is not performed by this package preparation.
See [PyPI's pending publisher setup](https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/)
for navigation to current setup instructions. A name lookup is not a reservation.
