"""Smoke installed official packages through real MCP, outside the checkout."""
import asyncio
import importlib.metadata
import json
import os
import sys
import tempfile
from pathlib import Path

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from xrefkit.discovery import discover_skill_packages


OFFICIAL = {
    "xrefkit-skills-project-management": "xrefkit.skills.project_management",
    "xrefkit-skills-brownfield": "xrefkit.skills.brownfield",
    "xrefkit-skills-csharp": "xrefkit.skills.csharp",
    "xrefkit-skills-batch-regression": "xrefkit.skills.batch_regression",
}


def expected_versions(report_path):
    if report_path is None:
        return dict.fromkeys(("xrefkit", *OFFICIAL), "0.8.0")

    report = json.loads(report_path.read_text(encoding="utf-8"))
    versions = {"xrefkit": report["core_version"]}
    for row in report["results"]:
        if row["scope"] != "published" or row["name"] not in OFFICIAL:
            continue
        name = row["name"]
        if name in versions or row["status"] != "passed":
            raise ValueError(f"Duplicate or unsuccessful published check for {name}")
        versions[name] = row["version"]
    missing = OFFICIAL.keys() - versions.keys()
    if missing:
        raise ValueError(f"Missing published checks for {sorted(missing)}")
    return versions


async def main():
    if len(sys.argv) > 2:
        raise SystemExit("Usage: check_combined_package_mcp.py [report.json]")
    expected = expected_versions(Path(sys.argv[1]) if len(sys.argv) == 2 else None)
    for name, version in expected.items():
        installed = importlib.metadata.version(name)
        if installed != version:
            raise ValueError(f"{name}: expected {version}, installed {installed}")
    packages = discover_skill_packages()
    for name, package_id in OFFICIAL.items():
        versions = [p.version for p in packages if p.package_id == package_id]
        if versions != [expected[name]]:
            raise ValueError(f"{package_id}: expected {expected[name]}, discovered {versions}")
    checks = 0
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        server = StdioServerParameters(
            command=sys.executable,
            args=["-m", "xrefkit.mcp.server", "--repo", str(root), "--audit-log", str(root / "audit.jsonl")],
            cwd=str(root),
            env={key: value for key, value in os.environ.items() if key != "PYTHONPATH"},
        )
        with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as errors:
            async with stdio_client(server, errlog=errors) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()

                    async def call(name, arguments):
                        nonlocal checks
                        result = await session.call_tool(name, arguments)
                        if result.isError:
                            raise ValueError(f"MCP call failed: {name}")
                        checks += 1
                        return result.structuredContent

                    await call("get_startup_context", {})
                    for package in packages:
                        provides = package.manifest.provides
                        for asset in provides.knowledge:
                            await call("get_document_by_xid", {"xid": asset.xid})
                            await call("expand_knowledge", {"xid": asset.xid})
                        for asset in [*provides.review_axes, *provides.schemas]:
                            await call("get_document_by_xid", {"xid": asset.xid})
                        for skill in provides.skills:
                            resolved = await call("resolve_skill_knowledge", {"skill_id": skill.id})
                            if resolved["unsatisfied_required"] or (
                                skill.required_knowledge and not resolved["slots"]
                            ):
                                raise ValueError(f"Missing required knowledge for {skill.id}")
    print(f"Installed combined package MCP: {checks} checks passed")


if __name__ == "__main__":
    asyncio.run(main())
