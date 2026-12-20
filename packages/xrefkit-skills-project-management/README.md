# XRefKit Project Management

Distribution: **xrefkit-skills-project-management 0.1.15**.
Package ID: `xrefkit.skills.project_management`.

For text tasks, Codex CLI is the default runner and needs no OpenAI runtime.
To use the direct OpenAI runner, separately install an optional
`xrefkit-openai-runtime` build that contains `xrefkit_openai_runtime.direct`.
Install with `python -m pip install "xrefkit-skills-project-management[api]"`.
From the repository root, you can also run
`python -m pip install ./packages/xrefkit-openai-runtime`.
Set `XREFKIT_PM_RUNNER=responses` and `OPENAI_API_KEY`. The key alone does not
switch runners; unset `XREFKIT_PM_RUNNER` to return to Codex CLI.
Core's `xrefkit.responses --pm` requires the same direct module. Custom runner
command arrays remain supported, and analyzer selection is independent.

When `xrefkit-pm advance`, `receive`, `confirm` or `intake` dispatches its
first plan task, Core opens the project's **Plans** view once per command.
The local execution monitor accepts read requests only and closes after
three minutes without requests. Set `XREFKIT_PM_OPEN_PROGRESS=0` for unattended
execution. Analysis, approvals without runnable tasks and library calls do
not launch a browser.

A process plan task may include optional `owner` (nonempty display text)
and `due` (ISO calendar date, YYYY-MM-DD). These fields are informational.
They do not confer approval authority or change scheduling or dispatch.
The monitor distinguishes a deadline from the planned finish or milestone date.

Use the installed `xrefkit-pm confirm` command to submit stakeholder text to an approved process plan. See the [confirmation intake and runner contract](src/xrefkit_skills_project_management/docs/packs/project-management/process.md).

Eight native SkillDefinitions form one Project Management job:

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
- `current_artifact_assessment`: inspect current project artifacts and record observations for a planned stakeholder review.
- `stakeholder_agreement_point_design`: design topic-scoped agreement points and their decision evidence and downstream links.
- `stakeholder_change_handoff`: prepare a scoped handoff when stakeholder responsibility or authority changes during a project.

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

## Learning criteria from project evidence

Install the optional Python readers with `pip install ".[documents]"` from the PM package directory. Read explicitly selected files before extracting Knowledge:

```shell
xrefkit-pm inspect-artifacts --artifact previous.xlsx --rule recording-standard.pdf --out sources.json
xrefkit-pm extract-criteria PROJECT sources.json --codex
```

Repeat either file option for additional documents. Inspection runs offline and writes a new UTF-8 file. Use `--rule` for a designated standard and `--artifact` for an example. Each passage identifies its file revision (SHA-256) and location. XLSX observations cover visible cells, formulas, number formats, emphasis, merged cells, table headers, validation, conditional formatting and print settings. PDF observations cover page text, emphasized lines, typography and detected table rows. Image regions and pages without extractable text are reported on stderr; OCR is outside these readers. Borderless or irregular tables may be available only as page text. A single example's color, blank cell or column order is evidence of a convention.

For an XLSX/PDF output use a locator emitted by inspection as the Knowledge binding's `location`, for example `Operations!A2:D2` or `page 1`. Receipt verification and evaluation check the original file's SHA-256 and read that location. Custom hosts can still supply authorized passages directly.

```json
{"sources":[{"id":"policy-1","revision":"rev-3","location":"section 2","text":"Each result identifies its owner."}]}
```

Run `xrefkit-pm extract-criteria ROOT sources.json --codex` or substitute `--host COMMAND ...` for an approved JSON analysis adapter. The response gives immutable Knowledge references. Project-local candidates remain inactive until the normal update gate approves them. `list-criteria ROOT` shows candidate scope, current-version assessments and prior-version assessments separately. Readers of the PM project must be authorized for its source excerpts. Share outside that project through existing governed adoption.

PM intake supplies these candidates to the planner. Schema 2 producing tasks optionally declare `knowledge_bindings` with `xid`, `content_hash`, `output`, `location`, `reason`, and `reviewer` from the destination milestone. The approved runner receives exact Knowledge and current requirement context. Each receipt accounts for each binding as applied or unused. Applied excerpts are checked against the verified text product or the declared XLSX/PDF location. An independent pre-review can consume that product using the existing task dependency mechanism.

Record the stakeholder decision through the existing review/confirm path. For criterion evaluations, set the reviewed artifact's `version_ref` to its verified SHA-256. The optional `feedback` holds stakeholder text. The trusted host may scope passages using `criterion_feedback` rows with `xid`, `content_hash`, `output`, `location`, `axes` (extraction, interpretation, application) and a verbatim `quote`. With no scoped feedback, the three assessments remain unevaluable. Use `criteria-review-targets ROOT` to obtain an eligible request and pass one row to `evaluate-criteria ROOT request.json --codex` or `--host COMMAND ...`. Repeat delivery returns the existing evaluation. Corrections require a new review. Cause hypotheses carry the existing finding's action reference for quality handling or requirement change; transfer and plan changes retain their own approval gates.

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
This explicit tool does not execute or promote the eight Skills.

For a new schema 2 project using Brownfield design or test, specify the
public Brownfield release in the task's `skill_version` before proposing the
plan. Install that exact Brownfield version in the execution environment.
PM shows the pinned release in the plan overview and supplies an opened Core
Skill Run to the host. Planning and startup both require access to PyPI.

## Optional PM output cycle

Use `xrefkit_skills_project_management.cycle` to validate references with
`validate_cycle`, bind a recorded choice with `option_digest` and prepare
read-only scope and schedule proposals with `prepare_next_cycle(cycle, resolver)`.
See the optional PM output cycle in the Project Management entry for the
resolver fields and handoff. With the PM, Brownfield and Core packages
available, run the synthetic offline example from the repository root.

```sh
python integration/brownfield_project_management/examples/external_service_cycle.py
```

## Readiness and installation

The eight coordination definitions are **trial**, following explicit user approval and a
set of bundled observations. Actual project operation is
not established by that observation. The stable domain agreement learning definition has a separate accepted trial and Brownfield handoff observation. Packaged governance is explicitly bound in the manifest and
checked against each definition's exact hash. This package requires Core
`>=0.7.21,<0.8.0` for native package-governance support. Publication and public
availability are verified separately from source and candidate-build validation.

Install after compatible Core and this package are published:

```console
python -m pip install xrefkit-skills-project-management==0.1.15
```

MCP discovery uses the normal `xrefkit.skill_packages` entry point and the enabled
package ID above. It exposes the eight trial coordination methods and the stable domain agreement learning method.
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
`xrefkit-skills-project-management-v0.1.15`. No tag or upload is created by
preparation. Configure PyPI pending Trusted Publisher with owner `synthaicode`,
repository `XRefKit`, workflow `python-skill-project-management-package.yml`,
environment `pypi`; existing OIDC publishing needs no API-token secret.
Account/project configuration is not performed by this package preparation.
See [PyPI's pending publisher setup](https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/)
for navigation to current setup instructions. A name lookup is not a reservation.

## Evaluation criteria and Issue acceptance

A process proposal owns overall criteria in its optional `evaluation_criteria` list. The process plan hash identifies the approved revision. Each scheduled detail plan carries its own list and refers to the approved parent by project, process revision and criterion ID. Its identity uses the scheduler key (for example `execution/delivery`) and revision number as text. A detail criterion adds a condition to its parent. Both conditions apply even when their wording overlaps. Updating a parent condition requires an approved process revision and a fresh assessment of its detail references.

An Issue linked to approved criteria carries references and a generated acceptance display. PM adapters resolve those references from the existing approval history for each current read. Historical reads can reproduce old statements but cannot establish current acceptance. Unlinked Issues retain their legacy acceptance text. Human View reports evidence coverage for each linked criterion separately from the authority's acceptance decision.

Use `xrefkit-pm criteria ROOT PLAN_ID REVISION CRITERION_ID ...` to resolve the approved source statements, produce the Core `approved_criteria` input, and read a stakeholder summary. The plan supplies every expected verification target. Results include outstanding conditions, residual risks, decision authority, checklist and target revisions, check IDs and evidence references. Current result files and their evidence must still match their captured digests. A detail criterion carries its own obligations plus the parent's obligations. The overall summary also checks all applicable criteria in linked details, including siblings referring to the same target.

A plan using structured criteria identifies its evaluation lifecycle through `evaluation_target`. Before saving a proposal, use that target's checklist and start operations (or record why initial generation was late). The stage is `overall_plan` for a process and `individual_plan` for a detail schedule. Freeze the exact candidate JSON with the process plan hash or schedule revision number, then evaluate it. Approval verifies the independently evaluated content, plan identity, stage, revision and passing mandatory coverage of each plan criterion. Existing plans with legacy acceptance use their existing flow.

A criterion declares `criterion_id`, `requirement_id`, `target`, `statement`, `reason`, `verification`, `authority`, `required_stages`, and `required_targets`. Each required target has a stage and target_id; revision, sha256 and checklist_sha256 can pin narrower expectations. A detail criterion also supplies its parent reference. A linked requirement's display text is generated from its criteria. In Issue adapters set `PMState.criterion_refs` to the canonical work scope, and pass the trusted project history directory as `criteria_root` for projection, delivery, and reconciliation. Current readback regenerates Issue acceptance and reports edits or stale references.
