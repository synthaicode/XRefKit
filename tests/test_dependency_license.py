"""Offline W03–04 contract. Artifact indexes map filenames to path/sha256."""
import csv
import hashlib
import json
import subprocess
from copy import deepcopy
from pathlib import Path

import pytest

from xrefkit import cli


@pytest.fixture
def api():
    from xrefkit import dependency_license
    return dependency_license


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def npm_project(root, single=False, empty=False):
    root.mkdir(parents=True, exist_ok=True)
    manifest = {"name": root.name.lower(), "version": "1.0.0"}
    packages = {"": manifest}
    graph = {"root": []}
    if not empty:
        manifest["devDependencies"] = {"a": "1.0.0"}
        graph.update(root=["a"], a=[])
        packages["node_modules/a"] = {"version": "1.0.0", "dev": True, "license": "MIT"}
        if not single:
            manifest["optionalDependencies"] = {"b": "1.0.0"}
            packages["node_modules/a"].update(dev=False, dependencies={"x": "1.0.0"})
            packages["node_modules/b"] = dict(version="1.0.0", license="ISC", optional=True,
                                              peerDependencies={"x": "^1"}, dependencies={"x2": "npm:x@2.0.0"})
            packages["node_modules/x"] = dict(version="1.0.0", license="MIT", dependencies={"a": "^1"})
            packages["node_modules/b/node_modules/x2"] = dict(name="x", version="2.0.0", license="MIT")
            graph.update(root=["a", "b"], a=["x"], b=["x", "x2"], x=["a"], x2=[])
    save(root / "package.json", manifest)
    save(root / "package-lock.json", dict(name=manifest["name"], version="1.0.0",
                                          lockfileVersion=3, packages=packages))
    components = []
    for ref in list(graph)[1:]:
        name = ref[0]
        version = "2.0.0" if ref == "x2" else "1.0.0"
        components.append({"bom-ref": ref, "name": name, "version": version, "type": "library",
                           "purl": f"pkg:npm/{name}@{version}",
                           "licenses": [{"license": {"id": "ISC" if ref == "b" else "MIT"}}]})
    if "x2" in graph:
        components[-1]["properties"] = [{"name": "cdx:npm:package:path",
                                         "value": "node_modules/b/node_modules/x2"}]
    return {"bomFormat": "CycloneDX", "specVersion": "1.5", "version": 1,
            "metadata": {"component": {"bom-ref": "root", "name": manifest["name"],
                                       "version": "1.0.0", "type": "application"}},
            "components": components,
            "dependencies": [{"ref": k, "dependsOn": v} for k, v in graph.items()]}


@pytest.fixture
def npm(monkeypatch):
    responses = {}
    calls = []

    def run(args, **kw):
        assert Path(args[0]).stem.lower() == "npm"
        value = "11.21.3"
        code = 0
        if "--version" not in args:
            assert {"sbom", "--package-lock-only", "--sbom-format=cyclonedx", "--include=dev",
                    "--include=optional", "--include=peer", "--ignore-scripts", "--offline"} <= set(args)
            cwd = Path(kw["cwd"]).resolve()
            calls.append(cwd)
            reply = responses[cwd]
            if reply == "missing":
                raise FileNotFoundError("npm")
            if reply == "timeout":
                raise subprocess.TimeoutExpired(args, 10)
            code = int(reply == "nonzero")
            value = "{" if reply == "invalid" else json.dumps(reply)
        err = "npm failed" if code else ""
        if not (kw.get("text") or kw.get("encoding") or kw.get("universal_newlines")):
            value, err = value.encode(), err.encode()
        result = subprocess.CompletedProcess(args, code, value, err)
        if kw.get("check"):
            result.check_returncode()
        return result

    monkeypatch.setattr(subprocess, "run", run)
    return responses, calls


def indexed(index, out, name):
    entry = index[name]
    path = out / entry["path"]
    assert path.resolve() == (out / name).resolve()
    assert digest(path) == entry["sha256"]
    return path


@pytest.mark.parametrize("mode", ["cycle", "single", "empty"])
def test_n1_n3_graph_and_reproducible_cli(tmp_path, npm, api, capsys, mode):
    replies, calls = npm
    app = tmp_path / "app"
    bom = replies[app] = npm_project(app, mode == "single", mode == "empty")
    for folder in ("node_modules/other", "work/dependency-license/generated"):
        save(app / folder / "package.json", {})
    lock = app / "package-lock.json"
    original = digest(lock)
    args = ["dependency-license", "--root", str(tmp_path)]
    assert cli.main(args) == 0
    index = json.loads(capsys.readouterr().out)
    out = tmp_path / "work/dependency-license"
    first = indexed(index, out, "snapshot.json")
    indexed(index, out, "components.csv")
    snap = json.loads(first.read_bytes())
    assert snap["schema_version"] == 1 and not snap["issues"]
    assert {i["path"]: i["sha256"] for i in snap["inputs"]}["app/package-lock.json"] == original
    assert any(t["name"] == "npm" and t["version"] == "11.21.3" and t["outcome"]
               and t["raw_ref"] for t in snap["tools"])
    target, = snap["targets"]
    assert target["status"] == "complete" and target["ecosystem"] == "npm"
    assert calls == [app]
    ids = {(c["name"], c["version"]): c["id"] for c in target["components"]}
    assert len(set(ids.values())) == len(target["components"]) == {"cycle": 4, "single": 1, "empty": 0}[mode]
    root = target["root_id"]
    assert root not in ids.values()
    assert sorted(c["name"] for c in target["components"] if c["direct"]) == {
        "cycle": ["a", "b"], "single": ["a"], "empty": []}[mode]
    if mode == "cycle":
        a, b, x, y = (ids[(n, v + ".0.0")] for n, v in ("a1", "b1", "x1", "x2"))
        assert len(target["edges"]) == 6
        assert {(e["from"], e["to"], e["kind"]) for e in target["edges"]} == {
            (root, a, "dev"), (root, b, "optional"), (a, x, "dependency"),
            (b, x, "peer"), (b, y, "dependency"), (x, a, "dependency")}
        paths = {c["id"]: c["paths"] for c in target["components"]}
        assert sorted(paths[x]) == sorted([[root, a, x], [root, b, x]])
        nested, = [c for c in target["components"] if c["id"] == y]
        assert (nested["alias"], nested["location"]) == ("x2", "node_modules/b/node_modules/x2")
        assert paths[y] == [[root, b, y]]
    bom["components"].reverse()
    bom["metadata"]["timestamp"] = "2026-12-03T00:00:00Z"
    other = tmp_path / "work/second"
    assert cli.main(args + ["--baseline", str(first), "--out", str(other)]) == 0
    index = json.loads(capsys.readouterr().out)
    second = json.loads(indexed(index, other, "snapshot.json").read_bytes())
    assert second["source_sha256"] == snap["source_sha256"]
    assert json.loads(indexed(index, other, "diff.json").read_bytes())["changes"] == []
    assert digest(lock) == original


def test_n1_shortest_path_tie_uses_component_id(tmp_path, npm, api):
    bom = npm[0][tmp_path] = npm_project(tmp_path, single=True)
    lock = tmp_path / "package-lock.json"
    data = json.loads(lock.read_bytes())
    packages = data["packages"]
    packages["node_modules/a"]["dependencies"] = {"c": "1.0.0", "d": "1.0.0"}
    bom["dependencies"][1]["dependsOn"] = ["c", "d"]
    for name in ("c", "d", "z"):
        row = packages["node_modules/" + name] = dict(version="1.0.0", license="MIT")
        if name != "z":
            row["dependencies"] = {"z": "1.0.0"}
        bom["components"].append(dict(deepcopy(bom["components"][0]), name=name,
                                      purl=f"pkg:npm/{name}@1.0.0", **{"bom-ref": name}))
        bom["dependencies"].append({"ref": name, "dependsOn": list(row.get("dependencies", {}))})
    for _ in range(2):
        save(lock, data)
        target, = api.collect(tmp_path)["targets"]
        assert target["status"] == "complete"
        nodes = {c["name"]: c for c in target["components"]}
        a, c, d, z = [nodes[k]["id"] for k in "acdz"]
        root = target["root_id"]
        assert sorted((e["from"], e["to"]) for e in target["edges"]) == sorted(
            [(root, a), (a, c), (a, d), (c, z), (d, z)])
        assert nodes["z"]["paths"] == [[root, a, min(c, d), z]]
        next(e for e in bom["dependencies"] if e["ref"] == "a")["dependsOn"].reverse()
        bom["dependencies"].reverse()
        bom["components"].reverse()
        packages["node_modules/a"]["dependencies"] = {"d": "1.0.0", "c": "1.0.0"}


@pytest.mark.parametrize("fault", [
    "no_lock", "range", "format", "broken_lock", "unresolved", "orphan", "license",
    "missing", "timeout", "nonzero", "invalid", "pnpm-lock.yaml", "yarn.lock"])
def test_n3_partial_collection_never_reuses_success(tmp_path, npm, api, capsys, fault):
    replies, _ = npm
    good, bad = tmp_path / "good", tmp_path / "bad"
    replies[good] = npm_project(good, single=True)
    bom = replies[bad] = npm_project(bad, single=True)
    args = ["dependency-license", "--root", str(tmp_path)]
    assert cli.main(args) == 0
    capsys.readouterr()
    out = tmp_path / "work/dependency-license"
    before = json.loads((out / "snapshot.json").read_bytes())
    lock = bad / "package-lock.json"
    data = json.loads(lock.read_bytes())
    unsupported = fault in ("pnpm-lock.yaml", "yarn.lock")
    if unsupported or fault == "no_lock":
        lock.unlink()
        if unsupported:
            (bad / fault).touch()
    elif fault == "range":
        save(bad / "package.json", dict(data["packages"][""], devDependencies={"a": "^2"}))
    elif fault == "format":
        save(lock, dict(data, lockfileVersion=999))
    elif fault == "broken_lock":
        lock.write_bytes(b"{")
    elif fault == "unresolved":
        bom["dependencies"][0]["dependsOn"].append("missing")
    elif fault == "orphan":
        bom["components"].append({"bom-ref": "z", "name": "z", "version": "1.0.0", "type": "library"})
    elif fault == "license":
        del bom["components"][0]["licenses"]
        del data["packages"]["node_modules/a"]["license"]
        save(lock, data)
    else:
        replies[bad] = fault
    assert cli.main(args) == 1
    index = json.loads(capsys.readouterr().out)
    after = json.loads(indexed(index, out, "snapshot.json").read_bytes())
    ok, = [t for t in after["targets"] if t["project"].startswith("good")]
    failed, = [t for t in after["targets"] if t["project"].startswith("bad")]
    assert ok["status"] == "complete" and ok["components"][0]["name"] == "a"
    assert failed["status"] in ({"unsupported"} if unsupported else {"failed", "partial"})
    assert any("bad" in str(i["target"]) and i["code"] and i["evidence_ref"] for i in after["issues"])
    assert not any(c["kind"] == "removed" for c in api.compare(before, after)["changes"])


EXPR = "(MIT OR Apache-2.0) AND GPL-2.0-only WITH Classpath-exception-2.0"
MIT = '<license type="expression">MIT</license>'


def nuget(root, declaration=MIT):
    cache = root / ".packages"
    project = root / "App/App.csproj"
    lib = root / "Lib/Lib.csproj"
    project.parent.mkdir()
    lib.parent.mkdir()
    (root / "Directory.Packages.props").write_text(
        "<Project><PropertyGroup><ManagePackageVersionsCentrally>true</ManagePackageVersionsCentrally>"
        '</PropertyGroup><ItemGroup><PackageVersion Include="A" Version="1.0.0"/>'
        '<PackageVersion Include="C" Version="1.0.0"/></ItemGroup></Project>')
    for path, name in ((project, "A"), (lib, "C")):
        reference = '<ProjectReference Include="../Lib/Lib.csproj"/>' if name == "A" else ""
        path.write_text('<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup>'
                        '<TargetFrameworks>net8.0;net9.0</TargetFrameworks></PropertyGroup>'
                        f'<ItemGroup><PackageReference Include="{name}"/>{reference}</ItemGroup></Project>')
        targets, libraries, frameworks = {}, {}, {}
        for key in ("net8.0", "net9.0", "net9.0/win-x64"):
            tfm = key.split("/")[0]
            frameworks[tfm] = {"targetAlias": tfm, "dependencies": {
                name: {"target": "Package", "version": "[1.0.0, )", "versionCentrallyManaged": True}}}
            items = targets[key] = {"C/1.0.0": {"type": "package"}}
            if name == "A":
                items["Lib/1.0.0"] = {"type": "project", "dependencies": {"C": "1.0.0"}}
                items["A/1.0.0"] = {"type": "package", "dependencies": {"B": "[1.0.0, 3.0.0)"}}
                items["B/1.0.0" if tfm == "net8.0" else "B/2.0.0"] = {"type": "package"}
                if "/" in key:
                    items["D/1.0.0"] = {"type": "package"}
                    items["A/1.0.0"]["dependencies"]["D"] = "1.0.0"
            for identity, item in items.items():
                if item["type"] == "project":
                    libraries[identity] = dict(type="project", path="../Lib/Lib.csproj",
                                               msbuildProject="../Lib/Lib.csproj")
                    continue
                pkg, version = identity.split("/")
                folder = cache / identity.lower()
                folder.mkdir(parents=True, exist_ok=True)
                spec = folder / (pkg.lower() + ".nuspec")
                spec.write_text('<package xmlns="http://schemas.microsoft.com/packaging/2013/05/nuspec.xsd">'
                                f'<metadata><id>{pkg}</id><version>{version}</version>'
                                f'{declaration if pkg == "A" else MIT}</metadata></package>')
                libraries[identity] = dict(type="package", path=identity.lower(), files=[spec.name])
        restore = dict(projectPath=str(path), projectName=path.stem, projectUniqueName=str(path),
                       packagesPath=str(cache), projectStyle="PackageReference",
                       originalTargetFrameworks=list(frameworks), frameworks={
                           tfm: {"projectReferences": {str(lib): {"projectPath": str(lib)}} if reference else {}}
                           for tfm in frameworks})
        save(path.parent / "obj/project.assets.json", dict(
            version=3, targets=targets, libraries=libraries, packageFolders={str(cache) + "/": {}},
            project=dict(restore=restore, frameworks=frameworks)))
    return cache / "a/1.0.0"


def app_targets(snapshot):
    rows = [t for t in snapshot["targets"] if t["project"] == "App/App.csproj"]
    assert rows
    return rows


CONFIGS = {"net8.0", "net9.0", "net9.0/win-x64"}


def assert_graph(t, lib):
    key = t["configuration"]
    expected = {"C": "1.0.0"}
    if lib:
        expected.update(A="1.0.0", B="1.0.0" if key == "net8.0" else "2.0.0")
        if "/" in key:
            expected["D"] = "1.0.0"
    assert t["status"] == "complete"
    assert len(t["components"]) == len(expected)
    assert {c["name"]: c["version"] for c in t["components"]} == expected
    assert [c["name"] for c in t["components"] if c["direct"]] == ["A" if lib else "C"]
    ids = {c["name"]: c["id"] for c in t["components"]}
    root = t["root_id"]
    assert len({root, *ids.values()}) == len(ids) + 1
    edges = [(root, ids["C"])]
    if lib:
        assert lib not in {root, *ids.values()}
        edges = [(root, ids["A"]), (ids["A"], ids["B"]), (root, lib), (lib, ids["C"])]
        if "D" in ids:
            edges.append((ids["A"], ids["D"]))
    assert sorted((e["from"], e["to"]) for e in t["edges"]) == sorted(edges)


def lib_roots(snap):
    libs = [t for t in snap["targets"] if t["project"] == "Lib/Lib.csproj"]
    assert len(libs) == 3 and {t["configuration"] for t in libs} == CONFIGS
    for t in libs:
        assert_graph(t, None)
    return {t["configuration"]: t["root_id"] for t in libs}


def test_g1_assets_are_scoped_by_framework_and_runtime(tmp_path, api):
    nuget(tmp_path)
    snap = api.collect(tmp_path)
    libs = lib_roots(snap)
    targets = app_targets(snap)
    assert len(snap["targets"]) == 6 and len(targets) == 3
    assert {t["configuration"] for t in targets} == CONFIGS
    for t in targets:
        assert_graph(t, libs[t["configuration"]])


def assert_issue(snap, t, code):
    assert any(i["target"] == {"project": t["project"], "configuration": t["configuration"]}
               and i["code"] == code and i["evidence_ref"] for i in snap["issues"]), (t, code)


@pytest.mark.parametrize("case", ["expression", "file", "missing_file", "escape", "url", "missing",
                                  "conflict", "unknown"])
def test_g2_license_evidence(tmp_path, api, case, monkeypatch):
    url = "https://example.invalid/license"
    declarations = {
        "expression": f'<license type="expression">{EXPR}</license>',
        "file": '<license type="file">LICENSE</license>',
        "missing_file": '<license type="file">LICENSE</license>',
        "escape": '<license type="file">../LICENSE</license>',
        "url": f"<licenseUrl>{url}</licenseUrl>", "missing": "",
        "conflict": MIT + '<license type="expression">ISC</license>',
        "unknown": '<license type="expression">NoSuchLicense-888</license>'}
    folder = nuget(tmp_path, declarations[case])
    monkeypatch.setattr("socket.getaddrinfo", lambda *a, **k: pytest.fail("unexpected network lookup"))
    body = folder / "LICENSE"
    if case == "file":
        body.write_bytes(b"terms\r\n\xff")
    (folder.parent / "LICENSE").write_bytes(b"outside")
    snap = api.collect(tmp_path)
    targets = app_targets(snap)
    assert len(targets) == 3 and {t["configuration"] for t in targets} == CONFIGS
    for t in targets:
        a, = [c for c in t["components"] if c["name"] == "A"]
        licenses = a["licenses"]
        if case in ("expression", "file"):
            assert t["status"] == "complete"
            entry, = licenses
            assert entry["kind"] == case and entry["evidence_ref"]
            if case == "expression":
                assert entry["expression"] == entry["raw"] == EXPR
            else:
                assert entry["path"] == "LICENSE" and entry["sha256"] == digest(body)
        else:
            assert t["status"] == "partial"
            assert_issue(snap, t, {
                "missing_file": "license_file_missing", "escape": "license_file_escape",
                "url": "license_url_only", "missing": "license_missing",
                "conflict": "license_conflict", "unknown": "license_expression_unknown"}[case])
            if case == "url":
                assert any(l["kind"] == "url" and l["url"] == url for l in licenses)
            if case == "missing":
                assert licenses[0]["kind"] == "unknown"
            if case == "escape":
                assert all(l["sha256"] is None for l in licenses)


@pytest.mark.parametrize("case", ["missing", "foreign", "restore", "tfm", "central", "nuspec", "legacy"])
def test_g3_incomplete_restore(tmp_path, api, case):
    if case == "legacy":
        (tmp_path / "packages.config").write_text('<packages><package id="A" version="1.0.0"/></packages>')
        snap = api.collect(tmp_path)
        legacy, = snap["targets"]
        assert legacy["project"] == "packages.config" and legacy["status"] == "unsupported"
        assert_issue(snap, legacy, "packages_config_unsupported")
        return
    folder = nuget(tmp_path)
    path = tmp_path / "App/obj/project.assets.json"
    data = json.loads(path.read_bytes())
    if case == "foreign":
        data["project"]["restore"]["projectPath"] = str(tmp_path / "Lib/Lib.csproj")
    elif case == "restore":
        data["logs"] = [{"code": "NU1101", "level": "Error", "message": "Could not find A"}]
    elif case == "tfm":
        del data["targets"]["net8.0"]
    elif case == "central":
        props = tmp_path / "Directory.Packages.props"
        props.write_text(props.read_text().replace("1.0.0", "3.0.0", 1))
    elif case == "nuspec":
        (folder / "a.nuspec").unlink()
    save(path, data)
    if case == "missing":
        path.unlink()
    snap = api.collect(tmp_path)
    targets = app_targets(snap)
    libs = lib_roots(snap)
    configs = CONFIGS - ({"net9.0/win-x64"} if case == "missing" else set())
    assert len(targets) == len(configs) and {t["configuration"] for t in targets} == configs
    for t in targets:
        if case == "tfm" and t["configuration"] != "net8.0":
            assert_graph(t, libs[t["configuration"]])
            continue
        assert t["status"] in {"partial", "failed"}
        assert_issue(snap, t, {
            "missing": "assets_missing", "foreign": "assets_project_mismatch",
            "restore": "restore_error", "tfm": "framework_missing",
            "central": "central_version_mismatch", "nuspec": "nuspec_missing"}[case])


def test_d1_matching_and_lossless_csv(tmp_path, api, npm):
    npm[0][tmp_path] = npm_project(tmp_path, single=True)
    before = api.collect(tmp_path)
    t, = before["targets"]
    sample, = t["components"]
    root = t["root_id"]
    t.update(components=[], edges=[])
    for key in ("old", "u", "u3", "l", "a", "b", "p"):
        name = key[0] if key == "u3" else key
        version = "3.0.0" if key == "u3" else "1.0.0"
        path = [root, "a", key] if key in ("p", "u3") else [root, key]
        location = "node_modules/a/node_modules/u" if key == "u3" else "node_modules/" + name
        t["components"].append(dict(deepcopy(sample), id=key, name=name, location=location,
                                    version=version, purl=f"pkg:npm/{name}@{version}",
                                    paths=[path], direct=len(path) == 2))
        t["edges"].append({"from": path[-2], "to": key, "kind": "dependency"})
    after = deepcopy(before)
    after["source_sha256"] = "d" * 64
    rows = after["targets"][0]["components"]
    rows[0].update(name="new", id="new", location="node_modules/new", purl="pkg:npm/new@1.0.0",
                   paths=[[root, "new"]])
    rows[1].update(version="2.0.0", purl="pkg:npm/u@2.0.0")
    rows[3]["licenses"][0].update(raw="ISC", expression="ISC")
    rows[-1]["paths"] = [[root, "b", "p"]]
    edges = after["targets"][0]["edges"]
    edges[0]["to"], edges[-1]["from"] = "new", "b"
    for snapshot, prefix in ((before, "left/"), (after, "right/")):
        target, = snapshot["targets"]
        for node in target["components"]:
            node["id"] = prefix + node["id"]
            node["paths"] = [[root, *(prefix + part for part in path[1:])] for path in node["paths"]]
        for edge in target["edges"]:
            if edge["from"] != root:
                edge["from"] = prefix + edge["from"]
            edge["to"] = prefix + edge["to"]
    rows.reverse()
    diff = api.compare(before, after)
    assert (diff["before_sha256"], diff["after_sha256"]) == (before["source_sha256"], after["source_sha256"])
    assert len(diff["changes"]) == 5
    changes = {c["kind"]: c for c in diff["changes"]}
    assert changes["added"]["before"] is None and changes["added"]["after"]["name"] == "new"
    assert changes["removed"]["after"] is None and changes["removed"]["before"]["name"] == "old"
    for side, version, license_id, parent in (("before", "1.0.0", "MIT", "a"), ("after", "2.0.0", "ISC", "b")):
        prefix = "left/" if side == "before" else "right/"
        for kind, name in (("version", "u"), ("license", "l"), ("path", "p")):
            assert changes[kind][side]["name"] == name
            assert changes[kind][side]["id"] == prefix + name
        assert changes["version"][side]["location"] == "node_modules/u"
        assert changes["version"][side]["version"] == version
        assert changes["license"][side]["licenses"][0]["raw"] == license_id
        assert changes["path"][side]["paths"] == [[root, prefix + parent, prefix + "p"]]
    rows[0]["licenses"][0]["raw"] = '日本語,"quoted"\nnext'
    out = tmp_path / "out"
    index = api.write_report(after, out)
    assert json.loads(indexed(index, out, "snapshot.json").read_bytes()) == after
    with indexed(index, out, "components.csv").open(encoding="utf-8-sig", newline="") as stream:
        records = list(csv.DictReader(stream))
    assert len(records) == len(rows)
    assert {r["id"]: (json.loads(r["paths"]), json.loads(r["licenses"])) for r in records} == {
        c["id"]: (c["paths"], c["licenses"]) for c in rows}


def test_d1_ambiguous_versions_preserve_exact_match(tmp_path, api, npm):
    # Synthetic resolver with a shared logical location and no further pairing key.
    npm[0][tmp_path] = npm_project(tmp_path, single=True)
    template = api.collect(tmp_path)

    def snapshot(prefix, versions):
        snap = deepcopy(template)
        snap["source_sha256"] = hashlib.sha256(prefix.encode()).hexdigest()
        target, = snap["targets"]
        root = target["root_id"]
        sample, = target["components"]
        target.update(components=[], edges=[])
        for major in versions:
            key = f"{prefix}/{major}"
            version = f"{major}.0.0"
            target["components"].append(dict(deepcopy(sample), id=key, version=version,
                                             purl=f"pkg:npm/a@{version}", paths=[[root, key]]))
            target["edges"].append({"from": root, "to": key, "kind": "dev"})
        return snap

    before = snapshot("old", [1, 3, 2])
    after = snapshot("new", [4, 5, 3])
    changes = api.compare(before, after)["changes"]
    assert sorted(c["kind"] for c in changes) == ["added", "added", "removed", "removed"]
    for kind, side, absent, expected in (("removed", "before", "after", [1, 2]),
                                          ("added", "after", "before", [4, 5])):
        entries = [c for c in changes if c["kind"] == kind]
        assert all(c[absent] is None for c in entries)
        assert sorted(c[side]["version"] for c in entries) == [f"{v}.0.0" for v in expected]


@pytest.mark.parametrize("ambiguous", [False, True])
def test_n2_workspace_aliases_and_nested_locations(tmp_path, npm, api, ambiguous):
    root = {"name": "parent", "version": "1.0.0", "private": True, "workspaces": ["w1", "w2"]}
    packages = {"": root}
    save(tmp_path / "package.json", root)
    components, dependencies = [], [{"ref": "root", "dependsOn": ["w1", "w2"]}]
    for workspace, version, refs in (("w1", "1.0.0", ["x1", "y"]), ("w2", "2.0.0", ["x2"])):
        manifest = dict(name=workspace, version="1.0.0", dependencies={"x": version})
        if workspace == "w1":
            manifest["dependencies"]["y"] = "npm:x@1.0.0"
        save(tmp_path / workspace / "package.json", manifest)
        packages[workspace] = manifest
        packages["node_modules/" + workspace] = {"link": True, "resolved": workspace}
        components.append({"bom-ref": workspace, "type": "application", "name": workspace,
                           "version": "1.0.0"})
        dependencies.append({"ref": workspace, "dependsOn": refs})
        for key in refs:
            alias = "y" if key == "y" else "x"
            path = f"{workspace}/node_modules/{alias}"
            packages[path] = dict(name="x", version=version, license="MIT")
            components.append({"bom-ref": key, "type": "library", "name": "x", "version": version,
                               "purl": f"pkg:npm/x@{version}", "licenses": [{"license": {"id": "MIT"}}],
                               "properties": [{"name": "cdx:npm:package:path", "value": path}]})
            dependencies.append({"ref": key, "dependsOn": []})
    if ambiguous:
        # The anonymous ref has neither a resolved version nor a lock mapping.
        next(d for d in dependencies if d["ref"] == "w2")["dependsOn"] = ["anonymous"]
        components[:] = [c for c in components if c["bom-ref"] != "x2"]
        components.append({"bom-ref": "anonymous", "name": "x", "type": "library"})
        dependencies[-1]["ref"] = "anonymous"
        del packages["w2/node_modules/x"]
    save(tmp_path / "package-lock.json", dict(name="parent", version="1.0.0",
                                              lockfileVersion=3, packages=packages))
    npm[0][tmp_path] = {
        "bomFormat": "CycloneDX", "specVersion": "1.5", "version": 1,
        "metadata": {"component": {"bom-ref": "root", "name": "parent",
                                   "version": "1.0.0", "type": "application"}},
        "components": components, "dependencies": dependencies}
    snap = api.collect(tmp_path)
    by_project = {t["project"]: t for t in snap["targets"]}
    assert not any(c["direct"] and c["name"] == "x" for c in by_project["package.json"]["components"])
    w1, w2 = (by_project[f"{w}/package.json"] for w in ("w1", "w2"))
    assert w1["status"] == "complete"
    assert {(c["name"], c["version"], c["location"], c.get("alias")) for c in w1["components"]
            if c["direct"]} == {("x", "1.0.0", "w1/node_modules/x", None),
                                ("x", "1.0.0", "w1/node_modules/y", "y")}
    if ambiguous:
        assert w2["status"] == "partial"
        assert any("w2" in str(i["target"]) and i["code"] for i in snap["issues"])
    else:
        assert w2["status"] == "complete"
        direct, = [c for c in w2["components"] if c["direct"]]
        assert (direct["name"], direct["version"], direct["location"]) == ("x", "2.0.0", "w2/node_modules/x")
