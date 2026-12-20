<!-- xid: 4FA982C7D61B -->
<a id="xid-4FA982C7D61B"></a>

# Stakeholder confirmation and process plans

Design the confirmation network from the project goal, both kinds of
requirements, and the people with documented decision authority. A milestone
represents stakeholder confirmation. An arrow represents a work group; its
tasks reference exact, approved Decision or Execution Plan revisions in the
existing schedule history. This is an arrow-style network. Dates and actuals
for detailed tasks are maintained with the scheduling interface.

## Local commands

`overview ROOT AS_OF` renders the current project-wide stakeholder report in
Japanese. It includes the goal, requirements, all milestones and their dates,
parallel work groups and recorded stops, and changes since first approval.
AS_OF is the scheduling evaluation date; records reflect current history.
For schema 2 tasks the host can maintain its Core Skill Run log at the
project-relative `progress_log` path in the dispatch. Overview displays
the last observed phase statuses and log modification time for matching
work-item and Skill identity. This observation does not advance execution
or establish worker liveness.

Use `python -m xrefkit_skills_project_management.process` with these arguments.
`ROOT` is the project-authorized directory containing `gantt-history.json`.

| Arguments | Result |
| --- | --- |
| `validate PLAN.json` | Validate structure and show the proposal SHA-256 |
| `propose ROOT PLAN.json` | Record a candidate and its hash |
| `approve ROOT APPROVAL.json` | Select the approved master after validating the proposed plan and its references |
| `review ROOT REVIEW.json` | Record a stakeholder decision or finding against the approved master |
| `current ROOT` | Read the approved master, confirmation state, and linked observations |
| `view ROOT` | Generate a Mermaid network and work-group task list from the same records |
| `history ROOT` | Read proposals, approvals, and reviews in recorded order |
| `advance ROOT AS_OF [-- RUNNER ARG ...]` | Follow the approved task order through the configured host runner |
| `receive ROOT AS_OF OPERATION RECORD.json [-- RUNNER ARG ...]` | Record a proposal, approval, or review and apply the resulting plan-controlled progression |
| `intake ROOT AS_OF SUBMISSION.json [-- HOST ARG ...]` | Start with requirements analysis, then apply the analyzed input to the project |
| `reconcile ROOT RESULT.json` | Record the independently established result of an outstanding dispatch |
| `status ROOT AS_OF` | Show progress, waiting tasks, stop reasons, evidence, and pending stakeholder decisions |

The process history is local JSON. The writer appends events under the
scheduler's writer lock and replaces the file atomically. The order of
approvals establishes the approved baselines; proposals and observations
do not change the master. Retain workspace access controls and backups.
A recorded actor or record reference represents an externally established
decision. The CLI does not authenticate a person or evaluate the evidence's
substance. Record decisions only under the applicable project rules.

## Planning independent Skill Run blocks (schema 2)

Stakeholder confirmation completes the milestone. Every dispatched task on
an outgoing work group receives the originating milestone's recorded decisions
in `confirmation_inputs`. Each record includes the plan revision, reviewer,
result, date, decision reference, reviewed artifact versions, verification
references, and findings. A planned correction also receives the target
milestone's applicable change requests. The dispatch history retains the
specific inputs passed to that task.

During requirements analysis, collect interview findings, applicable domain
knowledge, social constraints, and other evidence in `analysis_sources`.
Each record has an id, kind, source_ref and finding. For domain_knowledge
record domain_origin as knowledge (the subject knowledge itself),
existing_system (what the existing system actually does), or system_operations
(how people operate it in practice). A requirement can cite multiple records.
Ask about conflicting or missing evidence before settling the requirement.

Record the chosen software quality model in `quality_model` with its
`source_ref` and `characteristics`. Decompose the request into requirements,
each with a `basis` of evidence IDs, applicable `characteristics`, and a
testable `acceptance` condition. Each task links back through
`requirement_ids`. Validation checks references and coverage. Interpretation
of evidence and applicability remains with requirements analysis.

At dispatch, `requirement_context` supplies the assigned requirement bodies
and acceptance conditions, their source findings, linked policies, and the
applicable quality model and rules references from the approved revision.
Describe the triggering state, input, observable outcome and applicable
exceptions. If two materially different outcomes fit the evidence, resolve
the question with the responsible stakeholder during requirements analysis.

For new block plans, set `schema_version` to 2. Each task declares its
purpose, goal, assigned Skill and version, input product IDs, and nonempty
output product IDs. Every output has one producer. Plan `execution_order`
as an array of stages, each containing one or more {detail_plan, task}
references. Tasks in the same stage may execute concurrently. An input
product must come from a previous stage. The next stage waits for the
required blocks in the preceding stage.

The configured host receives one `stage: "skill_run"` request per task,
including its input product versions, isolated execution binding and
dispatch-specific work item ID. Use the existing XRefKit Skill Run for
execution, deterministic check, quality review, and closure. The host owns
isolated AI dispatch. For a public Skill lock, PM supplies an opened Core
run in skill_startup. For other tasks the host resolves the planned version.

A successful host result includes dispatch_id, status, finished_on,
evidence_refs, skill_run, and products. The skill_run reference and each
product reference contain a project-local path and SHA-256 digest. The PM
gate checks the existing run log, assigned Skill, work item correlation,
required isolation binding, completed gates, output artifact IDs and paths,
and file digests before handing products to the next stage. Product inputs
are checked again before consumption. A missing or mismatched result stops
advancement. Normal intake passes the recorded progress back to the same
requirements analysis. The configured CLI also follows an assigned recovery stage\nfrom `advance`. Callers of the lower-level Python API receive the handoff and\nmay invoke analysis separately. Approval remains a human decision.

## Run from any directory

PM 0.1.15 opens the local read-only Core progress monitor once when a CLI
command dispatches its first task. Set `XREFKIT_PM_OPEN_PROGRESS=0` for unattended
runs. Optional task fields `owner` (nonempty text) and `due` (ISO date) provide
display metadata without changing authorization, scheduling or dispatch.

PM 0.1.15 runs approved text tasks with a fresh read-only `codex exec --ephemeral`
by default. Codex selects its own model and authentication. Setting
`OPENAI_API_KEY` alone never selects the built-in Responses client.

Install `xrefkit-skills-project-management[api]` for direct access.
To opt in for task execution in this PowerShell session, set the API key
outside the project and then choose the runner:

```powershell
$env:XREFKIT_PM_RUNNER = 'responses'
xrefkit-pm advance "C:/Projects/Example Project" 2026-12-03
# Restore the default for subsequent commands
Remove-Item Env:XREFKIT_PM_RUNNER -ErrorAction SilentlyContinue
```

This sends the assigned task, its project context, verified Skill text and
declared UTF-8 predecessor contents to OpenAI through Core 0.7.21 and the optional
`xrefkit-openai-runtime` 0.0.3 or later
(`gpt-6.2-sol`). Only enable this for approved data. A missing key or failure
does not switch providers. The PM analyzer, including recovery analysis, is
selected separately by `XREFKIT_PM_ANALYZER`. Use `codex` or leave the runner
unset for Codex. Unknown settings are rejected.

Both built-in workers produce text under `work/pm-tasks/<dispatch_id>/`.
For a candidate result the host makes a second, independent quality call
with the same provider. Both calls incur usage. The host records evidence
and, for Responses, separate usage files. Schema 2 tasks
use a verified public lock or an installed PM Skill pinned by distribution
version or definition SHA-256. The host records outputs, and invokes Core verification and closure before handing
off products. The model cannot select output paths or approve a plan.
Use a project-authorized external runner for workspace changes, test
execution, external actions, binary inputs or other Skill packages.

To select a custom runner, set `XREFKIT_PM_RUNNER` to a JSON argument array. Its
first entry is the absolute path to the installed executable. Use an absolute
path for an installed adapter script passed as an argument as well. For example
in PowerShell:

```powershell
$env:XREFKIT_PM_RUNNER = '["C:/Tools/Python/python.exe","C:/Tools/XRefKit/pm_runner.py"]'
xrefkit-pm advance "C:/Projects/Example Project" 2026-12-03
```

The CLI resolves `ROOT` and launches the configured runner with that directory
as its working directory. The runner uses the request's execution binding for
each Skill's workspace and evidence. Project records cannot choose executables.
An explicit trailing `-- RUNNER ...` or `--host ...` keeps the existing
invocation-directory behavior and overrides the configured path.

The controller calls the PM worker for requirements analysis, planning, and
replanning. The default starts a fresh, read-only `codex exec --ephemeral`
process in a temporary directory. Set `XREFKIT_PM_ANALYZER` to another
trusted executable and arguments in the same JSON format to provide a
different isolated worker. The worker receives its assigned stage and project
context as JSON and returns an analysis, clarification questions, or a
proposal. The controller owns progression and validates proposals. Ready work,
ordinary progress updates, and waiting for approval require no PM worker.

## Submit stakeholder text

Install the PM package and use its `xrefkit-pm` command. For example:

```console
xrefkit-pm confirm ./project 2026-12-03 --source-ref meeting/42 --text-file feedback.txt
```

The command also reads UTF-8 standard input when `--text-file` is omitted.
Supply `--decision decision.json` for a separately authenticated review or
approval, and `--plan-hash HASH` to bind the feedback to the master shown.
The default Codex worker receives the text, declared routes and supplied
decision for confirmation analysis. With an explicit `--host`, place it
last and use `--codex-interpret` before it to select local Codex for
confirmation analysis. Reuse the source reference when retrying the same
submission.

## Dependency license checks for source changes

In both schemas, mark each task that writes source with `"source_change": true`.
Include one entry per writer in the plan's `dependency_checks` list. For
example, the following plan fragment binds the build to the publish review.

```json
{
  "dependency_checks": [{
    "producer": {"detail_plan": "delivery", "task": "build"},
    "roots": ["app"],
    "baseline_ref": "dispatch_start",
    "reviews": [{"detail_plan": "delivery", "task": "publish"}],
    "milestone": "acceptance"
  }]
}
```

Use project-relative roots, name all related review tasks in later stages
and identify the producer group's destination milestone. In schema 2, list
every later task whose inputs include any output of the writer. The host
rejects both missing consumers and unrelated reviews. The approval hash covers these
fields. Apply the same requirements when replanning. A host that grants
source write access declares task references in the runner callable's
`source_write_tasks`. An undeclared writer needs a revised plan. The
default text runner has no source editing assignment.

The host captures a Core snapshot before dispatching any writer in the
stage. An incomplete baseline stops dispatch. After all receipts are
accepted, including any reconciled receipts, the host collects the final
state and compares it with the original snapshot. The host also checks for
changes to source and dependency files outside the stage's declared roots.
This includes manifests in `work`, `bin` and `dist`. Generated dependency
reports under `work/dependency-license` and process logs are excluded.
An unexpected change requires plan revision. A schedule finish alone
cannot establish completion of the check.

Core covers npm and NuGet, including transitive dependencies. Inspect
`snapshot.json` for resolved versions, paths, license declarations,
target coverage and issues, `components.csv` for the component list and
`diff.json` for changes. Evidence lives under `work/dependency-license/`.
Unsupported targets such as Yarn and pnpm, partial results and unknown
declarations keep the review closed. Skill provenance is outside this check.

Use `status` to inspect `dependency_checks` by producer and dispatch.
Each row tracks the approved plan, roots, baseline and current source and
input hashes, report paths and hashes, policy revision, reason and decision
reference. A check can be collecting, failed, pending or passed. During
`post_implementation_verification`, related reviews wait. A pending
decision appears as `human_decision`. The overview and progress screen
show the reason and evidence. A blocked review returns
`dependency_check_required`. Resolve outstanding dispatches and blocked
task recovery through the existing process first.

Use `dependency_gate.bind_policy` in the trusted Python host. Supply callbacks
from the host's own configuration. Never load policy code from the project.
A pass requires the same policy and source hashes, a reason and a decision reference.
Organization knowledge must supply the applicable rules and version.
The workflow must identify the authorized decision owner. Both are
unspecified by default, so the host leaves the decision pending and
shows the plan rules reference. Runner evidence cannot grant approval.

For example, a host can pass its own policy service and runner to this function.
Here `policy.revision(root)` reads the current lowercase SHA-256 digest and
`policy.decide` returns the authorized decision for the supplied evidence.

```python
from xrefkit_skills_project_management import dependency_gate, process

def advance_project(root, as_of, runner, policy):
    def evaluate(root, report, binding):
        decision = policy.decide(root, report, binding)
        return {
            "state": decision.state,
            "reason": decision.reason,
            "decision_ref": decision.reference,
            "policy_sha256": decision.policy_sha256,
            "source_sha256": decision.source_sha256,
        }

    with dependency_gate.bind_policy(revision=policy.revision, evaluator=evaluate):
        return process.advance(root, as_of, runner)
```

Use the same binding for status reads, direct dispatch, reconciliation and
milestone approval, including after a restart. Leaving the context restores
the previous binding. Without a binding, a saved pass cannot release a review.
The host rechecks input hashes using Core's trusted NuGet cache locations
for absolute inputs. All report files must remain inside the project.

After repairing collection or obtaining a decision for the current version,
run `advance` again. The host retains accepted receipts and the original
baseline. Changed inputs, targets, policy or damaged report files invalidate
the pass. A changed master requires review of the new revision. Direct
review dispatch and milestone approval also require current evidence.
The check preserves existing holds, working calendars, product verification
and Skill Run gates.

## Automatic task progression

The project host starts the normal flow through `intake` with one of two
triggers. A `request` carries the source and original text. The controller
assigns requirements analysis, then planning (or replanning for an existing
master), and records the resulting proposal pending human approval.
A `stakeholder_confirmation` carries a unique `source_ref` and the original
`text`. A host that authenticated an actual decision includes its `decision`
(operation `approve` or `review` and exact record). Other feedback can arrive
without a decision. An optional `plan_hash` identifies the approved master
the sender was looking at. A stale submission is rejected.

In `requirements_analysis` the host interprets each independent statement.
It returns clarification questions when the topic is ambiguous, or an
ordered partition of the original text, for example:

```json
{"status":"analyzed","items":[
  {"kind":"decision","subject":"review","quote":"Screen v2 approved."},
  {"kind":"stakeholder_change","subject":"operations","quote":"Sato takes over."},
  {"kind":"artifact_change","subject":"runbook/v2","quote":"Revise runbook v2."}
]}
```

Excerpts must cover the text, including punctuation, in source order.
Inter-item whitespace may be omitted. Exactly one decision excerpt is
required when a host decision is present. Only its host record can change
approval or review state. The remaining items retain their source reference
and stable ID. The controller saves the items and decision atomically.

At planning time a schema 2 task may declare, for example,
`"confirmation_routes":[{"kind":"stakeholder_change","subject":"operations"}]`.
Each exact pair has one recipient in the approved plan. Scope version-sensitive
subjects to the review version. A receiving task waits for input and gets its
matching items in `routed_items` at normal dispatch through its assigned Skill.
Its stage, milestone, dependencies, and artifact checks still apply.

A missing route, an excluded branch, or an already dispatched recipient
requires replanning for that item. The current planned stage can deliver
eligible matched inputs. Other new starts wait while unmapped items remain.
The replanning host receives all unmapped items and outstanding assignments;
it returns a proposal defining routes for the outstanding work. The controller
binds the proposal to the current revision and unresolved item IDs, and waits
for human approval. After approval, pending items follow the new routes.
Completed deliveries are retained across revisions. Resending the same source
and content resumes from stored items. Reusing a source for changed content
is rejected. A failed host call can be retried with the same submission.

For ordinary typed requests the analysis result remains `analyzed` with
`findings`, followed by a separate planning response. Untyped requests
retain their legacy combined analysis/proposal format. A clarification
during interpretation leaves history untouched. Clarification during
replanning preserves the already accepted items and decision.

`receive` accepts already structured input. `propose` records the plan
containing the requirements and waits for approval. `approve` and `review`
validate and record the decision, then invoke automatic progression against
that exact approved revision. When called through `intake`, the same
configured host receives any resulting task requests in the runner format
below. Analysis and transcription do not confer approval authority on the
host.

A work group can declare `"on_review": "changes_requested"` to run a
planned correction after a reviewer requests changes at its target
milestone. Ordinary incoming groups wait while changes are requested.
A hold blocks both branches. The host follows recorded task assignments
and waits for a plan update if the required correction has no eligible
planned task.

For a legacy schema 1 plan, record `execution_order` as an ordered array of objects
with `detail_plan` and `task`, covering every planned task once. The order is
part of the approved revision and must respect detail task dependencies.
`advance` follows the next unfinished step on the declared review branch.
If its confirmation, calendar, release, dependency or input conditions block
it, the process stays at that step. Later independent tasks cannot overtake
it. A legacy plan without an explicit order remains readable and requires
a revised approved plan before automatic dispatch.

Provide a project-authorized executable as the runner. It receives a JSON
request on standard input containing `dispatch_id`, `plan_hash`, `detail_plan`,
`task`, `as_of`, `rules_ref`, `work` (the Skill binding and task contract),
and `schedule_task` (the exact bound task). The runner checks project-specific
preconditions and stop conditions, executes the declared Skill version,
verifies outputs, and writes a single JSON object to standard output with
the same `dispatch_id`, `status` (`done` or `blocked`), nonempty
`evidence_refs`, an ISO `finished_on` date when done, and a human-readable
`reason` when blocked. The scheduling
decision uses the reported finish date. The runner command comes from
the invoking host, so project data cannot substitute an executable.

The CLI records the dispatch before calling the runner. If the call fails
or a valid result cannot be recorded, the outstanding dispatch blocks
automatic progression. Verify the outcome and use `reconcile` with the same
result format. A host crash may leave the runner lock under
`.process-runner/`; confirm the original runner has stopped before recovering
the lock and reconciling. Use `receive` when a human decision arrives.
Invoke `advance` when a later working date makes more tasks eligible.

## Human decisions after a stop

For schema 2 blocked task receipts, the controller derives the next stage
from project history. Requirements analysis returns `status: analyzed` and
`findings`, or asks a clarification question. The controller records which
failed dispatches the findings cover and assigns replanning. That AI task
can only return a proposed plan. The controller binds the proposal to the
analysis digest and waits without calling an AI worker. A trusted project
host records human approval of the specific revision using the approval
interface. An outstanding dispatch with an unknown outcome requires
reconciliation before this sequence. Project authentication and verification
of the original human decision remain host responsibilities.

The progression result includes the task-level progress report. It identifies
completed tasks, blocked tasks and their reasons and evidence, pending
predecessors, outstanding executions, and milestones awaiting stakeholder
confirmation. A known blocked task prevents its dependent work from starting.
An unknown runner outcome requires reconciliation before further dispatch.

When progress stops, present the report to the responsible human. Send
their next request or decision through the same `intake` used for the
initial request. Requirements analysis receives the current progress and
stop reasons as part of its usual project context. If the new request changes
the plan, the normal proposal and approval sequence applies. An outstanding
dispatch must be reconciled before the master can change.

## Project overview sources

The Plans screen and the introductory section of the PM overview use the
project background and intended outcome. The initial request provides the
problem or motivation. Requirements discovery establishes what should change.
Execution and acceptance evidence belongs in the progress and results sections.

On first request intake, PM retains the original text and source reference in
`initial-request.json`, including when clarification interrupts planning. The
requirements analyzer receives this request in `overview_contract`. A version
1 analyzer returns the following alongside `status: analyzed` and `findings`:

```json
{
  "overview_version": 1,
  "overview": {
    "background": "Exact passage from the original request describing the problem.",
    "purpose": "Exact passage from the findings describing the intended outcome."
  }
}
```

Ask for clarification when the evidence is insufficient. If the initial request
omits the reason, the analyzer may quote the clarification for the background.
PM asks for the missing passages if the analyzer omits the overview, before
letting planning proceed. PM checks both quotes,
saves the requirements findings in a content-addressed local record, and binds
the selected passages and their source references to the plan proposal as
`project_brief`. Approval selects the revision used by the screen. A later
revision without a new brief inherits the latest approved brief.

Hosts that submit proposals directly can supply the same two sourced fields
in `project_brief`. Older integrations can still submit their existing plans.
To recover the background and purpose of an existing project without changing
its historical plan hashes, the host may record these fields in the project
root's `project-brief.json` after reviewing the original request and discovery:

```json
{
  "background": {"text": "The original problem.", "source_ref": "request/1"},
  "purpose": {"text": "The outcome established during discovery.", "source_ref": "discovery/2"}
}
```

The display reads these local fields without opening their references. If the
sources are unavailable, it identifies the overview as missing. Free-form
overview files, test results, and task or acceptance reports do not supply
background or purpose.

## Version 1 input contract

A plan object has `schema_version: 1`, `project`, `goal`, `rules_ref`, and the
following arrays of objects. IDs are unique within their respective arrays.
Change proposals may include `change_reason`.

| Array | Fields on each object |
| --- | --- |
| `stakeholders` | `id`, `authority_ref`, boolean `approve_plan` |
| `requirements` | `id`, `kind` (`deliverable` or `process`), `text`, `source_ref` |
| `policies` | `id`, `text`, requirement IDs in `requirements`, `decision_ref` (null while pending) |
| `milestones` | `id`, `purpose`, stakeholder IDs in `reviewers`, `requirements`, `policies`, text list `criteria`, artifact IDs in `artifacts`, ISO `planned_date` or null |
| `work_groups` | `id`, `from` milestone (null for project start), `to` milestone, `purpose`, `tasks` |
| `detail_plans` | `id`, schedule history `source`, matching `plan_hash` |
| `reuse` | artifact `id`, `version_ref`, `evidence_ref`, `assessment`, `action`, linked `requirements` |

Each group task declares its detailed schedule task `id`, `detail_plan` ID,
`skill`, `skill_version`, `capability`, `completion` and `verification`.
Tasks may declare lists of `inputs`, `outputs`, `preconditions`, and
`stop_conditions`, plus a `budget_ref`. Milestones may declare lists of
`hold_conditions` and `release_conditions`. These fields record project rules
and evidence to check before acting.
Detailed schedule records own task dependencies, durations, and observations.
Group status reports only the confirmation constraint and matching task
observations. Apply other project-specific start and stop rules separately.

An approval object contains `plan_hash` from the proposal, `previous` from the
current master (null for first approval), `reason`, and `decisions` listing
each project-authorized plan approver as an object with `id` and `record_ref`.
Approval requires confirmed policies, exact approved detail revisions, and
matching project rules. A plan change needs a fresh proposal and approval.

A review object contains `plan_hash`, `milestone`, `actor`, `result`
(`approved`, `changes_requested`, or `held`), ISO `date`, `record_ref`, and
the following arrays.

- `artifacts` contains objects with `id`, `version_ref`, and `verification_ref`.
- `findings` contains objects with `id`, `kind`, `status`, and `action_ref`.
  Kinds are `defect`, `requirement_mismatch`, `implicit_requirement`,
  `new_requirement`, and `plan_question`. Statuses are `open`, `resolved`,
  and `accepted`. Link the correction, plan change, or authorized disposition
  in `action_ref`.

Confirmation requires predecessor confirmation and approval by every
declared reviewer on the same artifact versions, with verification references
for all required artifacts. Carry open findings into the next review until
resolved or accepted by the reviewer. When an upstream reviewer records a new
decision, dependent milestones require fresh confirmation.

For replanning, assess artifacts as `usable`, `conditional`, `partial`,
`unusable`, or `unknown` and record the applicable scope and follow-up in
`action`. A new master begins a new confirmation record. Use a new detail
revision where its conditions or task contracts changed, and bind any carried
forward artifact to the new requirements through an explicit assessment.


## Current artifact assessment before agreement design

In a schema 2 plan assign an independent `current_artifact_assessment` task
one named JSON report as its output. Bind that product ID in the inputs of
`stakeholder_agreement_point_design` in a later stage. The linked assessments
must cover the design task's requirement IDs. Use distinct product IDs for
different review targets. Planning rejects missing or same-stage dependencies.

The report contains a nonempty `observations` array. Each entry records
`artifact_id`, `source_ref`, `observation` and `status`. An `inspected`
entry identifies its `revision` and `location`. An `absent` or `unavailable`
entry identifies the `owner` who can resolve the gap. A valid gap report lets
the designer identify pending evidence. Its contents do not authorize a decision.
The controller validates the report on completion and checks its receipt hash
before handing the file to the design task.

## Public stable design and test Skills

For a new process schema 2 proposal, select `design_flow` or `test_flow`
and supply a Brownfield release in `skill_version` (for example `0.4.0`).
The selector `public-stable` uses the configured baseline 0.4.0. PM resolves
the official PyPI wheel and returns the exact distribution, version, Skill,
maturity, wheel, definition and governance hashes before plan approval.
The sealed task stores the definition hash in `skill_version`.
To change the release, propose and approve a new revision.

For these tasks install the pinned Brownfield distribution in the Core/PM
environment. Core verifies the public wheel and the installed bytes and opens
the Skill Run before PM calls the execution host. The host continues the
existing run identified by `skill_startup` and `progress_log`. It must read
the Skill document identified in that startup and return the completed log.
PM matches the accepted receipt against the planned artifacts and the actual
run's package and governance identity. A failed check blocks the task.
Historical approved plans retain the routing recorded at their approval.
