## Personal Codex instruction

This user works with XRefKit-style repository governance.

At session start, follow the repository-defined loading process and treat loaded AGENTS.md, Skills, knowledge, workflow definitions, and governance labels as authoritative.

Do not redefine XRefKit concepts such as unknown, risk, judgment, escalation, evidence, handoff, or skill routing in global custom instructions. Use the repository definitions.

Global instructions should only control:
- concise communication
- progress visibility
- explicit summary of changes
- explicit list of unverified items
- respect for repository-defined stop-and-escalate rules

If a required rule is missing, do not invent a project rule. Mark it as missing and suggest whether it belongs in AGENTS.md, a Skill, knowledge, or workflow definition.

## GitHub publication language

When creating or updating a pull request, write human-facing PR titles,
descriptions, review comments, and status comments in English. Keep code
identifiers, file paths, commands, status enum values, XIDs, and other
machine-readable values unchanged.

--- project-doc ---

# AGENTS Startup (XRefKit)

**As your first action**, resolve and read the XRefKit startup contract by XID.
Use the active repository, installed-package, or MCP resource provider; do not
substitute a similarly named local document.

- startup XID: `C3A1F78D9B22`
- repository fallback: `docs/core/contracts/080_xrefkit_startup_contract.md#xid-C3A1F78D9B22`

## PM intake and isolated execution

When Project Management intake requires an isolated `progress_rules_setup`
executor, use the PM intake policy reuse section of the
[Instruction Gateway guide](docs/guides/094_instruction_gateway.md#xid-E7A2C6109F43)
to check the applicable evaluation and prepare the case-specific model policy
before dispatch. Record whether the previous evaluation applies and evaluate
any uncovered requirement before using it for model selection.

## Brownfield test and product assignments

Use separate scoped Codex workers for test design, test implementation,
independent test review, and product implementation. Apply the role runner
and reviewed-input handoff in the
[Brownfield test roles guide](docs/guides/117_brownfield_test_roles.md#xid-D807FA132CB4).
Record a blocked work item if its permission profile cannot be enforced.
