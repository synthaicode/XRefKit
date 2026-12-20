# Standard Knowledge ports

The controller accepts ports explicitly. There is no implicit admin connection.
Keep `updates=False` and `omission=[]` until the deployment has been verified.
Only the boolean `True` enables update attempts. A disabled updater can still
reconcile a previously recorded intent.

* Give the collector `DiscoveryStore(db_path, evidence=resolve_bytes)` from
  `xrefkit.knowledge_ports`. Use a protected database outside the served
  catalog. Resolve evidence from the collector's allowlist. The store preserves
  the verified bytes and the received item together. Neither is an MCP tool.
* Give analysis workers only the standard reader profile. The host constructs
  `KnowledgeReader(catalog, inputs=observe, generations=read_generations,
  identities=lookup)` from `xrefkit.mcp.knowledge_runtime`. The optional lookup
  maps namespace and logical key to a catalog and an existing XID. It must only
  return visible identities. New local identities use the PM namespace/key
  hash. Do not treat a foreign catalog reference as permission to create a copy.
* Supply authoritative input and rule revisions, per-unit manifest hashes,
  verified evidence requirements and applicable conditions through `observe`.
  Graph changes require a boundary map for each changed unit. Dependency links
  must pin XID and revision. Return no observation if coverage is uncertain.
  Read the service XID and graph, document, service and index generation map
  from independently maintained sources via `read_generations`.
* Only a separately isolated management process may construct
  `KnowledgeUpdater(catalog, authorize=check, gate_request=bind,
  approval=verify, identities=lookup)`. The host must check worker isolation,
  policy, live lease, generation, cancellation, evidence and target on every
  callback. Refuse if any check is unavailable. Bind returns the existing
  catalog gate arguments. Verify accepts the frozen packet and obtains a host
  receipt, independent human assertion and verifiers from trusted storage.
  Never take these from an agent's proposal. Protect the operation database
  and registry from workers. An unknown result requires reconciliation using
  the same operation ID. Never retry it under a fresh ID.
* For an embedded standard MCP host, pass a host object to
  `server.main(..., knowledge_host=host)`. Its reader(catalog) and
  updater(catalog) factories create these ports. Only the admin profile calls
  the latter. Without a host, new staging tools refuse calls, and the reader
  cannot certify fresh inputs. The existing governed activation tools retain
  their run binding and approval requirements.
* For rollback disable updates and omission first. Retain the runtime ledger,
  receipts, operation database, overlay registry and version files together.
  Reconcile unresolved intents and read back the accepted version before
  resuming. A runtime hold is not a human acceptance decision.
