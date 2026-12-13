---
schema_version: 1
skill_id: stakeholder_change_handoff
xid: D3E96B4A817C
summary: prepare a scoped handoff when stakeholder responsibility or authority changes during a project
applies_when:
  - "A stakeholder joins, leaves, changes assignment or delegation, or reports that a decision exceeds their authority while a project has active or pending work."
exclusions:
  - "Assigning an unexplained successor, retroactively changing decision records, revoking approvals by default, or promoting a revised execution master."
inputs:
  - "Source notification with time and origin, active plan revision, applicable project rules, authority map and authoritative organizational contact."
  - "Previous decisions and their evidence, pending request packages and exact versions, case scopes, delayed answers if any, and dependent task state."
outputs:
  - "Authority change assessment and proposed effective-dated history updates, retaining former assignments and source evidence."
  - "Bounded handoff by topic revision and case range with decision validity, pending request transfer, affected work, continuation basis, and restart conditions."
criteria:
  - id: effective_authority
    statement: "Each affected assignment states the organizational change source, period, scope and confirmed successor or vacancy."
    verification: "Compare the effective-time evidence with current and historical authority and test a delayed response."
  - id: decision_continuity
    statement: "Past decisions remain historically attributable, while applicability or reopening is justified by project rules."
    verification: "Trace retained, pending and reopened decisions to their original receipt and scoped disposition."
  - id: bounded_hold
    statement: "Only work that needs unresolved authority or decision scope waits, with a concrete mitigation or release point."
    verification: "Walk task dependencies for an affected branch and independent authorized work."
knowledge_needs: []
control_refs: []
---
<!-- xid: D3E96B4A817C -->
<a id="xid-D3E96B4A817C"></a>

# Skill: stakeholder_change_handoff

## Inputs and output record

Read the source notification, effective-time evidence, current plan and
authority-map revision, decision and request records, and actual affected work.
Prepare one handoff with the trigger source, received time, plan reference,
effective time and its source, and a row per changed assignment and affected
topic. Each row identifies old and new assignment or vacancy, delegation and
organizational confirmation, target requirement and cases, original decision
or pending request and source, disposition with reason and evidence, receiving
owner or inquiry route, impacted task and its intended wait point, and
conditions for continuation or release. Preserve historical assignments and
decisions; use change events or proposed amendments.

## Method

1. Route the notice into the project's ordinary request interpretation. Link
   the effective date and scope to a source. Confirm the impacted role or
   delegation with the designated organizational contact. For a new participant,
   elicit newly affected business work and concerns, and identify any new
   topic, materials or consultation route needed. Return discovery of new
   authority to [pm_coordination_setup](../pm_coordination_setup/SKILL.v1.md#xid-F7B3C9A204D6).
2. Trace each assignment to affected open and completed decisions. For an
   accepted decision, preserve the actor, timestamp, judged version, original
   scope and then-effective authority. Determine continuing applicability from
   project rules and recorded evidence. Reopen only the affected topic where
   revocation, expiry, changed applicability or a confirmed rule requires it.
   Treat uncertainty as an open decision about applicability.
3. Retain each pending request and transfer the same versioned material,
   prior exchanges and open questions to the confirmed successor for the
   matching scope. If the old contact replies late, record original receipt
   time separately from the effective date of the change. Verify the actual decision time and scope against the authority that
   applied at that time. Route the evidence to PM Decision Coordination for
   disposition. An unknown time, mismatch or unknown authority keeps the
   pending scope unresolved.
4. Trace affected decisions and topics through task dependencies. For started
   or imminent work, identify the first step that requires the missing
   decision, earlier work that has already occurred, and unaffected work
   permitted by the applicable plan and rules. Propose a bounded hold or
   consultation and explicit release condition. Where the plan must change,
   send a revised-plan request preserving the current master and actuals.
5. Check that every affected topic has an applicability disposition and
   receiving owner or vacancy inquiry. Compare against the current plan so
   the handoff names the exact waiting and continuing tasks and known scope
   boundaries. Attach links to the records a successor needs to resume.

## Example trace

For an illustrative operations-owner change, an already accepted handover
procedure remains tied to the prior owner's May decision and its confirmed
scope. Transfer the pending no-results monitoring topic with the exact
prototype and log examples to the confirmed successor. If the successor
remains vacant, keep the monitoring decision and dependent operations
acceptance waiting. A separate authorized interface change can continue if
its inputs remain valid.

## Stop, closure, and handoff

Use the confirmed [persistence handoff](../progress_rules_setup/references/persistence_handoff.md#xid-62A9D4E7B103)
for the assigned output and delivery evidence. Keep unresolved delivery steps
visible and route them to their owners. Saving a record confers no approval.

The handoff cannot approve scope, revise plans, start work or authorize external actions.
Changes require current, explicit human authorization for the affected scope.

Block disputed or unknown authority indications from advancing their dependent
decisions. Close preparation when affected topics carry either a supported
disposition and recipient or a documented vacancy, inquiry and bounded hold.
Give scoped decision evidence to PM Decision Coordination (XID `C8E4A1D760B3`),
eligible work and hold conditions to Work Progress Coordination
(XID `A4D902C7E651`); send newly affected topics to Stakeholder Agreement Point
Design (XID `A7C51E9B2D64`) and material plan changes to the designated project planner.
Any changes to the master follow its recorded human approval route.
