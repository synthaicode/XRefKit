# Changelog

## 0.8.0 (local candidate)

- Move the source-only XDDP Design Skill into `xrefkit.skills.brownfield`.
  Preserve `xddp.design.change_design`, its XIDs and relative asset paths.
  Keep the 26 XDDP cases under `evaluation/xddp/manifest.yaml` alongside
  the existing Brownfield evaluation.

- Existing PM agreement commands use Brownfield through `xrefkit-skills-project-management[documents]`. PM handles `--codex`.

- Brownfield now owns stable `domain_agreement_learning` as its sixth native Skill and requires Core `>=0.8.0,<0.9.0`. Use `xrefkit-brownfield-agreements` without PM for `inspect-artifacts`, `extract-agreements` with a local `--host`, `list-agreements` and `show-agreement`.
- Preserve Skill XID `9C85E6DA37F1`, stable governance and existing agreement IDs, content hashes and evidence. PM 0.1.15 and Brownfield 0.4.1 remain historical standalone installed-package test targets.

- Update the optional `project-management` extra to require `xrefkit-skills-project-management>=0.8.0,<0.9.0`. Brownfield still works without the extra.

## 0.4.1

- Supply stage-specific evaluation methods and carry change-impact evidence into checklist revisions.

## 0.4.0

- Publish the standalone test_flow Skill and promote design_flow and test_flow to stable.

## 0.3.2

- Record evidence-backed design findings and route unresolved findings to Project Management.

## 0.3.1 — 2026-11-20

- Connect reporting conclusions to the requested purpose, confirmed conditions
  and supporting details while preserving task-owned output formats.
- Inventory source conditions before drafting and check their decision-relevant
  effects in both directions against the finished report.
- Preserve exact named targets and each target's actions and conditions when
  grouping documents, data or other scope members.
- Keep existing evidence, uncertainty, human-decision and maturity boundaries.

## 0.3.0 — 2026-11-14

- Compare explicit requirement-understanding revisions, including removal,
  evidence, approval and artifact-version changes with their reason and basis.
- Analyze declared Knowledge Requirements and derive proposed investigation or
  verification activities from supplied methods, evidence targets and owners.
  Missing planning inputs remain gaps; no duration or approval is invented.
- Return requirement-to-artifact traceability and the receiver-owned
  `brownfield.change_impact/v1` notification for Project Management impact analysis.
- Provide the standard report sections `要求事項`, `確認事項`, `進め方`, preserving
  status, evidence, open items and handoff content inside them.
- Save immutable technical-analysis revision bundles with idempotent exact retries;
  leave schedule history, CPM and Mermaid generation to Project Management.
- Add an optional Project Management integration extra. Existing four native
  Skills retain their trial governance; distribution does not promote maturity.

## 0.2.0

- Added four individually governed trial Skills alongside the existing workflow.
