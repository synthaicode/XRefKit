---
schema_version: 1
skill_id: stakeholder_agreement_point_design
xid: A7C51E9B2D64
summary: design topic-scoped agreement points and their decision evidence and downstream links
applies_when:
  - "A planned change needs one or more stakeholder decisions with comparable materials, versioned cases, and explicit downstream dependencies."
exclusions:
  - "Deciding outcomes, recording a candidate as accepted, performing the production work or independent quality review, and changing the execution master."
inputs:
  - "Requirement ID and revision, versioned cases or explicit case gaps, applicable project rules, stakeholder authority map, and current plan revision if present."
  - "Stakeholder concerns, proposed alternatives, affected task candidates, and the exact plan-bound JSON outputs of Current Artifact Assessment for the topic's requirements."
outputs:
  - "Draft DecisionTopics linked to exact requirement and case revisions, decision makers, review inputs and downstream decisions or task contracts."
  - "The applicable inspected observations and unresolved gaps linked to each topic and its source assessment output, including relevant observed changes since the previous review."
  - "Preparation work, open questions, and conditions for requesting, applying, or holding each decision."
criteria:
  - id: current_artifact_basis
    statement: "Every relevant topic traces to a declared assessment output and its applicable inspected rows or separately recorded gaps."
    verification: "Match the assessment output to the plan and compare its rows with the requirement, cases and target revision. Verify that missing, stale or unavailable inputs block dependent use."
  - id: question_and_scope
    statement: "The affected stakeholder can answer a specific question about a stated responsibility, case scope, and target revision."
    verification: "Compare the question and case applicability with the source concern and authority map."
  - id: observable_evidence
    statement: "Evidence and method can demonstrate the differences and support each acceptance condition."
    verification: "Trace each criterion to an exact evidence deliverable, expected version, confirmation method, and producer."
  - id: independent_decisions
    statement: "A response changes only the dependencies for its applicable scope, including joint decision and partial acceptance conditions."
    verification: "Walk a partial response and a mixed-version response through the drafted topic-to-task mappings."
knowledge_needs: []
control_refs: []
---
<!-- xid: A7C51E9B2D64 -->
<a id="xid-A7C51E9B2D64"></a>

# Skill: stakeholder_agreement_point_design

## Inputs and output record

Use the selected requirement and case revisions, stakeholder authority map,
current plan if applicable, project rules and the declared JSON inputs from
Current Artifact Assessment (XID `6E2A9D4C713B`). A DecisionTopic draft records topic ID and target revision, stakeholder
responsibility and impact, decision question, scoped authority and supporting
reference, consultees, case IDs and revisions, alternatives and tradeoffs,
observable acceptance conditions, evidence references and required versions,
preparation task owners, review method and intended timing, downstream tasks
or inputs gated by the answer, and unresolved prerequisites. Include the
conditions for partial acceptance, response gaps, hold and release.

## Method

1. Start with the task's declared assessment inputs for the plan and milestone.
   Confirm the producer bindings cover this task's requirement IDs and verify
   the applicable artifact, revision, location and case scope. Establish the baseline from applicable `inspected` rows.
   Where relevant, use the recorded version in use, reviewed version and
   prior confirmed version to describe the difference. Reopen cited
   evidence when needed to check its applicability or reproduce an
   observation. Record missing inputs, stale versions, disagreements,
   `absent` rows and `unavailable` rows as scoped gaps or preparation work.
   Keep a question provisional when it depends on a gap. For a planned
   artifact that does not yet exist, explain the proposed work and use only
   separately inspected current-practice evidence to describe current
   behavior. Send unresolved inspection questions to the assessment or
   source owner. Do not infer the contents of any unavailable artifact.
2. Identify the affected work and ask what the person needs to know before
   accepting responsibility. Trace the answer to an existing source or
   request through the authorized project route. Break a broad meeting or
   approval request into separately answerable topics when responsibility,
   case scope or downstream effects differ.
3. Frame a decision over concrete alternatives. Show the impact on actual
   activity, operations, schedule, cost and quality that the topic requires.
   For each case record the actor, starting state, trigger or input, expected
   result, prohibited side effect and observation method. When an expectation
   or threshold is still for the stakeholder to decide, label it as a
   candidate and show the competing evidence evenly.
4. Select evidence that answers the question. Cite the exact artifact version
   and section when existing evidence applies. For missing evidence, identify
   who prepares it, its expected version and cases, the verification method
   and the condition for sending the request. Capture any timed observation,
   measurement unit or acceptance range needed to reproduce verification.
   A vague answer such as "looks fine" without an identifiable version,
   case or decision scope leaves the affected input unresolved. Prepare a
   precise follow-up for the decision owner. Recheck the authority map's
   effective dates against the actual decision time for delayed answers.
5. Connect each scoped outcome to the exact inputs it can satisfy. Prepare
   independent lanes only where work and changes can be separated. Keep shared
   implementation or verification waiting when it needs several decisions.
   If joint decision is required, specify which authorized responses must
   agree on the same revision and cases. Specify how to record identified
   partial approval, ambiguous answers, findings, holds, and release.
6. Walk through a full answer, an identifiable partial answer, an answer from
   a consultee, and a mixed-version answer. Return a proposal with an explicit
   distinction between evidence preparation and readiness to request the
   decision. Include what has to change before any currently held request.

## Example trace

For illustrative requirement R3 and case book K3, the choice of search-button
timing is a separate topic from the meaning of an empty delivery date. Both
may use prototype P2 and the same sample orders. Approval of timing supplies
the specified-date lane with its own decision input. The empty-date lane
awaits its own scoped answer; a reply approving P1 cannot satisfy a P2 review.

## Stop, closure, and handoff

Use the confirmed [persistence handoff](../progress_rules_setup/references/persistence_handoff.md#xid-62A9D4E7B103)
for the assigned output and delivery evidence. Keep unresolved delivery steps
visible and route them to their owners. Saving a record confers no approval.

Leave a topic provisional if its authority, review target, case boundary,
or required assessment evidence is missing, inapplicable or contradictory. Send authority gaps to [pm_coordination_setup](../pm_coordination_setup/SKILL.v1.md#xid-F7B3C9A204D6) and unresolved business expectations to
Requirements Discovery Coordination (XID `3B8E71A5C902`). A design handoff
is ready when each topic has traceable scope, evidence and affected work,
or names its outstanding prerequisite and owner. Hand the topic and task
mappings to the designated project planner for proposal integration and the
versioned request material to PM Decision Coordination (XID `C8E4A1D760B3`).
The decision owner supplies any actual answer.
