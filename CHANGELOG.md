# Changelog

## 0.8.0 (local candidate)

- Keep deterministic agreement XID generation shared in `xrefkit.knowledge_ports.knowledge_xid`. Brownfield uses the same namespace and key encoding as earlier PM versions.

## 0.7.21

- Open Plans by default and show compact task states in portrait mode. Inspect blocked work and pending decisions from the progress summary.
- Add a local read-only plan monitor for PM dispatch and unify the management console, including side-by-side quality corrections.

## 0.7.20

- Delegate synchronous Responses requests to the optional OpenAI Runtime. Install `xrefkit[api]` for direct access.

## 0.7.13

- Add engineering decision checks, scoped decision handoffs, and offline host execution evidence.

## 0.7.12 (2026-11-15)

- Add Quality Issue metadata to existing Skill observation contributions, with
  explicit correction evidence, client transfer permission checks, preserved
  unknowns, report relationships, and signed human decision history.
- Integrate Quality Issues, Governance, Runtime Diagnostics, and Quality
  Evaluation in the Python Management Console. Existing diagnostics and
  `/api/runs` remain available; contribution review/adoption reuse their existing
  human approval and governance gates.
- Provide a client correction-callback adapter; host conversation access,
  redaction, and production approval identity integration remain host-owned.
- Retain the Next.js dashboard pending actual-use and migration confirmation.

## 0.7.2

- Preserve exact UTF-8 receipt and adoption bytes, including CRLF, with strict
  hash and byte-count validation.
- Preserve literal Windows paths in workflow quality reports.
- Automatically record bounded Skill Run operation facts and stable-key receipts
  in the existing Run log; add a read-only observation summary. No measurement
  LLM calls or MCP round trips are added. Semantic effects and unavailable usage
  remain unknown; declared check results are not inferred test executions.

## 0.7.0

- Guide migration from the new connected AI: inspect client-local legacy Skills,
  shared Python tools, tests and dependency files without executing them; prepare
  selected resources and concrete work items in the existing Workflow runtime.
- Generate static test preparation scaffolds while preserving missing behavioral
  expectations as unknown. Observed legacy outputs remain distinct from
  business-approved expected results; unavailable checks never count as passing.
- Transfer prepared assets through existing contribution upload, review and human
  adoption. Register only the exact adopted bundle, retaining converted Skill
  readiness and explicit client verification requirements.
- Associate registered Skills with shared resource manifests, pinned metadata and
  file hashes. Fetch resources over HTTP MCP into a verified local version cache
  while preserving relative paths. Python runs on the client; the server does
  not execute migrated code or install its dependencies.
- Reject unsafe resource paths, changed adopted bytes and damaged caches; retain
  preparation progress and migration failures for explicit recovery.
- Document the package-first HTTP workflow, test-safety boundary, registration,
  client execution and separate evidence required for completion.

Compatibility requires the official Skill dependency-admission updates:
Brownfield 0.1.6, CSharp 0.1.2 and Batch Regression 0.4.4. Core release gates check
the exact Core wheel against both published and candidate Skills. XDDP remains
an unpublished candidate. Real legacy environments still require their own
dependency, safe-execution and business-expectation verification.

## 0.6.2

- Preserve the released 0.6.1 runtime, including MCP contribution and maturity
  review, instruction gateway, guided legacy migration, setup, and Attention Pet.
- Adopt 62 audited canonical repository Skill definitions, retaining original
  source obligations, declared runtime-policy provenance, legacy invocation/XID
  aliases, explicit missing-input refusal, and draft refusal. External split/YAML
  Skill APIs remain supported; new runtime records retain Workflow ownership.
- Return the selected canonical definition's actual raw content with stable
  conditional retrieval and collision/freshness checks.
- Split source-analysis criteria into a stable common router and 11 coherent
  on-demand fragments. Preserve all original source lines and consumer obligations;
  no similarity-based knowledge merge or deletion occurs.
- Require reviewable ontology assessment during material knowledge authoring,
  with bounded structural evidence validation that does not certify semantic truth.
- Use task-owned report shapes and supplementary readability guidance inspired
  by ASD-STE100. Preserve task-specific detail and evidence; no fixed heading
  sequence or ASD compliance guarantee is imposed. Machine Run Logs are unchanged.
- Gate Core releases on the exact wheel with separately verified published and
  repository candidate official Skills, executed regressions, and combined installs.
  XDDP remains an unpublished candidate and is not released by this Core update.

Compatibility: 0.6.2 stays within the public Brownfield0.1.5, Csharp0.1.1, and
Batch regression0.4.3 distribution ranges. Dependency admission is not a passing
compatibility claim; the release requires the exact-wheel checks and CI to pass.
Repository source adoption is scoped to this repository's explicit manifest and
does not silently migrate third-party repositories or promote Skill maturity.
