<!-- xid: 3B765C880DD2 -->
<a id="xid-3B765C880DD2"></a>

# Gateway review dispatch

Desktop intake uses the UserPromptSubmit hook and the pm_gateway MCP server
together. The parent selects one action by intent. Wording and line endings
can vary. A review evaluation has exactly two string fields.

| Evaluation | Responsible Skill | Fixed review |
| --- | --- | --- |
| `{"classification":"PM_REQUIRED","action":"review_collection"}` | test_flow | T10 collection audit |
| `{"classification":"PM_REQUIRED","action":"review_design"}` | design_flow | D design review with Podman or an approved workspace |

For quotations, negations and status questions use `ANSWER_ONLY / none`.
For ambiguous or compound requests use `CLARIFY / none` and ask for clarification.
Neither creates a review. The strict standalone selector supports old `review`
and T10-only `t10` decisions and detects conflicting routes. It does not
choose intent for the parent. Replay preserves the original decision.

## Opt in on an isolated host

1. Pin a trusted checkout and interpreter with the MCP SDK, XRefKit and the
   required PM packages available. Keep them outside caller control. Use a
   separate isolated review workspace. Provision an absolute local `HOME_DIR`
   outside both trees with owner-only permissions (0700 on POSIX, restricted
   ACL on Windows). Exclude links, redirects, shared files and worker writes.
   Keep the Gateway ledger, PM state, journal and runner state private and durable.
2. Before cutover, pause submissions, stop the old monitor, consumers and
   `judgment_pm` server, and disable their registrations. Preserve their records.
   Reconcile pending and in-flight jobs with PM assignments, runner evidence and
   published results. Resolve uncertain claims manually. Never rescan chat
   archives, import prompts as new turns or fall back to another executor.
3. In the isolated Desktop profile only, substitute absolute paths for the
   placeholders below. Register the first command for UserPromptSubmit with
   the original JSON event on stdin and hook JSON on stdout. Pass the returned
   additional context to the parent. Register the second as the sole PM MCP
   stdio server. PreModelRequest can use the hook command for telemetry only.

   ```text
   PYTHON -I -B -X utf8 CHECKOUT/tools/pm_gateway.py HOME_DIR hook
   PYTHON -I -B -X utf8 CHECKOUT/tools/pm_gateway.py HOME_DIR
   ```

4. Require the host to authenticate parent identity and prevent callers from
   overriding metadata. Match hook `session_id` and `turn_id` to MCP `threadId`
   and `turnId`. Preserve the canonical session UUID, opaque turn and nonblank
   prompt exactly, including newlines. The parent calls `evaluate_pm` once before
   answering or working. Missing context, identity conflicts or digest failures
   must stop processing. Keep `.pm_gateway.sqlite3` across restarts.
5. For case creation and continuation, provision private UTF-8 `policy.json`
   with `repo` set to the absolute isolated Git checkout, `revision` to the full
   lowercase commit SHA and `access` initially empty (`{}`). Preserve `.chat`.
   Update grants atomically. Only the Gateway invokes the internal
   `pm_chat_mcp.py --worker` for `new` and `continue`.

A review returns `awaiting_authorization` with run, skill and view. Replay
returns the original receipt after checking the submission, stored decision,
route and event. It does not report execution status or authorize work.
The internal authorizing transition is unavailable for external replay.

## Run the repository management host

Provision the same private home, `policy.json` and trusted local Git root for
all actions. Keep HEAD at the approved revision. Place standing rules in
`pm/rules.txt` under a private `pm` directory. Retain `.management.sqlite3`,
`runner`, `pm/work` and `outputs` across restarts. Use one management host.

Before submission, record `SELECT coalesce(max(rowid),0) FROM turns` in
`.pm_gateway.sqlite3` as the exclusive waterline. Never renumber turns.
Atomically replace private UTF-8 `management.json` with `{"grants":[]}` or
populate that list with objects containing exactly these fields.

| Field | Operator value |
| --- | --- |
| `id`, `session` | Unique single-use UUID and authenticated session UUID |
| `after`, `action` | Recorded waterline and one of `review_collection`, `review_design`, `new`, `continue` |
| `case` | Selected case UUID for continue, empty string otherwise |
| `project` | Stable logical token such as `example`, mapped to the native opening run |
| `repo`, `revision` | Absolute Git root and full lowercase commit SHA matching policy |
| `rules_sha256`, `expires`, `enabled` | Lowercase rules byte digest, Unix seconds and boolean |
| `plan` | One approved plan below |
| `turn`, `prompt_sha256` | Required only for new and continue. Opaque turn and SHA-256 of the exact original UTF-8 bytes |

Preauthorize only the next matching review. Use `{}` for T10. D requires
`files` mapping requirements, plan, policy, structure, design and xddp to
`{"path":"role.md","sha256":"..."}` pins. For Podman supply `options` containing `model`,
`root`, `probe` set to false, and absolute `auth` and `cli_dir` paths for the
verified live Podman deployment. Keep credentials out of grants.

For case work, wait for the routed receipt and independently verify intent
before publishing the grant with the two extra fields. Preserve the original
waterline. Retain cross-session selection rights in `policy.json`. Use one plan.

```json
{"kind":"inspect","path":"README.md","sha256":"..."}
{"kind":"investigate","files":{"README.md":"...","tools/a.py":"..."},"symbol":"foo"}
{"kind":"create","path":"memo.md","text":"approved text"}
{"kind":"test","tests":["tests/test_x.py::test_x"]}
{"kind":"edit_test","tests":["tests/test_x.py::test_x"],"path":"sample.py","sha256":"...","before":"one","after":"two"}
```

Replace each digest placeholder with the lowercase SHA-256 of the tracked
Git blob contents at the approved revision. `inspect` returns the first
2,000 decoded UTF-8 characters of that blob in `preview`, preserving newlines.

For `investigate`, approve the exact file selection on a routed `new` or
`continue` turn. Select 1–12 distinct repository-relative regular files
ending in `.md`, `.py`, `.html` or `.toml`. Each must also exist without
links in the worktree. Both versions must fit within 1 MiB each. Use an
ASCII identifier for `symbol` or `""` to skip searching. No template or
command is accepted. The worker reads current UTF-8 text without importing
or running selected code.

Evidence records the approved `revision` and a `files` list. Each entry
includes its `path`, committed Git object ID (`blob`), current byte `sha256`,
`changed` relative to the blob, and total `lines`. The worktree `outline`
lists up to 60 `[line, name]` pairs for Python top-level functions, classes
and their methods, Markdown or HTML headings, or TOML sections. `omitted`
counts remaining entries. Whole-word, case-sensitive matches count once
per line in `matched_lines`. The first 120 matching line numbers appear in
`line_numbers`, with the rest counted in `omitted_matches`. Keep the selected
snapshot stable through publication and lookup. Drift causes a hold.

Creation requires literal path and text in the
request and an absent destination under `outputs`. Test execution uses a
disposable checkout. Both pytest routes execute trusted project code.
Enforce isolation from secrets, private state, source writes and network at
the host boundary. A temporary checkout and filtered environment alone
cannot enforce that boundary.

```text
PYTHON -I -B -X utf8 CHECKOUT/tools/pm_gateway_manager.py HOME_DIR once
PYTHON -I -B -X utf8 CHECKOUT/tools/pm_gateway_manager.py HOME_DIR serve
PYTHON -I -B -X utf8 CHECKOUT/tools/pm_gateway_manager.py HOME_DIR stop
PYTHON -I -B -X utf8 CHECKOUT/tools/pm_gateway_manager.py HOME_DIR status RUN
PYTHON -I -B -X utf8 CHECKOUT/tools/pm_gateway_manager.py HOME_DIR result GRANT_UUID
```

After `serve`, pass the original grant's `id` to `result` to retrieve the
same JSON as `status RUN`. The host finds the run in its private journal.
No database query by the operator is needed. An unclaimed or unknown grant
returns `null`. Lookup cannot start work or redirect a claim. Keep previews
and investigation evidence private.

Python callers use `once(home)`, `serve(home, stop_event)`,
`result(home, identifier)` and `status(home, run)`. Once returns new summaries. Status rechecks current
authority and evidence. Keep grants available while results are needed.
Disable a grant to revoke it. Stop ends polling after current work.
Reconcile holds and interrupted claims manually. Never reuse a grant ID.

## Select isolation for D and T01–T09

The operator freezes `isolation` alongside `plan` in a formal order. For
managed D place it inside the grant's `plan` alongside `files` and `options`.
The manager copies it to the order. Keep the existing material, revision,
artifact stage, checklist, expiry and authorization checks. For a trusted
workspace-only D smoke run, use this grant plan with real tracked paths and
replace each placeholder with its file's approved Git blob SHA-256.

```json
{
  "files": {
    "requirements": {"path":"requirements.md","sha256":"..."},
    "plan": {"path":"plan.md","sha256":"..."},
    "policy": {"path":"policy.md","sha256":"..."},
    "structure": {"path":"structure.md","sha256":"..."},
    "design": {"path":"design.md","sha256":"..."},
    "xddp": {"path":"xddp.md","sha256":"..."}
  },
  "options": null,
  "isolation": {"role":"reviewer","requires":["workspace"],"method":"workspace"}
}
```

Place this separate UTF-8 JSON in private `HOME_DIR/isolation.json`. Adjust
both absolute paths for the host. Keep this file, the interpreter and the
worker under operator control, outside the checkout and unavailable for AI
edits. Never take host settings, observations or command arguments from a
prompt, grant plan or worker output. L1 needs no Podman, CLI or credentials.

```json
{
  "allowed": ["workspace"],
  "priority": ["workspace"],
  "method": "auto",
  "workspace_command": ["/usr/bin/python3", "-I", "/opt/review/smoke.py"],
  "workspace_timeout": 1200
}
```

For a disposable D smoke exercise, install this local `smoke.py`. It emits
an explicit unknown for every condition. Expect a managed hold and a formal
`unknown` candidate. Replace it with a trusted reviewer for actual findings.

```python
import json
from pathlib import Path

request = json.loads(Path("request.json").read_bytes())
assert request["view"] == "D"
path, lines = next(iter(request["files"].items()))
line = next(i for i, text in enumerate(lines, 1) if text.strip())
checks = [dict(id=key, status="unknown", path=path, line=line, reason="動作確認のため未審査")
          for key in request["conditions"]]
Path("output/result.json").write_text(json.dumps(dict(op="finish", checks=checks)),
                                      encoding="utf-8")
```

For direct use with an approved order and a trusted host dictionary:

```python
from tools.pm_runner_entry import execute

result = execute(state, order, root, authorize=check, environment=host)
print(result["isolation"])
```

Use a safe role token such as `audit_2`. Supply a nonempty list of distinct
requirements. Only `["workspace"]` allows L1. The warning appears on stderr
before launch and in evidence: **最低限の作業領域分離。領域外へのアクセス制限なし**.
L1 separates files for trusted work. The process retains host permissions,
environment, network and potential access to credentials, source and other
workspaces. A pass is a review candidate and provides no independent approval.

The command runs without a shell in a fresh private directory containing
`input/` with only approved copies, `request.json` with the fixed prompt,
`work/` for scratch data and empty `output/`. Write one UTF-8 finish object
to `output/result.json` within 65536 bytes. Cite nonblank lines from the
prompt (only the tests file for T views). Leave the directories in place,
finish all child work and exit zero. The positive timeout defaults to 1200
seconds. Use separate private state directories for concurrent roles.

For automatic choice set the plan method to `auto` and set both host lists
to `["workspace","podman"]`, ordered as desired in `priority`. Provide
Podman options for that candidate. The optional host method defaults to
`auto`. A specific method on either side pins the selection. Conflicts,
disallowed pins and missing or unverified requirements hold the run.
Auto stops at the first allowed verified match. No fallback occurs after
selection. Change requirements through plan revision and approval with a new
attempt ID. The pure `tools.pm_isolation.select(policy, environment, observations)`
accepts hypothetical per-method condition maps. Only literal true confirms
a requirement. The live runner obtains its own facts.

### Deployment inventory and recovery

- Without `isolation`, live formal reviews still require Podman regardless
  of host settings. Offline `invoke=` remains injected and T10 deterministic.
  Neither accepts live isolation policy. Legacy PM routes are unchanged.
- `pm_fixed_review._live` checks deployment identity, CLI and auth.
  `pm_review_podman` checks rootless operation and inspects the exact mounts
  before starting. It provides a fresh workspace, read-only staged sources
  (`source_readonly`) and excludes executor directories (`executor_hidden`).
  Keep trusted CLI and credential mounts separate from executor material.
  Live networking remains enabled. Neither backend provides `no_network`
  or `guest_os`. Only workspace and Podman are implemented.
- `pm_formal_runner` retains Podman step, retry, exit and cleanup proof.
  `pm_review_cleanup` still reconciles outstanding leases before dispatch.
  The runner journal stores role, requirements, candidates, reasons, selection,
  warning, attempt, revision, version, exit, collection and cleanup. L1 uses
  `live-workspace`. The manager reports isolation on completion and hold.
  Replay checks stored evidence hashes. An unknown exit blocks the slot.
  Reconcile retained workspaces and interrupted attempts manually before reuse.

## Podman credentials and crash recovery

Use the verified Linux deployment (UID 1003, local rootless Podman), a
trusted private runner directory on persistent local storage with flock
support, and private directories under /dev/shm. Use the same user, Podman
store and absolute state path across restarts. Keep other processes from
changing these directories. The Gateway uses `home / "runner"`.

For a provisioned source, supply an absolute path to a nonempty, single-link
regular file owned by the runner, mode 0400 or 0600, in its own owner-only
directory under /dev/shm. The operator retains the original and is responsible
for removing it. Each formal live step mounts only a fresh 0400 copy read-only.
Probes, injected reviews and standalone adapter calls have no managed lease.

For direct staging, feed binary stdin from a trusted pipe ending at EOF.
Both staging and copying accept up to 1 MiB. Keep bytes out of commands,
environment variables, grants, logs and evidence. For example, in a trusted
operator process with the existing approval integration available:

```python
import sys
from tools import pm_gateway_manager, pm_review_cleanup

state = home / "runner"
with pm_review_cleanup.temporary_source(state, sys.stdin.buffer) as auth:
    # The operator supplies this callback and independently approves the path.
    publish_approved_grant(auth_path=str(auth))
    summaries = pm_gateway_manager.once(home)
```

Run the manager or authorized formal dispatch synchronously on the same
thread inside the context. For direct dispatch use the yielded Path as
`options.auth`. A separate poller cannot borrow this lock. The path expires
on exit. Later checks that require the original path can return a hold.
Use a provisioned source when ongoing path validation is required.

The private `.review-cleanup` directory tracks the staged source and step
copy separately before any secret bytes are written. After SIGKILL, run
`once` or restart `serve` even if no grants remain. Opening the formal
runner store also retries cleanup. An outstanding create inherits the lock.
Recovery checks the generated exact name, ownership label and recorded ID
when available, then removes only the inspected full ID. It never prunes.
Unlinking a copy cannot revoke access through a running container's mount.

Busy or unresolved cleanup blocks new dispatch. An empty poll alone does
not prove cleanup. Check `pm_review_cleanup.recover(state)` while idle.
If it returns false, wait for active work, verify storage and Podman access,
and reconcile any changed file, label or ID against private evidence before
retrying. Preserve unresolved intents. Investigate possible credential
exposure and rotate through the operator's credential provider if needed.
Cleanup cannot restore lost evidence, release a PM hold, approve a result
or replay a claim. It covers only these two intents in this state directory.

## Integrate a custom review host

Supply these callbacks in operator code outside the model and MCP surface.
Use one stable absolute journal path across polls, processes and restarts,
separate from the Gateway ledger. Use a threading event for shutdown.

```python
from tools.pm_gateway_auto import serve

serve(home, home / "jobs.sqlite3", policy=policy, prepare=prepare,
      permission=permission, transport=transport, stop=stop)
```

- `policy(sid, turn, body, response)` checks the exact original body and
  receipt against independent approval for this session, turn, run, route,
  project and scope. Reject misclassification, changed text and revoked grants.
  A model decision or a matching digest alone supplies no authority.
- `prepare(sid, turn, body, response)` returns exactly `ticket`, `order`,
  `state` and `workspace`. Obtain a live PM assignment for the receipt run,
  project and dispatch. Use absolute Path objects for separate private runner
  state and staged input. Pin the approved revision and materials in a
  pm_runner_entry order with future `expires_at`, matching project and view,
  and `plan.attempt_id` equal to `"audit-" + response["run"]`.
- `permission(sid, turn, ticket, skill, view, order)` independently matches
  the live assignment and full frozen order to the same approved scope and
  material pins. Recheck current rights at claim, execution and publication.
  Keep approval separate from mutable preparation data. Both checks must
  return literal `True`. Direct semantic `pm_gateway_runner.run` also requires
  `policy=` and `permission=` after `issue` binds the ticket.
- Use `transport=None` for the local entry or provide a trusted adapter that
  preserves its order validation, single-use state and authorization callback
  before execution and publication. Supply live D settings only on the trusted
  host. T10 collection can execute project code. Isolate it from authority
  files and use trusted inputs.

## Validation, recovery and rollback

Before enabling polling, have the coordinator run
`pwsh -File tests/Invoke-PmGateway.ps1 -Python PYTHON` from the checkout.
Use `-AllPm` for the broader PM suite. Verify metadata delivery and denial
with a disposable profile, then enable one approved pilot. Offline checks
cannot certify Desktop metadata authenticity, host ACLs, live grants or
Podman isolation. A fixed review covers only its view. A pass does not
grant human acceptance.

On failure, stop new submissions and signal the poller to stop. Preserve the
journal, ledger, orders and PM evidence. Reconcile claimed, assigned, running,
held and lost-response jobs before any reissue. Check verdicts separately
from `done`. Never clear claims to force a retry. Disable the hook and MCP
registration together, restore the previous pinned profile while paused,
verify state compatibility and resume only one intake after reconciliation.
