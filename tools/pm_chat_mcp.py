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

from pathlib import Path
import sys

from mcp.server.fastmcp import Context, FastMCP

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import pm_chat


def _identity(meta, name, alias):
    values = [meta[key] for key in (name, alias) if key in meta]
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
            chat = pm_chat._uuid(_identity(meta, "threadId", "codex/thread-id"))
            turn_id = _identity(meta, "turnId", "codex/turn-id")
        except Exception:
            return dict(action=action, status="denied")
        result = pm_chat.turn(home, chat, action, case, scope)
        return dict(result, chat=chat, turn_id=turn_id, action=action)

    server.run(transport="stdio")


if __name__ == "__main__":
    main()
