# Synthetic existing project record, revision r7

This is test data, not a real project decision, budget, quality verdict or promise.
One existing document supplies multiple sections; consumers reuse its references.

## Scope

Retain local document search and image viewing. Proposed difference: an optional
external OCR connection. UI redesign and replacement of the search index are out
of scope. Deliverables: connection adapter and connection-check evidence.
Acceptance remains owned by the service owner: retained functions must continue
working and authentication, timeout, retry and data-consistency checks must pass.

## Roles

Existing role map: technical owner is responsible for the adapter; PM is accountable
for scoped planning choices; quality owner is consulted for verification; service
owner accepts delivered functionality; support is informed of operational changes.
This record does not assign new people or expand the PM's authority.

## Quality

Method: retained-function regression plus connection-boundary verification.
Observed result: retained search/view tests passed in synthetic evidence TEST-R7.
Remaining: external authentication, timeout, retry and data-consistency checks.
Evidence: TEST-R7 and CHECK-CONNECTION-PENDING. Acceptor: service owner.
An option choice is not a product-quality acceptance.

## Risks, issues and changes

Issue: external OCR usage volume remains unknown. Impact: variable-cost estimate
and acceptance workload may change. Owner: technical owner. Needed by: before
scope commitment on 2026-11-25. Judgment source: planning note DECISION-CYCLE-1.
Next check: measured usage sample and connection results on 2026-11-23.
Change: add connection checks without deleting retained-function obligations.
