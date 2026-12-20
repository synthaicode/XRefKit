# Local runtime control operator runbook

**Opt-in development deployment only. Production remains disabled.** Importing
this package installs no service, scheduler, network listener, account, live
provider or Knowledge writer. Use one local SQLite file per isolated trust
domain on one host. Keep the deployment closed if a required port, policy,
identity or OS boundary is missing.

## Establish the boundary

1. A trusted OS supervisor authenticates each client and selects its principal
   from protected configuration. Create two anonymous pipes per principal.
   Give the client only the request write end and reply read end. Give the
   endpoint only the request read end and reply write end. Restrict inherited
   handles explicitly (on Windows use an explicit handle list), close duplicate
   ends immediately and prevent further inheritance. Use blocking binary streams.
2. In the endpoint construct a fresh `Control(db, policy=policy, ports=ports)`.
   Pin an absolute local path under a service-only directory, a real clock,
   and a constant zero-argument `ports["principal"]` callback for this endpoint.
   Call `serve(control, reader, writer)` from `xrefkit.runtime_control.host`.
   On EOF or I/O failure close both ends and the handle. Retire the pair on
   identity change. Never launch a shell or accept paths, role selection,
   callable names, plugins or port configuration from a client.
3. Deny workers and reviewers access to the DB and sidecars, snapshots, service
   code/configuration, other pipes, admin credentials, approval material and
   managed trees. Use separate OS identities and ACLs. Verify denial with the
   actual worker token, including handle duplication and environment inheritance.
   Workers submit findings through a trusted collector that checks assignment,
   source, sequence, hashes and visibility. Resolve evidence IDs through a
   restricted store. Never open a client-supplied filesystem path.
4. Minimize environment and journal inputs. Pass opaque IDs, scoped summaries
   and evidence references only. Keep secrets, prompts, raw transcripts and
   private assignment text outside frames, events, reports and logs. Successful
   RPC replies contain actual Control data. Restrict clients to the whole
   ledger they may read. There is no per-row client isolation or automatic
   secret detection.

The private RPC uses one UTF-8 JSON object per LF, at most 65,536 bytes
including LF in each direction. Send one request and drain its reply before
sending another. Example request and reply for an empty DB

```json
{"id":"r1","method":"get_status","args":[["C1","D1"]]}
{"id":"r1","result":{"status":"absent"}}
```

IDs use 1–128 ASCII letters, digits or `_.:-` and correlate replies only.
Errors have an `error` field and may have a null ID. Duplicate keys, nonfinite
numbers, extra envelope fields and unterminated frames are invalid. On timeout,
broken pipe, oversized reply or `outcome_unknown`, query durable state before
any retry. A stalled peer can block its endpoint. Supervise timeouts externally.
Use trusted local reporting for histories too large for one frame.

| Principal | Allowed operations |
| --- | --- |
| pm | Read status, overview and events, submit, check acceptance, reconcile |
| controller | Read, reserve, start, renew, record result, stop, reconcile, resume, ingest, controller tick |
| monitor | Read, stop, ingest probes and violations, monitor tick |
| delivery / updater | Each may tick only its own component |
| adapter | Ingest verified capture events |
| host | Ingest independent Host verification |
| Configured human owner | Read, stop, acknowledge, decide, ingest review and exclusion |
| Worker, reviewer or unknown | None |

Use a distinct owner identity outside service and worker names. Keep the
delegate separate. Notification routing alone grants no decision authority.
Event kinds are restricted by principal in `host.py`. Keep source IDs bound to
their producers in the trusted collectors. No RPC exposes backup or restore.

## Start and supervise

- Set `rules_rev`, `owner`, `delegate`, `case` and `work` limits in matching
  units, `attempts`, `retries`, `lease`, `freshness`, `warning`, `stall`,
  `retry_at`, `delegate_at` and `decide_at`. Use integer seconds for durations
  and offsets. Specify work deadlines, per-call bounds, primary and alternate
  destinations, retention and whole-host outage monitoring. Keep admission
  closed for missing settings. Check `policy.configured` and actual port
  availability separately.
- Start independently supervised services outside the interactive session.
  Supply `health()` with measured `capabilities` and a `down` list from real
  process and event-path checks. Start the controller heartbeat with dispatch
  disabled. Have only the authenticated monitor run `tick("monitor")` **before
  the first submission**. Verify a new committed probe and fresh
  `get_overview(case_id)["health"]["last_good"]` by readback. Check that the
  controller cannot mint this proof. Require the corresponding ledger and
  monitor changes before use. A successful tick response alone is insufficient.
- Schedule monitor and controller ticks in separate processes, e.g. every
  10 seconds with 30 seconds freshness and a shorter lease in a lab. Allow for
  I/O and SQLite lock waits. The monitor can use `monitor.run_monitor` with a
  stop event. Independently schedule `tick("controller")` for expiry,
  `tick("delivery")` for discovery and notification outboxes, and only in an
  authorized isolated trial `tick("updater")` for publication. Give each its
  own Control and required ports. Bound port calls and alert on missed cycles,
  stalled watermarks, blind intervals and ageing queues. A blocked delivery
  port can delay notifications. Provide a separately monitored alternate route.
- Supply durable appendable, iterable `fallback` storage outside the primary DB
  and a `notify(message)` port that returns true only for confirmed delivery.
  Preserve incident IDs across replay. Monitor host loss from another machine
  if required. On stale proof block admission and renewal, request cancellation
  and verify old processes and remote outcomes. Keep lookup and evidence
  preservation available. Closing a display leaves supervision running.
- Read `render_overview(control.get_overview(case_id))` for scope, holds,
  remaining budgets, references, collection, publication generations and
  incidents. Times use the ledger clock (Unix seconds by default). Unknown
  deadlines require operator investigation. Compare receipt and decision
  deadlines separately. Delivery, personal acknowledgement, decision and
  resolution are distinct. Escalate missing receipt to the delegate and overdue
  decisions to the responsible authority. Check version, resolution evidence,
  decision conditions, settlement and fresh admission before controller resume.

## Wire the trusted adapters

Use the package-side `runtime_bridge` modules in the trusted harness. The
following shows composition with supervisor-provided dependencies.

```python
from xrefkit.runtime_control import Control
from xrefkit_openai_runtime.runtime_bridge import DesktopBridge, ManagedDesktop
from xrefkit_skills_project_management.runtime_bridge import PMBridge

desktop = DesktopBridge(desktop_dispatch, private_journal, desktop_host)
executor = ManagedDesktop(desktop, origin=(thread, turn, origin_owner),
                          assignment=assignment, result=result)
controller = Control(db, policy=policy, ports=dict(
    service_ports, principal=lambda: "controller", executor=executor))
bridge = PMBridge(pm_control, project_root, settings=settings,
                  case_id=case_id, work_id_for=stable_work_id)
```

- Give `pm_control` its own PM identity and authorized lookup/acceptance ports.
  Set rules revision, objective, criteria, route, required capabilities and
  Knowledge scope or explicit exclusion in settings. Preserve stable work IDs
  across plan changes. Pass `bridge.runner` to PM advance after durable dispatch.
  Leave local dispatch unset for controller-owned execution. Pending work stays
  in reconciliation. PM retains artifact validation and final acceptance.
- Measure `executor.capabilities` in health. Authenticate the permit and
  thread/turn/owner at the Desktop host. Resolve `assignment(call_id)` privately
  to request_id and text. Bind `result(call_id, desktop_receipt)` to checked
  PM evidence, verified criteria and pm_result. Reserve with the original
  case/dispatch key, unique call and external IDs, attempt, stage, model,
  expected artifacts, scope and bounded quote. Start only an allowed permit
  with its generation. Both Desktop purpose and common budgets must pass.
  Use settled `executor.lookup(external_id)` for `record_result` on that call
  and generation. Recover with `bridge.recover(dispatch_id)`.
- Treat managed, observation-only and unobserved routes separately. Reject
  missing required capabilities. Final CLI usage cannot guarantee a strict
  in-flight cost cap. Direct shells, unmanaged tools and external runners
  outside this path have no enforcement guarantee. Never fall back automatically.

## Back up, restore and recover

Before migration or rollback, freeze dispatch and updates, record the journal
watermark and outstanding IDs, and retain coordinated PM, Desktop, evidence,
fallback, policy and Core records. Use protected, previously unused paths.

```python
controller.backup(snapshot_path)
Control.restore(snapshot_path, new_db_path)
```

Exercise restore offline with isolated ports. Check SQLite integrity, schema,
journal sequence, work generations, totals, reservations, receipts and incident
IDs against the snapshot. Fence all old writers and executors before selecting
a restored path. Preserve the original DB. A snapshot may predate real sends.
Keep admission disabled through these steps in order.

1. Inventory pending send intents and outboxes against PM dispatches and
   Desktop claims. Look up the original key. Register a missing claim only
   after absence is proven. Never replay a send from a stale snapshot.
2. Reconcile unknown results by original call, external and operation IDs.
   Use read-only Desktop and Core lookups. Retain paid unknowns and unmeasured
   usage as unresolved reservations. Release only confirmed unsent work.
   Apply late receipts once to the original generation. Quarantine ambiguous
   updates and verify applied revisions by readback.
3. Check expired leases, deadlines, monitor gaps and unconfirmed stops.
   Reimport fallback incidents under their original IDs, reconcile missing
   sequences and escalate overdue notifications and decisions.
4. Check missing evidence and K01 receipts by source, observation ID and hash.
   Deliver only confirmed missing records under the same IDs. Recheck K04
   inputs, dependencies, K05 generations and required publication. Recover
   saved PM results once. Verify fresh independent monitoring and all resume
   conditions before releasing affected work.

## Independent rollback controls

- **Omission** — Set `policy["omission"] = []` across handles. Revalidate
  affected pins and replan full authorized investigation with cumulative
  budgets intact. Keep observation running.
- **Observation** — Stop new capture at the trusted collector and remove its
  ingest channel. Hold work requiring coverage. Preserve pending receipts and
  let delivery drain. Do not treat missing observation as zero discoveries.
- **Updates** — Set `policy["updates"] = False`, stop updater ticks and isolate
  admin credentials. Reconcile outstanding operations by ID through authorized
  lookup. Retain candidates, approvals and receipts. Keep readers available.

K01 requires internal Core receipt ports and verified evidence. K02/K03 need
an isolated updater, independent Host verification and human approval. K04
requires a trusted reader and input manifest. K05 requires dependency and
publication readback including matching Graph generations where applicable.
Keep unavailable operations disabled. Simulated adapters establish no live
Core, reader, admin, model or approval capability.

## Disposable smoke check

Run from the integrated checkout in PowerShell with Python and test dependencies.
This uses temporary SQLite files, simulated health and no live executor.

```powershell
@'
from pathlib import Path
from tempfile import TemporaryDirectory
from xrefkit.runtime_control import Control
from xrefkit.runtime_control.host import render_overview

policy = dict(rules_rev="lab", owner="owner", delegate="backup",
              work={"tokens": 5}, case={"tokens": 10}, attempts=1, retries=0,
              lease=10, freshness=30, warning=20, stall=60, retry_at=[5],
              delegate_at=10, decide_at=20, omission=[], updates=False)
with TemporaryDirectory() as folder:
    base = Path(folder)
    ports = dict(principal=lambda: "monitor",
                 health=lambda: dict(capabilities={}, down=[]))
    monitor = Control(base / "lab.db", policy=policy, ports=ports)
    assert monitor.tick("monitor")["status"] == "processed"
    view = monitor.get_overview("lab")
    assert view["health"]["last_good"] is not None
    print(render_overview(view))
    monitor.backup(base / "copy.db")
    monitor.close()
    Control.restore(base / "copy.db", base / "restored.db")
    restored = Control(base / "restored.db", policy=policy, ports=ports)
    assert restored.get_overview("lab")["health"] == view["health"]
    restored.close()
'@ | python -
if ($LASTEXITCODE) { throw "Smoke failed" }
python -m pytest -q -rs tests/test_runtime_host.py tests/test_runtime_control.py tests/test_runtime_control_integration.py tests/test_runtime_contracts.py
```

Expect a monitor summary and matching restored health. Inspect skips and
failures individually. Record revision, environment, commands and evidence per
test. Real OS pipes and SQLite in local tests do not establish Windows account
isolation, independent service survival, actual provider billing, live MCP,
approval, notification delivery or disaster recovery. Verify each separately
before considering deployment.
