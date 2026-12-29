<!-- xid: 3B765C880DD2 -->
<a id="xid-3B765C880DD2"></a>

# Gateway review dispatch

The Instruction Gateway records fixed review requests. Only a trusted operator
can assign and run them. No Desktop monitor or session archive scan is needed.

| Direct request | Responsible Skill | Formal runner |
| --- | --- | --- |
| 作業依頼：設計書を審査してください。 | design_flow | pm_fixed_review D, live Podman |
| 作業依頼：テストの収集漏れを確認してください。 | test_flow | pm_fixed_review T10, local collection audit |

The selector recognizes a small Japanese grammar with explicit synonyms and
an optional receipt-only instruction. It makes no general language inference.
No match means no delegation. A registered assignment can remain pending
operator review. A Skill ID identifies the responsible review contract.
Running a fixed check does not perform every stage of the parent Skill.

Standalone `T10を実行してください。`, `Run T10` and `Run T10 now` select the
same collection audit. The optional receipt-only suffix does not grant authority.

## Record a receipt

Use the same private absolute home for the Gateway hook, MCP server and
operator. Preserve `.pm_gateway.sqlite3` across restarts.

1. Send the parent turn's `UserPromptSubmit` event to
   `python -m tools.pm_gateway ABS_HOME hook`. This records the original
   prompt and snapshot. `PreModelRequest` records telemetry only.
2. Run `python -m tools.pm_gateway ABS_HOME` over stdio. The Desktop parent
   calls `evaluate_pm` with an evaluation such as
   `{"classification":"PM_REQUIRED","action":"review"}`. The Gateway takes
   the session and turn from authenticated MCP metadata. T10 also accepts
   action `t10`. Omit case and scope for fixed reviews.
3. A matching review returns an `awaiting_authorization` receipt with
   `run`, `skill` and `view`. Repeating the same evaluation returns the original
   receipt. It neither launches work nor reports current execution status.

## Assign and execute

Keep ticket issuance, orders, permission checks and runner configuration
outside the model and MCP tool surface. Protect the ledger and callbacks
from review worker writes. Obtain a live PM ticket for the approved request,
receipt run, project and dispatch. Supply a trusted `pm_runner_entry` order
with a future `expires_at`, the matching project and view, and
`plan.attempt_id` equal to `"audit-" + receipt["run"]`.

```python
from tools.pm_gateway_runner import issue, run

if issue(home, sid, turn, ticket):
    result = run(home, sid, turn, order=order, permission=check,
                 state=runner_state, workspace=staged_root,
                 options=design_options if receipt["view"] == "D" else None)
```

`issue` binds the active ticket to the waiting receipt. At claim, execution
and publication, `check(sid, turn, ticket, skill, view, order)` must revalidate
the approved request, scope, material pins and current rights. Only literal
`True` authorizes work. The runner checks the live PM assignment, receipt
binding, frozen order and expiry. Use a trusted checkout for T10 because
collection can execute project code.

The Gateway commits a single `running` claim before runner I/O. Reconcile
a crash, lost response or uncertain outcome before any reissue. Never retry
through a direct executor. Check the verdict separately from `done`.
A failure or hold blocks the PM task. A pass does not grant human acceptance.

Legacy `pm_chat_mcp` T10 access with empty case and scope is read-only.
It can observe an existing matching turn in `intake.sqlite` only. It cannot
create a Gateway receipt, claim work or execute a review.
