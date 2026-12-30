# XRefKit Project Management

Local candidate: **xrefkit-skills-project-management 0.8.0**.
Package ID: `xrefkit.skills.project_management`.

`XREFKIT_PM_RUNNER` defaults to `codex`, the only built-in task runner.
Sign in to the Codex CLI using the current user's `.codex` directory. Set
`XREFKIT_PM_CODEX_EXE` to the fixed absolute path of the installed executable,
such as `C:/Tools/Codex/codex.exe` on Windows (.exe required) or
`/opt/codex/bin/codex` on Linux. PM checks the executable before dispatch.
PM rejects `XREFKIT_PM_RUNNER=responses` even when `OPENAI_API_KEY` is set.
It passes no API credentials to the CLI and has no API fallback.
Custom commands remain available as JSON argument arrays. Configure the
analyzer separately with `XREFKIT_PM_ANALYZER`.

Each CLI call writes a `.usage.json` receipt. A completed but malformed reply
allows one correction. Skill document tasks share one correction across creation
and review (`MAX_RETURNS=1`). PM never automatically retries an unknown outcome.
Reconcile the dispatch against its receipts before proceeding.

Desktop hosts should pass the authenticated native user turn to
`desktop_detail.receive(document_host, sid, turn, prompt)` before selecting
a project or classifying work. Only a return value of `None` falls through.
Use `desktop_detail.evidence(document_host, actor, request, prompt)` for
the matching background review. Keep the original receipt, unique detail
claim and separate plan approval checks in the host. A detail reply alone
does not authorize dispatch. Installing the package does not edit host scripts.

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

Brownfield 0.8.0 owns the stable `domain_agreement_learning` Skill (XID
`9C85E6DA37F1`). PM loads Brownfield on demand for agreement commands and handoff
reads. Unrelated PM operations work without it. Install the optional integration
with `python -m pip install "xrefkit-skills-project-management[documents]"`
for Markdown, XLSX and text-based PDF input. The existing PM commands continue
to read PM 0.1.15 Knowledge by domain, XID and content hash without rewriting
stored bytes or citations. Mark decisions and standards with `--rule` and
examples with `--artifact`.

```shell
xrefkit-pm inspect-artifacts --rule meeting-decision.md --artifact previous-form.xlsx --out passages.json
xrefkit-pm extract-agreements PROJECT passages.json --domain ledger --codex
xrefkit-pm list-agreements PROJECT --domain ledger
xrefkit-pm show-agreement PROJECT XID CONTENT_HASH --domain ledger
```

PM handles `--codex`. For offline use without PM, replace `xrefkit-pm` with
`xrefkit-brownfield-agreements` for inspection, listing and reading. Supply
your local analysis command for extraction.

```shell
xrefkit-brownfield-agreements extract-agreements PROJECT passages.json --domain ledger --host LOCAL_ANALYZER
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
This explicit tool does not execute or promote the eight Skills.

For a new schema 2 project using Brownfield design or test, specify the
public Brownfield release in the task's `skill_version` before proposing the
plan. For new proposals, `public-stable` selects Brownfield 0.8.0.
Until it is available on PyPI, pin a published version explicitly.
Install the exact selected Brownfield version in the execution environment.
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
not established by those observations. Packaged governance is explicitly bound in the manifest and
checked against each definition's exact hash. This package requires Core
`>=0.8.0,<0.9.0` for native governance and the Desktop monitor. Publication and public
availability are verified separately from source and candidate-build validation.

Install after compatible Core and this package are published:

```console
python -m pip install xrefkit-skills-project-management==0.8.0
```

MCP discovery uses the normal `xrefkit.skill_packages` entry point and the enabled
package ID above. It exposes only the eight trial coordination methods.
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
`xrefkit-skills-project-management-v0.8.0`. No tag or upload is created by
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

## Desktop chat intake (host integration)

Use `chat_intake.select` with the authorized cases and current conversation
bindings. An explicit project ID can select a case from another conversation
only within the authorized set. Resolve ambiguous references before writing.
A chat interview can supply the request evidence without an attached file.
Record work without an approved schedule with `awaiting_detail=True`. The board
shows the request and the hold until a decision has been authenticated.
For text assignments, `chat_intake.analysis` provides callbacks for the normal
PM intake and planning pipeline. The host supplies a verified schedule and
plain-text model adapter. Technical operations require their own executor.

The trusted host calls `desktop_continuity.submit_document` on a dedicated
SQLite connection per turn. Keep the database and native project directory
together. Bind the session, receipt UUID, selected project UUID, rules file
and SHA-256 to the authenticated host context. The host owns the access
check for each intent. Provide only disclosure-safe text and excerpts.

* Use `new` only for an explicitly independent deliverable. Unselected
  continuations return candidates. Use `status` for a read, `note` for
  in-scope evidence, `answer` for clarification and `change` for revised
  requirements. Never infer selection, intent or authority from a document.
* Resolve an opaque attachment through `read_authorized(session, run, handle)`.
  Return name, content (UTF-8 bytes), sections (verbatim excerpts),
  repository and branch. Provide analysis_sources, quality_model, title and
  text. The analyzer must reference already approved schedule revisions.
  Missing evidence or clarification keeps the same case open.
* Check the returned stop and project. Show the plan hash, change and
  reuse_dispatches to the decision owner. Use a fresh receipt for a decision.
  The host must authenticate the complete decision, including the previous
  hash and any reused dispatches, and authorize each assignment. Changes
  hold new dispatches until resolved. After outstanding results settle, call
  `replan` with a fresh receipt and the original analysis inputs when the
  proposal has become stale. Approval and rejection never start execution.
* Call `advance_document` with the approved revision and an authorized runner.
  Its callbacks receive the exact project, version and assignment. Reconcile
  unexpected outcomes against the original dispatch before resuming. Retain
  the original receipt UUID for identical retries. Never feed document
  cases through the legacy immediate-execution path.
* Set `XREFKIT_PM_OPEN_PROGRESS=0` for unattended CLI workers. Reusing an
  existing Desktop monitor opens another tab only when the caller explicitly
  sets `XREFKIT_PM_REOPEN_PROGRESS=1`. Disable new assignments for rollback,
  retaining both histories and the receipt database for read and reconciliation.

The package does not replace a machine's private Desktop host or grant access.
Browser integration tests accept a local `XREFKIT_TEST_DOCUMENT` fixture and
an existing `XREFKIT_PM_CAPTURE` output directory. The test host simulates
analysis, stakeholder decisions and Skill Run verification.
