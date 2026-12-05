---
schema_version: 1
skill_id: domain_agreement_learning
xid: 9C85E6DA37F1
summary: Learn the decisions stakeholders have agreed on from existing domain records and hand evidence-bound Knowledge to a receiving Skill.
applies_when:
- Existing records can answer questions about decisions in a named domain, and a later task needs to reuse what was learned.
exclusions:
- Making or approving a new stakeholder decision, publishing Knowledge, or deciding on behalf of a receiving Skill.
inputs:
- Domain identifier, selected documents or passages with their source roles, and the question or intended use when known.
outputs:
- Domain-scoped Knowledge references with immutable versions and located quotations, or a report of what the documents leave unresolved.
criteria:
- id: evidence
  statement: Each claim points to supporting passages and preserves whether the evidence records agreement, an inference, or a conflict.
  verification: Read the quoted passage in the specified source revision and check the claimed decision and conditions.
- id: domain_scope
  statement: The decision, people involved, conditions and exceptions come from this domain's evidence.
  verification: Compare the record to its passages and check that gaps and conflicts are visible.
- id: usable_handoff
  statement: The receiving Skill can locate the exact version in the intended domain and decide whether it applies to its task.
  verification: Resolve the handed-off domain, XID and content hash and inspect the evidence, scope and intended use.
knowledge_needs: []
control_refs:
- B7A2C94F0E61
---
<!-- xid: 9C85E6DA37F1 -->
<a id="xid-9C85E6DA37F1"></a>

# Domain agreement learning

## Method

1. Identify the domain and the documents the requester selected. Record which documents establish a decision and which illustrate practice. Retain revision and passage location. Use a reader suited to the medium when it helps preserve this evidence.
2. Ask what decision the passage addresses, what the participants agreed to, who took part, and under which conditions the agreement holds. Look for exceptions, qualifications, later corrections and disagreement. Learn the subject, detail or level of description from the evidence when relevant. An empty result is valid when the material supplies no reusable point.
3. Trace each proposed rule to verbatim evidence. A worked example can support an inference. A document designated as a rule can still contain examples or proposals. Use the passage itself to establish the basis. Keep contradictory positions visible until a source resolves them. If the actor is unknown, leave the stakeholder unspecified.
4. Save the result in its domain. Reuse a logical key only when updating the same decision. Preserve the exact Knowledge version and the source revisions used for the handoff. Keep project-local candidates within the authorized project.
5. For each receiving task, identify which decision needs the learned Knowledge. Hand over the domain, XID, content hash, conditions and evidence. The receiving Skill checks applicability, identifies where it applied the rule or why it left it unused, and retains conflicts and inferences as such. The receiver owns its judgment and output.

## Tool-supported workflow

From an environment containing the project-management agreement commands, inspect the selected documents, extract candidates and read back a chosen version. Replace the uppercase operands with values for this run.

~~~shell
xrefkit-pm inspect-artifacts --rule DECISION_DOCUMENT --artifact EXAMPLE_DOCUMENT --out SOURCES_JSON
xrefkit-pm extract-agreements PROJECT_ROOT SOURCES_JSON --domain DOMAIN --codex
xrefkit-pm list-agreements PROJECT_ROOT --domain DOMAIN
xrefkit-pm show-agreement PROJECT_ROOT XID CONTENT_HASH --domain DOMAIN
~~~

Choose only the applicable reader options, and repeat them for additional documents. Authorized, already located passages can also supply the extraction input. Inspect the returned quotations before reporting agreement. Pass the selected version and supporting evidence through the receiving Skill's existing input contract.

## Stop and handoff

Report unreadable passages and decisions whose scope or provenance cannot be established. When evidence conflicts, identify the question for the domain decision owner. Record unverified applicability with the receiving task. Adoption, activation and publication use the project's separate authority.
