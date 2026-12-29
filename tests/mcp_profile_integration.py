from __future__ import annotations

import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def profile_logs():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        yield {name: root / f"{name}.jsonl" for name in ("reader", "admin")}


class McpProfileIntegrationTests(unittest.TestCase):
    def test_private_logs_cleaned_on_success_and_error(self):
        with profile_logs() as first:
            with self.assertRaisesRegex(RuntimeError, "injected"):
                with profile_logs() as second:
                    paths = [*first.values(), *second.values()]
                    self.assertEqual(len(set(paths)), 4)
                    for path in paths:
                        self.assertTrue(path.is_absolute())
                        path.touch()
                    raise RuntimeError("injected")
            self.assertFalse(second["reader"].parent.exists())
            self.assertTrue(first["reader"].exists())
        self.assertTrue(all(not path.parent.exists() for path in paths))

    def test_reader_hides_update_tools_and_admin_exposes_them(self) -> None:
        try:
            import anyio
            from mcp.client.session import ClientSession
            from mcp.client.stdio import StdioServerParameters, stdio_client
        except ImportError as exc:
            self.skipTest(f"mcp integration dependency is unavailable: {exc}")

        async def tool_names(profile: str, audit: Path) -> tuple[set[str], dict]:
            repo = Path(__file__).resolve().parents[1]
            with tempfile.TemporaryFile(dir=audit.parent, mode="w+", encoding="utf-8") as stderr:
                server = StdioServerParameters(
                    command=sys.executable,
                    args=[
                        "-m",
                        "xrefkit.mcp.server",
                        "--repo",
                        str(repo),
                        "--profile",
                        profile,
                        "--audit-log",
                        str(audit),
                    ],
                    cwd=str(repo),
                )
                async with stdio_client(server, errlog=stderr) as (read, write):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        tools = await session.list_tools()
                        startup = await session.call_tool("get_startup_context", {})
                        return (
                            {item.name for item in tools.tools},
                            startup.structuredContent["server_profile"],
                        )

        with profile_logs() as logs:
            reader_tools, reader_profile = anyio.run(tool_names, "reader", logs["reader"])
            admin_tools, admin_profile = anyio.run(tool_names, "admin", logs["admin"])
        self.assertFalse(logs["reader"].parent.exists())

        for name in ("resolve_knowledge_identity", "check_knowledge_validity"):
            self.assertIn(name, reader_tools)
            self.assertIn(name, admin_tools)
        for name in ("stage_knowledge", "stage_knowledge_revision", "get_knowledge_operation"):
            self.assertNotIn(name, reader_tools)
            self.assertIn(name, admin_tools)
        for name in ("record_discovery", "get_discovery"):
            self.assertNotIn(name, reader_tools)
            self.assertNotIn(name, admin_tools)
        self.assertNotIn("prepare_skill_edit", reader_tools)
        self.assertNotIn("create_local_knowledge", reader_tools)
        self.assertNotIn("create_contribution_upload_session", reader_tools)
        self.assertNotIn("adopt_contribution_return", reader_tools)
        self.assertIn("prepare_skill_edit", admin_tools)
        self.assertIn("create_local_knowledge", admin_tools)
        self.assertIn("create_contribution_upload_session", admin_tools)
        self.assertIn("adopt_contribution_return", admin_tools)
        self.assertEqual(reader_profile["name"], "reader")
        self.assertIs(reader_profile["skill_updates"], False)
        self.assertEqual(admin_profile["name"], "admin")
        self.assertIs(admin_profile["skill_updates"], True)
        self.assertEqual(admin_profile["update_transport"], "local_overlay")
        self.assertIs(admin_profile["inbound_webdav"], False)
