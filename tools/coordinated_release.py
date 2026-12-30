"""Seal, verify, stage and confirm the Core and Skill distributions for 0.8.0."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import shutil
import tarfile
import time
import urllib.error
import urllib.request
import zipfile
import zlib
from email.parser import BytesHeaderParser
from http.client import HTTPException
from pathlib import Path

VERSION = "0.8.0"
PROJECTS = (
    "xrefkit",
    "xrefkit-skills-project-management",
    "xrefkit-skills-brownfield",
    "xrefkit-skills-csharp",
    "xrefkit-skills-batch-regression",
)
MANIFEST = "manifest.json"
ATTEMPTS = 12


def _metadata(path: Path, stem: str, data: bytes) -> bytes:
    stream = io.BytesIO(data)
    if path.suffix == ".whl":
        target = f"{stem}.dist-info/METADATA"
        with zipfile.ZipFile(stream) as wheel:
            if wheel.namelist().count(target) != 1:
                raise ValueError(f"{path}: expected one {target}")
            return wheel.read(target)

    # setuptools also writes an egg-info/PKG-INFO below the project root.
    target = f"{stem}/PKG-INFO"
    with tarfile.open(fileobj=stream, mode="r:gz") as source:
        matches = [member for member in source if member.name == target]
        if len(matches) != 1 or not matches[0].isfile():
            raise ValueError(f"{path}: expected one regular {target}")
        with source.extractfile(matches[0]) as metadata:
            return metadata.read()


def _inventory(directory: Path, expected: set[str]) -> None:
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError(f"Invalid directory: {directory}")
    actual = {entry.name for entry in directory.iterdir()}
    if actual != expected:
        raise ValueError(f"{directory}: missing {expected - actual}, unexpected {actual - expected}")


def _digests(directory: Path, *, project: str | None = None) -> dict[str, str]:
    name = directory.name if project is None else project
    if name not in PROJECTS:
        raise ValueError(f"Unknown project: {name}")
    stem = f"{name.replace('-', '_')}-{VERSION}"
    filenames = {f"{stem}-py3-none-any.whl", f"{stem}.tar.gz"}
    result = {}
    try:
        _inventory(directory, filenames)
        for filename in filenames:
            path = directory / filename
            if path.is_symlink() or not path.is_file():
                raise ValueError(f"Expected regular file: {path}")
            data = path.read_bytes()
            headers = BytesHeaderParser().parsebytes(_metadata(path, stem, data))
            if headers.get_all("Name") != [name] or headers.get_all("Version") != [VERSION]:
                raise ValueError(f"{path}: expected {name} {VERSION}")
            result[filename] = hashlib.sha256(data).hexdigest()
    except (OSError, EOFError, tarfile.TarError, zipfile.BadZipFile, zlib.error, RuntimeError) as exc:
        raise ValueError(f"Cannot read distributions in {directory}: {exc}") from exc
    return result


def _manifest(root: Path, sha: str, *, sealed: bool) -> dict:
    if not re.fullmatch("[0-9a-f]{40}", sha):
        raise ValueError("Expected a full Git commit SHA")
    expected = set(PROJECTS)
    if sealed:
        expected.add(MANIFEST)
    try:
        _inventory(root, expected)
    except OSError as exc:
        raise ValueError(f"Cannot inspect {root}: {exc}") from exc
    return {"commit": sha, "projects": {name: _digests(root / name) for name in PROJECTS}}


def _serialize(record: dict) -> bytes:
    return (json.dumps(record, indent=2, sort_keys=True) + "\n").encode("utf-8")


def seal(root: Path, sha: str) -> None:
    record = _manifest(root, sha, sealed=False)
    with (root / MANIFEST).open("xb") as output:
        output.write(_serialize(record))


def verify(root: Path, sha: str) -> dict:
    record = _manifest(root, sha, sealed=True)
    path = root / MANIFEST
    try:
        if path.is_symlink() or not path.is_file() or path.read_bytes() != _serialize(record):
            raise ValueError(f"{path} does not match commit {sha} and its distributions")
    except OSError as exc:
        raise ValueError(f"Cannot read {path}: {exc}") from exc
    return record


def stage(root: Path, sha: str, name: str, destination: Path) -> None:
    """Give the publisher a disposable pair so signing cannot alter the train."""
    if name not in PROJECTS:
        raise ValueError(f"Unknown project: {name}")
    expected = verify(root, sha)["projects"][name]
    if destination.resolve().is_relative_to(root.resolve()):
        raise ValueError(f"Upload directory must be outside {root}")
    destination.mkdir()
    for filename in expected:
        shutil.copyfile(root / name / filename, destination / filename)
    if _digests(destination, project=name) != expected:
        raise ValueError(f"Staged files do not match the manifest for {name}")


class IncompleteRelease(ValueError):
    """All visible files match, but PyPI has not listed both yet."""


def _check_files(expected: dict[str, str], payload: dict) -> None:
    if not isinstance(payload, dict) or not isinstance(payload.get("urls"), list):
        raise ValueError("Missing PyPI file list")
    remaining = expected.copy()
    for entry in payload["urls"]:
        if not isinstance(entry, dict) or not isinstance(entry.get("digests"), dict):
            raise ValueError("Invalid PyPI file entry")
        filename = entry.get("filename")
        if not isinstance(filename, str) or filename not in remaining:
            raise ValueError(f"Unexpected or duplicate PyPI file: {filename}")
        if entry["digests"].get("sha256") != remaining.pop(filename):
            raise ValueError(f"PyPI SHA256 mismatch: {filename}")
    if remaining:
        raise IncompleteRelease(f"Missing PyPI files: {sorted(remaining)}")


def check_remote(directory: Path, payload: dict) -> None:
    _check_files(_digests(directory), payload)


def confirm(root: Path, sha: str, name: str) -> None:
    if name not in PROJECTS:
        raise ValueError(f"Unknown project: {name}")
    expected = verify(root, sha)["projects"][name]
    url = f"https://pypi.org/pypi/{name}/{VERSION}/json"
    for attempt in range(ATTEMPTS):
        try:
            with urllib.request.urlopen(url, timeout=10) as response:
                payload = json.load(response)
            _check_files(expected, payload)
            return
        except (OSError, HTTPException, json.JSONDecodeError, IncompleteRelease) as exc:
            if isinstance(exc, urllib.error.HTTPError) and exc.code not in (404, 408, 429) and exc.code < 500:
                raise
            if attempt == ATTEMPTS - 1:
                raise ValueError(f"Could not confirm {name}: {exc}") from exc
            time.sleep(5)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("seal", "verify", "stage", "confirm"):
        sub = commands.add_parser(command)
        sub.add_argument("root", type=Path)
        sub.add_argument("sha")
        if command in ("stage", "confirm"):
            sub.add_argument("name", choices=PROJECTS)
    args = parser.parse_args()
    try:
        if args.command == "confirm":
            confirm(args.root, args.sha, args.name)
        elif args.command == "stage":
            stage(args.root, args.sha, args.name, Path("upload"))
        elif args.command == "seal":
            seal(args.root, args.sha)
        else:
            verify(args.root, args.sha)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
