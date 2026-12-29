"""Expose the scoped Brownfield worker to an ordinary Codex coordinator chat."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Literal

from mcp.server.fastmcp import FastMCP

if __package__:
    from .brownfield_codex_role import repo_path, test_file, validate_role
else:
    from brownfield_codex_role import repo_path, test_file, validate_role


Role = Literal["test-design", "test-author", "test-review", "product-implementation"]
RUNNER = Path(__file__).resolve().with_name("brownfield_codex_role.py")
WORKER_TIMEOUT_SECONDS = 210


def validate_request(
    role: Role, revision: str, write_paths: list[str], prompt: str,
    approved_test_hashes: dict[str, str],
) -> None:
    if not re.fullmatch(r"[a-f0-9]{40}", revision):
        raise ValueError("revision must be a full Git commit SHA")
    if not 1 <= len(write_paths) <= 64 or len(approved_test_hashes) > 64:
        raise ValueError("Specify 1 to 64 output paths and at most 64 approved tests")
    if any(not value.isprintable() for value in [*write_paths, *approved_test_hashes]):
        raise ValueError("Paths must use printable characters")
    validate_role(role, [repo_path(value) for value in write_paths])
    if not prompt.strip() or len(prompt.encode("utf-8")) > 32768:
        raise ValueError("The role prompt must contain 1 to 32768 UTF-8 bytes")
    if role == "product-implementation" and not approved_test_hashes:
        raise ValueError("Product implementation requires independently reviewed test hashes")
    for raw_path, digest in approved_test_hashes.items():
        if not test_file(repo_path(raw_path)) or not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ValueError("Approved tests require an exact test path and SHA-256 digest")


def checked_output_directory(directory: Path, *, create: bool) -> Path:
    """Keep bridge output below the configured directory without following aliases."""
    for part in reversed((directory, *directory.parents)):
        try:
            info = part.lstat()
        except FileNotFoundError:
            if not create:
                raise
            part.mkdir(exist_ok=True)
            info = part.lstat()
        reparse_point = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        if not stat.S_ISDIR(info.st_mode) or reparse_point:
            raise ValueError(f"Output directory contains a non-directory or reparse point: {part}")
    return directory


def terminate_worker(process: subprocess.Popen) -> None:
    if os.name == "nt":
        taskkill = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"
        try:
            subprocess.run(
                [str(taskkill), "/PID", str(process.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if process.poll() is None:
        process.kill()
    process.wait()


def dispatch(
    repo: Path, codex: Path, output_root: Path, role: Role, revision: str,
    write_paths: list[str], prompt: str, approved_test_hashes: dict[str, str],
) -> dict[str, object]:
    validate_request(role, revision, write_paths, prompt, approved_test_hashes)
    checked_output_directory(output_root, create=True)
    work = Path(tempfile.mkdtemp(prefix="role-", dir=output_root))
    prompt_file = work / "worker-prompt.txt"
    log_file = work / "worker.log"
    output = work / "candidate"
    command = [
        sys.executable, str(RUNNER), "--repo", str(repo), "--codex", str(codex),
        "--revision", revision, "--role", role, "--prompt-file", str(prompt_file),
        "--output", str(output),
    ]
    command.extend(f"--write={path}" for path in write_paths)
    command.extend(f"--approved-test={path}={digest}" for path, digest in approved_test_hashes.items())
    receipt: dict[str, object] = {
        "role": role, "revision": revision, "write_paths": write_paths,
        "approved_test_hashes": approved_test_hashes,
        "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
        "status": "starting", "exit_code": None,
    }
    receipt_file = work / "receipt.json"

    def record() -> None:
        receipt_file.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    record()
    try:
        prompt_file.write_text(prompt, encoding="utf-8")
        with log_file.open("xb") as stream, subprocess.Popen(
            command, cwd=RUNNER.parent, stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT,
            start_new_session=os.name != "nt",
        ) as process:
            try:
                receipt["exit_code"] = process.wait(timeout=WORKER_TIMEOUT_SECONDS)
                receipt["status"] = "candidate_ready" if process.returncode == 0 else "worker_failed"
            except subprocess.TimeoutExpired:
                terminate_worker(process)
                receipt["exit_code"] = process.returncode
                receipt["status"] = "worker_timeout"
    except OSError as error:
        receipt["status"] = "worker_error"
        receipt["error"] = type(error).__name__
    finally:
        prompt_file.unlink(missing_ok=True)
        record()

    result: dict[str, object] = {
        "status": receipt["status"], "role": role, "revision": revision,
        "exit_code": receipt["exit_code"], "receipt": str(receipt_file), "log": str(log_file),
    }
    if receipt["status"] == "candidate_ready":
        result["candidate"] = str(output)
        result["files"] = write_paths
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True, help="Trusted XRefKit checkout")
    parser.add_argument("--codex", type=Path, required=True, help="Trusted native Codex executable")
    parser.add_argument("--output-root", type=Path, help="Trusted output root; defaults to work/brownfield-codex-chat")
    args = parser.parse_args()
    repo = args.repo.resolve(strict=True)
    codex = args.codex.resolve(strict=True)
    if not repo.is_dir() or not codex.is_file():
        parser.error("--repo must be a directory and --codex must be a file")
    output_root = (args.output_root or (repo / "work" / "brownfield-codex-chat")).absolute()
    checked_output_directory(output_root, create=True)
    server = FastMCP(
        "XRefKit Brownfield roles",
        instructions="Route an assigned Brownfield role through dispatch_brownfield_role. Outputs are candidates for the coordinator.",
    )

    @server.tool()
    async def dispatch_brownfield_role(
        role: Role, revision: str, write_paths: list[str], prompt: str,
        approved_test_hashes: dict[str, str] | None = None,
    ) -> dict[str, object]:
        """Run one assigned Brownfield role. Use a pinned Git commit and approved write paths.

        Test design and review write role-result.md. Test authoring stages test files.
        Product implementation requires the independent review's exact test Git blob SHA-256.
        The server returns candidate files and evidence in a private work directory.
        """
        return await asyncio.to_thread(
            dispatch, repo, codex, output_root, role, revision, write_paths, prompt, approved_test_hashes or {},
        )

    server.run(transport="stdio")


if __name__ == "__main__":
    main()
