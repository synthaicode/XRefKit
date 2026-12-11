<!-- xid: D807FA132CB4 -->
<a id="xid-D807FA132CB4"></a>

# Brownfield test roles and reviewed inputs

Use separate Codex worker invocations for test design, test implementation, independent test review, and product implementation. The Brownfield coordinator selects the role, pinned input commit, allowed outputs, and approval evidence before invoking a worker. Worker outputs are candidates and the coordinator validates and promotes them. A product worker runs with the reviewed tests in the read-only input and product edits confined to staging. A test implementation worker receives approved test cases and may stage only test files. Design and review workers stage their own records.

Launch a normal Codex worker through `tools/brownfield_codex_role.py` using a Codex executable that supports enforced permission profiles. Run on WSL when native Windows cannot enforce the selected profile. On native Windows, the launcher uses the Codex MXC sandbox. The input revision and review digests refer to Git bytes, not checkout newline conversion. The work item stays blocked if the role sandbox cannot start or the approved test digest does not match. Use separate invocations and carry the design and the review record forward through Brownfield work items and artifacts.

For a product work item, invoke the launcher with the absolute Codex executable, checkout, approved Git revision, reviewed test hash, and approved product paths:

```text
python tools/brownfield_codex_role.py --codex <executable> --repo <checkout> --revision <commit> --role product-implementation --write xrefkit/xref.py --approved-test tests/test_xref.py=<sha256> --prompt-file <task.md> --output <new-directory>
```

The repository check guards changes to tests, fixtures, test configuration, and the control files that enforce this boundary. It uses the GitHub-reported base and head and does not run code from the PR. A protected change requires an independent review and exact approval for its PR number, base commit, and head commit. Only the coordinator may write `.github/brownfield-test-approvals.json` on `codex/xref-check-pilot-ci`. Record the independent review in the Brownfield run before adding the exact approval entry, then rerun the check. If either commit changes, review the new diff before recording a replacement approval. Removing an approval entry does not invalidate a status that GitHub already accepted. To withdraw approval, rerun the check and confirm the current head is blocked before treating withdrawal as effective. GitHub records this status on the commit; do not reuse approved heads for separately governed work. The PR needs its own ordinary executable tests in addition to this integrity check.

Example approval record:

```json
{
  "approvals": [
    {"number": 123, "base": "<40-character base SHA>", "head": "<40-character head SHA>"}
  ]
}
```
