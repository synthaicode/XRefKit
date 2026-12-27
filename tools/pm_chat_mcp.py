"""Dedicated judgment_pm stdio server.

Install the MCP Python SDK in a trusted interpreter. Run only for a trusted
host that supplies authenticated thread and turn metadata and prevents tool
callers from overriding it. Keep the script checkout and interpreter outside
caller control. Launch with absolute local paths using

    python -I -B -X utf8 ABS/tools/pm_chat_mcp.py ABS_HOME

Provision ABS_HOME privately (0700 on POSIX, restricted ACL on Windows),
outside the isolated trusted Git checkout and outside caller write access.
Use ordinary local directories without links or redirects. Collection executes
repository code, so use a trusted revision and isolate it from untrusted users.
Create UTF-8 policy.json in ABS_HOME with an absolute checkout path, a full
lowercase commit SHA and initially empty access, for example

    {"repo":"/srv/review","revision":"<full SHA>","access":{}}

Atomically replace policy.json to add or revoke access. Each access key is
a canonical chat UUID with a value shaped like

    {"select":["<case UUID>"],"run":{"<case UUID>":{"attempt":"audit-1",
     "expires":1893456000.0}}}

Use Unix seconds and a fresh unique attempt token for each new approval.
Owners may continue directly. Other chats must explicitly continue a selected
case before running it and retain select access. All runs need a run grant.
Preserve .chat and runner across restarts. A verdict is only review evidence.
"""

import json
from pathlib import Path
import sys

from mcp.server.fastmcp import Context, FastMCP

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import pm_chat


def _unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate metadata key")
    return obj


def _identity(meta, nested, name, alias, nested_name, *, require_top=False):
    values = [meta[key] for key in (name, alias) if key in meta]
    if require_top and not values:
        raise ValueError("missing top-level identity")
    if nested_name in nested:
        values.append(nested[nested_name])
    if not values or any(type(value) is not str or not value.strip()
                         or value != values[0] for value in values):
        raise ValueError("missing or conflicting metadata")
    return values[0]


def main():
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("expected one absolute PM home")
    home = Path(sys.argv[1])
    server = FastMCP("judgment_pm")

    @server.tool()
    def turn(ctx: Context, action: str, case: str = "", scope: str = "") -> dict:
        """Start a new case with scope, continue a case, or request t10."""
        try:
            meta = ctx.request_context.meta.model_dump()
            nested = meta.get("x-codex-turn-metadata", {})
            if isinstance(nested, str):
                nested = json.loads(nested, object_pairs_hook=_unique_object)
            if not isinstance(nested, dict):
                raise ValueError("invalid turn metadata")
            chat = pm_chat._uuid(_identity(
                meta, nested, "threadId", "codex/thread-id", "thread_id", require_top=True
            ))
            turn_id = _identity(meta, nested, "turnId", "codex/turn-id", "turn_id")
            sandbox_mode = nested.get("sandbox_mode")
        except Exception:
            return dict(action=action, status="denied")
        result = pm_chat.turn(home, chat, action, case, scope)
        response = dict(result, chat=chat, turn_id=turn_id, action=action)
        if type(sandbox_mode) is str and sandbox_mode.strip():
            response["sandbox_mode"] = sandbox_mode
        return response

    server.run(transport="stdio")


if __name__ == "__main__":
    main()
