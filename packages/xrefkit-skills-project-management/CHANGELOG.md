# Changelog

## 0.8.0 (local candidate)

- Brownfield owns stable `domain_agreement_learning`. Its standalone `xrefkit-brownfield-agreements` CLI supports `inspect-artifacts`, `extract-agreements` with `--host`, `list-agreements` and `show-agreement`.

- PM provides eight trial coordination Skills and requires Core `>=0.8.0,<0.9.0`. Existing `xrefkit-pm` agreement commands and handoff reads delegate to optional Brownfield via `xrefkit-skills-project-management[documents]`. PM retains `--codex`.
- Preserve Skill XID `9C85E6DA37F1`, stable governance and existing agreement IDs, content hashes and evidence. PM 0.1.15 and Brownfield 0.4.1 remain historical standalone installed-package test targets.

- Default new Brownfield design and test proposals to 0.8.0. Explicit version pins and existing locks remain unchanged.

- Remove the PM `[api]` extra. Codex CLI is the only built-in PM task runner. Set `XREFKIT_PM_CODEX_EXE` to the absolute path of the Codex executable. PM rejects `XREFKIT_PM_RUNNER=responses` before dispatch even with an API key. Custom commands and Core's shared API remain available separately.
- Check the configured executable before dispatch. An unavailable CLI raises `OSError`. PM never falls back to the API or passes API credentials to the CLI.
- Keep standard and Skill document creation and review on `pm_codex` with one managed call per attempt. A malformed response allows one automatic retry (`MAX_RETURNS=1`). PM never automatically retries an uncertain outcome. Explicit retries retain their dispatch IDs and receipts.

## 0.1.15

- Open the Core progress monitor on the first task dispatched by each PM command. Set `XREFKIT_PM_OPEN_PROGRESS=0` for unattended execution.
- Show optional task owners and deadlines separately from planned dates. Requires Core 0.7.21 or later in the 0.7 series.

## 0.1.14

- Keep Codex CLI as the default runner and provide the `api` extra for direct Responses execution with Runtime 0.0.3 and Core 0.7.20.

## 0.1.13

- Use Codex CLI by default for PM text tasks. Allow explicit Responses API execution and existing custom hosts.

## 0.1.12

- Support on-demand PM execution and review of project goals and cycle results.
- Separate clarification result validation from initial analysis handling.
- Add three trial methods for artifact assessment, agreement topics and stakeholder handoff.
- Extend setup with time-bound authority and discovery with observable quality requirements.

## 0.1.11

- Derive stakeholder criteria from approved plans and verify current target evidence.

## 0.1.10

- Publish stable `domain_agreement_learning` with document readers, domain-scoped versioned agreement extraction, and a Brownfield Skill Run handoff.

## 0.1.9

- Generate project summaries from the initial request and requirements analysis. Preserve source references across clarification and plan revisions, and keep execution reports out of the summary.

## 0.1.7

- Pin public stable Brownfield design and test Skills at proposal time and verify their Core Run provenance before accepting a handoff.

## 0.1.6

- Add `xrefkit-pm confirm` for source-linked stakeholder feedback, approved
  task routes, and revision-bound replanning with human approval.
- Execute planned task stages with verified artifact handoffs and expose
  project-wide progress and observed AI task states.

## 0.1.5

- Define separate rules for planning, execution, and replanning. Track WBS
  hierarchy and dependencies, reuse applicable investigation results, and
  register and communicate task changes as they occur.
- Define bounded independent checks and downstream holds when required review
  coverage is unavailable.
- Assess benefits, future risks, and change options in decision coordination.
  Apply effective decisions to the current baseline and reuse matching
  notification records.

## 0.1.4

- Evaluate downstream start conditions and explain evidence gaps, actions, and dependencies in Issue reports.

## 0.1.3 — 2026-11-21

- Prepare a compact Issue view from the current Issue work record and verified
  Project Management and technical references. Resolve AI handoffs from current
  inputs and retain original Issue revisions for audit.
- Preserve manual text, historical links and platform history through verified
  archive and revision checks. Reconcile partial deliveries using readback of
  the Issue and its linked records.
- Keep the Issue's work-specific requirements and acceptance conditions readable
  in place. Reuse native Issue edit history without a separate Original file.

## 0.1.2 — 2026-11-21

- Explain project stage and status codes in reader-facing updates by naming
  the work, its current state and any pending decision.

## 0.1.1 — 2026-11-21

- Keep Project and Issue updates, progress reports, review results and approval
  requests focused on human decisions and material changes.
- Preserve evidence, prior Issue content and AI handoff sources through the
  existing persistence route. Keep review results, design approval and work
  authorization distinct.

## 0.1.0 — 2026-11-14

- Add separate structured Decision/Execution plans, deterministic calendar-aware
  CPM, remaining-work forecasts, Mermaid views and plan/baseline comparisons.
- Save immutable Revision/Snapshot source and chart files with linked history,
  reasons, requirement XIDs, evidence, judgment and approval; preserve baselines.
- Connect Brownfield requirement changes, investigation, method decisions and
  data-migration findings through validated impact notifications and explicit Holds.
- Extend the three existing coordinator responsibilities while preserving
  project/quality/transition authority.
- Promote all five Skills to trial on explicit user authority with durable
  authoring/readiness bootstrap evidence and separately bound packaged governance;
  actual project use remains unverified.

## 0.1.0a2

- Add PM coordination setup and PM decision support to the initial three Skills.
