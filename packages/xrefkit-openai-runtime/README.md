# XRefKit OpenAI Runtime

This optional package provides synchronous Responses API access for XRefKit
Core and Project Management, and the Desktop background execution host.
Codex CLI remains the default PM runner. Install
`xrefkit-skills-project-management[api]` for the API option. Set
`OPENAI_API_KEY` outside the project and explicitly select
`XREFKIT_PM_RUNNER=responses` to send approved tasks to OpenAI.
Unset `XREFKIT_PM_RUNNER` to restore the default.

## Managed Core Runtime acquisition

The optional package exposes `xrefkit-openai-runtime-core`. Installing or
importing it and displaying its help require no Core lookup. Invoke this
entry point when a caller needs a compatible Core Runtime.

```text
xrefkit-openai-runtime-core --lock PATH --local-python INTERPRETER
xrefkit-openai-runtime-core --lock PATH --offline --wheelhouse DIRECTORY -- workflow --help
xrefkit-openai-runtime-core --lock PATH --offline --refresh
```

Supply a reviewed, target-specific JSON lock as a trusted deployment input.
Set `schema` to `1`, and set `target` to the Python implementation, exact
Python version and `sysconfig.get_platform()` joined with hyphens (for example
`cpython-3.12.9-win-amd64`). The `packages` object maps normalized package names
to objects with a pinned `version` and a nonempty `sha256` list of approved
wheel hashes. Include `xrefkit` and its entire target-specific dependency
closure. Managed setup requires a Python installation with venv and ensurepip (pip 22.3 or newer).

An explicit local interpreter must pass the target, Core version and
interface checks. Managed resolution otherwise uses the cache, a supplied
local wheelhouse, or the PyPI index. A wheelhouse disables index access.
`--offline` allows resolution from verified local inputs only. These flags
govern acquisition. A Core command passed after `--` retains its own behavior
and exit status.

With no Core command, the CLI emits a JSON resolution record that includes
the selected interpreter, source, Core version, binding schema revision,
Python target and lock digest.
Managed records also include wheel digests and environment generation.
Retain this record when pinning the interpreter for a run.

The cache is per-user by default. Use a trusted local filesystem and keep
the cache, lock and wheelhouse under the caller's control. A changed lock
selects a different entry. Invalid environments are rebuilt from verified
wheels when available. `--refresh` creates a new environment generation.
Old and incomplete generations are retained so an already-resolved
interpreter stays usable. Remove them only after confirming that no run
uses the cache.

## Installed Windows commands

The wheel contains the approved Windows x64 / CPython 3.12.9 lock for
Core 0.7.13 and the SHA-256-pinned startup contract.

- Run `xrefkit-openai-runtime-core` to acquire the bundled Core lock from
  PyPI. Use `--offline --wheelhouse PATH` to seed the same cache locally.
- Run `xrefkit-openai-runtime-desktop --rollback` to block new executions in the
  current Windows profile. Saved results and the purpose ledger remain available.
  After approval to resume, run `xrefkit-openai-runtime-desktop --enable` to
  allow admission again. Each command takes no other arguments and makes no
  provider request. API settings and purpose limits still apply to subsequent work.
- For work assigned in a local Desktop turn, Codex runs
  `xrefkit-openai-runtime-desktop --turn-id TURN --run-assignment KEY --request-input PATH`.
  The launcher verifies the originating turn, uses the bundled Core contract,
  and reads the user's API configuration and purpose budget before submission.
- The default per-user Core cache is
  `%LOCALAPPDATA%\xrefkit-openai-runtime\Cache`. Desktop admission state
  is stored at `%LOCALAPPDATA%\XRefKit\desktop-api-host.sqlite`.

### Codex assignments on Windows

Install the wheel and run `xrefkit-openai-runtime-setup WORKSPACE` once to place the bundled assignment skill in the workspace's Codex skill directory. Open that workspace in Desktop. Codex invokes the launcher for assigned work using a stable key, the scoped input, the originating turn and an existing Core reference when applicable. Setup can be repeated and preserves an existing locally modified skill.

On successful Core verification, the launcher emits one `core_runtime_ready` event with the Core version and source, Python target, Binding schema version, lock digest, startup XID and startup digest. The host reads the next event without replying to this informational event. A subsequent admission or result event identifies the outcome of the assignment.

| Startup hold reason | What to check |
| --- | --- |
| `core_startup_contract_mismatch` | Verify the inherited startup reference and the installed contract against the release pin. |
| `core_local_incompatible` | Check the explicitly selected Core interpreter against the Windows version and Binding requirements. |
| `core_offline_cache_miss` | Supply the reviewed local wheelhouse or seed the cache for this lock. |
| `core_acquisition_stopped` | After a new assignment is authorized, reuse the same cache to resume from verified artifacts. |
| `core_integrity_mismatch` | Check the installed lock and supplied wheel hashes against the release. |
| `core_workflow_unconfirmed` | Check the existing Core run, work item, Binding and scope. |
| `core_startup_unavailable` | Check the installation, file access and availability of dependencies. |

The Windows user profile directory is `%LOCALAPPDATA%\XRefKit`. The `api.json` file accepts the single Boolean field `enabled`. Missing settings or a disabled API prevent submission. The separate `desktop-purpose.json` contains operator-approved values for one purpose. Configure the following fields from that purpose's authorization and the published limits and pricing of the model used by Codex.

| Field | Meaning |
| --- | --- |
| project, purpose | Dedicated OpenAI project ID and stable budget ledger key for this purpose |
| budget_microusd | Cumulative budget in millionths of a US dollar |
| model | Model covered by this tariff. The launcher's effective model comes from the originating Codex turn and must match. |
| max_input_tokens | Purpose-specific input bound. After reservation, the Runtime counts the exact model and input with the Responses input-token endpoint and checks the bound before generation. |
| max_output_tokens | Approved output bound sent with the request |
| input_nanousd_per_token, output_nanousd_per_token | Standard text rates in billionths of a dollar per token |
| standard_input_threshold | Largest input covered by the base tariff. Longer inputs retain the reservation pending reconciliation. |
| input_ceiling_nanousd_per_token, output_ceiling_nanousd_per_token | Highest applicable rates across the authorized context range and cache pricing, used for the reservation. |
| max_lookups, cancel_seconds | Maximum automatic status lookups per execution and seconds from first authorization through which a matching Stop may cancel the original response |

The launcher retains the purpose terms with the original execution. Retries preserve the original reservation, lookup count and deadline. Supply the credential through OPENAI_API_KEY. Every submit, retrieve and cancel reply must include a nonblank model string matching the original model exactly. A mismatch keeps the response ID for reconciliation and blocks settlement and delivery. Legacy text without model proof stays unavailable until a verified reply supplies fresh text. Existing charges remain unchanged.

Missing usage, cached-input usage without an approved rate, an unrecognized service tier, and amounts above the reservation require reconciliation. Verified output remains available under the usual delivery and Stop recovery rules while pricing is unresolved. The recorded cost is a usage estimate. To claim a saved result in its active original turn, use `--deliver-saved-result EXECUTION --turn-id TURN` and complete the host receipt exchange. A lost acknowledgement leaves the saved result pending.
