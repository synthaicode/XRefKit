---
schema_version: 1
skill_id: requirements_discovery_coordination
xid: 3B8E71A5C902
summary: coordinate repeated clarification and evidence investigation from ambiguous requests while persisting questions, answers and requirement candidates
applies_when:
- a partial request needs alternating human clarification and bounded investigation before responsible humans can finalize requirements
- an initial request or confirmation result requires quality cases for an assigned requirement revision
exclusions:
- replacing technical investigation or interview methods, requiring finalized requirements before discovery, and settling stakeholder agreement or final requirements
inputs:
- goal or problem and current-state clues, confirmed applicable progress rules, selected project root and sources, and available prior question, answer and investigation records
- for assigned quality analysis, the adopted quality model and version, prior cases, applicability evidence and decision owners
outputs:
- versioned discovery-cycle artifacts or records linking questions and scope to evidence, candidate changes, human answers, unresolved items, next investigation, and requirement-owner handoff, with completed and remaining delivery steps
- when assigned, a versioned quality case table with source references, dispositions, unresolved questions and affected holds
criteria:
- id: early_investigation
  statement: Bounded discovery can begin with an investigable question and permitted sources without treating finalized requirements as a prerequisite.
  verification: Compare the initial question and selected route's actual conditions with the starting request and approved access.
- id: evidence_and_candidate_separation
  statement: Observations, human statements, proposed changes, agreement and final requirement decisions remain separately traceable.
  verification: Trace each candidate to evidence or hypothesis, answer source, scope and explicit decision owner.
- id: operating_requirements_traceability
  statement: Goal finalization and feature extraction require owner agreement on intended operation for the affected scope. Planning retains links from feature candidates to that agreed operation.
  verification: Trace each handed-off feature candidate to the versioned operating requirements and the responsible owner's agreement. Check that gaps hold the affected finalization and feature approval, and that feature acceptance and actual use are tracked separately.
- id: durable_iteration
  statement: Each completed cycle persists questions, findings, human answers, changed scope and next actions in the designated records.
  verification: Inspect saved artifacts or record links and project-required delivery evidence, including unapplied answers and unresolved gaps.
- id: quality_characteristic_requirements_decomposition
  statement: Assigned quality analysis accounts for each adopted characteristic and links affected cases to reproducible evidence and responsible decisions.
  verification: Compare coverage to the adopted model revision, check inherited behavior and exclusions, and trace vague acceptance or missing inputs to scoped questions and holds.
knowledge_needs:
- id: project_rules_and_sources
  query: selected project progress rules discovery permissions source layout business context requirement decision owners record mapping
  required_when: Required before selecting a discovery scope or persisting its records.
  seed_xids: []
control_refs: []
---
<!-- xid: 3B8E71A5C902 -->
<a id="xid-3B8E71A5C902"></a>

# Skill: requirements_discovery_coordination

Public trial source. Select the matching external record at
`governance/skills/requirements_discovery_coordination.json` for readiness or a run. Trial
uses an authoring/readiness observation, not operational validation. Preserve
project-specific prerequisites and human authority; publication is not adoption.

## Startup and routing

Read the current project settings and designated records, including prior
questions, answers, decisions and investigation results. If progress rules
are unresolved, hand setup to
[progress_rules_setup](../progress_rules_setup/SKILL.v1.md#xid-91F7D3B6A204).
Do not infer missing settings from a previous chat.

Use existing Skills for the substantive work. Select their current definitions
semantically and respect their runtime readiness, inputs and handoff conditions:

- [business_learning_interview](https://github.com/synthaicode/XRefKit/blob/main/skills/packs/business-intake/business_learning_interview/SKILL.v1.md#xid-B6C4E9A2D781) for goal-first learning
  from fragments; [business_intake_scoping](https://github.com/synthaicode/XRefKit/blob/main/skills/packs/business-intake/business_intake_scoping/SKILL.v1.md#xid-B6C4E9A2D782) when its readiness conditions hold.
- [investigation_flow](https://github.com/synthaicode/XRefKit/blob/main/skills/investigation_flow/SKILL.v1.md#xid-E8B2D6A4C190) or the applicable technical Skill
  for current behavior, code, design, log/data evidence and impact investigation.
- [requirements_flow](https://github.com/synthaicode/XRefKit/blob/main/skills/requirements_flow/SKILL.v1.md#xid-D4A7C91E2B60) when its post-investigation and
  estimation applicability and input conditions hold; do not route early merely
  because this coordination record mentions a requirement.
- [brownfield_workflow](https://github.com/synthaicode/XRefKit/blob/main/skills/brownfield-workflow/SKILL.v1.md#xid-E1A7C4D9B260) for its technical reconciliation,
  design, implementation and quality work, not as this coordinator's checklist.

This Skill coordinates the loop and record continuity; it does not execute a
delegated method in prose or bypass a route that refuses missing prerequisites.

## Discovery cycle

1. From the purpose, problem and current clues, state the first answerable
   question, bounded target and evidence to seek. Requirement finalization is
   not a discovery-start condition. Confirm the actual selected Skill's
   prerequisites and project permissions; ask only for the missing minimum
   material, access or scope needed for that investigation. Do not turn these
   candidate start checks into invented project governance.
2. Persist the question and intended scope before dispatch. Link a technical
   handoff to its source records, expected findings and open issues. Record an
   explicit gap if no applicable load-ready route or permitted source exists.
3. Receive the investigation result and preserve its evidence scope and
   limits. Present supported related-function and change-target candidates,
   possible after-change business flow and remaining questions. Distinguish
   observed behavior from documented rules, human statements and proposals;
   code behavior alone is not an approved specification. Unsupported links stay
   hypotheses. Do not convert a candidate into a fact or approved requirement.
4. Give the human a small set of questions with record links and the decision
   needed. Stakeholder discussion and agreement belong to people. Record who
   answered, the answer's source, affected scope and any stated agreement;
   do not infer unanimous agreement from one answer or silence.
5. Apply confirmed answers to the question/requirement-candidate record and
   adjust investigation scope. Preserve the previous version and a trace of
   what changed. Track answer received separately from answer applied. If an
   answer conflicts with evidence or a prior decision, retain both and route
   the unresolved conflict to its owner; do not silently select one.
6. Persist the updated cycle using the
   [persistence handoff](../progress_rules_setup/references/persistence_handoff.md#xid-62A9D4E7B103).
   Repeat the smallest useful investigation until the requirement owner can
   explicitly finalize the bounded requirement set, or until a named issue
   needs human resolution. No automatic iteration count grants approval.

## Decompose assigned quality requirements into cases

When the plan assigns quality analysis, identify the requirement revision,
trigger, case scope and project-adopted quality model and version. If the
analysis is unassigned, record that boundary and continue ordinary discovery
without claiming coverage. If the model or version is unspecified, ask the
owner which applies. Keep dependent coverage claims open and continue
independent investigation. Do not choose a model by default.

1. Trace each statement to testimony, a domain rule, observed system or
   operating behavior, or an applicable social constraint. Record source,
   version, applicability and conflicts. Map new answers to the exact prior
   assumptions and cases they address. Preserve prior decisions.
2. For each characteristic in the adopted model, record its ID, the affected
   requirement, disposition (change, unchanged, needs decision or excluded),
   reason and evidence. For unchanged behavior, name the baseline, version,
   operating conditions, expected observation and comparison method.
   Justify exclusions by scope. Missing evidence cannot establish an
   exclusion. Ask the owner to resolve conflicting practice and documentation.
3. Give each affected case an ID and revision, actor, starting conditions,
   stimulus and boundary inputs, expected observable result, acceptance
   method, evidence, explicit or inferred basis, decision owner and downstream
   use. Explain the impact on the user's work. For vague acceptance terms
   such as "fast enough", ask which workload, timing method and threshold
   apply. Leave unresolved values open and preserve implementation choices.
4. Return the versioned cases, sources and outstanding questions for
   independent check and quality review. Distinguish inherited and revised
   cases. Record expected and observed evidence, the affected use, resolver
   and release condition for each gap. Route a blocking discrepancy through
   requirements intake. Hold only dependent approval or use. Send applicable
   case revisions through the assigned plan to
   [stakeholder_agreement_point_design](../stakeholder_agreement_point_design/SKILL.v1.md#xid-A7C51E9B2D64)
   when a stakeholder decision is needed. A proposed case grants no approval.

## Goal finalization and planning handoff

Before finalizing a goal and moving to feature extraction for a bounded scope,
record the intended operation alongside the purpose or problem:

- who will use the result;
- in what situation they will use it and what triggers or enables them to start;
- what they will do;
- what result they need or what decision they need to make;
- what observable conditions will establish that the operation succeeds.

Record the responsible owner's explicit agreement, its source, affected scope
and the exact version agreed. Link each extracted feature candidate to the
agreed operating requirement it supports. Carry those links, the agreement
record, and the candidates' approval status into planning. Feature approval
remains with the responsible owner.

Record each unresolved operating requirement or missing agreement with its
affected scope, owner and next action. Hold goal finalization and feature
approval for that scope. Continue permitted discovery and independent work
whose prerequisites are met.

Track feature acceptance against its agreed criteria separately from evidence
of actual use after delivery. Verify operational success against the intended
users, situations and success conditions when actual-use evidence is available.
Passing feature acceptance does not establish actual use or operational success.

## Decision plans and Brownfield trace continuity

For configured scheduling, maintain the Decision plan for questions, investigation,
PoC, verification and method/data-migration decisions. Use explicit estimates and
information/decision dependencies; unknown duration or unsupported relationships
remain a planning gap. Do not infer an implementation commitment from an estimate.
Each activity links its requirement XIDs, evidence, decision record and Work item.

Consume Brownfield understanding changes and Knowledge Requirement findings as
proposed impact notifications. Preserve the three user-facing sections
`要求事項`, `確認事項`, `進め方`, with the reason and evidence/decision traces of
each item. Link investigation and verification activities to the Knowledge
Requirement they answer, expected evidence and decision owner; substantive
analysis still belongs to the selected Brownfield or technical Skill.

Use the [scheduling interface](../../../../docs/packs/project-management/scheduling.md#xid-73E20A8D9C51)
to calculate Decision dependencies and compare revisions. Persist an immutable
new plan revision when understanding, scope, dependency or estimate changes;
save actual observations separately. At the Decision-to-Execution handoff carry
the exact decision, evidence, approval, affected work and unresolved conditions.
If an Execution problem reopens a method or migration choice, add/reopen a Decision
plan and link the affected Execution Hold. Never insert cross-plan task IDs into
one local CPM network or erase the previous Execution plan.

## Completion and handoff

For a cycle, return saved artifacts or record links, evidence/version, candidate
state, completed delivery steps, unresolved item owner and next action. If upload
or linking is unsupported, prepare the authorized attachment-ready artifact and
minimal human steps; assess delivery completion against the project's chosen
endpoint. This preparation does not change the agreed destination, format or
sharing method; route any alternative through progress_rules_setup for human
confirmation. A waiting cycle is not a finalized
requirement. For finalization, link the responsible owner's explicit decision
and exact requirement version before handing approved work to planning. Include
the agreed intended operation and feature-candidate links for the approved scope.
Persist remaining unknowns/holds even when another bounded part can advance.
Stop only the affected discovery, delivery or readiness claim when its required
permission, route, evidence or destination is missing. Continue independent
authorized artifact preparation and return the minimum resolving handoff.
