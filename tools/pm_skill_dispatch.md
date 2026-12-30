<!-- xid: 3B765C880DD2 -->
<a id="xid-3B765C880DD2"></a>

# Gateway review dispatch

Desktop intake uses the UserPromptSubmit hook and the pm_gateway MCP server
together. The parent selects one action by intent. Wording and line endings
can vary. A review evaluation has exactly two string fields.

| Evaluation | Responsible Skill | Fixed review |
| --- | --- | --- |
| `{"classification":"PM_REQUIRED","action":"review_collection"}` | test_flow | T10 collection audit |
| `{"classification":"PM_REQUIRED","action":"review_design"}` | design_flow | D design review with live Podman |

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

## Connect a trusted management process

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
