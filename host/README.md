# Single-user PM pilot

This directory contains source for an isolated Windows pilot. The client is Codex or VS Code. Both use the same local MCP stdio server. A browser is unnecessary. The existing pilot launcher and UI remain dependencies of the verified file manifest. The MCP entry point never starts the HTTP server.

## Runtime boundary

The pilot requires a separately provisioned, trusted W8 deployment bundle. A repository checkout alone cannot start it. Deployment supplies the FastMCP installation, the pinned bundle with its original STAGE.json and host dependencies (including pm_dispatch and w0_assignment), a profile bound to the Windows owner, and an independent Git checkout containing only README.md. The sibling state directory belongs to that checkout. Use a fresh state directory for a fresh trial. Keep it for subsequent sessions.

The deployment places pilot_mcp.py beside an app directory containing the verified launcher, core, UI, manifest, profile, bundle, repo and state. The client runs the deployment's Python interpreter with these arguments.

```text
-I -B -X utf8 <absolute-path-to-pilot_mcp.py> <pilot_start.py-sha256> <PILOT.json-sha256>
```

Use a trusted installation and independently supplied pins. The launcher checks the owner, manifest, bundle and import origins. Its pins cover neither the outer adapter nor the installed interpreter and FastMCP. Local launch settings, case-specific hosts, credentials and state stay outside source control. Keep the standard PM configuration unchanged.

## Client behavior

Expose only start_work in a dedicated client session. Opening the session should never submit a request.

- Use action=status with empty text to check readiness or retrieve the saved report.
- Use action=handoff only for an explicit investigation request. Pass the entire original message as text. The adapter preserves the input it receives. The client is responsible for transmitting it verbatim.
- Unsupported requests are held. The accepted request uses the existing PM and investigation runner. Completion closes intake and subsequent calls return the verified report. An interrupted accepted request stops without an automatic retry.

The pilot reads the tracked document and leaves its contents and Git history unchanged. PM records and reservation markers are local to the trial. The chosen chat client can send messages and tool results to its model provider. Use only material approved for that client.

## Checks

Run the pilot tests in an isolated development environment with the repository and PM package on the import path. They exercise the adapter with a fake MCP service and the PM with synthetic Git responses. They use no live case or production host. A deployment check additionally needs a separate trial repository and real stdio client. Verify the two pins, idle status, rejection of unsupported actions, one assignment, one report and retrieval after restart.
