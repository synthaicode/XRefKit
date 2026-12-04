"""Bind a native Skill to an immutable public PyPI wheel and its approved governance."""
from __future__ import annotations

from configparser import ConfigParser
from hashlib import sha256
from importlib import metadata
from io import BytesIO
import json
from pathlib import Path, PurePosixPath
import re
from urllib.parse import urlsplit
from urllib.request import urlopen
from zipfile import BadZipFile, ZipFile

import yaml

from .models import PackageManifest
from .models.common import validate_package_id
from .skill_definition import parse_skill_definition
from .skill_definition_governance import match_definition, parse_governance_record

_FIELDS = {"distribution", "version", "skill_id", "package_id", "maturity", "definition_sha256",
           "governance_sha256", "wheel_sha256", "wheel_filename"}
_NAME = r"[a-z0-9]+(?:-[a-z0-9]+)*"
_VERSION = r"[A-Za-z0-9]+(?:[.!+_-][A-Za-z0-9]+)*"
_SKILL = r"[a-z][a-z0-9_]*"


def _field(value, pattern, label):
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ValueError(f"invalid public Skill {label}: {value!r}")


def validate_public_skill_lock(lock):
    if not isinstance(lock, dict) or set(lock) != _FIELDS:
        raise ValueError("public Skill lock has missing or unknown fields")
    _field(lock["distribution"], _NAME, "distribution")
    _field(lock["version"], _VERSION, "version")
    _field(lock["skill_id"], _SKILL, "skill ID")
    if not isinstance(lock["package_id"], str):
        raise ValueError("public Skill package_id must be a string")
    validate_package_id(lock["package_id"])
    _field(lock["wheel_filename"], r"[A-Za-z0-9_.!+-]+\.whl", "wheel filename")
    for key in ("definition_sha256", "governance_sha256", "wheel_sha256"):
        _field(lock[key], r"[0-9a-f]{64}", key)
    if lock["maturity"] != "stable":
        raise ValueError("public Skill lock requires stable maturity")
    return lock


def _same(field, expected, actual):
    if expected != actual:
        raise ValueError(f"public Skill {field}: expected {expected!r}, actual {actual!r}")


def _download(url, host, limit):
    if urlsplit(url).netloc != host or urlsplit(url).scheme != "https":
        raise ValueError(f"unexpected public Skill download host (expected {host})")
    with urlopen(url, timeout=30) as response:  # nosec B310 - restricted HTTPS PyPI hosts
        final = urlsplit(response.geturl())
        if final.netloc != host or final.scheme != "https":
            raise ValueError("public Skill download changed origin")
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("public Skill download exceeds size limit")
    return data


def _published_wheel(distribution, version, pinned=None):
    _field(distribution, _NAME, "distribution")
    _field(version, _VERSION, "version")
    index = json.loads(_download(f"https://pypi.org/pypi/{distribution}/{version}/json",
                                 "pypi.org", 4_000_000))
    _same("distribution", distribution, re.sub(r"[-_.]+", "-", index["info"]["name"]).lower())
    _same("version", version, index["info"]["version"])
    choices = [row for row in index["urls"] if row["packagetype"] == "bdist_wheel"
               and not row.get("yanked") and (not pinned or row["filename"] == pinned["wheel_filename"])]
    if len(choices) != 1:
        raise ValueError(f"expected one unambiguous public wheel for {distribution} {version}, found {len(choices)}")
    release = choices[0]
    digest = release["digests"]["sha256"]
    if pinned:
        _same("wheel_sha256", pinned["wheel_sha256"], digest)
    body = _download(release["url"], "files.pythonhosted.org", 64_000_000)
    _same("wheel_sha256", digest, sha256(body).hexdigest())
    return release["filename"], digest, body


def _member(archive, name, limit):
    if archive.namelist().count(name) != 1:
        raise ValueError(f"expected one {name} in public wheel")
    with archive.open(name) as handle:
        body = handle.read(limit + 1)
    if len(body) > limit:
        raise ValueError(f"public Skill member exceeds size limit: {name}")
    return body


def _relative_path(text):
    path = PurePosixPath(text)
    if not path.parts or path.is_absolute() or path.as_posix() != text or ".." in path.parts or "\\" in text or ":" in text:
        raise ValueError("invalid package-relative public Skill path")
    return path


def _binding(distribution, version, skill_id, pinned=None):
    _field(skill_id, _SKILL, "skill ID")
    filename, wheel_hash, wheel = _published_wheel(distribution, version, pinned)
    try:
        with ZipFile(BytesIO(wheel)) as archive:
            registrations = [n for n in archive.namelist() if n.endswith(".dist-info/entry_points.txt")]
            if len(registrations) != 1:
                raise ValueError("public Skill wheel must declare its XRefKit entry point")
            entry_points = ConfigParser(interpolation=None)
            entry_points.read_string(_member(archive, registrations[0], 128_000).decode("utf-8"))
            if not entry_points.has_section("xrefkit.skill_packages") or not entry_points.items("xrefkit.skill_packages"):
                raise ValueError("public wheel is not an XRefKit Skill Package")
            manifests = [n for n in archive.namelist() if n.endswith("/package_manifest.yaml")]
            if len(manifests) != 1:
                raise ValueError("public Skill wheel requires one package manifest")
            manifest_path = _relative_path(manifests[0])
            manifest_bytes = _member(archive, str(manifest_path), 1_000_000)
            manifest = PackageManifest.model_validate(yaml.safe_load(manifest_bytes))
            _same("manifest version", version, manifest.version)
            items = [item for item in manifest.provides.skills if item.id == skill_id and item.governance_path]
            if len(items) != 1:
                raise ValueError(f"expected one native governed Skill {skill_id}, found {len(items)}")
            item = items[0]
            definition_path = manifest_path.parent / _relative_path(item.path)
            governance_path = manifest_path.parent / _relative_path(item.governance_path)
            definition_bytes = _member(archive, str(definition_path), 512_000)
            governance_bytes = _member(archive, str(governance_path), 128 * 1024)
    except BadZipFile as exc:
        raise ValueError("invalid public Skill wheel") from exc
    definition = parse_skill_definition(definition_bytes.decode("utf-8-sig"))
    definition["content_hash"] = sha256(definition_bytes).hexdigest()
    _same("definition skill ID", skill_id, definition["metadata"]["skill_id"])
    _same("definition XID", item.xid, definition["metadata"]["xid"])
    gov = parse_governance_record(governance_bytes, source=str(governance_path))
    match_definition(gov, definition)
    _same("maturity", "stable", gov["maturity"])
    _same("promotion decision", "approved", gov["promotion"]["decision"])
    lock = dict(distribution=distribution, version=version, skill_id=skill_id, package_id=manifest.package_id,
                maturity=gov["maturity"], definition_sha256=definition["content_hash"],
                governance_sha256=sha256(governance_bytes).hexdigest(), wheel_sha256=wheel_hash,
                wheel_filename=filename)
    return validate_public_skill_lock(lock), (
        (manifest_path, sha256(manifest_bytes).hexdigest()), (definition_path, lock["definition_sha256"]),
        (governance_path, lock["governance_sha256"]))


def resolve_public_skill(distribution, version, skill_id):
    """Resolve a proposed Skill using public wheel bytes, independently of local overlays."""
    lock, _ = _binding(distribution, version, skill_id)
    return lock


def verify_public_skill(lock) -> tuple[Path, Path]:
    """Return exact installed definition and governance paths matching the approved public wheel."""
    validate_public_skill_lock(lock)
    name = lock["distribution"]
    try:
        dist = metadata.distribution(name)
    except metadata.PackageNotFoundError as exc:
        raise ValueError(f"public Skill distribution: expected {name} {lock['version']}, actual not installed") from exc
    _same("installed version", lock["version"], dist.version)
    if not any(ep.group == "xrefkit.skill_packages" for ep in dist.entry_points):
        raise ValueError(f"{name} is not an installed XRefKit Skill Package")
    actual, members = _binding(name, lock["version"], lock["skill_id"], pinned=lock)
    for key in sorted(lock):
        _same(key, lock[key], actual[key])
    owned = {p.as_posix() for p in dist.files or ()}
    site = Path(dist.locate_file("")).resolve()
    verified = []
    for member, expected in members:
        if str(member) not in owned:
            raise ValueError(f"expected {name} to own {member}, actual absent from installed distribution")
        path = Path(dist.locate_file(member)).resolve()
        if not path.is_relative_to(site):
            raise ValueError(f"installed public Skill member is outside the distribution: {member}")
        _same(str(member), expected, sha256(path.read_bytes()).hexdigest())
        verified.append(path)
    return verified[1], verified[2]
