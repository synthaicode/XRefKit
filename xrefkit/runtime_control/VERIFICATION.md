# Runtime control verification, 2026-12-20

The opt-in local path passed the offline checks below. Production activation, live Knowledge changes and release are outside this change. See the [operator runbook](README.md).

## Current settings and earlier results

Use `xrefkit help --json` to discover settings and `xrefkit help updates`
for the management boundary. The baseline below predates the
[standard Knowledge adapters](KNOWLEDGE_PORTS.md). The local integration
tests exercise Core storage, catalog activation with test credentials and
a fresh reader. They do not certify live deployment.

## Scope and baseline

Base main `1617629b7e53e3495f8d8ca68e66864b699d3a56`. Application and test run `0d910cc0`. Packaging follow-up `56a9285f`. Inspect the exact file list with `git diff --name-status 1617629b 56a9285f`. The integration wraps the PM runner seam. Existing unbound runners, external commands and direct MCP calls remain outside control. PM owns final acceptance, Desktop owns provider billing, and the common ledger tracks permits, reservations, incidents and evidence references.

| Path on the base | Availability | Change and remaining dependency |
| --- | --- | --- |
| PM process.py and process_blocks.py | Available | Reuse durable dispatch, validation and reconciliation through PMBridge. |
| task_runner.py and confirmation_interpreter.py | Partial | Bind create, review, planning and confirmation to managed calls explicitly. |
| DesktopDispatch, desktop_reconcile, launcher and stop watch | Partial | Keep original admission and billing. Bind external and physical attempts and expose lookup through the adapter. |
| Offline controller and budget | Partial | Extract pure rule functions. The common policy takes snapshots without importing the optional Runtime. |
| Progress observations and human reports | Partial | Separate host summary, incident outbox and supervised monitor entry point. Existing PM UI stays unchanged. |
| Standard MCP server and catalog | Available for existing reads | No new live reader or admin method installed. |
| K01 | Missing | Contribution returns require an existing run. Core needs durable internal discovery receipts and lookup. |
| K02 | Partial | PM domain agreement IDs exist. Shared identity resolution and authorized allocation still need Core. |
| K03 | Partial | Existing knowledge edits and governed overlays cover creation and review. Versioned staging, compare-and-apply and operation lookup still need Core. |
| K04 | Missing | A trusted validity reader and measured input manifest are required for omission. |
| K05 | Partial | Existing references do not establish atomic dependency and index generations. Require reverse lookup and coherent readback. |

No import of PR #351. The baseline K01–K05 tests used test-only adapters. A configuration with missing authority or unavailable dependencies cannot claim controlled execution for the affected operations. Leave omission and updates disabled outside a verified environment.

## Reproduce the results

Windows 11 build 26300, Python 3.12.9, SQLite 3.45.3, pytest 9.1.1. Use an isolated environment with the Core, Brownfield, PM and OpenAI Runtime test and build dependencies. Run from the repository root. The local verification used a dedicated dependency directory for reportlab, pdfplumber and openpyxl.

```powershell
$env:PYTHONPATH="$PWD;$PWD/packages/xrefkit-skills-project-management/src;$PWD/packages/xrefkit-openai-runtime/src;$PWD/packages/xrefkit-skills-brownfield/src"
python -B -m pytest -p no:cacheprovider -q tests/test_pm_runtime_bridge.py tests/test_runtime_host.py tests/test_runtime_control.py tests/test_runtime_control_integration.py packages/xrefkit-openai-runtime/tests packages/xrefkit-skills-project-management/tests --junitxml=final.xml --tb=short
```

At the tested revision the PM bridge tests were collected from the PM package directory. The command above uses their current location. The run passed 884 tests and 305 subtests in 339.33 seconds with zero failures or skips. The original JUnit file has SHA-256 `94f7810dcbc902107af6350f052853dae88d8dc7207280048226244a36713bcd`. It is retained locally. Each ID below selects the matching JUnit test names in the five runtime control, integration, host and bridge test files. To repeat a row, append `-k T01` with its ID to the command. All rows passed in this environment. The 186 distinct new cases include multi-ID checks, so rows overlap.

| ID | Passed | Verified behavior | Evidence boundary |
| --- | ---: | --- | --- |
| T01 | 25 | Crash after registration, send and result persistence. Recover once through both PM versions. | Real subprocess cuts, SQLite and PM. Scripted provider. |
| T02 | 1 | Replay duplicate and out-of-order events and expose gaps. | Local ledger and generated events. |
| T03 | 13 | Race two reservations against a shared cap, release unsent calls and settle delayed usage once. | Real SQLite connections. Simulated provider and price. |
| T04 | 10 | Keep the attempt cap across sessions and account separately for create, review and planning. | Local controller. Stubbed prompt execution. |
| T05 | 3 | Distinguish repeated proof from progress and stop stalled work. | Injected clock and events. |
| T06 | 36 | Require independent monitor proof and hold after lost health, persistence or authority. | Separate authenticated test handles and local pipes. Faults injected. No live service outage. |
| T07 | 5 | Escalate unacknowledged incidents and separate receipt from decision. | Scripted delivery and clock. |
| T08 | 7 | Keep late results and charges with the stopped generation. | Scripted cancellation and lookups. |
| T09 | 10 | Refuse insufficient metering before launch. | Injected capabilities. |
| T10 | 4 | Recover discovery delivery using the original observation ID. | Local process interruption. Scripted Core. |
| T11 | 11 | Require verified analysis evidence despite a no-storage claim. | Scripted artifact and discovery ports. |
| T12 | 7 | Require publication readback only when part of acceptance. | Scripted reader. PM rechecks products. |
| T13 | 12 | Resolve duplicate identities and reject unauthorized and foreign catalog writes. | Test catalog and principal bindings. |
| T14 | 11 | Preserve competing proposals and reject stale or mismatched reviews. | Test updater and approval fixtures. |
| T15 | 4 | Reconcile an unknown activation before any retry. | Scripted operation lookup and readback. |
| T16 | 14 | Project six reuse verdicts, contradictions and lookup failure. Observe without skipping. | Scripted K04 decisions and evidence. |
| T17 | 9 | Charge only investigated scope and require residual and boundary outputs. | Scripted Graph scope and token prices. |
| T18 | 6 | Re-evaluate affected dependencies while independent work continues. | Scripted reverse lookup and invalidation. |
| T19 | 1 | Hold publication on generation mismatch and verify after repair. | Scripted Graph, service, document and index versions. |
| T20 | 6 | Replace the executor with existing authority, reservations and observations intact. | Local reopen and replacement adapter doubles. |

## Regression and recovery evidence

- The original process, offline controller, budget and Desktop dispatch baseline passed 144 tests and 138 subtests. The expanded PM suite exposed four legacy prompt signature failures. Restoring the previous callable shape fixed them.
- Independent review identified five additional counterexamples. Eight negative variants failed before correction and the positive control passed. All nine passed after binding external IDs and settlement authority, retaining unknown outcomes, separating monitor proof and requiring residual investigation artifacts.
- The staged checks ran T01–T09, then T10–T12 and T16, then T13–T15 and T19, then T17–T20. The integration exercises two real PM journal versions and local Desktop billing with a scripted provider. The runbook smoke restored an online SQLite backup to a new file with matching monitor health. A separate Windows Python monitor exited after committing a probe. The first reservation succeeded, the controller could not refresh proof, and a new reservation after 3.25 seconds was held under a three-second lab freshness limit.
- The full run preceded a packaging-only change to runtime_build.py and its exact inventory test. The initial Runtime wheel lacked runtime_bridge.py. At `56a9285f`, `python -B -m pytest -p no:cacheprovider -q packages/xrefkit-openai-runtime/tests/test_runtime_distribution.py` passed all four checks, including source archive and rebuilt wheel. Ran `python -B -m build --wheel --no-isolation` per package in a clean Git export and verified Core host.py and both package bridges in the three wheels. No package was published.

- The published PM compatibility run exposed that released PM wheels lack the new bridge module. Moved the 23 new PM bridge cases to the repository suite and updated two fixture paths. All 186 runtime control and integration cases passed again, with no skips. The existing published package tests are unchanged. Reference validation reported zero issues.

## Unverified before deployment

Windows cross-account ACLs, inherited handle confinement, credential isolation, unattended service survival and whole-host loss detection require deployment tests. OS pipes, subprocess termination and SQLite were exercised locally. Live model execution and charges, live MCP and K01–K05, independent real Host verification, human approvals and actual notification receipt were not exercised. Provider, approval, delivery and Knowledge effects were simulated. The tests establish no production savings or whole-system enforcement. Operators must provision thresholds, responsibility and escalation contacts, retention and recovery policy before enablement.
