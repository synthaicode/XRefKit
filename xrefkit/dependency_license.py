"""Offline dependency evidence. Collection status carries no policy decision."""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections import defaultdict, deque
from pathlib import Path, PureWindowsPath

_INVALID = (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError,
            ET.ParseError, RecursionError, LookupError)
_SKIP = {".git", ".venv", ".next", ".packages", "__pycache__", ".pytest_cache",
         "node_modules"}
_LOCKS = {"pnpm-lock.yaml", "yarn.lock", "npm-shrinkwrap.json", "bun.lock", "bun.lockb"}
_FIELDS = {"dependencies": "dependency", "devDependencies": "dev",
           "optionalDependencies": "optional", "peerDependencies": "peer"}


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _inside(base, name):
    path = PureWindowsPath(name)
    if path.anchor or ".." in path.parts or ":" in str(name):
        raise ValueError("unsafe relative path")
    result = base.joinpath(*path.parts)
    if result.resolve() != result or not result.is_relative_to(base):
        raise ValueError("redirected path")
    return result


class _Collection:
    def __init__(self, root):
        self.root = root
        self.inputs = {}
        self.tools = []
        self.issues = []
        self.targets = []

    def ref(self, path):
        if path.is_relative_to(self.root):
            return path.relative_to(self.root).as_posix()
        return path.as_posix()

    def read(self, path):
        if path.resolve() != path or not path.is_file():
            raise FileNotFoundError(path)
        data = path.read_bytes()
        key = self.ref(path)
        digest = _sha(data)
        if self.inputs.setdefault(key, digest) != digest:
            raise ValueError("input changed during collection")
        return data

    def target(self, path, ecosystem, config="default", root_id="root"):
        target = dict(project=self.ref(path), ecosystem=ecosystem, configuration=config,
                      root_id=root_id, status="complete", components=[], edges=[])
        self.targets.append(target)
        return target

    def issue(self, target, code, evidence, status="partial", detail=None):
        if target["status"] == "complete" or status != "partial":
            target["status"] = status
        self.issues.append(dict(target={k: target[k] for k in ("project", "configuration")},
                                code=code, evidence_ref=str(evidence), detail=detail))


def _paths(ctx, target):
    graph = defaultdict(set)
    for edge in target["edges"]:
        graph[edge["from"]].add(edge["to"])
    root = target["root_id"]
    paths = defaultdict(list)
    for start in sorted(graph[root]):
        seen = {root, start}
        queue = deque([[root, start]])
        while queue:
            path = queue.popleft()
            paths[path[-1]].append(path)
            for child in sorted(graph[path[-1]] - seen):
                seen.add(child)
                queue.append(path + [child])
    for row in target["components"]:
        key = row["id"]
        row.update(direct=key in graph[root], paths=paths[key])
        if not paths[key]:
            ctx.issue(target, "unreachable_component", key)
    target["edges"].sort(key=_json)
    target["components"].sort(key=lambda c: c["id"])


def _known(expression):
    try:
        from packaging.licenses import canonicalize_license_expression
    except ImportError:
        # Core has no mandatory SPDX database. Recognize a conservative subset.
        ids = set(("MIT ISC 0BSD BSD-2-Clause BSD-3-Clause Apache-2.0 MPL-2.0 "
                   "BlueOak-1.0.0 CC-BY-4.0 CC0-1.0 Python-2.0 LGPL-3.0-or-later "
                   "GPL-2.0-only GPL-3.0-only Unlicense Zlib MS-PL").split())
        depth = 0
        state = "operand"
        for token in re.findall(r"[()]|[^\s()]+", expression):
            if state == "operand" and token == "(":
                depth += 1
            elif state == "operand" and token in ids:
                state = "license"
            elif state == "license" and token == "WITH":
                state = "exception"
            elif state == "exception" and token == "Classpath-exception-2.0":
                state = "end"
            elif state in {"license", "end"} and token == ")" and depth:
                depth -= 1
                state = "end"
            elif state in {"license", "end"} and token in {"AND", "OR"}:
                state = "operand"
            else:
                return False
        return not depth and state in {"license", "end"}
    try:
        return bool(canonicalize_license_expression(expression)) and "licenseref-" not in expression.lower()
    except ValueError:
        return False


def _licenses(ctx, target, declarations, ref, folder=None):
    result = []
    if not declarations:
        declarations = [("unknown", None)]
    if len({raw for kind, raw in declarations if kind != "url"}) > 1:
        ctx.issue(target, "license_conflict", ref)
    if all(kind == "url" for kind, _ in declarations):
        ctx.issue(target, "license_url_only", ref)
    for kind, raw in declarations:
        entry = dict(kind=kind, raw=raw, expression=None, url=None, path=None,
                     sha256=None, evidence_ref=ref)
        result.append(entry)
        if not raw:
            entry["kind"] = "unknown"
            ctx.issue(target, "license_missing", ref)
        elif kind == "expression":
            entry["expression"] = raw
            if not _known(raw):
                ctx.issue(target, "license_expression_unknown", ref)
        elif kind == "url":
            entry["url"] = raw
        elif kind == "file" and folder:
            entry["path"] = raw
            try:
                entry["sha256"] = _sha(ctx.read(_inside(folder, raw)))
            except ValueError:
                ctx.issue(target, "license_file_escape", ref)
            except OSError:
                ctx.issue(target, "license_file_missing", ref)
        else:
            ctx.issue(target, "license_unknown", ref)
    return result


def _npm_bom(ctx, directory):
    # Only constant arguments reach Windows batch dispatch. Never search the
    # project directory for a command or interpolate it into the command line.
    command = "npm.cmd" if os.name == "nt" else "npm"
    executable = str(Path(sys.executable).with_name(command))
    for item in os.get_exec_path():
        folder = Path(item)
        if folder.is_absolute() and not item.startswith(("\\\\", "//")):
            candidate = folder / command
            if candidate.is_file() and not candidate.resolve().is_relative_to(ctx.root):
                executable = str(candidate)
                break
    if os.name == "nt" and re.search(r'[%!&|<>^"\r\n]', executable):
        raise ValueError("unsafe npm command path")
    tool = dict(name="npm", version=None, outcome="failed", raw_ref=f"#/tools/{len(ctx.tools)}/raw",
                project=ctx.ref(directory), raw="")
    ctx.tools.append(tool)

    def run(*args):
        proc = subprocess.run([executable, *args], cwd=directory, capture_output=True,
                              timeout=90, shell=False, encoding="utf-8", errors="replace",
                              env={**os.environ, "npm_config_offline": "true",
                                   "npm_config_update_notifier": "false", "npm_config_ignore_scripts": "true"})
        tool.update(raw=proc.stdout, stderr=proc.stderr, returncode=proc.returncode)
        proc.check_returncode()
        return proc.stdout

    tool["version"] = run("--version").strip()
    bom = json.loads(run("sbom", "--package-lock-only", "--sbom-format=cyclonedx",
                         "--include=dev", "--include=optional", "--include=peer",
                         "--ignore-scripts", "--offline"))
    if bom["bomFormat"] != "CycloneDX" or not tool["version"]:
        raise ValueError("invalid npm output")
    tool["outcome"] = "success"
    return bom


def _npm_name(row):
    name = row["name"]
    group = row.get("group")
    if group and not name.startswith("@"):
        return "@" + group.lstrip("@") + "/" + name
    return name


def _version_key(value, *, nuget=False):
    """Compare numeric components and prerelease identifiers, ignoring build metadata."""
    match = re.fullmatch(r"(\d+(?:\.\d+){0,3})(?:-([\w-]+(?:\.[\w-]+)*))?(?:\+[\w.-]+)?", value)
    if not match:
        raise ValueError(f"invalid version {value!r}")
    core, pre = match.groups()
    numbers = tuple(map(int, core.split(".")))
    if not nuget and len(numbers) != 3:
        raise ValueError(f"invalid npm version {value!r}")
    if pre and nuget:
        pre = pre.lower()
    labels = tuple((0, int(s)) if s.isdigit() else (1, s) for s in (pre or "").split("."))
    return numbers + (0,) * (4 - len(numbers)), pre is None, labels


def _npm_range(version, spec):
    if spec.startswith("npm:"):
        spec = spec.rsplit("@", 1)[-1]
    actual = _version_key(version)

    def matches(group):
        group = re.sub(r"(\S+)\s+-\s+(\S+)", r">=\1 <=\2", group.strip())
        group = re.sub(r"([<>=~^])\s+", r"\1", group)
        allow_pre = actual[1]
        for token in group.split():
            match = re.fullmatch(r"(>=|<=|[<>~^=]?)v?([\dxX*]+(?:\.[\dxX*]+){0,2})([-+].+)?", token)
            if not match:
                return False
            op, core, suffix = match.groups()
            parts = core.split(".")
            while parts and parts[-1] in ("x", "X", "*"):
                parts.pop()
            if not parts:
                if op in ("<", ">") or suffix:
                    return False
                continue
            width = len(parts)
            base = _version_key(".".join(parts + ["0"] * (3 - width)) + (suffix or ""))
            allow_pre |= not base[1] and actual[0] == base[0]
            if op in (">=", "<", ">", "<="):
                left, right = actual, base
                if width < 3 and op in (">", "<="):
                    left, right = actual[0][:width], base[0][:width]
                if not {">=": left >= right, "<": left < right,
                        ">": left > right, "<=": left <= right}[op]:
                    return False
            elif op in ("^", "~") or width < 3:
                if op == "~":
                    width = min(width, 2)
                elif op == "^":
                    width = next((i + 1 for i in range(width) if base[0][i]), width)
                if actual < base or actual[0][:width] != base[0][:width]:
                    return False
            elif actual != base:
                return False
        return allow_pre

    try:
        return any(matches(group) for group in spec.split("||"))
    except ValueError:
        return False


def _npm_location(packages, parent, alias):
    """Follow node_modules lookup from the requesting lock location."""
    while True:
        if parent.rsplit("/", 1)[-1] != "node_modules":
            candidate = f"{parent}/node_modules/{alias}" if parent else f"node_modules/{alias}"
            if candidate in packages:
                return candidate
        if not parent:
            return None
        parent = parent.rpartition("/")[0]


def _npm_graph(ctx, targets, packages, bom, lock_ref):
    root = bom["metadata"]["component"]
    root_id = root["bom-ref"]
    main = targets[""]
    manifest = packages[""]
    identity = f"{manifest.get('name')}@{manifest.get('version')}"
    folder_identity = (manifest.get("name") and manifest.get("version")
                       and _npm_name(root) == (ctx.root / main["project"]).parent.name
                       and root_id == identity and root.get("purl") == "pkg:npm/" + identity)
    if (not root_id or (manifest.get("version") and root.get("version") != manifest["version"])
            or (manifest.get("name") and _npm_name(root) != manifest["name"] and not folder_identity)):
        ctx.issue(main, "sbom_root_mismatch", lock_ref, detail=identity)
    nodes = {}
    hints = defaultdict(set)
    graph = defaultdict(set)
    for row in bom["components"]:
        key = row["bom-ref"]
        if not key or key == root_id:
            raise ValueError("invalid component identity")
        if key in nodes:
            for field in ("name", "group", "version", "purl", "licenses", "type"):
                if nodes[key].get(field) != row.get(field):
                    ctx.issue(main, "conflicting_component", key)
        nodes[key] = row
        for prop in row.get("properties", []):
            if prop["name"] == "cdx:npm:package:path":
                hints[key].add(prop["value"].replace("\\", "/").removeprefix("./"))
    for edge in bom["dependencies"]:
        if not isinstance(edge["dependsOn"], list):
            raise ValueError("invalid dependency list")
        graph[edge["ref"]].update(edge["dependsOn"])
    if root_id not in graph or set(graph) - {root_id} - nodes.keys():
        ctx.issue(main, "invalid_graph", lock_ref)

    locations = defaultdict(list)
    for location, row in packages.items():
        if location in targets or row.get("link"):
            continue
        if ".." in PureWindowsPath(location).parts or PureWindowsPath(location).anchor:
            raise ValueError("unsafe lock location")
        name = row.get("name") or location.rsplit("node_modules/", 1)[-1]
        locations[name, row["version"]].append(location)
    # npm can collapse multiple installations into one CycloneDX reference.
    # Keep explicit paths authoritative when distinct refs share an identity.
    by_identity = defaultdict(set)
    for key, node in nodes.items():
        by_identity[_npm_name(node), node.get("version")].add(key)
    refs = {"": root_id}
    for workspace, target in targets.items():
        if workspace:
            matches = [k for k, n in nodes.items() if _npm_name(n) == packages[workspace]["name"]
                       and n.get("version") == packages[workspace].get("version")]
            if len(matches) != 1:
                ctx.issue(target, "workspace_unresolved", lock_ref)
                continue
            refs[workspace] = matches[0]
        target["root_id"] = refs[workspace]

    used = set(refs.values())
    covered = set()
    for workspace, start in refs.items():
        target = targets[workspace]
        pending = [start]
        seen = set()
        resolved = {start: [workspace]}
        while pending:
            key = pending.pop()
            if key in seen:
                continue
            seen.add(key)
            used.add(key)
            if key not in graph:
                ctx.issue(target, "dependency_record_missing", key)
            sources = [packages[p] for p in resolved.get(key, [])]
            if key != start:
                node = nodes[key]
                name, version = _npm_name(node), node.get("version")
                places = resolved.get(key, [])
                if not places or not version or not re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][\w.+-]+)?", version):
                    ctx.issue(target, "lock_identity_unresolved", key)
                aliases = {p.rsplit("node_modules/", 1)[-1] for p in places} - {name}
                if aliases and len({p.rsplit("node_modules/", 1)[-1] for p in places}) > 1:
                    ctx.issue(target, "ambiguous_alias", key)
                raw = {r.get("license") for r in sources} - {None}
                declarations = set(raw)
                for item in node.get("licenses", []):
                    lic = item.get("license", {})
                    value = item.get("expression") or lic.get("id") or lic.get("name")
                    if value:
                        declarations.add(value)
                licenses = _licenses(ctx, target, [("expression", v) for v in sorted(declarations)],
                                     lock_ref + "#" + (places[0] if places else key))
                target["components"].append(dict(id=key, name=name, version=version,
                    purl=node.get("purl"), location=places[0] if places else None,
                    locations=places, alias=next(iter(sorted(aliases)), None), licenses=licenses))
            required = set()
            for source in sources:
                dependencies = set(source.get("dependencies", {}))
                if key == start:
                    dependencies.update(source.get("devDependencies", {}))
                dependencies.update(source.get("peerDependencies", {}))
                dependencies.difference_update(source.get("optionalDependencies", {}))
                for peer, meta in source.get("peerDependenciesMeta", {}).items():
                    if meta.get("optional"):
                        dependencies.discard(peer)
                required.update(dependencies)
            for child in sorted(graph[key]):
                if child in refs.values():
                    if child != root_id:
                        required.discard(_npm_name(nodes[child]))
                        target["edges"].append({"from": key, "to": child, "kind": "workspace"})
                    else:
                        ctx.issue(target, "unexpected_root_edge", key)
                    continue
                if child not in nodes:
                    ctx.issue(target, "unresolved_edge", child or key)
                    continue
                node = nodes[child]
                name = _npm_name(node)
                identity = name, node.get("version")
                candidates = locations[identity]
                if not hints[child].issubset(candidates):
                    ctx.issue(target, "lock_location_mismatch", child)
                    places = []
                elif len(by_identity[identity]) == 1:
                    places = sorted(candidates)
                else:
                    places = sorted(hints[child])
                    if not places:
                        ctx.issue(target, "ambiguous_lock_location", child)
                resolved[child] = places
                aliases = {p.rsplit("node_modules/", 1)[-1] for p in places} or {name}
                kind = None
                for parent in resolved.get(key, []):
                    source = packages[parent]
                    for field, label in _FIELDS.items():
                        deps = source.get(field, {})
                        for alias in sorted(aliases & deps.keys()):
                            location = _npm_location(packages, parent, alias)
                            if location not in places:
                                continue
                            covered.add(location)
                            required.discard(alias)
                            kind = label
                            spec = deps[alias]
                            if key == start and alias != name and not spec.startswith(f"npm:{name}@"):
                                ctx.issue(target, "alias_mismatch", child)
                            if key == start and not _npm_range(node["version"], spec):
                                ctx.issue(target, "version_mismatch", child,
                                          detail=f"{alias} {spec} resolved to {node['version']}")
                if kind is None:
                    ctx.issue(target, "undeclared_edge", key, detail=f"{child} at {places}")
                target["edges"].append({"from": key, "to": child, "kind": kind or "unknown"})
                pending.append(child)
            for name in sorted(required):
                ctx.issue(target, "dependency_missing", lock_ref, detail=f"{key} requires {name}")
        _paths(ctx, target)
    for key in sorted(nodes.keys() - used):
        ctx.issue(main, "orphan_component", key)
    for places in locations.values():
        for place in sorted(set(places) - covered):
            ctx.issue(main, "lock_component_missing", lock_ref + "#" + place,
                      detail=f"No matching reachable SBOM edge for {place}@{packages[place]['version']}")


def _npm(ctx, directory, claimed):
    manifest = directory / "package.json"
    lock = directory / "package-lock.json"
    targets = {"": ctx.target(manifest, "npm")}
    main = targets[""]
    for filename in sorted(_LOCKS):
        if (directory / filename).exists():
            ctx.issue(main, "unsupported_lock", ctx.ref(directory / filename), "unsupported")
            return
    if not lock.is_file():
        ctx.issue(main, "lock_missing", ctx.ref(lock), "failed")
        return
    try:
        data = json.loads(ctx.read(lock))
        if data["lockfileVersion"] not in (2, 3):
            ctx.issue(main, "lock_version_unsupported", ctx.ref(lock), "failed")
            return
        packages = data["packages"]
        for location, row in packages.items():
            if row.get("link"):
                workspace = row["resolved"]
                if not workspace or workspace not in packages or workspace in targets:
                    raise ValueError("invalid workspace link")
                path = _inside(directory, workspace) / "package.json"
                claimed.add(path.parent)
                targets[workspace] = ctx.target(path, "npm", workspace)
        for location, target in targets.items():
            source = json.loads(ctx.read(ctx.root / target["project"]))
            locked = packages[location]
            if not location and source.get("workspaces") and len(targets) == 1:
                ctx.issue(target, "workspace_unresolved", ctx.ref(lock))
            differences = [k for k in (*_FIELDS, "workspaces")
                           if source.get(k, {}) != locked.get(k, {})]
            differences.extend(k for k in ("name", "version")
                               if (k in locked and locked[k] != source.get(k))
                               or (not location and k in data and data[k] != source.get(k)))
            if differences:
                ctx.issue(target, "manifest_lock_mismatch", ctx.ref(lock), detail=", ".join(differences))
            for field in ("name", "version"):
                if field in source:
                    locked.setdefault(field, source[field])
        bom = _npm_bom(ctx, directory)
        _npm_graph(ctx, targets, packages, bom, ctx.ref(lock))
    except _INVALID + (subprocess.SubprocessError,) as exc:
        for target in targets.values():
            ctx.issue(target, "npm_" + type(exc).__name__, ctx.ref(lock), "failed", str(exc))


def _xml(data):
    if b"<!DOCTYPE" in data.replace(b"\0", b"").upper():
        raise ValueError("DTD not supported")
    root = ET.fromstring(data)
    for node in root.iter():
        node.tag = node.tag.rsplit("}", 1)[-1]
    return root


def _cache(ctx, raw):
    if str(raw).startswith(("\\\\", "//")):
        raise ValueError("remote package folder")
    path = Path(raw)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("invalid package folder")
    allowed = [ctx.root, Path.home() / ".nuget/packages"]
    if os.environ.get("NUGET_PACKAGES"):
        allowed.append(Path(os.environ["NUGET_PACKAGES"]))
    if not any(path.is_relative_to(parent) for parent in allowed) or path.resolve() != path:
        raise ValueError("untrusted package folder")
    return path


def _nuspec(ctx, target, caches, library, name, version):
    location = library["path"]
    if location.lower() != f"{name}/{version}".lower():
        raise ValueError("invalid package location")
    spec_name = name.lower() + ".nuspec"
    for cache in caches:
        folder = _inside(cache, location)
        spec = _inside(folder, spec_name)
        if spec.is_file():
            break
    else:
        ctx.issue(target, "nuspec_missing", location)
        return _licenses(ctx, target, [], location)
    meta = _xml(ctx.read(spec)).find("metadata")
    ref = ctx.ref(spec)
    if meta.findtext("id", "").lower() != name.lower() or meta.findtext("version") != version:
        ctx.issue(target, "nuspec_identity_mismatch", ref)
    values = [(n.get("type", "unknown"), n.text) for n in meta.findall("license")]
    values.extend(("url", n.text) for n in meta.findall("licenseUrl"))
    return _licenses(ctx, target, values, ref, folder)


def _references(project, tag):
    return {n.get("Include").lower(): n.get("VersionOverride") or n.get("Version")
            or n.findtext("Version") for n in project.iter(tag) if n.get("Include")}


def _project_path(ctx, base, raw):
    if PureWindowsPath(raw).anchor and not Path(raw).is_absolute():
        raise ValueError("foreign project path")
    path = Path(os.path.abspath(base / raw.replace("\\", "/")))
    if not path.is_relative_to(ctx.root) or path.resolve() != path:
        raise ValueError("project path outside root")
    return path


def _nuget_graph(ctx, target, path, project, central, assets, evidence):
    config = target["configuration"]
    tfm = config.partition("/")[0]
    restore = assets["project"]["restore"]
    if assets["version"] not in (3, 4) or restore.get("projectStyle") != "PackageReference":
        ctx.issue(target, "assets_unsupported", evidence, "unsupported")
        return
    if Path(restore["projectPath"]) != path or Path(restore.get("projectUniqueName", path)) != path:
        ctx.issue(target, "assets_project_mismatch", evidence)
    if any(log.get("level", "").lower() == "error" for log in assets.get("logs", [])):
        ctx.issue(target, "restore_error", evidence)
    frameworks = assets["project"]["frameworks"]
    if config not in assets["targets"] or tfm not in frameworks:
        ctx.issue(target, "framework_missing", evidence, "failed")
        return

    items = assets["targets"][config]
    caches = []
    for raw in assets["packageFolders"]:
        try:
            caches.append(_cache(ctx, raw))
        except ValueError:
            # Restore may list fallback directories which were never used.
            # Missing evidence is reported per package below.
            continue
    keys = {}
    identities = {}
    versions = {}
    for identity, row in sorted(items.items()):
        name, version = identity.rsplit("/", 1)
        if not re.fullmatch(r"[\w.-]+", name) or not re.fullmatch(r"\d+(?:\.\d+){1,3}(?:[-+][\w.+-]+)?", version):
            raise ValueError("invalid NuGet identity")
        library = assets["libraries"][identity]
        if library["type"] != row["type"] or name.lower() in keys:
            raise ValueError("ambiguous NuGet library")
        if row["type"] == "project":
            other = _project_path(ctx, path.parent, library["msbuildProject"])
            key = "project:" + ctx.ref(other)
        elif row["type"] == "package":
            key = "pkg:nuget/" + name + "@" + version
            try:
                licenses = _nuspec(ctx, target, caches, library, name, version)
            except _INVALID as exc:
                ctx.issue(target, "nuspec_invalid", identity, detail=str(exc))
                licenses = _licenses(ctx, target, [], identity)
            target["components"].append(dict(id=key, name=name, version=version,
                location=name.lower(), purl=key, licenses=licenses))
        else:
            raise ValueError("unsupported library type")
        identities[identity] = keys[name.lower()] = key
        versions[name.lower()] = version

    def connect(parent, name):
        child = keys.get(name.lower())
        if not child:
            ctx.issue(target, "unresolved_edge", evidence, detail=name)
        else:
            target["edges"].append({"from": parent, "to": child, "kind": "dependency"})

    for identity, row in items.items():
        for name, constraint in row.get("dependencies", {}).items():
            connect(identities[identity], name)
            actual = versions.get(name.lower())
            if actual and not _nuget_satisfies(actual, constraint):
                ctx.issue(target, "dependency_version_mismatch", evidence,
                          detail=f"{identity} requires {name} {constraint}, resolved {actual}")
    root = target["root_id"]
    direct = {name.lower(): value for name, value in frameworks[tfm].get("dependencies", {}).items()}
    references = _references(project, "PackageReference")
    for name, metadata in direct.items():
        connect(root, name)
        if name not in references:
            if not metadata.get("autoReferenced") and not metadata.get("isImplicitlyDefined"):
                ctx.issue(target, "stale_package_reference", evidence, detail=name)
            elif name in versions and not _nuget_satisfies(versions[name], metadata.get("version")):
                ctx.issue(target, "package_version_mismatch", evidence, detail=name)
    for name, version in references.items():
        expected = version or central.get(name)
        if name not in direct or not keys.get(name, "").startswith("pkg:"):
            ctx.issue(target, "package_reference_missing", evidence, detail=name)
        elif not expected or not _version_agrees(expected, versions[name], direct[name].get("version")):
            ctx.issue(target, "package_version_mismatch" if version else "central_version_mismatch",
                      evidence, detail=f"{name} requested {expected}, restored {direct[name].get('version')}, "
                                       f"resolved {versions[name]}")
    expected = {_project_path(ctx, path.parent, n.attrib["Include"])
                for n in project.iter("ProjectReference")}
    actual = {_project_path(ctx, path.parent, value["projectPath"])
              for value in restore["frameworks"][tfm].get("projectReferences", {}).values()}
    if expected != actual:
        ctx.issue(target, "project_reference_mismatch", evidence)
    for other in sorted(actual):
        key = "project:" + ctx.ref(other)
        if key not in keys.values() or not other.is_file():
            ctx.issue(target, "project_reference_missing", evidence)
        else:
            target["edges"].append({"from": root, "to": key, "kind": "project"})
    _paths(ctx, target)


def _nuget_bounds(spec):
    spec = spec.replace(" ", "")
    if not spec.startswith(("[", "(")):
        return _version_key(spec, nuget=True), True, None, False
    if not spec.endswith(("]", ")")):
        raise ValueError("invalid NuGet range")
    lo, sep, hi = spec[1:-1].partition(",")
    if not sep:
        if not (spec.startswith("[") and spec.endswith("]") and lo):
            raise ValueError("invalid NuGet pin")
        hi = lo
    return (_version_key(lo, nuget=True) if lo else None, spec.startswith("["),
            _version_key(hi, nuget=True) if hi else None, spec.endswith("]"))


def _nuget_satisfies(actual, spec):
    if not spec:
        return False
    lo, inclusive_lo, hi, inclusive_hi = _nuget_bounds(spec)
    key = _version_key(actual, nuget=True)
    return ((lo is None or key > lo or (inclusive_lo and key == lo))
            and (hi is None or key < hi or (inclusive_hi and key == hi)))


def _version_agrees(requested, actual, restored):
    if not restored or not _nuget_satisfies(actual, requested) or not _nuget_satisfies(actual, restored):
        return False
    if _nuget_bounds(requested) == _nuget_bounds(restored):
        return True
    return not requested.startswith(("[", "(")) and _nuget_bounds(restored) == _nuget_bounds(f"[{requested}]")


def _nuget(ctx, path):
    file = path.parent / "obj/project.assets.json"
    evidence = ctx.ref(file)
    configs = set()
    error = None
    try:
        project = _xml(ctx.read(path))
        configs.update(value.strip() for n in project.iter()
                       if n.tag in ("TargetFramework", "TargetFrameworks")
                       for value in (n.text or "").split(";") if value.strip())
        declared = configs.copy()
        runtimes = {value.strip() for n in project.iter()
                    if n.tag in ("RuntimeIdentifier", "RuntimeIdentifiers")
                    for value in (n.text or "").split(";") if value.strip()}
        configs.update(f"{tfm}/{rid}" for tfm in declared for rid in runtimes)
        central = {}
        for parent in path.parents:
            props = parent / "Directory.Packages.props"
            if props.is_file():
                central = _references(_xml(ctx.read(props)), "PackageVersion")
                break
            if parent == ctx.root:
                break
        assets = json.loads(ctx.read(file))
        ctx.tools.append(dict(name="NuGet assets", version=str(assets["version"]),
                              raw_ref=evidence, outcome="read"))
        restored_runtimes = set(assets["project"].get("runtimes", {}))
        configs.update(assets["targets"])
        configs.update(assets["project"]["frameworks"])
        configs.update(assets["project"]["restore"].get("originalTargetFrameworks", []))
        if not configs:
            raise ValueError("empty frameworks")
    except _INVALID as exc:
        error = ("assets_missing" if not file.is_file() else "assets_invalid", str(exc))
    for config in sorted(configs or {"unknown"}):
        target = ctx.target(path, "nuget", config, "project:" + ctx.ref(path))
        if error:
            ctx.issue(target, error[0], evidence, "failed", error[1])
            continue
        try:
            tfm, _, rid = config.partition("/")
            if declared and tfm not in declared:
                ctx.issue(target, "stale_framework", evidence, detail=tfm)
            if not rid and runtimes and restored_runtimes and restored_runtimes != runtimes:
                ctx.issue(target, "runtime_identifier_mismatch", evidence,
                          detail=f"requested {sorted(runtimes)}, restored {sorted(restored_runtimes)}")
            if rid and runtimes and rid not in runtimes:
                ctx.issue(target, "stale_runtime_identifier", evidence, detail=rid)
            if rid and config not in assets["targets"]:
                ctx.issue(target, "runtime_target_missing", evidence, "failed", config)
                continue
            _nuget_graph(ctx, target, path, project, central, assets, evidence)
        except _INVALID as exc:
            ctx.issue(target, "assets_invalid", evidence, "failed", str(exc))


def _report_files(base, files):
    # Custom output directories may also contain source files.
    if "snapshot.json" in files and "components.csv" in files:
        path = base / "snapshot.json"
        try:
            if path.resolve() == path:
                report = json.loads(path.read_bytes())
                if (isinstance(report, dict) and report.get("schema_version") == 1
                        and {"source_sha256", "inputs", "targets", "issues", "tools"} <= report.keys()):
                    return {"snapshot.json", "components.csv", "diff.json"}
        except _INVALID:
            pass
    return set()


def _source_files(root, roots, failure):
    """Yield direct collection inputs without running dependency tools."""
    if not roots or isinstance(roots, str):
        raise ValueError("expected a sequence of roots")
    for raw in roots:
        path = _inside(root, raw)
        if not raw or not path.is_dir():
            raise ValueError("invalid dependency root")
        for folder, subdirs, files in os.walk(path, onerror=failure):
            base = Path(folder)
            subdirs[:] = sorted(d for d in subdirs if d.lower() not in _SKIP
                                and (base.name.lower(), d.lower()) != ("work", "dependency-license"))
            for name in subdirs.copy():
                child = base / name
                if child.resolve() != child:
                    subdirs.remove(name)
                    failure(OSError(1, "redirected directory", str(child)))
            for name in sorted(set(files) - _report_files(base, files)):
                file = base / name
                if raw == "." and file.relative_to(root).as_posix() in {
                    ".schedule.lock", ".process-runner/.schedule.lock", "gantt-history.json",
                }:
                    continue
                if name == "process-history.json" and (base == root or base.parent.name == "work"):
                    continue
                yield file


def collect(root, *, roots=(".",)):
    """Collect under repository-relative roots. Bind source bytes before invoking npm."""
    root = Path(root).resolve(strict=True)
    ctx = _Collection(root)
    directories = set()
    projects = set()

    def failure(exc):
        target = ctx.target(Path(exc.filename) if exc.filename else root, "filesystem")
        ctx.issue(target, "input_unreadable", target["project"], "failed", str(exc))

    for file in _source_files(root, roots, failure):
        if file.name in _LOCKS | {"package.json", "package-lock.json"}:
            directories.add(file.parent)
        if file.suffix.lower() in {".csproj", ".fsproj", ".vbproj"}:
            projects.add(file)
        if file.name == "packages.config":
            target = ctx.target(file, "nuget")
            ctx.issue(target, "packages_config_unsupported", ctx.ref(file), "unsupported")
        try:
            ctx.read(file)
        except (OSError, ValueError) as exc:
            failure(OSError(1, str(exc), str(file)))
    claimed = set()
    for directory in sorted(directories):
        if directory not in claimed:
            _npm(ctx, directory, claimed)
    for path in sorted(projects):
        _nuget(ctx, path)
    if not ctx.targets:
        target = ctx.target(root, "unknown")
        ctx.issue(target, "no_supported_projects", ".", "unsupported")
    inputs = [dict(path=p, sha256=h) for p, h in sorted(ctx.inputs.items())]
    return dict(schema_version=1, source_sha256=_sha(_json(inputs).encode()), inputs=inputs,
                tools=ctx.tools, targets=ctx.targets, issues=ctx.issues)


def _groups(snapshot):
    groups = defaultdict(list)
    if snapshot["schema_version"] != 1 or not snapshot["targets"] or not re.fullmatch(
            "[a-f0-9]{64}", snapshot["source_sha256"]):
        raise ValueError("invalid snapshot")
    for target in snapshot["targets"]:
        scope = tuple(target[k] for k in ("project", "ecosystem", "configuration"))
        names = {c["id"]: (c["name"], c["location"] or "") for c in target["components"]}
        names[target["root_id"]] = ("", "")
        parents = defaultdict(list)
        for edge in target["edges"]:
            parent = edge["from"]
            parents[edge["to"]].append((names.get(parent, (parent, "")), edge["kind"]))
        for row in target["components"]:
            groups[scope + names[row["id"]]].append((row, names, sorted(parents[row["id"]])))
    return groups


def _semantics(pair):
    row, names, parents = pair
    licenses = sorted(_json({k: v for k, v in entry.items() if k != "evidence_ref"})
                      for entry in row["licenses"])
    paths = sorted([[names.get(k, (k, "")) for k in path] for path in row["paths"]])
    return {"version": row["version"], "license": licenses,
            "path": (row["direct"], paths, parents, sorted(row.get("locations", [])))}


def _complete(snapshot):
    return bool(snapshot["targets"]) and not snapshot["issues"] and all(
        target["status"] == "complete" for target in snapshot["targets"])


def _coverage(snapshot):
    # A failed sibling project does not erase evidence for healthy targets.
    return {(t["project"], t["ecosystem"], t["configuration"]): t["status"] == "complete"
            for t in snapshot["targets"]}


def compare(before, after):
    """Match exact versions first. Preserve ambiguous residuals as separate changes."""
    left, right = _groups(before), _groups(after)
    previous, current = _coverage(before), _coverage(after)
    before_ok, after_ok = _complete(before), _complete(after)
    changes = []
    for key in sorted(left.keys() | right.keys()):
        old, new = left[key], right[key]
        scope = dict(zip(("project", "ecosystem", "configuration"), key))

        def record(kind, a=None, b=None):
            changes.append(dict(target=scope, kind=kind, before=a and a[0], after=b and b[0]))

        pairs = []
        for a in old.copy():
            match = next((b for b in new if a[0]["version"] == b[0]["version"]), None)
            if match:
                old.remove(a)
                new.remove(match)
                pairs.append((a, match))
        if len(old) == len(new) == 1:
            pairs.append((old.pop(), new.pop()))
        for a, b in pairs:
            first, second = _semantics(a), _semantics(b)
            for kind in first:
                if first[kind] != second[kind]:
                    record(kind, a, b)
        if current.get(key[:3], after_ok):
            for a in old:
                record("removed", a)
        if previous.get(key[:3], before_ok):
            for b in new:
                record("added", None, b)
    return dict(before_sha256=before["source_sha256"], after_sha256=after["source_sha256"],
                changes=changes, complete=before_ok and after_ok)


def _components_csv(report):
    csv_file = io.StringIO(newline="")
    fields = ("project", "ecosystem", "configuration", "status", "id", "name", "version",
              "location", "locations", "alias", "purl", "direct", "paths", "licenses")
    writer = csv.DictWriter(csv_file, fieldnames=fields)
    writer.writeheader()
    for target in report["targets"]:
        for row in target["components"]:
            values = {k: row.get(k, target.get(k)) for k in fields}
            for field in ("paths", "licenses", "locations"):
                values[field] = _json(values[field])
            writer.writerow(values)
    return csv_file.getvalue().encode("utf-8-sig")


def _generated_diff(out):
    """Require an intact previous report and a Core diff bound to that snapshot."""
    try:
        path = out / "diff.json"
        snapshot = out / "snapshot.json"
        components = out / "components.csv"
        if any(not p.is_file() or p.resolve() != p for p in (path, snapshot, components)):
            return False
        data = path.read_bytes()
        diff = json.loads(data)
        if (not isinstance(diff, dict)
                or diff.keys() != {"before_sha256", "after_sha256", "changes", "complete"}
                or not re.fullmatch("[a-f0-9]{64}", diff["before_sha256"])
                or not isinstance(diff["complete"], bool)
                or not isinstance(diff["changes"], list)
                or data != _json(diff).encode()):
            return False
        for change in diff["changes"]:
            if (change.keys() != {"target", "kind", "before", "after"}
                    or change["target"].keys() != {"project", "ecosystem", "configuration"}
                    or change["kind"] not in {"added", "removed", "version", "license", "path"}):
                return False
            for side, absent in (("before", "added"), ("after", "removed")):
                row = change[side]
                if change["kind"] == absent:
                    if row is not None:
                        return False
                elif not {"id", "name", "version", "location", "direct", "paths", "licenses"} <= row.keys():
                    return False
        prior = json.loads(snapshot.read_bytes())
        if (prior.keys() != {"schema_version", "source_sha256", "inputs", "targets", "issues", "tools"}
                or not all(isinstance(prior[k], list) for k in ("inputs", "targets", "issues", "tools"))
                or prior["source_sha256"] != diff["after_sha256"]
                or prior["source_sha256"] != _sha(_json(prior["inputs"]).encode())):
            return False
        _groups(prior)
        return components.read_bytes() == _components_csv(prior)
    except _INVALID:
        return False


def write_report(report, out, diff=None):
    """Write each artifact atomically and return paths relative to out."""
    out = Path(out).absolute()
    if out.resolve() != out:
        raise ValueError("redirected output directory")
    out.mkdir(parents=True, exist_ok=True)
    index = {}

    def save(name, data):
        path = out / name
        with tempfile.NamedTemporaryFile(dir=out, delete=False) as stream:
            temp = Path(stream.name)
            try:
                stream.write(data)
                stream.close()
                temp.replace(path)
            finally:
                temp.unlink(missing_ok=True)
        index[name] = dict(path=name, sha256=_sha(data))

    csv_data = _components_csv(report)
    if diff is None and _generated_diff(out):
        (out / "diff.json").unlink(missing_ok=True)
    save("components.csv", csv_data)
    if diff is not None:
        save("diff.json", _json(diff).encode())
    save("snapshot.json", _json(report).encode())
    return index


def main(argv=None):
    parser = argparse.ArgumentParser(prog="xrefkit dependency-license")
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--out", type=Path)
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return exc.code
    try:
        snapshot = collect(args.root)
        diff = None
        if args.baseline:
            diff = compare(json.loads(args.baseline.read_bytes()), snapshot)
        print(json.dumps(write_report(snapshot, args.out or args.root / "work/dependency-license", diff)))
        return int(not _complete(snapshot) or bool(diff and not diff["complete"]))
    except _INVALID as exc:
        print(f"dependency-license: {exc}", file=sys.stderr)
        return 1
