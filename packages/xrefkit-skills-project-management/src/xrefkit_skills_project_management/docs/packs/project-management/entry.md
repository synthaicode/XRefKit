<!-- xid: 78C2A5F1D903 -->
<a id="xid-78C2A5F1D903"></a>

# Project Management

Project Management groups eight work-practice Skills for one coordination job.
It does not replace technical investigation, quality verification or human
agreement. The [pack manifest](../../../skills/packs/project-management/pack.md#xid-6A37D1F9B804)
owns the grouping and records eight trial coordination methods. When a project
needs to learn decisions from existing documents, route to Brownfield's stable
[domain agreement learning Skill](https://github.com/synthaicode/XRefKit/blob/main/skills/domain_agreement_learning/SKILL.v1.md#xid-9C85E6DA37F1).
It returns versioned, project-scoped Knowledge with evidence for a receiving Skill.

```mermaid
flowchart TD
    A[Project request] --> B{Applicable progress rules confirmed?}
    B -->|No| C[progress_rules_setup]
    C --> D[Human confirms destination, format, delivery and completion rules]
    D --> B
    B -->|Yes| E{Current work}
    E -->|Ambiguous request| F[requirements_discovery_coordination]
    F --> G[Existing investigation + human answers]
    G --> F
    E -->|Contributor progress| H[work_progress_coordination]
    H --> I[Scoped prerequisites, holds and quality-owner results]
    I --> J[Next person and action]
    E -->|PM coordination settings| K[pm_coordination_setup]
    E -->|Review current evidence| O[current_artifact_assessment]
    O -->|Scoped report| P[stakeholder_agreement_point_design]
    P -->|Proposed topics| M
    E -->|Representative changes| Q[stakeholder_change_handoff]
    Q -->|Confirm new authority| K
    K --> L[Confirmed authority, roles and trace records]
    L --> M[pm_decision_coordination]
    F -->|Internal confirmation items| M
    H -->|Scoped readiness results| M
    M --> N[PM routing, agreement and start choices]
    N -->|Decisions and conditions| F
    N -->|Decisions and conditions| H
```

- [current_artifact_assessment](../../../skills/packs/project-management/current_artifact_assessment/SKILL.v1.md#xid-6E2A9D4C713B) can inspect current project artifacts and record observations for a planned stakeholder review.
- [stakeholder_agreement_point_design](../../../skills/packs/project-management/stakeholder_agreement_point_design/SKILL.v1.md#xid-A7C51E9B2D64) can design topic-scoped agreement points and their decision evidence and downstream links.
- [stakeholder_change_handoff](../../../skills/packs/project-management/stakeholder_change_handoff/SKILL.v1.md#xid-D3E96B4A817C) can prepare a scoped handoff when stakeholder responsibility or authority changes during a project.

Check delegation scope and expiry in PM setup. In discovery, turn quality concerns
into observable criteria or record the unresolved question and its owner. A review
proposal or a transfer of work alone grants no authority to decide or start work.

Semantic routing selects the appropriate stage without requiring the user to
name a Skill. Selection does not grant project authority. Always bind the
matching `governance/skills/<skill_id>.json`; missing records must not be used to
obtain an unassessed run. Trial promotion and human adoption remain separate.

The base setup stage establishes record destination, format, sharing/attachment
method and completion criteria. Operations cannot substitute Markdown or another
method without confirmation. Within existing authorization, prepare supported
artifacts even when a delivery step is unavailable; distinguish creation, saving,
upload/link, handoff and confirmed shared visibility.

The outer PM loop complements the existing three methods throughout the project.
`pm_coordination_setup` consumes the base setup and adds only decision authority,
stakeholder responsibilities and trace-record settings. Organization rules and
project-specific values remain separately selected Knowledge, not bundled policy.
`pm_decision_coordination` receives existing internal questions, supports the PM's
routing and scoped agreement judgment, and returns decisions and conditions to
internal owners. It tracks answer sufficiency, delivery, reflection and quality
results separately. The existing progress method owns readiness evaluation. A
current standing PM decision can select the bounds in advance as described below.
Neither new method
sends external messages, assigns stakeholders or changes plans automatically.

## Optional PM output cycle

Use this procedure when the next scope and schedule reviews depend on a
choice between options. Reuse sections of existing records. A single table
can cover several areas, and the Python adapter is optional.

### Prepare the review

1. In `progress_rules_setup`, confirm the format, destination, sharing method
   and completion rules. Map each output to a section the next reader can open.
   In `pm_coordination_setup`, confirm who supplies evidence, who decides,
   the bounds and expiry of delegation, and where decisions are recorded.
2. Have the responsible owners compare each option with the same baseline.
   Use `current_artifact_assessment` for observations and
   `stakeholder_agreement_point_design` for questions needing agreement.
   If representation changes, use `stakeholder_change_handoff` and recheck
   authority in PM setup before relying on a new decision.
3. Give the PM the options, exact source revisions and open questions together.
   Cover each area below, including why an area does not apply or who will
   determine whether it applies.

| Area | What to show for the decision |
| --- | --- |
| `scope_difference` | Compare retained, added, changed and excluded functions. Identify new connections and the checks required for each. |
| `schedule` | Identify the baseline and proposed plan, dependencies, durations, observation date and forecast impact. Keep the approved baseline identifiable. |
| `cost` | Cite prices, currency, period and quantity assumptions. Separate fixed costs from usage estimates and identify missing volume evidence. |
| `roles` | Name the delivery, review, decision and follow-up owners and the limits of their authority. |
| `quality` | Link observable criteria, verification results, outstanding checks and the person responsible for acceptance. |
| `external_commitments` | Identify the counterparty, terms, dates and evidence of agreement. Distinguish a proposed promise from a confirmed obligation. |
| `risks_issues_changes` | Link each risk, issue or change to its impact, response, owner and next review. Keep Brownfield findings and technical impact evidence with their producers. |

### Bind the choice to the reviewed revision

For Python intake, set `schema` to `project_management.decision_cycle/v1`.
Supply a nonblank `cycle_id`, positive integer `revision`, `sources`, `areas`,
`options` and `choice_ref`. Use null for `choice_ref` until a choice record
exists. All references use local keys in `sources`. Keep each reference list
free of duplicates.

- Each source specifies nonblank text for `artifact`, `revision`, `section`,
  `authority` and `resolver` (the owner of retrieval problems). Its `selection`
  has a `mode` of `exact` or `current` and a `conditions` list of unique names.
- Key `areas` by all seven names above. Each value has `applicability` with
  `status` and a nonblank `reason`, plus `source_refs` and `unknowns` lists.
  Use `applicable` with sources or an explicit unknown, `not_applicable` with
  the reason, or `unknown` with a follow-up. Each unknown supplies `question`,
  `resolver` and `next_action`.
- Supply at least one option. Give each a unique `id`, a `label` and nonempty
  source lists for `retained_functionality`, `cost_basis`, `schedule_effects`
  and `evidence_refs`. Include `added_connection_checks` and `decision_refs`
  even when empty. For an optional `schedule_comparison`, choose distinct
  `before_ref` and `after_ref` from that option's `schedule_effects`.

In `pm_decision_coordination`, present the revision to the authorized person.
Record their choice separately and point `choice_ref` to its source. Its
`content` contains `cycle_id`, `cycle_revision`, `option_id`, `option_digest`,
`status` (`proposed`, `rejected` or `adopted`), a named `actor`, a readable
`authority_ref` and a `conditions` list. Capture `option_digest(cycle, option_id)`
at decision time. It binds the option, all seven areas and their referenced
selectors. If these change, preserve the old record and submit a new revision
for decision. Recomputing the stored digest during intake would hide changes.

Give each choice condition a unique `id`, `status` (`met`, `unmet` or `unknown`),
`evidence_refs`, `resolver` and `next_action`. A `met` condition requires
evidence references. Carry unresolved conditions forward separately from
source selection checks.

### Read the records and hand off the result

Pass a read-only callable as `resolver`. It receives a detached source
descriptor for each declared source. Retrieve the actual section under the
project's access and verification rules. Raise `LookupError` for missing or
ambiguous records. Return a dictionary with exactly these fields.

- `artifact`, `revision`, `section` and `authority` must match the request.
- `current_revision` must equal the requested revision for `current`. For
  `exact`, a newer head or null is allowed. Read the pinned revision in either case.
- `condition_results` maps each requested selection condition to its observed
  result. Every requested condition must be `met`.
- `content` holds the retrieved section. For schedule comparisons use an object
  with a scheduler `plan` and optional `snapshot`. For immutable history,
  `load_schedule_record(history_root, source)` reads an indexed record after
  verifying history. Pass the history entry's relative `source` path.

Try this offline from the repository root with the Project Management and
Brownfield packages and their Core dependency available. The example supplies
synthetic records and a resolver you can replace with your own.

```python
from integration.brownfield_project_management.examples.external_service_cycle import (
    fixture, resolver_for,
)
from xrefkit_skills_project_management.cycle import prepare_next_cycle, validate_cycle

cycle, records, _ = fixture()
review = prepare_next_cycle(validate_cycle(cycle), resolver_for(records))
print(review["status"], review["selected_option"])
for gap in review["source_gaps"]:
    print(gap["source_ref"], gap["reason"], gap["resolver"], gap["next_action"])
if review["schedule_review"] and review["schedule_review"]["comparison"]:
    print(review["schedule_review"]["comparison"]["finish_delta_calendar_days"])
```

Expect `review_proposal_with_conditions`, `external` and a five-calendar-day
delay. Retain local search and viewing, add connection verification and return
the usage estimate to the PM with both open choice conditions still visible.

`validate_cycle` returns a detached copy or raises `CycleError` for an invalid
envelope. `prepare_next_cycle` also validates the input. Read its
`project_management.next_cycle_review/v1` result as follows.

- For `awaiting_choice` (absent or proposed choice) or `choice_rejected`,
  return to the PM with no selection or reviews.
- For `needs_resolution`, route each `source_gaps` entry to its resolver and
  repeat intake after correction. An invalid choice blocks selection. A valid
  adoption may still have gaps in its supporting records. If either schedule
  fails, both comparisons stay null.
- For `review_proposal` or `review_proposal_with_conditions`, pass the cycle
  ID and revision, `selected_option`, `areas`, `resolved_sources`, `unknowns`
  and `conditions` with the reviews. The conditional result retains open
  questions or unmet or unknown conditions. Send `scope_review` to
  `requirements_discovery_coordination` for scope and investigation follow-up.
  Send `schedule_review` to `work_progress_coordination` for schedule review.
  Check both `comparison` for dates and forecasts and `plan_comparison` for
  task and evidence changes even when dates stay fixed.

The adapter writes nothing. The digest cannot authenticate external bytes
or human authority. Owners still verify evidence and quality. Progress
coordination evaluates readiness separately. No result clears a hold,
approves a plan, changes a baseline or authorizes work.

## Goal and Issue plan review

For an Epic or other work that spans multiple Issues, review the goal and
the Issue plan before authorizing implementation.

An Epic can coordinate several Issues toward a shared outcome. Each delivery
Issue has one goal and one independently assessable completion decision.
Keep tasks together when they are all needed to reach that goal. When two
outcomes can be accepted or deferred independently, give them separate
Issues, connect them through their handoff, and track their status separately.
During plan review, apply this check to existing Issues before deciding
which to retain, narrow, or split. Preserve prior evidence with the outcome
it supports.

1. **Review the goal.** In the parent Issue, state who needs the outcome,
   what they must be able to do, the scope, and the observable completion
   conditions. Walk through the intended user or operator flow and check
   that its outcome satisfies the stated goal. Record the reviewed revision,
   reviewer, decision, and any conditions using the existing PM decision route.
2. **Map the work to the goal.** Keep one current map in the parent Issue
   or link the authoritative PM plan revision from it. Follow the flow from
   the first user action through the result. For each step and completion
   condition, identify its Issue, owner, required input or predecessor,
   deliverable, receiving Issue, and acceptance evidence. Identify who will
   verify the whole flow and what common candidate or baseline they will use.
3. **Review the Issue plan.** Read each current Issue body against the map.
   Keep its purpose, scope, inputs, deliverables, acceptance conditions, and
   handoff together in the current work record. Keep historical evidence
   linked. Check for missing or overlapping work, conflicting criteria,
   and handoffs whose recipient cannot use the proposed output. Record
   findings and their disposition against the reviewed plan revision.
4. **Use the reviewed map during delivery.** Resolve blocking findings
   before starting the affected implementation. For design reviews and
   progress reports, identify the current map step, its contribution to the
   goal, the next handoff, and any remaining evidence. Review affected rows
   again when the goal, scope, dependencies, or acceptance conditions change.

### Work discovered during progress review

When a progress review identifies a concrete obstacle whose resolution can
be tracked and verified independently, add a separate work item with one
goal. Record the affected Issue, the observed obstacle, the next owner,
the evidence needed to clear it, and the work that can resume once it is
cleared. Reuse an existing work item that has the same goal. Link the
dependency in the current plan and track the resolution separately from
the affected Issue. Continue unaffected work within its approved scope.

## Implementation and verification sequence

For work that changes code, plan and record the following stages in order.

1. **Design.** Before coding, check external interfaces such as APIs, SDKs,
   and services against the applicable official documentation. Record the
   source URL and version or date, and the constraints that affect the
   design and tests. Carry unresolved contract details into the existing
   decision and handoff process.
2. **Implementation.** Implement the approved end-to-end change, including
   its failure paths, before sending the candidate to code review.
3. **Code review.** Review the complete candidate against the design and the
   documented interfaces. Address blocking findings before logic testing.
4. **Stub and logic tests.** Before testing against real dependencies, create
   stubs for the affected external interfaces and run automated logic tests
   for normal, error, and boundary cases. Record the exact candidate and
   results. Record why a stub is inapplicable for a change with no external
   boundary.
5. **Real-environment tests.** After the logic tests pass, test the same
   candidate through the real entry point and relevant dependencies under
   the existing authorization. Record the environment, result, and any
   checks still pending because a dependency or approval is unavailable.

If a test reveals a defect, correct the candidate, review the correction,
and rerun the affected logic and real-environment tests in that order.
Keep offline evidence and real-environment results distinct.

## Progression under standing approval

Use `pm_coordination_setup` to record a project-wide decision from the designated
human authority. The decision can delegate ordinary offline transitions once
for an explicitly bounded scope. Record which transitions it covers, designated
roles, required evidence, and how to handle existing holds. Keep the exact policy
revision and approval reference in the project's current decision records.
Without applicable standing authority, use the existing decision route.

Present the whole proposed flow before collecting decisions. Remove checks that
can be resolved using current policy and evidence from the human approval list.
Group remaining exceptions by decision owner and include their impact, options
and the recommended treatment in one handoff.

| Transition | Current evidence required |
| --- | --- |
| Start authorized offline work | Scoped readiness: approved scope and cases, exact baseline and inputs, assigned implementer and independent reviewer, and satisfied dependencies or an authorized bounded overlap. |
| Send the candidate to independent review | Required verification passed on the exact candidate and the evidence packet is ready. |
| Record offline acceptance | Required verification and independent review passed for the same exact candidate. Resolve any blocking findings and repeat affected checks after changes. |
| Hand off the accepted artifact | Recorded offline acceptance and its evidence apply to the exact candidate. Recheck the receiving task's own start conditions before it advances. |

For the deterministic match used by `work_progress_coordination`, use
`xrefkit_skills_project_management.offline_progress.evaluate_offline_transition`.
The host resolves the current policy, work identity and revision, applicable holds, and
attributable check results through authoritative records before calling it.
The matcher consumes those verified inputs. It does not read repository prose
as authority, perform verification or independently attest a reviewer.

- `proceed`: act within standing authorization and record the policy revision,
  approval reference, exact work/candidate revision, relevant evidence and action
  through the configured persistence route. Advance immediately where the host
  can perform the authorized action. Use the existing technical and quality
  routes for their work. Record offline acceptance as policy-based progression.
- `await_evidence`: route missing, failed, stale or conflicting checks to their
  existing owner and refresh the result. Escalate if resolving the gap requires
  an exception, changed scope, or a reserved human decision.
- `human_decision`: consolidate out-of-policy actions and decisions still reserved
  to a human. Existing explicit holds apply until the authorized decision record
  resolves them. Live API calls, real Tools, real-data transfer, merge, release,
  and any governed human acceptance use their existing authority records.

The matcher does not change an Issue or Project on its own. Persist authorized
transitions with current revision checks and delivery readback.

## Project updates and decisions

The eight Skills use the shared
[persistence handoff](../../../skills/packs/project-management/progress_rules_setup/references/persistence_handoff.md#xid-62A9D4E7B103)
for record ownership, updates and review handoffs. Keep the existing project
mapping.

| Record | What the reader can rely on |
| --- | --- |
| Canonical Issue | Current intent, requirements, active decisions and approval state, next action and owner. For plan-linked acceptance, the Issue names the plan, approved revision and criterion IDs. Its acceptance display derives from those references. An unlinked legacy Issue retains its recorded acceptance and identifies the unconfirmed plan mapping. |
| Approved plan revision | Owns its stakeholder criteria. Overall criteria belong to the process plan; detail criteria belong to the detail revision and reference their approved parents. Revise the owning plan through its existing approval path, then refresh the Issue projection. |
| GitHub Project | Current board status and other configured Project fields. The Issue explains evidenced dependency holds that affect the work. |
| Project Management | Decision and Execution plans, dependencies, schedules and CPM, scoped approval evidence, baselines, revisions and observations. |
| Technical records | Versioned designs, contracts, tests, verification, sources and evidence in existing stores. Include the owner, applicability, and revision, XID or hash when needed for an exact lookup. |
| Issue history | GitHub's native edit history and comments retain audit context. Use the configured history route for exact readback when a write needs it. |
| Human View | A concise display at the top of the Issue. Lead with material changes or the current state, then show actionable decisions, risks, blockers and the next step. |

### Current Issue record and AI handoff

The package module `xrefkit_skills_project_management.issue_work_record`
supports an Issue with one inline managed `IssueWorkRecord` outside the top
Human View. Keep current and archival reference declarations distinct in that
record. `resolve_work_handoff` starts from the current Issue body, resolves the
configured Project and PM locators, and checks the current designated technical
and Decision revisions against the Issue's references. Carry the applicable decisions, execution inputs, unknowns,
authorization scope, verification and stop conditions through the existing
Workflow Runtime Binding. If a required reference is missing, stale, unrelated
or out of scope, stop the affected handoff. Historical snapshots remain available through the Issue history or a separately configured audit route.

A host maps existing reads to the input types, checks the destination's access
rules, and supplies exact readbacks and reader-accessible references. Keep its
normalized values bound to the verified bytes. The Issue uses a small inline
record plus links to the project's existing PM and technical stores. The
package does not require a new record store or redefine project approvals,
scheduling history, or Brownfield and Runtime contracts.

### Prepare and deliver an update

1. Save and verify applicable management and technical changes in their
   existing stores. Resolve their exact versions before linking them from the
   current Issue. Prepare the top summary from the current work record, mapped
   Project and applicable sources.
2. Preserve the preceding Issue body and the existing comments and platform
   edit history. Routine updates can use a verified readback from the existing
   Issue history route. Compare prior delivery and managed work-record identity
   before replacing managed
   content, and preserve manual content outside the declared blocks. For a
   legacy migration, require explicit approval for the exact Issue revision,
   verify complete prior-body readback, and check the old fragment mapping. Prefer native Issue history and preserve existing anchors on the Issue.
3. Refresh the Issue, Project and required sources before delivery. Use the
   host's guarded writer for automated changes. If a receiving route lacks the
   required guarantee, hand off the prepared candidate for review.
4. Read back the actual destination and sources after a partial or uncertain
   result. `reconcile_current_update` recognizes a confirmed prepared body
   and a verified unchanged prior body or creation reservation. Divergence
   requires a new review. Preserve already verified saves, record any gaps, and retry only
   the unresolved authorized step. A completed source save alone establishes
   no Issue or Project update.

The existing `render_view`, `prepare_create`, `prepare_update` and
`apply_update` routes remain available. `apply_update` requires the guarded
writer's atomic Issue and Project revision comparison. GitHub REST documents
conditional reads and does not document that compare-and-update guarantee for
the Issue body and Project together. Without a host that provides the
guarantee, use the configured review handoff. Test with copied or synthetic
records before seeking production migration approval.

## Distribution

The local candidate for `xrefkit-skills-project-management` is version
`0.8.0`, package ID `xrefkit.skills.project_management`. It packages the native
definitions, shared persistence reference, per-Skill governance, promotion
observations and this entry. The [scheduling interface](scheduling.md#xid-73E20A8D9C51)
adds structured Decision/Execution plans, immutable Gantt history, deterministic
CPM/remaining forecasts and Brownfield impact handoffs.
Distribution and grouping do not grant maturity. Existing technical and storage
Skills are selected only when available and applicable; absent dependencies are
explicit handoffs, not copied procedures or automatic integrations.

This package requires Core `>=0.8.0,<0.9.0` for native governance and the Desktop monitor.
Core `0.7.4` cannot supply that guarantee. Build/installation checks against a
local candidate Core do not establish public installability.
See the package README for the release prerequisites and supported entry point.
