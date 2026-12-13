---
schema_version: 1
skill_id: current_artifact_assessment
xid: 6E2A9D4C713B
summary: inspect current project artifacts and record observations for a planned stakeholder review
applies_when:
  - A stakeholder review needs to start from the deliverables that currently exist, or from explicit gaps in the expected evidence.
  - A repeated review needs observations on the version in use, the version presented, or changes since the prior confirmed version.
exclusions:
  - Changing source artifacts, asserting missing contents, adopting requirements, designing decision points, or approving an artifact.
inputs:
  - Plan and revision, milestone, assigned requirement IDs and case scope, expected artifact identities, authorized sources, and known authoritative or last-confirmed versions.
  - Declared task output ID and plan-specific JSON destination, plus the resolution owner for each anticipated access or identification gap.
outputs:
  - One uniquely named JSON output declared for this producing task in this plan revision, with a nonempty observations array containing inspected artifacts and explicit gaps.
criteria:
  - id: bounded_scope
    statement: Every artifact expected in the assigned scope has a traceable observation or an explicit gap.
    verification: Compare artifact IDs with the plan and case scope and inspect the source references for the corresponding rows.
  - id: versioned_observation
    statement: Inspections identify the revision and exact location and distinguish direct observation from inference.
    verification: Reopen a cited artifact at the given revision and location and reproduce the recorded observation.
  - id: explicit_gap
    statement: An absence or inability to inspect names a resolution owner, preserves the reason, and provides no evidence of the artifact contents.
    verification: Inspect one absent or unavailable example and check which source was checked and which requested conclusion remains unresolved.
  - id: declared_output
    statement: The producer writes exactly the JSON output declared for its task and plan revision.
    verification: Parse the declared file and verify a nonempty observations array with the required fields for each status.
knowledge_needs: []
control_refs: []
---
<!-- xid: 6E2A9D4C713B -->
<a id="xid-6E2A9D4C713B"></a>

# Skill: current_artifact_assessment

## Startup and scope

Read the assigned plan revision, milestone or topic scope, requirement IDs and case references,
expected artifacts, authorized access, and prior review evidence where it
applies. Confirm the configured task's output ID and JSON destination. Plan
owners assign a unique output name within their plan and bind it to this
producer and the consumer. Use that name and destination. Resolve an absent
or ambiguous output binding before writing.

## Inspection

1. Enumerate the expected artifacts within the assigned scope, including
   planned deliverables that may not exist yet. Identify available versions
   and their role in the review. Distinguish versions in use, versions being
   presented, and versions previously confirmed. If more than one is needed,
   record distinct observation rows for the applicable versions.
2. Open each available artifact in an authorized source. Record the content or
   observed behavior relevant to the topic and cases, with the exact
   retrievable source, revision and location. For repeat review, cite the
   compared versions in the observation, describe the observed change and
   identify earlier findings whose status can be verified. Label gaps or
   conflicts explicitly. Use observed outputs or content as evidence of the
   stated observation only.
3. Record `absent` when the relevant authorized source supports that a
   planned artifact is missing. Record `unavailable` for inaccessible,
   ambiguous, or disputed versions or locations that prevent inspection.
   Include the source checked or expected, what is missing or unresolved, and
   the person or role responsible for resolving it. Attach any separately
   inspected current-practice evidence as its own row.
4. Write one valid UTF-8 JSON file to the plan's declared destination. Check
   that every in-scope artifact is represented, the arrays and statuses are
   valid, every inspected row is reopenable, and every gap has a named owner.
   Return the declared artifact identity, exact plan revision, receipt, and
   scope of any gaps via the configured task handoff.

## Output contract

The top-level object contains `observations`, a nonempty array. Every row
contains nonempty strings for `artifact_id`, `status`, `source_ref` and
`observation`. Use `inspected`, `absent`, or `unavailable` as the status.
An `inspected` row also contains nonempty `revision` and `location`
strings. An `absent` or `unavailable` row also contains a nonempty `owner`
string. Put project-specific findings and version comparisons in
`observation`. The execution record binds the declared output identity,
plan revision and producing run.

This is an illustrative output. The example references refer to a fictional project.

```json
{
  "observations": [
    {
      "artifact_id": "delivery-search-prototype",
      "status": "inspected",
      "source_ref": "project-record/prototypes/delivery-search/P2",
      "revision": "P2",
      "location": "Search screen, specified-date case K3-01",
      "observation": "The list stays unchanged until the Search button is used."
    },
    {
      "artifact_id": "operations-runbook",
      "status": "unavailable",
      "source_ref": "project-record/operations/runbook",
      "observation": "The current runbook revision could not be accessed for this review.",
      "owner": "operations document owner"
    }
  ]
}
```

## Stop, closure, and handoff

Use the confirmed [persistence handoff](../progress_rules_setup/references/persistence_handoff.md#xid-62A9D4E7B103)
for the assigned output and delivery evidence. Keep unresolved delivery steps
visible and route them to their owners. Saving a record confers no approval.

If the output binding, artifact scope, or required access authority is
unclear, return the specific question to the owner and hold the dependent
scope. A completed inspection may include gaps when each has a source,
reason and resolution owner. Hand the JSON to Stakeholder Agreement Point
Design (XID `A7C51E9B2D64`) through its declared input. The dependent topic
waits for required unresolved evidence. Agreement, applicability and
acceptance remain with their assigned owners.
