<!-- xid: 6A37D1F9B804 -->
<a id="xid-6A37D1F9B804"></a>

# Pack Manifest: Project Management

- pack_id: `project-management`
- summary: establish project progress rules, coordinate iterative requirements discovery, and guide contributors using recorded prerequisites and independent quality decisions, and support PM decisions and stakeholder agreement
- maturity: `trial`
- stable_skill: `domain_agreement_learning`
- depends_on:
  - os_contract_version: `1`
- entry: `../../../docs/packs/project-management/entry.md#xid-78C2A5F1D903`
- owns_skills:
  - `skills/packs/project-management/progress_rules_setup`
  - `skills/packs/project-management/requirements_discovery_coordination`
  - `skills/packs/project-management/work_progress_coordination`
  - `skills/packs/project-management/pm_coordination_setup`
  - `skills/packs/project-management/pm_decision_coordination`
  - `skills/packs/project-management/current_artifact_assessment`
  - `skills/packs/project-management/stakeholder_agreement_point_design`
  - `skills/packs/project-management/stakeholder_change_handoff`
  - `skills/packs/project-management/domain_agreement_learning`
- uses_skills:
  - `skills/packs/business-intake/business_learning_interview`
  - `skills/investigation_flow`
  - `skills/requirements_flow`
  - `skills/planning_flow`
  - `skills/brownfield-workflow`
  - `skills/os/local_work_management`
  - `skills/os/azure_work_item_integration`
- uses_knowledge:
  - `knowledge/operations/161_local_client_work_management.md#xid-F3A8D602C951`
  - `knowledge/operations/160_azure_devops_client_work_integration.md#xid-C8E2A591D740`
- inputs: purpose and current clues, project-selected rules and records, human answers, evidence and separate quality decisions
- outputs: confirmed setup or setup gaps, iterative discovery records, scoped next actions, persistent artifacts, PM judgments with agreement-to-quality traceability, bounded start choices and explicit human handoffs

The five coordination definitions select project Knowledge through their query needs;
no fictional project settings are bundled. The used operating-model Knowledge
applies only when its corresponding persistence adapter is selected. Existing
technical Skills and quality ownership remain external handoff dependencies.
Trial status uses explicit human approval and an authoring/readiness observation;
it does not establish operational adoption or install those dependencies.
