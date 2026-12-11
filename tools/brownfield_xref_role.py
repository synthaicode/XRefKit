"""Run one Brownfield xref check role with kernel-enforced write boundaries."""

from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tarfile
import tempfile


IMAGE = "python@sha256:e6dae589c1c05976188fd3bd019afd091445fc533ed2ea29001beddc7368a9c8"
TEST = "tests/test_xref.py"
PRODUCT = "xrefkit/xref.py"
INPUTS = ("docs", "xrefkit", TEST, "pyproject.toml")
ROLES = {
    "test-design": None,
    "test-author": TEST,
    "test-review": None,
    "product-implementation": PRODUCT,
}
DOCKER_HOST = (
    "npipe:////./pipe/dockerDesktopLinuxEngine" if os.name == "nt"
    else "unix:///var/run/docker.sock"
)


def git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], check=True,
                          capture_output=True)


def prepare(repo: Path, revision: str, temp: Path) -> Path:
    """Export committed inputs without a working tree, Git config, or credentials."""
    snapshot = temp / "snapshot"
    snapshot.mkdir()
    archive_path = temp / "source.tar"
    with archive_path.open("wb") as archive:
        subprocess.run(["git", "-C", str(repo), "-c", "core.autocrlf=false",
                        "archive", revision, "--", *INPUTS],
                       stdout=archive, check=True)
    seen = set()
    with tarfile.open(archive_path) as archive:
        for member in archive:
            path = PurePosixPath(member.name)
            if (path.is_absolute() or not path.parts or
                    any(part.lower() in {"..", ".git"} or ":" in part or "\\" in part
                        for part in path.parts) or not (member.isdir() or member.isfile())):
                raise ValueError(f"Unsupported archive path: {member.name}")
            key = path.as_posix().casefold()
            if key in seen:
                raise ValueError(f"Duplicate archive path: {member.name}")
            seen.add(key)
            archive.extract(member, snapshot, filter="data")
    # The reviewed hash always identifies Git blob bytes, regardless of platform conversion.
    (snapshot / TEST).write_bytes(git(repo, "show", f"{revision}:{TEST}").stdout)
    return snapshot


def mount(source: Path, target: str, *, readonly: bool) -> list[str]:
    if any(character in str(source) for character in (",", "\n", "\r", '"')):
        raise ValueError("The local Docker mount source path contains an unsupported character")
    value = f"type=bind,source={source},target={target}"
    if readonly:
        value += ",readonly"
    return ["--mount", value]


def invoke(repo: Path, revision: str, role: str, output: Path, command: list[str],
           approved_test_sha256: str | None) -> int:
    with tempfile.TemporaryDirectory(prefix="xref-role-") as directory:
        temp = Path(directory).resolve()
        snapshot = prepare(repo, revision, temp)
        if role == "product-implementation":
            actual = hashlib.sha256((snapshot / TEST).read_bytes()).hexdigest()
            if actual != approved_test_sha256:
                raise ValueError("Approved test SHA-256 does not match the committed input")

        writable = ROLES[role]
        effect = temp / "effect"
        effect.write_bytes((snapshot / writable).read_bytes() if writable else b"")
        effect.chmod(0o666)
        if writable is None:
            # Docker needs a file destination in the otherwise read-only workspace.
            (snapshot / "role-result.md").touch()

        args = [
            "docker", "--host", DOCKER_HOST, "run", "--rm", "--pull", "never", "--network", "none",
            "--user", "65534:65534", "--read-only", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges", "--workdir", "/workspace",
            "--env", "HOME=/tmp", "--env", "PYTHONDONTWRITEBYTECODE=1",
            "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,mode=1777",
            *mount(snapshot, "/workspace", readonly=True),
            *mount(effect, f"/workspace/{writable or 'role-result.md'}", readonly=False),
            IMAGE, *command,
        ]
        status = subprocess.run(args, check=False).returncode
        if status == 0:
            with output.open("xb") as destination:
                destination.write(effect.read_bytes())
        return status


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--revision", required=True, help="Full reviewed Git commit SHA")
    parser.add_argument("--role", required=True, choices=ROLES)
    parser.add_argument("--output", type=Path, required=True, help="New file for the role's output")
    parser.add_argument("--approved-test-sha256", help="Hash of the reviewed Git blob for product runs")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="Use -- to introduce the container command")
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("a container command is required")
    if not re.fullmatch(r"[0-9a-f]{40}", args.revision):
        parser.error("--revision must be a full Git commit SHA")
    if args.role == "product-implementation" and not re.fullmatch(
        r"[0-9a-f]{64}", args.approved_test_sha256 or ""
    ):
        parser.error("product-implementation requires --approved-test-sha256")
    if args.output.exists() or args.output.is_symlink():
        parser.error("--output must be a path to a new file")
    try:
        if git(args.repo, "cat-file", "-t", args.revision).stdout.strip() != b"commit":
            raise ValueError("--revision must identify a commit")
        return invoke(args.repo, args.revision, args.role, args.output, command,
                      args.approved_test_sha256)
    except (OSError, ValueError, tarfile.TarError, subprocess.CalledProcessError) as error:
        parser.exit(2, f"brownfield xref role: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
