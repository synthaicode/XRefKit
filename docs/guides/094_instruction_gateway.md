<!-- xid: E7A2C6109F43 -->
<a id="xid-E7A2C6109F43"></a>

# Instruction gateway: measured requirements and model routing

The gateway combines Skill metadata, existing user profile files, the current
instruction and input evidence before selecting execution models. It separates
deterministic work from interpretation; business execution remains inside the
[Skill operating contract](../core/contracts/058_skill_operating_contract.md#xid-B7A2C94F0E61).

## Implemented boundary

`xrefkit gateway prepare` snapshots explicitly supplied existing files without
changing them. `route` validates an evidence-bearing assessment and filters an
operator-supplied evaluated model policy. `workflow-init`, `workflow-route`, and
`workflow-result` continue that decision per pending workflow node. `evaluate`
measures explicit feedback. `schema` prints the exact strict JSON schemas,
including workflow state, work-item result, authorization, and dispatch records.

Semantic extraction is performed by the gateway agent, not a keyword counter.
The Python boundary deterministically validates and selects from that assessment;
it does not claim to prove the truth or coverage of the agent's interpretation.
No universal complexity score, real model ranking, or price table is built in.

The optional `.github/agents/instruction-gateway.agent.md` is the VS Code
Copilot entry point. Select it and a suitable parent model in the UI. Installing
the file does not force all other chat entry points through the gateway. Model
dispatch is performed by the host agent, not by this CLI. An implementation or
operational route returns `dispatch_status: subagent_dispatch_required` and an explicit
`subagent_dispatches` plan; a route without delegated work returns
`dispatch_status: not_dispatched`. Live host execution is unverified.

## First run

### MCP entry (preferred when MCP is configured)

`get_startup_context` includes `instruction_gateway` regardless of optional
workflow/reporting initial-protocol selection. Apply base startup first, then
use these tools for each incoming instruction before workflow execution:

1. `get_instruction_gateway_contract`: procedure and strict schemas.
2. `prepare_instruction_gateway(request)`: receive instruction, environment,
   revision and source snapshots; return an incomplete assessment.
3. `route_instruction_gateway(assessment, policy, current_sources)`: choose
   eligible models from the completed assessment and fresh client snapshots.
4. `evaluate_instruction_feedback(feedback)`: evaluate repeat instructions and
   explicit acceptance after execution.

For workflow execution, continue with:

1. `initialize_instruction_workflow(assessment, previous_state?)`.
2. `route_instruction_work_items(assessment, policy, workflow_state, current_sources)`.
3. Execute only active assignments and host-ready dispatches.
4. `record_instruction_work_item_result(assessment, workflow_state, result)`.
5. Persist the returned state and repeat from step 2.

The strict lifecycle and failure rules are defined by the
[work-item model routing contract](../core/contracts/110_work_item_model_routing.md#xid-F2C91B7E4A60).

These tools require startup, but deliberately do not require `bind_skill_run`:
the selection must be available before the execution it selects. Existing
Prompt Flow correlation and Skill loading gates remain in effect. The startup
instructions tell clients to enter here; this does not intercept every host
chat request or add a new mandatory gate to existing bind/run operations.

Profile files remain owned by the client environment. Their paths are opaque
references to the MCP server; it never opens them. Clients supply SHA-256/byte
snapshots of the material they read, including Skill metadata obtained through
MCP, and refresh those snapshots before routing. Server-side equality checks
use one instruction snapshot computed from the exact instruction string encoded
as UTF-8 without a BOM; the server checks its hash and byte count. Other snapshots
remain client-reported. Snapshot equality checks
detect reported changes; they do not prove that the client re-read the files.
MCP output therefore says `source_verification: client_reported_snapshot`,
not local-file verification. No profile contents are persisted on the server.

The routing engine itself does not call a provider. After a ready result, the
client host invokes the chosen model under the existing execution protocol.

### Local CLI entry

Store the current instruction in a UTF-8 file. Supply the existing profile paths;
the gateway makes no assumption about their storage provider or internal schema.
Do not pass a Skill body before the normal runtime loading gate permits it.

```powershell
python -m xrefkit gateway prepare --request-id request-001 --environment vscode:work --instruction-file work/instruction.txt --skill-file skills/python_implementation_flow/meta.md --profile-root C:/path/to/active-vscode-profile --profile-file preferences.md --input-file work/input.csv --out work/request-001.json
python -m xrefkit gateway schema assessment
python -m xrefkit gateway schema policy
python -m xrefkit gateway schema skill_adapter_request
```

The prepared document intentionally contains `steps: []` and `unresolved: null`.
It cannot route until the gateway has assessed it. Complete a separate assessment
file: list steps in dependency order, give each its task, scope and evidence
(`source_id`, `locator`), and explicitly resolve or retain unknowns. An empty
`unresolved` array means the gateway assessed applicability/conflicts and found
none. Current instructions override preferences; external evidence cannot expand
authority. Record the outcome in the step scope and supporting evidence.

Profiles remain managed separately by each execution environment. `environment`
identifies the host and active user profile; the model policy must match it.
For VS Code, the host supplies the active user-profile location. `--profile-root`
resolves relative profile references there and rejects files escaping that root,
including resolved symlinks. No default AppData path, cross-host fallback, profile
copy, or alternate persistence store is created. Explicit absolute file references
also remain supported when the host has already resolved the provider location.
Automatic discovery of the active VS Code profile is a host integration task.

After the Skill runtime envelope has produced concrete work items, adapt each
model or deterministic item separately. The adapter request names the
load-ready Skill profile and one work item. It does not accept a Skill body as a
substitute for decomposition. Supply `execution_kind`, dependencies, capability
inputs, evidence-bearing `model_requirements`, and all six measurements explicitly for model work;
supply `tool_ref` and no `model_requirements` for deterministic work. Capability
inputs may be retained for task/domain semantics in either kind of work item.

```powershell
python -m xrefkit gateway skill-adapt --request work/skill-item-001.json --policy work/model-policy.json --out work/step-001.json
```

For a canonical `skill_definition_v1`, `capability`, `tuning`, and
`responsibility` are instruction-derived runtime binding fields recorded on the
work item and ExecutionBinding. The Workflow Protocol owns their meanings and
derivation; see [Workflow Runtime Binding](../core/contracts/111_workflow_runtime_binding.md#xid-8D50A972BA9F).
They describe the requested work context; they are not fixed SkillDefinition
identity and do not map to, filter, rank, or select a model. `model_tier` and fixed triad values in legacy split Skill
metadata remain compatibility and quality-gate inputs only; they are not v1
routing selectors. For each concrete model work item, supply `model_requirements` with the candidate-requirement
labels actually needed, an optional minimum cost tier, and evidence for those
requirements. The environment policy supplies evaluated candidate labels,
limits, input-byte limits, cost tiers, and `evaluation_ref` evidence. Eligibility
comes only from that work-item requirement, the six measurements, input size,
and the environment-owned candidate evidence. Missing `model_requirements`, a
mismatched environment, or an `unknown` axis remains `needs_assessment`.
Every non-ready adapter response returns `step: null`, so it cannot be added to
an Assessment for routing. A legacy `skill_adapter` mapping block may remain in
an existing policy for compatibility, but the gateway ignores it for selection.
The adapter request may carry the complete binding as
`work_item.runtime_binding`. The adapter returns it unchanged as
`workflow_runtime_binding` and uses its `execution_mode` for placement. If the
field is absent, the existing `skill.execution_mode` path remains available for
legacy clients. `skill_semantics` remains a compatibility response field and is
not the canonical owner of binding semantics.
The same policy lists host-supported
`subagent_execution_kinds`. Keep `analysis` absent unless that host can perform
the requested SubAgent dispatch; keep `implementation` and `operation` present
because their existing mandatory dispatch behavior is unchanged.

Deterministic steps require `tool_ref` and have no model requirements. They are
not executed by the gateway. Model steps require `execution_kind` (`analysis`,
`implementation`, or `operation`), `model_requirements`, and all axes. Skill
capability names may remain as task/domain context, but are never model
requirements. Use
`operation` for operational work that still needs model judgment, including PR
composition or CI/release-result interpretation. Keep a command deterministic
when its behavior is already fixed and no judgment is needed.

| Axis | Counting convention |
|---|---|
| constraints | Independently verifiable active requirements |
| branch_depth | Maximum nested conditional depth; zero for no branch |
| dependency_depth | Longest relevant prerequisite chain, counted in edges |
| cross_source_links | Distinct relationships requiring cross-source comparison |
| scope_changes | Relevant incremental instruction changes to retain |
| integration_links | Distinct upstream output relationships needed for integration |

Each measurement has `value`, `basis` (`measured`, `estimated`, `unknown`) and
evidence. Unknown uses null and prevents model selection. Byte count is measured
from files and conservatively summed across all supplied sources. It is not a
token count or a proof of context-window fit. Candidate-requirement labels are
owned by the evaluated environment policy; examples include
`orthogonal_array_interpretation`, `incremental_scope`, and
`image_table_reading`. They must be justified in the concrete work item's
`model_requirements`; the presence of a table alone does not establish a model
requirement. Gatekeeper extraction quality needs its own evaluation.

## PM intake policy reuse

Use these templates when a Project Management intake routes
`progress_rules_setup` to an isolated analysis executor:

- [Model policy template](templates/pm-model-policy.template.json) for Gateway
  policy input. Required fields with `null` values must be completed before the
  policy validates. The template carries no evaluated model or limits.
- [Model evaluation record template](templates/pm-model-evaluation.template.json)
  for the case scope, previous evidence, additional evaluations, and observed
  routing and execution. Store the completed record with the case and reference
  it from the candidate's `evaluation_ref`.

### Decide whether the previous evaluation applies

1. Identify the current environment, Skill revision, required candidate
   capabilities, six work-item measurements, and total bytes of the source
   snapshots sent to the Gateway. Compare those values with the previous
   evaluation and record the evidence and the decision.
2. Reuse the evaluated limits and capability labels for the new case when the
   active host and permissions support the same isolated dispatch, the exact
   model is callable, and the case's decisions, evidence types, and input size
   are covered by the evaluation. Confirm the current case's authority,
   completion criteria, record destination, and handoff separately.
3. Evaluate the affected part before reuse if the model or execution environment
   changes, a Skill revision introduces a new decision, evidence comes from a
   source the evaluator has not covered, or a workload exceeds a recorded
   limit. Identify the difference and the expected result before the trial.
   Compare runs using the same rubric. Record actual outcomes, evidence, and
   the supported limits. A previous evaluation can still support the parts
   that are comparable.

### Check the assignment in the current case

The evaluation record includes three starting cases: previous project rules are
out of scope; authorized evidence satisfies the current completion criterion;
and required approval or evidence is missing. Add scenarios that cover the
differences identified for the new case.

Use the resulting case-specific policy with the actual work item. Confirm that
the Gateway returns an `analysis_subagent` assignment with
`dispatch_ready: true` before dispatching the PM work. Record the route ID and
the actual model observed when the host starts the separate executor. A missing
evaluation or a model mismatch must stay visible in the routing and execution
record. Follow the Gateway's existing reassessment or recovery procedure
before proceeding. Case-level evaluation and routing do not establish
project authority or change PM closure requirements.

## Evaluated policy and routing

Each candidate supplies an exact host model `id`, `cost_tier`, `priority`,
`capabilities`, per-axis `limits`, `max_input_bytes`, and `evaluation_ref`.
`selection_strategy: priority` is the default and preserves the original rule:
lower priority wins, then ID order. A policy may explicitly select
`lowest_cost_eligible`; that chooses lower cost tier, then priority and ID.
The strategy is explicit policy, not an inferred cost/quality score.
Calibrate limits and priorities using same-input, same-rubric experiments,
including orthogonal arrays, scoped edits and repeated corrections. A reference
is an evidence pointer; the CLI does not validate the underlying benchmark.

The `vscode_copilot` host policy requires `parent_cost_tier` and
`parent_model_id`, which identify the conversation model and evaluated rank
reported by the host policy. Candidates above that tier cannot be dispatched.
These host cost ranks are supplied by the operator and are independent of
legacy Skill `model_tier`; no existing quality requirement is relaxed by
routing.

For every ready `implementation` or `operation` model work item, routing emits one
`subagent_dispatches` record with `parent_model`, `selected_model`,
an `implementation_subagent` or `operational_subagent` role, `rationale`, and
`parent_execution: prohibited`. The parent conversation remains the gateway and
coordinator: it must create a separate subagent using the exact
`selected_model`, then record the observed model identity separately. A missing
`parent_model_id` prevents an implementation or operational route from becoming ready. This
contract selects the worker model; it does not claim that the host performed
the dispatch. Adapted `analysis` Steps also emit an `analysis_subagent` dispatch
when the Skill declares `subagent_preferred` or `subagent_required` and the host
policy includes `analysis` in `subagent_execution_kinds`. Required analysis
dispatch stops when the host does not support it; preferred analysis may remain
in the current executor context.

When every model step has an intrinsically eligible candidate, but
one or more are blocked only by the current parent tier, routing returns
`conversation_upgrade_required`. The accompanying proposal contains the current
conversation model/tier, minimum tier that makes at least one evaluated worker
callable for every blocked step, affected steps, worker evidence references and
the exact request revision to reroute. It remains `proposal_only`; the gateway
does not switch the conversation or dispatch work. The client presents it to the
user, waits for the host-side model selection, refreshes source snapshots and
the environment policy, and reruns routing. If capabilities, measurements,
scope, evidence or environment are unresolved, status remains `needs_assessment`
instead of implying that a more expensive conversation model would solve it.

```powershell
python -m xrefkit gateway route --assessment work/assessment-001.json --policy work/model-policy.json --out work/route-001.json
```

Exit 0 means ready, 1 means reassessment or a conversation-model upgrade is
needed, and 2 means invalid input or I/O failure. Outputs are created exclusively: use a new file
for each revision. Missing files fail explicitly; changed source hashes invalidate
the assessment. A route contains the full assessment, policy and rejection
reasons, allowing a worker to retain scope and a reviewer to replay the choice.
Recheck before dispatch after any change. Request ID/revision do not replace the
workflow's Flow/run IDs; carry both when starting or continuing the existing
runtime. This release supplies the handoff contract, not automatic runtime binding.

## Per-work-item routing and re-entry

The initial route remains available for compatibility. For executable workflows,
initialize a `WorkflowState` and use the returned state as the next re-entry
token. Routing considers only dependency-ready `pending` nodes. It records an
at most one assignment as `in_progress` per call; record its result before
routing the next node. This serial boundary prevents lost updates because the
local and MCP APIs are stateless and return whole-state replacements. Repeated
routing with that returned state cannot
dispatch it again. A `done` node stays done. Reopening it requires a newer
assessment revision and explicit `scope_change` reason, affected steps, and
evidence.

Removing a node also requires a `removed_steps` tombstone matching its prior ID,
node, definition hash, status, and authorization. The returned state retains the
removed item and its route, failure, resolution, and completion history under
`retired_items`.

```powershell
python -m xrefkit gateway workflow-init --assessment work/assessment-001.json --out work/state-001.json
python -m xrefkit gateway workflow-route --assessment work/assessment-001.json --policy work/model-policy.json --state work/state-001.json --out work/route-001.json
python -m xrefkit gateway workflow-result --assessment work/assessment-001.json --state work/active-state-001.json --result work/result-001.json --out work/state-002.json
```

External writes carry a separate authorization record containing action, exact
scope, status, and evidence. Model selection ignores authorization. A missing
authorization can therefore return the same selected low-cost model while
preventing assignment and host dispatch until authorization is refreshed.

A known transient failure can request an exact deterministic tool retry. It does
not raise model tier. An unexpected tool, CI, security, or dependency failure
can request model rerouting only with classification evidence, revised diagnosis
or fix scope, an additional capability, complete evidence-bearing measurements,
and a minimum tier above the failed route. Successful recovery records the
observed model and resolution evidence. The next routine node is evaluated from
its own requirements, so an explicit lowest-cost policy can return to the low
worker for merge, release coordination, or registry verification.

## Repeated instructions and acceptance

```powershell
python -m xrefkit gateway schema feedback
python -m xrefkit gateway evaluate --feedback work/feedback.json --out work/evaluation-001.json
```

Attempts have IDs, goal IDs, scope revisions, observed model, route reference,
optional predecessor and explicit reason. Classify `instruction_miss`,
`scope_error`, and `dissatisfaction` as quality retries only with evidence.
`requirement_change` requires a new scope revision; `unknown` stays separate.
Similar wording alone is not evidence of dissatisfaction. Acceptance/rejection
requires evidence; silence remains null. First-acceptance rate reports its
observed denominator and unjudged cases, excluding unjudged cases from the rate.

Cost is a measured monetary amount in one declared unit, including gateway,
worker, verification and retry overhead for that attempt. Missing measurements
remain null, with known subtotals and missing counts. `token_cost` retains its
existing repository meaning and is not repurposed. Elapsed time and user revision
time are recorded separately. Per-goal/scope summaries stop at the first explicit
acceptance and retain incomplete attempts as observations, not successful closure.
The evaluator does not silently retrain or rewrite policy/profile files.

## Validation and remaining integration

Tests cover capability exclusion, host limits, implementation and operational
subagent dispatch plans, parent-execution prohibition, scope/measurement unknowns,
stale profiles, instruction mismatches, dependency integrity, pending-only state,
authorization separation, deterministic retry, failure escalation, resolution,
de-escalation, feedback attribution, CLI re-entry, and real MCP stdio calls.
Actual Copilot models, profile provider discovery,
automatic mandatory entry enforcement, and production routing calibration are
not established by those tests. Supply the existing profile location and actual
evaluated host policy to exercise that integration.

Official host behavior:
- [VS Code subagents](https://code.visualstudio.com/docs/agents/run/subagents)
- [VS Code custom agents](https://code.visualstudio.com/docs/agent-customization/custom-agents)
