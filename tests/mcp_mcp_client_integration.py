from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from xrefkit.__main__ import main as xrefkit_main
from xrefkit.dashboard import build_payload


def external_directory(repo: Path):
    for base in (Path(tempfile.gettempdir()).resolve(), repo.parent.resolve()):
        if base.is_relative_to(repo):
            continue
        try:
            return tempfile.TemporaryDirectory(dir=base)
        except OSError:
            continue
    raise RuntimeError(f"No writable temporary directory outside {repo}")


class McpClientIntegrationTests(unittest.TestCase):
    def test_external_directory_layouts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            repo = root / "checkout"
            inside, outside = repo / "tmp", root / "tmp"
            inside.mkdir(parents=True)
            outside.mkdir()
            for default, expected in ((outside, outside), (inside, root)):
                with self.subTest(default=default), patch.object(tempfile, "tempdir", str(default)):
                    with external_directory(repo) as private:
                        self.assertEqual(Path(private).resolve().parent, expected)
                    self.assertFalse(Path(private).exists())

    def test_startup_and_skill_links_resolve_over_mcp(self) -> None:
        try:
            import anyio
            from mcp.client.session import ClientSession
            from mcp.client.stdio import StdioServerParameters, stdio_client
        except ImportError as exc:
            self.skipTest(f"mcp integration dependency is unavailable: {exc}")

        # errlog needs a real OS file handle on Windows (subprocess creation
        # calls stderr.fileno()), so a plain io.StringIO() will not work here.
        repo = Path(__file__).resolve().parents[1]
        audit_dir = external_directory(repo)
        self.addCleanup(audit_dir.cleanup)
        captured_stderr = tempfile.TemporaryFile(dir=audit_dir.name, mode="w+", encoding="utf-8")
        self.addCleanup(captured_stderr.close)
        audit_path = Path(audit_dir.name) / "xid_audit.jsonl"
        run_log = Path(audit_dir.name).resolve() / "run.md"
        # An implicit root and external output bypass Git checkpoint creation.
        self.assertFalse(run_log.is_relative_to(repo))
        run_stdout = io.StringIO()
        with (
            contextlib.chdir(repo),
            contextlib.redirect_stdout(run_stdout),
            patch("xrefkit.decision_trace._checkpoint",
                  side_effect=AssertionError("unexpected Git checkpoint")) as checkpoint,
        ):
            self.assertEqual(
                0,
                xrefkit_main(
                    [
                        "skill", "run",
                        "--meta", "skills/csharp_review/meta.md",
                        "--task", "MCP correlation integration", "--out", str(run_log), "--json",
                    ]
                ),
            )
        checkpoint.assert_not_called()
        run_payload = json.loads(run_stdout.getvalue())
        trace = run_payload["decision_trace_checkpoint"]
        self.assertEqual(trace["status"], "unavailable")
        self.assertEqual(trace["reason"], "run output is outside the implicit project root")
        run_id = run_payload["run_id"]
        results: dict[str, object] = {}

        async def scenario() -> None:
            server = StdioServerParameters(
                command=sys.executable,
                args=[
                    "-m",
                    "xrefkit.mcp.server",
                    "--repo",
                    str(repo),
                    "--audit-log",
                    str(audit_path),
                ],
                cwd=str(repo),
            )
            async with stdio_client(server, errlog=captured_stderr) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()

                    identity_result = await session.call_tool(
                        "get_repository_identity",
                        {},
                    )
                    identity = identity_result.structuredContent
                    self.assertEqual(
                        len(identity["repository_fingerprint"]),
                        32,
                    )
                    self.assertEqual(
                        identity["cache_namespace"],
                        identity["repository_fingerprint"],
                    )

                    rejected_result = await session.call_tool(
                        "get_document_by_xid",
                        {"xid": "8A666C1FD121"},
                    )
                    self.assertTrue(rejected_result.isError)
                    self.assertIn(
                        "XREFKIT_STARTUP_REQUIRED",
                        rejected_result.content[0].text,
                    )

                    rejected_fm_result = await session.call_tool(
                        "get_xrefkit_runtime_manifest", {}
                    )
                    self.assertTrue(rejected_fm_result.isError)
                    self.assertIn(
                        "XREFKIT_STARTUP_REQUIRED",
                        rejected_fm_result.content[0].text,
                    )

                    rejected_bodies_result = await session.call_tool(
                        "list_skills",
                        {"include_content": True, "limit": 1},
                    )
                    self.assertTrue(rejected_bodies_result.isError)
                    self.assertIn(
                        "XREFKIT_STARTUP_REQUIRED",
                        rejected_bodies_result.content[0].text,
                    )

                    metadata_skills_result = await session.call_tool(
                        "list_skills",
                        {"limit": 1},
                    )
                    self.assertFalse(metadata_skills_result.isError)
                    metadata_entry = metadata_skills_result.structuredContent[
                        "result"
                    ][0]
                    self.assertIsNone(metadata_entry["meta_content"])
                    self.assertIsNone(metadata_entry["skill_content"])
                    self.assertNotIn("required_tools", metadata_entry)
                    self.assertTrue(metadata_entry["document_versions"])

                    startup_result = await session.call_tool("get_startup_context", {})
                    startup = startup_result.structuredContent
                    self.assertEqual(
                        startup["repository_identity"]["repository_fingerprint"],
                        identity["repository_fingerprint"],
                    )
                    self.assertEqual(
                        startup["link_resolution"]["resolver_tool"],
                        "get_document_by_xid",
                    )
                    self.assertEqual(startup["access_policy"]["mode"], "mcp_only")
                    self.assertEqual(
                        startup["access_policy"]["required_tools"]["xid_link_resolution"],
                        "get_document_by_xid",
                    )
                    self.assertTrue(
                        any(
                            "get_document_by_xid" in instruction
                            for instruction in startup["client_instructions"]
                        )
                    )
                    obligation_ids = {
                        obligation["id"] for obligation in startup["client_obligations"]
                    }
                    self.assertIn("startup.first_call", obligation_ids)
                    self.assertIn("tools.materialize_from_mcp", obligation_ids)
                    self.assertIn("core_runtime.fetch_immediately", obligation_ids)

                    binding_result = await session.call_tool(
                        "bind_skill_run",
                        {"run_id": run_id, "skill_id": "csharp_review"},
                    )
                    self.assertFalse(binding_result.isError)
                    binding = binding_result.structuredContent
                    self.assertEqual(run_id, binding["run_id"])
                    self.assertEqual("csharp_review", binding["skill_id"])
                    self.assertEqual(
                        identity["repository_fingerprint"],
                        binding["repository_fingerprint"],
                    )
                    self.assertIn("xrefkit skill correlate", binding["client_record_command"])
                    results["binding"] = binding

                    search_result = await session.call_tool(
                        "search_knowledge_catalog",
                        {"query": "uncertainty protocol", "limit": 3},
                    )
                    self.assertFalse(search_result.isError)

                    core_runtime = startup["core_runtime_distribution"]
                    self.assertEqual(core_runtime["package_id"], "xrefkit")
                    self.assertIs(
                        core_runtime["update_policy"]["gated_by_skill_selection"], False
                    )

                    # Unlike client_tool_download, the xrefkit runtime must be
                    # reachable without ever selecting a Skill first.
                    fm_bundle_result = await session.call_tool(
                        "get_xrefkit_runtime_bundle", {}
                    )
                    self.assertFalse(fm_bundle_result.isError)
                    fm_bundle = fm_bundle_result.structuredContent
                    fm_paths = {file["path"] for file in fm_bundle["files"]}
                    self.assertIn("xrefkit/__init__.py", fm_paths)
                    self.assertIn("xrefkit/skillrun.py", fm_paths)

                    fm_file_result = await session.call_tool(
                        "get_xrefkit_runtime_file", {"path": "xrefkit/__init__.py"}
                    )
                    self.assertIn("__version__", fm_file_result.structuredContent["content"])

                    fm_package_result = await session.call_tool(
                        "get_xrefkit_runtime_pip_package", {}
                    )
                    fm_package = fm_package_result.structuredContent
                    self.assertEqual(fm_package["package_id"], "xrefkit")
                    self.assertGreater(len(fm_package["content_base64"]), 1000)

                    fm_version_result = await session.call_tool(
                        "check_xrefkit_runtime_version", {"installed": {}}
                    )
                    self.assertIs(fm_version_result.structuredContent["ok"], False)

                    uncertainty = next(
                        ref
                        for ref in startup["references"]
                        if ref["xid"] == "8A666C1FD121"
                    )
                    self.assertIsNone(uncertainty["content"])
                    self.assertIs(uncertainty["content_omitted"], True)
                    self.assertIs(uncertainty["included_in_startup_contract_pack"], True)
                    self.assertIn(
                        "Startup Contract Pack v1",
                        startup["startup_contract_pack"]["body"],
                    )
                    self.assertEqual(
                        startup["startup_contract_pack"]["source_hashes"][uncertainty["xid"]],
                        uncertainty["content_hash"],
                    )
                    self.assertGreater(len(uncertainty["links"]), 0)
                    self.assertEqual(
                        uncertainty["links"][0]["resolver_tool"],
                        "get_document_by_xid",
                    )
                    cached_startup_result = await session.call_tool(
                        "get_startup_context",
                        {
                            "known_document_versions": {
                                ref["xid"]: ref["content_hash"]
                                for ref in startup["references"]
                            }
                        },
                    )
                    cached_startup = cached_startup_result.structuredContent
                    self.assertTrue(
                        all(
                            ref["content_omitted"]
                            and ref["content"] is None
                            and ref["included_in_startup_contract_pack"]
                            for ref in cached_startup["references"]
                        )
                    )

                    startup_link_xid = uncertainty["links"][0]["xid"]
                    startup_doc_result = await session.call_tool(
                        "get_document_by_xid", {"xid": startup_link_xid}
                    )
                    startup_doc = startup_doc_result.structuredContent
                    self.assertEqual(startup_doc["xid"], startup_link_xid)
                    self.assertEqual(
                        startup_doc["repository_fingerprint"],
                        identity["repository_fingerprint"],
                    )
                    self.assertGreater(len(startup_doc["content"]), 1000)
                    self.assertIn("control_reminder", startup_doc)
                    cached_doc_result = await session.call_tool(
                        "get_document_by_xid",
                        {
                            "xid": startup_link_xid,
                            "known_version": startup_doc["content_hash"],
                        },
                    )
                    cached_doc = cached_doc_result.structuredContent
                    self.assertEqual(cached_doc["cache_status"], "not_modified")
                    self.assertIs(cached_doc["content_omitted"], True)
                    self.assertNotIn("content", cached_doc)

                    rejected_manifest_result = await session.call_tool(
                        "get_client_tool_manifest", {}
                    )
                    self.assertTrue(rejected_manifest_result.isError)
                    self.assertIn(
                        "XREFKIT_SKILL_SELECTION_REQUIRED",
                        rejected_manifest_result.content[0].text,
                    )
                    mismatched_skill_result = await session.call_tool(
                        "get_skill", {"skill_id": "python_review"}
                    )
                    self.assertTrue(mismatched_skill_result.isError)

                    skill_result = await session.call_tool(
                        "get_skill", {"skill_id": "csharp_review"}
                    )
                    skill = skill_result.structuredContent
                    self.assertEqual(skill["skill_id"], "csharp_review")
                    self.assertIn("# Skill: csharp_review", skill["skill_content"])
                    self.assertGreater(len(skill["skill_links"]), 0)
                    self.assertIn("client_tool_download", skill)
                    self.assertIs(skill["client_tool_download"]["do_not_download_at_startup"], True)
                    self.assertEqual(
                        skill["client_tool_download"]["manifest_tool"],
                        "get_client_tool_manifest",
                    )
                    requirements_result = await session.call_tool(
                        "get_skill_requirements",
                        {"skill_id": "csharp_review"},
                    )
                    requirements = requirements_result.structuredContent
                    self.assertFalse(requirements_result.isError)
                    self.assertNotIn("meta_content", requirements)
                    self.assertNotIn("skill_content", requirements)
                    self.assertIn("required_tools", requirements)
                    self.assertEqual(
                        skill["skill_links"][0]["resolver_tool"],
                        "get_document_by_xid",
                    )
                    cache_aware_skill_result = await session.call_tool(
                        "get_skill",
                        {
                            "skill_id": "csharp_review",
                            "known_document_versions": {},
                        },
                    )
                    cache_aware_skill = cache_aware_skill_result.structuredContent
                    self.assertIsNone(cache_aware_skill["meta_content"])
                    self.assertIsNone(cache_aware_skill["skill_content"])
                    # Contract 096: adopted v1 transfers the one raw definition,
                    # identified by the same source receipt as the selected entry.
                    self.assertEqual(cache_aware_skill["definition_format"], "skill_definition_v1")
                    self.assertEqual(len(cache_aware_skill["documents"]), 1)
                    definition = cache_aware_skill["documents"][0]
                    source_path = "skills/csharp_review/SKILL.v1.md"
                    raw = (repo / source_path).read_bytes()
                    self.assertEqual(cache_aware_skill["path"], source_path)
                    self.assertEqual(definition["xid"], skill["definition_xid"])
                    self.assertEqual(definition["content"].encode("utf-8"), raw)
                    self.assertEqual(definition["content"], skill["skill_content"])
                    self.assertEqual(definition["content_hash"], hashlib.sha256(raw).hexdigest())
                    self.assertEqual(definition["content_hash"], skill["definition_content_hash"])
                    skill_versions = {
                        document["xid"]: document["content_hash"]
                        for document in cache_aware_skill["documents"]
                    }
                    cached_skill_result = await session.call_tool(
                        "get_skill",
                        {
                            "skill_id": "csharp_review",
                            "known_document_versions": skill_versions,
                        },
                    )
                    cached_skill = cached_skill_result.structuredContent
                    self.assertEqual(
                        [(d["xid"], d["content_hash"], d["repository_fingerprint"]) for d in cached_skill["documents"]],
                        [(definition["xid"], definition["content_hash"], definition["repository_fingerprint"])],
                    )
                    self.assertEqual(cached_skill["path"], source_path)
                    self.assertIs(cached_skill["documents"][0]["content_omitted"], True)
                    self.assertTrue(
                        all(
                            document["cache_status"] == "not_modified"
                            and "content" not in document
                            for document in cached_skill["documents"]
                        )
                    )

                    skill_link_xid = skill["skill_links"][0]["xid"]
                    skill_doc_result = await session.call_tool(
                        "get_document_by_xid", {"xid": skill_link_xid}
                    )
                    skill_doc = skill_doc_result.structuredContent
                    self.assertEqual(skill_doc["xid"], skill_link_xid)
                    self.assertGreater(len(skill_doc["content"]), 1000)

                    manifest_result = await session.call_tool(
                        "get_client_tool_manifest", {}
                    )
                    manifest = manifest_result.structuredContent
                    self.assertEqual(manifest["execution_location"], "client")
                    self.assertEqual(manifest["version"], "0.1.0")
                    self.assertIs(manifest["server_executes_tools"], False)
                    self.assertEqual(manifest["file_hash_algorithm"], "sha256")
                    self.assertEqual(
                        manifest["materialization"]["bundle_tool"],
                        "get_client_tool_bundle",
                    )
                    self.assertIn("xrefkit-client-tools", manifest["required_package_ids"])
                    self.assertTrue(
                        any(
                            file["path"] == "tools/cs_scope_probe.py"
                            for file in manifest["files"]
                        )
                    )
                    self.assertTrue(
                        any(
                            file["path"]
                            == "skills/import_skill/scripts/inspect_imported_skill.py"
                            for file in manifest["files"]
                        )
                    )

                    tool_file_result = await session.call_tool(
                        "get_client_tool_file",
                        {"path": "tools/cs_scope_probe.py"},
                    )
                    tool_file = tool_file_result.structuredContent
                    self.assertEqual(tool_file["kind"], "python")
                    self.assertIn("argparse", tool_file["imports"])
                    self.assertIn("def main", tool_file["content"])

                    skill_script_result = await session.call_tool(
                        "get_client_tool_file",
                        {
                            "path": "skills/import_skill/scripts/inspect_imported_skill.py"
                        },
                    )
                    skill_script = skill_script_result.structuredContent
                    self.assertEqual(skill_script["kind"], "python")
                    self.assertEqual(
                        skill_script["run_hint"],
                        "python skills/import_skill/scripts/inspect_imported_skill.py",
                    )

                    package_result = await session.call_tool(
                        "get_client_tool_pip_package", {}
                    )
                    package = package_result.structuredContent
                    self.assertEqual(package["package_format"], "zip-sdist")
                    self.assertEqual(package["version"], "0.1.0")
                    self.assertIn("python -m pip install", package["install_command"])
                    self.assertGreater(len(package["content_base64"]), 1000)
                    self.assertTrue(
                        any(
                            "skills" in warning
                            for warning in package["warnings"]
                        )
                    )
                    package_zip = zipfile.ZipFile(
                        io.BytesIO(base64.b64decode(package["content_base64"]))
                    )
                    self.assertFalse(
                        any("/skills/" in name for name in package_zip.namelist())
                    )

                    version_result = await session.call_tool(
                        "check_client_tool_versions",
                        {
                            "installed": {
                                "xrefkit-client-python-tools": "0.1.0",
                                "xrefkit-client-tools": "0.1.0",
                            }
                        },
                    )
                    self.assertIs(version_result.structuredContent["ok"], True)

                    contracts_result = await session.call_tool("list_tool_contracts", {})
                    contracts = {
                        contract["tool_id"]: contract
                        for contract in contracts_result.structuredContent["result"]
                    }
                    self.assertEqual(
                        contracts["xref.list_skills"]["response_envelope"],
                        "mcp_result_array",
                    )
                    self.assertEqual(
                        contracts["xref.get_document_by_xid"]["input_json_schema"]["properties"]["xid"]["type"],
                        "string",
                    )
                    self.assertIn("xref.end_skill_run", contracts)

                    knowledge_context_result = await session.call_tool(
                        "build_knowledge_context",
                        {"query": "csharp review synchronization", "limit": 3},
                    )
                    knowledge_context = knowledge_context_result.structuredContent
                    self.assertGreater(len(knowledge_context["entries"]), 0)
                    results["knowledge_context"] = knowledge_context

                    end_result = await session.call_tool("end_skill_run", {"run_id": run_id})
                    self.assertFalse(end_result.isError)
                    self.assertEqual(run_id, end_result.structuredContent["run_id"])

        anyio.run(scenario)

        captured_stderr.seek(0)
        console_output = captured_stderr.read()
        # The MCP server logger may wrap fields differently depending on the
        # platform/terminal width. Normalize all whitespace before checking
        # the structured field sequence so the assertion is not tied to the
        # human-readable console layout.
        structured_log = " ".join(console_output.split())
        self.assertIn("tool=get_startup_context xid=8A666C1FD121", structured_log)
        for expanded in results["knowledge_context"]["entries"]:
            self.assertIn(
                f"tool=build_knowledge_context xid={expanded['entry']['xid']}",
                structured_log,
            )
        audit_events = [
            json.loads(line)
            for line in audit_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        self.assertTrue(audit_events)
        self.assertTrue(all(event["run_id"] == run_id for event in audit_events))
        self.assertTrue(all(event["mcp_session_id"] for event in audit_events))
        self.assertIn("run.bound", {event["event_type"] for event in audit_events})
        self.assertIn("knowledge.search", {event["event_type"] for event in audit_events})
        self.assertIn("xid.resolved", {event["event_type"] for event in audit_events})
        binding = results["binding"]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(
                0,
                xrefkit_main(
                    [
                        "skill", "correlate", "--log", str(run_log),
                        "--run-id", run_id,
                        "--mcp-session-id", binding["mcp_session_id"],
                        "--repository-fingerprint", binding["repository_fingerprint"],
                    ]
                ),
            )
        dashboard = build_payload(
            repo,
            Path(audit_dir.name),
            audit_path,
        )
        correlated_run = dashboard["runs"][0]
        self.assertEqual(run_id, correlated_run["run_id"])
        self.assertEqual(binding["mcp_session_id"], correlated_run["mcp_session_id"])
        self.assertEqual(
            binding["repository_fingerprint"],
            correlated_run["repository_fingerprint"],
        )
        self.assertTrue(correlated_run["mcp_events"])
        self.assertTrue(correlated_run["queried_xids"])


if __name__ == "__main__":
    unittest.main()
