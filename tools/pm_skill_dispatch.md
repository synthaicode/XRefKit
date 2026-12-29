<!-- xid: 3B765C880DD2 -->
<a id="xid-3B765C880DD2"></a>

# Isolated Desktop delegation

This opt-in library connects a trusted operator's Desktop record feed to two
fixed v9.11 review paths. It installs no hooks, profiles, service or MCP
configuration. Use a disposable PM root with pinned synthetic progress rules.
Never treat the lab's synthetic requester records as production approval.

| Direct request | Responsible Skill | Formal runner |
| --- | --- | --- |
| 作業依頼：設計書を審査してください。 | design_flow | pm_fixed_review D, live Podman |
| 作業依頼：テストの収集漏れを確認してください。 | test_flow | pm_fixed_review T10, local collection audit |

The selector recognizes a small Japanese grammar with explicit synonyms and
an optional receipt-only instruction. It makes no general language inference.
No match means no delegation. A registered assignment can remain pending
operator review. A Skill ID identifies the responsible review contract.
Running a fixed check does not perform every stage of the parent Skill.

## One execution path for Desktop

A standalone request such as `T10を実行してください。`, `Run T10` or
`Run T10 now` follows the same path as the collection request above.
The host pairs the authenticated conversation and turn with one persistent
intake record. Use one supervisor database per feed. All hosts that claim
work must share that database. Keep it across restarts.

The supervisor registers the assignment. The trusted host calls
`pm_skill_dispatch.dispatch`, which claims the run before launching the
formal runner. The model cannot create an additional attempt by calling a
second Desktop tool. Keep the Desktop Hook disabled.

When using the optional `judgment_pm` server, set its private home to LAB.
Its new and continue actions handle case selection. A t10 call without case
or scope observes only the matching recorded T10 turn. A denial may mean the
record is not yet visible. Never fall back to a direct run. Explicit legacy
case IDs cannot be mapped implicitly to a newly registered project.
The old gateway and its subprocess also refuse direct execution.

The standalone Python API in pm_chat retains its own grant-based audit
for offline callers. Do not register it as a Desktop tool or invoke it
alongside the supervisor for the same work. Separate databases cannot
provide a shared execution claim.

## Host integration

The operator supplies separate private directories for the lab and the input
stream, a permitted Desktop workspace, the hash of lab/pm/rules.txt, and a
trusted material and order provider. Run these processes with the PM package
and the repository on the Python import path.

    python -m tools.pm_record_intake supervise LAB WORKSPACE SESSIONS RULES_SHA256
    python -m tools.pm_record_intake mcp LAB WORKSPACE SESSIONS

Use stdio for the second process. Its start_work(session, turn) reads status
after scanning. The supervisor can register work without any model tool call.
Supply only authorized local JSONL streams under SESSIONS. Never point this
at an entire personal session archive. On Windows verify actual file identity
and workspace membership after normalizing extended drive paths. Preserve
session metadata, direct composer turn attribution, context and input bytes.
An operator must exclude historical work before enabling the feed.

After registration the host dispatches assigned turns. The arguments below
are trusted host inputs. Do not derive paths, permissions, transports,
credentials, runner options or executable names from message text.

    from tools.pm_record_intake import Intake
    from tools.pm_skill_dispatch import dispatch

    intake = Intake(lab, workspace, sessions)
    result = dispatch(intake, session, turn, authorize=check_assignment,
                      orders=orders, state=runner_state, root=staged_root,
                      options=design_options)

Build orders keyed by D and T10 using the pm_runner_entry contract. Each plan
must contain the assigned project, attempt_id equal to "audit-" plus the PM
run ID, and the corresponding view. Pin the checklist digest and expiry.
D uses requirements, plan, policy, structure, design and xddp artifacts.
Use approved inputs and a submitted design. T10 has empty files and artifacts
and runs pytest on a trusted synthetic Git checkout. It can execute project
code. Keep it separate from untrusted worktrees and production credentials.

check_assignment(ticket, skill, view) must validate the active PM ticket,
the operator's Skill and material pins, current scope and execution rights.
Only literal True permits work. The native executor is pm_runner_entry.execute.
A cross-OS host may supply a trusted transport with the same interface. It
must run the same entry point, relay authorization checks, verify the result
identity and preserve evidence. This repository does not include the private
Desktop session locator or authentication transport used in the Windows lab.

A done intake means dispatch handling ended. Check the PM task_result and
runner verdict separately. A failed or indeterminate review blocks the PM
task. A crash during a claim requires reconciliation before any reissue.
Neither a successful invocation nor a pass grants human acceptance.

## Connecting an existing Desktop MCP host

Use `tools.pm_desktop_host` to connect the record monitor and the existing
`start_work` handler. The adapter has no installation side effects. Keep
Desktop hooks disabled. The host supplies a trusted Codex home, a project
root, a separate private state directory for that project, and a fixed UTC
cutover timestamp. Persist these settings across restarts. Never accept them
from a tool argument. Run the monitor and MCP workers under the same owner.

    from tools.pm_desktop_host import DesktopHost, issue, run

    host = DesktopHost(codex_home, project_root, private_state, since=cutover)
    # Supervisor, in a dedicated thread
    host.watch(stop_event, interval=2)

    # MCP intake worker, using authenticated client metadata
    receipt = host.handle(session_id, turn_id, operation, legacy, scope, audit)

Use the same settings in both processes. The monitor checks the latest turn
of each eligible thread, including the most recent completed request. An aborted turn does not create a receipt. It is not a historical queue. A turn superseded
between polls may need reconciliation. The adapter expects the Desktop
`state_5.sqlite` thread index and linked composer messages under `sessions/`.
Recheck these assumptions after Desktop changes. The handler accepts an
omitted turn ID only for an active turn. After closure, the client needs an
exact turn ID to observe an existing fixed-route receipt.

Registration does not require a particular permission profile. Fixed D and
T10 requests never fall back to the old executor. The final Japanese period
of the receipt-only suffix is optional. The original body remains intact.
For other requests, keep the existing permission checks inside
`scope(context, session_id, True)` and `legacy(session_id, turn_id, operation)`.
Raise ValueError from scope to retain the receipt without granting execution.
Supply an audit callback accepting an event name and keyword fields.

The trusted coordinator binds a live PM ticket and runs a frozen order:

    if issue(host.intake, session_id, turn_id, ticket):
        result = run(host.intake, session_id, turn_id, order=order,
                     permission=check, state=runner_state, workspace=staged_root,
                     options=design_options)

Keep issue and run outside the MCP tool surface. Bind the ticket to the
recorded run, the project and the approved request before issuing it.
`check(session, turn, ticket, skill, view, order)` must revalidate all these
bindings, the materials and current rights at each call. Use None for T10
options. Never use the disposable lab supervisor to grant production rights.
Keep the private ledger and callbacks outside the review worker's write scope.
No chat profile or process-local database protects against an administrator
who can modify the host itself.
