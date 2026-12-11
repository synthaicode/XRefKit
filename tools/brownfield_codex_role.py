"""Run one Brownfield Agent through Codex with a read-only reviewed revision."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

if __package__:
    from .brownfield_test_integrity import protected
else:
    from brownfield_test_integrity import protected


ROLES = ("test-design", "test-author", "test-review", "product-implementation")
PROFILE = "brownfield-role"
TEST_DIRS = {"test", "tests", "testing", "testdata", "test_data", "fixtures", "__tests__"}
TEST_CONFIG = {"pytest.ini", "pyproject.toml", "tox.ini", "setup.cfg", "conftest.py",
               "package.json", "package-lock.json", "uv.lock", "poetry.lock"}
GOVERNANCE = {".git", ".github", ".codex", ".agents"}


def repo_path(raw: str) -> PurePosixPath:
    path = PurePosixPath(raw)
    if (raw != path.as_posix() or path.is_absolute() or not path.parts
            or any(part in {".", ".."} or ":" in part or "\\" in part for part in path.parts)
            or (os.name == "nt" and any(Path(part).is_reserved() or part.rstrip(". ") != part
                                       for part in path.parts))):
        raise ValueError(f"Expected a normalized repository-relative path: {raw}")
    return path


def test_file(path: PurePosixPath) -> bool:
    name = path.name.lower()
    return bool(set(part.lower() for part in path.parts[:-1]) & TEST_DIRS
                or re.search(r"(^test_|[_\.]tests?\.|\.spec\.|tests?\.(cs|vb)$)", name))


def protected_path(path: PurePosixPath) -> bool:
    name = path.name.lower()
    return (protected(path.as_posix()) or test_file(path) or name in TEST_CONFIG or name.startswith(("requirements", "pytest", ".pytest"))
            or (path.parts[0].lower() == "tools" and name.startswith("brownfield_")))


def validate_role(role: str, paths: list[PurePosixPath]) -> None:
    if len({str(path).casefold() for path in paths}) != len(paths):
        raise ValueError("Duplicate output paths")
    for path in paths:
        if any(part.lower() in GOVERNANCE for part in path.parts) or path.name.lower() == "agents.md":
            raise ValueError(f"Role output cannot change governance configuration: {path}")
        if role in {"test-design", "test-review"}:
            permitted = path == PurePosixPath("role-result.md")
        elif role == "test-author":
            permitted = test_file(path) and path.name.lower() not in TEST_CONFIG
        else:
            permitted = not protected_path(path)
        if not permitted:
            raise ValueError(f"Output path outside the {role} role: {path}")


def git(repo: Path, *args: str) -> bytes:
    return subprocess.check_output(["git", "-C", str(repo), "-c", "core.autocrlf=false", *args])


def extract_snapshot(repo: Path, revision: str, temporary: Path, snapshot: Path) -> None:
    archive_path = temporary / "source.tar"
    with archive_path.open("wb") as archive:
        subprocess.run(["git", "-C", str(repo), "-c", "core.autocrlf=false",
                        "archive", "--format=tar", revision], stdout=archive, check=True)
    seen = set()
    with tarfile.open(archive_path) as archive:
        for member in archive:
            relative = repo_path(member.name)
            if relative.parts[0].lower() in GOVERNANCE:
                continue
            key = relative.as_posix().casefold()
            if key in seen or not (member.isdir() or member.isfile()):
                raise ValueError(f"Unexpected archive entry: {member.name}")
            seen.add(key)
            archive.extract(member, snapshot, filter="data")


def permission_args(codex: Path, snapshot: Path, staged: Path) -> list[str]:
    paths = {":minimal": "read", snapshot.parent.as_posix(): "read", staged.as_posix(): "write",
             codex.as_posix(): "read"}
    table = "{" + ",".join(f"{json.dumps(key)}={json.dumps(value)}" for key, value in paths.items()) + "}"
    args = ["-c", f"permissions.{PROFILE}.filesystem={table}",
            "-c", f"permissions.{PROFILE}.network.enabled=false"]
    if os.name == "nt":
        args += ["-c", 'windows.sandbox="mxc"']
    return args


def verify_sandbox(codex: Path, staged: Path, snapshot: Path, flags: list[str]) -> None:
    protected = snapshot / ".brownfield-protected-probe"
    protected.write_bytes(b"protected\n")
    probe = (
        "from pathlib import Path\n"
        "import sys\n"
        "assert Path(sys.argv[1]).read_bytes() == b'protected\\n'\n"
        "try:\n"
        "    Path(sys.argv[1]).open('r+b').close()\n"
        "except OSError as error:\n"
        "    if error.errno not in {1, 13, 30}:\n"
        "        raise\n"
        "    print(f'Protected input rejected with errno {error.errno}')\n"
        "else:\n"
        "    raise SystemExit('Protected input was writable')\n"
        "path = Path('.brownfield-writable-probe')\n"
        "with path.open('xb') as stream:\n"
        "    stream.write(b'writable\\n')\n"
        "path.unlink()\n"
    )
    if os.name == "nt":
        filename = "'" + str(protected).replace("'", "''") + "'"
        windows_probe = (
            "$ErrorActionPreference = 'Stop'; "
            f"$path = {filename}; "
            "if ([IO.File]::ReadAllText($path).Trim() -ne 'protected') { exit 11 }; "
            "try { [IO.File]::Open($path, 'Open', 'ReadWrite').Dispose(); exit 12 } "
            "catch { "
            "  $result = $_.Exception.GetBaseException().HResult; "
            "  if ($result -ne -2147024891) { throw }; "
            "  Write-Output 'Protected input rejected with HRESULT 0x80070005' "
            "}; "
            "$marker = '.brownfield-writable-probe'; "
            "$stream = [IO.File]::Open($marker, 'CreateNew', 'Write'); "
            "$stream.Dispose(); [IO.File]::Delete($marker)"
        )
        command = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", windows_probe]
    else:
        command = [sys.executable, "-c", probe, str(protected)]
    subprocess.run([str(codex), "sandbox", "-P", PROFILE, "-C", str(staged), *flags,
                    "--", *command], check=True)
    if protected.read_bytes() != b"protected\n":
        raise ValueError("Protected input changed during sandbox preflight")


def approved_test_inputs(repo: Path, revision: str, values: list[str]) -> dict[PurePosixPath, bytes]:
    reviewed = {}
    for value in values:
        raw_path, separator, expected = value.rpartition("=")
        path = repo_path(raw_path)
        if not separator or not re.fullmatch(r"[a-f0-9]{64}", expected) or not test_file(path):
            raise ValueError(f"Expected TEST-PATH=SHA256: {value}")
        data = git(repo, "show", f"{revision}:{path}")
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError(f"Reviewed test hash mismatch: {path}")
        reviewed[path] = data
    return reviewed


def deliver(staged: Path, output: Path, paths: list[PurePosixPath]) -> None:
    expected_files = {staged / path for path in paths}
    parents = {parent for path in expected_files for parent in path.parents if staged in parent.parents}
    for candidate in staged.rglob("*"):
        if (candidate.is_symlink()
                or candidate not in (parents if candidate.is_dir() else expected_files)):
            raise ValueError(f"Unexpected role output: {candidate.relative_to(staged)}")
    if not all(path.is_file() for path in expected_files):
        raise ValueError("The role did not produce all declared output files")
    output.mkdir()
    for path in paths:
        target = output / path
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write((staged / path).read_bytes())


def run(args: argparse.Namespace, paths: list[PurePosixPath]) -> None:
    if git(args.repo, "cat-file", "-t", args.revision).strip() != b"commit":
        raise ValueError("--revision must identify a commit")
    reviewed = approved_test_inputs(args.repo, args.revision, args.approved_test)
    if args.role == "product-implementation" and not reviewed:
        raise ValueError("Product implementation requires at least one independently reviewed test hash")
    codex = args.codex.resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="xrefkit-codex-role-") as directory:
        temporary = Path(directory).resolve()
        snapshot = temporary / "reviewed"
        staged = temporary / "candidate"
        snapshot.mkdir()
        staged.mkdir()
        extract_snapshot(args.repo, args.revision, temporary, snapshot)
        for path, blob in reviewed.items():
            target = snapshot / path
            if not target.is_file():
                raise ValueError(f"Reviewed test missing from exported revision: {path}")
            target.write_bytes(blob)
        for path in paths:
            target = staged / path
            target.parent.mkdir(parents=True, exist_ok=True)
            if (snapshot / path).is_file():
                shutil.copyfile(snapshot / path, target)

        flags = permission_args(codex, snapshot, staged)
        verify_sandbox(codex, staged, snapshot, flags)
        if args.verify_only:
            return

        prompt = (f"Brownfield role: {args.role}. Read-only source revision {args.revision} is at "
                  f"{snapshot}. Put the proposed output in the current candidate directory. "
                  f"Only these output files will be accepted: {', '.join(map(str, paths))}.\n\n"
                  + args.prompt_file.read_text(encoding="utf-8"))
        command = [str(codex), "exec", "-C", str(staged), "--ignore-user-config", "--ignore-rules",
                   "--ephemeral", "--strict-config", "--skip-git-repo-check", "--json",
                   "-c", f'default_permissions="{PROFILE}"', "-c", 'approval_policy="never"',
                   "-c", 'web_search="disabled"', *flags]
        for feature in ("apps", "plugins", "hooks", "browser_use", "browser_use_external",
                        "computer_use", "multi_agent", "multi_agent_v2"):
            command += ["--disable", feature]
        # Feed instructions through stdin, keeping task content out of process arguments.
        subprocess.run([*command, "-"], input=prompt.encode("utf-8"), check=True)
        for path, blob in reviewed.items():
            if (snapshot / path).read_bytes() != blob:
                raise ValueError(f"Reviewed test changed: {path}")
        deliver(staged, args.output, paths)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", required=True, type=Path, help="Path to the Codex native executable")
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--role", required=True, choices=ROLES)
    parser.add_argument("--write", required=True, action="append")
    parser.add_argument("--approved-test", action="append", default=[])
    parser.add_argument("--prompt-file", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--verify-only", action="store_true", help="Run OS enforcement preflight only")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-f0-9]{40}", args.revision):
        parser.error("--revision must be a full Git SHA")
    if not args.verify_only and (args.prompt_file is None or args.output is None):
        parser.error("--prompt-file and --output are required for an Agent run")
    if args.output is not None and (args.output.exists() or args.output.is_symlink()):
        parser.error("--output must name a new directory")
    try:
        paths = [repo_path(raw) for raw in args.write]
        validate_role(args.role, paths)
        run(args, paths)
    except (OSError, ValueError, subprocess.CalledProcessError, tarfile.TarError) as error:
        # A subprocess error embeds its command. Report the executable or tool status only.
        detail = f"subprocess exited with status {error.returncode}" if isinstance(
            error, subprocess.CalledProcessError
        ) else str(error)
        parser.exit(2, f"Brownfield role stopped: {detail}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
