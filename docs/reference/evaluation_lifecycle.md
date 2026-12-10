<!-- xid: 3701703CA475 -->
<a id="xid-3701703CA475"></a>

# Evaluation checklist lifecycle

The project holds the approved criterion in its plan revision. Before drafting a plan or starting a stage, generate the technical checklist in the project's evaluation history. Each numbered JSON file under `work/evaluation/<target hash>/` is an immutable event containing its own artifact. The parent event digest and sequence record order. Evaluate a frozen target against its selected checklist. Approval remains with the plan's existing authority.

## Prepare a checklist

Run `xrefkit evaluation-lifecycle checklist --workspace . --target export-design --input checklist.json`. The following JSON is illustrative. Replace the source digest and revision with the values from the actual requirement. In a Skill Run, first create its work item and provide `run_log` and `run_skill_id` on this initial request. Standalone histories can omit both.

```json
{
  "operation_id": "export-design-checklist-1",
  "expected_sequence": 0,
  "input": {
    "work_item": "WI-1",
    "stage": "design",
    "artifact_type": "design specification",
    "plan": {"plan_id": "P2", "revision": "1"},
    "requirements": [{
      "id": "R1",
      "statement": "Only records visible to the requesting user can be exported.",
      "criterion_ids": ["G1"],
      "source": {"id": "R1", "revision": "1", "sha256": "0000000000000000000000000000000000000000000000000000000000000000"}
    }],
    "existing_system": {"unresolved": ["Inspect scheduled exports and their execution identities."]}
  },
  "specification": {"id": "CL-export-design", "revision": "1", "target_id": "export-design", "author": "technical-planner"},
  "package_skill": "xrefkit.skills.brownfield::design_flow",
  "evaluator": "design-reviewer",
  "run_log": "work/sessions/export-design.md",
  "run_skill_id": "design_flow"
}
```

Use `skill_path` for a workspace-local SkillDefinition or `package_skill` for an installed package. The selected Skill's `references/evaluation-methods.md` supplies the method and required evidence for the stage. Extra project-specific checks can appear in `specification.methods`. Each generated entry identifies the original viewpoint and method-source digest. The project can use its configured Knowledge and source-resolution workflow to produce the derivation input before this step.

| Stage | Packaged method supplier | Expected evidence |
|---|---|---|
| overall_plan, individual_plan | project_management::work_progress_coordination | Plan and parent revision, completion conditions, evidence and decision owner |
| requirements | brownfield::requirements_flow | Requirement text, boundary examples, unknowns |
| design | brownfield::design_flow | Design paths, constraints, decision table |
| implementation | brownfield::test_flow | Implementation revision, affected paths and manufacturing tests |
| test_design | brownfield::test_flow | Test cases and independent expected outcomes |
| test_implementation | brownfield::test_flow | Fixtures, assertions and a rejected wrong outcome |
| test_results | brownfield::test_flow | Executed build, environment, expected and actual values, omissions |

Package IDs in the table are prefixed with `xrefkit.skills.`. The repository also supplies methods for `implementation_flow` and `qa_gate_review`, including an operations assessment.

## Record work and revision

Use the same `--workspace` and `--target` for all lifecycle calls. Each change has a unique `operation_id` and the last observed `expected_sequence`. Replaying an identical request returns its receipt. Concurrent changes require reloading the history.

1. `start` records the start of drafting or stage execution. The payload includes the owner, operation ID and expected sequence. A pre-existing plan may be imported with `late_reason` describing the actual circumstances and the unverified pre-draft scope. That exception remains visible in the checklist history.
2. `checklist` with a new revision records additional findings without replacing the initial file. Supply the updated input, checks, `specification.addition_reason` and `discovery_source`. For Brownfield changes, `xrefkit-brownfield-understanding CURRENT --previous PREVIOUS --evaluation-discovery` returns a discovery descriptor that can be saved and supplied as `discovery_file`. It refers to the same versioned notification as the regular PM handoff. Open holds become unresolved items. Plan scope or authority changes still follow the existing PM change path.
3. `freeze` takes `path`, target `revision` and `author`. It captures the file digest and the latest checklist digest. Reusing the same artifact revision for different bytes is rejected. A revised checklist requires a new freeze before evaluating.
4. `evaluate` takes `submission` with the frozen target object, target author, independent evaluator, checklist digest, and results per assigned check. Include a reason and relative evidence file paths with SHA-256 digests. A missing check remains unknown. Consecutive evaluations can record the work of separate assigned evaluators for the same frozen target; previous evidence is rechecked. Result files remain separate from checklist files.
5. `history` returns the sequence, immutable artifacts, derivation basis and unresolved findings. Keep old files referenced by hash for historical inspection. Local readers who need a current result can call `EvaluationHistory.current_evaluation()` to verify the current physical target and evidence.

## Use the native Skill Run

During Planning, run `xrefkit skill phase --log work/sessions/export-design.md --phase planning --status done --evaluation-workspace . --evaluation-target export-design --evaluation-stage design`. The initial checklist must name this Run, skill, work item, target and stage. The Run receives a source link; when its native Quality Gate applies, each checklist item becomes a pending check artifact.

Use the ordinary Quality phase after evaluation. It verifies the latest target and evidence, projects the individual outcomes and links the result as evidence. Completion requires resolved checks. The native escalation and independent reviewer roles still apply. Closure checks the current history again. No new approval route or Quality Gate is enabled for an unbound Run.


## Supersede a target after a plan change

A revised checklist for the same target retains its mandatory conditions. If the plan authority retires an old obligation, register the new target in the successor PM plan revision through the existing approval process. Create the successor target's initial checklist with `supersedes_target` containing `target_id`, `checklist_sha256`, `previous_criterion_id`, `current_criterion_id` and `reason`. Both the historical and current approved criteria must designate their respective targets at that stage. The recorded predecessor event and revision preserve the audit trail. PM current reports use the successor plan's target inventory, which requires a fresh evaluation of the new target.

## Derive criteria from source files

Use `xrefkit evaluation prepare-agent --root PROJECT --input request.json --out packet.json`. The request contains the derivation context (work item, stage, artifact type, and a plan ID and revision) and the source list. Each source provides an ID, revision, project-relative path and either the requirement_design or existing_system route. The optional package_skill, knowledge_packages and domain_knowledge_roots select the installed Skill and Knowledge providers. Use seed XIDs for explicit retrieval and a query for search. Keep the resulting packet with its source and prompt digest.

Run the selected agent with that packet. Submit its output with the original packet as the two fields packet and response to `xrefkit evaluation apply-agent --input response-bundle.json --out grounded.json`. The adapter checks quoted passages, source identity and criterion references. Direct requirement excerpts, observations, Knowledge judgments and additional hypotheses are recorded separately. A source without verified coverage or a need without applicable Knowledge remains unresolved.

Use `xrefkit evaluation derive --input grounded.json --out derivation.json` to inspect the candidate criteria and technical viewpoints. For semantic comparison, supply advisory relations between already derived viewpoint IDs and rerun derive. To compare proposed baselines, use `evaluation impact` with before and after artifact inventories. Each entry contains id, kind, revision and upstream references. The report lists changed and dependent artifacts, both revisions and unknowns. Proposed plan revisions and human decisions continue through PM. For a human quality correction, `evaluation quality-feedback` prepares the existing quality issue payload using its explicit feedback and transfer policy. Keep requirement changes in change management.

Use `xrefkit-pm criteria ROOT PLAN_ID REVISION CRITERION_ID` to retrieve the stakeholder view for approved plan criteria. The lower-level `xrefkit evaluation report --root PROJECT --input expected.json` takes criteria with required_stages and required_targets and reads the current frozen evaluation and evidence for each target from the local history.
