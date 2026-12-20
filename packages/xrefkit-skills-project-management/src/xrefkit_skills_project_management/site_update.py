"""Project-local Skill pins and disposable, offline Site previews."""

from hashlib import sha256
import json
from pathlib import Path, PureWindowsPath
import re
import shutil
from tempfile import mkdtemp

from xrefkit.skill_definition import load_skill_definition


_MANIFEST = "site/source_manifest.json"


def _relative(name):
    if not isinstance(name, str) or not name or "\\" in name or ":" in name:
        raise ValueError(f"invalid relative path: {name!r}")
    if any(not part or part.endswith((" ", ".")) or PureWindowsPath(part).is_reserved()
           for part in name.split("/")):
        raise ValueError(f"unsafe path: {name}")
    return Path(name)


def _source(project, name):
    path = project / _relative(name)
    if path.resolve() != path or path.is_symlink() or not path.exists():
        raise ValueError(f"missing or redirected source: {name}")
    return path


def register(project, procedure):
    """Return a Registry resolver. Reopen the local definition on every dispatch."""
    project = Path(project).resolve()
    name, version, path = (procedure[k] for k in ("skill_id", "version", "path"))

    def read_digest():
        definition = load_skill_definition(_source(project, path))
        if definition["metadata"]["skill_id"] != name:
            raise ValueError("local Skill identity mismatch")
        return definition["content_hash"]

    expected = read_digest()
    if procedure.get("definition_sha256", expected) != expected:
        raise ValueError("incorrect registered digest")

    def resolve(skill):
        if skill != name or not isinstance(version, str) or not version.strip():
            raise ValueError("unregistered Skill or missing version")
        if read_digest() != expected:
            raise ValueError("local Skill digest changed")
        return dict(skill_id=name, version=version, path=path, definition_sha256=expected)

    return resolve


def _snapshot(project, root):
    """Copy only declared inputs. Walk directories without following redirects."""
    raw = _source(project, _MANIFEST).read_bytes()
    data = json.loads(raw)
    if data.get("schema") != "xrefkit.site/v1" or data.get("base_tree") != "site":
        raise ValueError("unsupported Site layout")

    def copy(name):
        source = _source(project, name)
        target = root / name
        if target.exists():
            return
        if source.is_dir():
            target.mkdir(parents=True)
            for child in source.iterdir():
                copy(child.relative_to(project).as_posix())
        elif source.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
        else:
            raise ValueError(f"unsupported source: {name}")

    copy("site")
    if (root / _MANIFEST).read_bytes() != raw:
        raise ValueError("manifest changed during staging")
    for group in ("files", "trees"):
        for item in data.get(group, []):
            if group == "files" or item["target"] != "":
                _relative(item["target"])
            copy(item["source"])
    return data


def _check_links(root, manifest):
    """Constrain the builder's filesystem probes before it resolves local links."""
    from tools.site_build import _LINK_RE

    def check(page, target):
        if target.suffix.lower() != ".html":
            return
        for link in _LINK_RE.findall(page.read_text(encoding="utf-8", errors="replace")):
            if link.startswith(("http://", "https://", "mailto:", "#", "data:", "javascript:")):
                continue
            local = link.split("#", 1)[0].split("?", 1)[0]
            depth = 0 if local.startswith("/") else len(target.parent.parts)
            for part in local.split("/"):
                if part == "..":
                    depth -= 1
                    if depth < 0:
                        raise ValueError(f"link escapes preview: {link}")
                elif part not in ("", "."):
                    _relative(part)
                    depth += 1

    for page in (root / "site").rglob("*.html"):
        check(page, page.relative_to(root / "site"))
    for item in manifest.get("files", []):
        check(root / item["source"], Path(item["target"]))
    for tree in manifest.get("trees", []):
        source = root / tree["source"]
        for page in source.rglob("*.html"):
            check(page, Path(tree["target"]) / page.relative_to(source))


def _draft(project, root, report, edits):
    rows = [row for row in report["coverage"] if row["channel"] == "Site"]
    if not {"ja", "en"} <= {row["language"] for row in rows} or set(edits) != {
            row["path"] for row in rows}:
        raise ValueError("edits must cover the linked Site sources")
    drafts = {}
    for row in rows:
        name = row["path"]
        path = _source(project, name)
        relative = _relative(name)
        if relative.parts[:3] != ("site", "sources", row["language"]) or any(
                row[k] != report[k] for k in ("feature_xid", "requirement_xid")):
            raise ValueError("source outside explanation coverage")
        edit = edits[name]
        original = (root / relative).read_bytes()
        if sha256(original).hexdigest() != edit["before_sha256"] or path.read_bytes() != original:
            raise ValueError(f"stale source: {name}")
        text = edit["text"]
        figure = re.compile(
            rf"""<figure\b[^>]*\sid=["']{re.escape(row['diagram'])}["'][^>]*>(.*?)</figure>""",
            re.DOTALL,
        )
        diagram = figure.search(text)
        previous = figure.search(original.decode("utf-8"))
        if (report["after"] not in text or not diagram or not diagram[1].strip()
                or (previous and previous[1] == diagram[1])
                or (report["before"] and report["before"] in text)):
            raise ValueError(f"incomplete command or diagram update: {name}")
        drafts[relative] = text.encode("utf-8")
    for relative, content in drafts.items():
        (root / relative).write_bytes(content)
    return drafts


def _receipts(report, drafts, verify):
    subject = dict(version=report["to_version"], command=report["after"],
                   feature_xid=report["feature_xid"], requirement_xid=report["requirement_xid"],
                   revision=report["revision"])
    refs = {}
    for kind in ("launch", "release", "publication"):
        if kind == "publication":
            subject["sources"] = {p.as_posix(): sha256(b).hexdigest() for p, b in drafts.items()}
        ref = verify(kind, dict(subject))
        if isinstance(ref, str) and ref.strip():
            refs[kind] = ref
    return refs


def stage(project, report, edits, verify):
    """Build a private preview. The caller owns the returned temporary directory.

    verify is the trusted offline evidence lookup, including human receipts.
    No command, release or publication is performed here.
    """
    from tools.site_build import build_site

    if report.get("status") != "answered" or report.get("outcome") != "update_needed":
        raise ValueError("an answered update report is required")
    if any(report.get(key) for key in ("published", "available", "command_final")):
        raise ValueError("unverified status in report")
    project = Path(project).resolve()
    workspace = Path(mkdtemp(prefix="site-draft-")).resolve()
    root, preview = workspace / "project", workspace / "preview"
    try:
        if workspace.is_relative_to(project):
            raise ValueError("temporary directory inside project")
        manifest = _snapshot(project, root)
        drafts = _draft(project, root, report, edits)
        _check_links(root, manifest)
        for check in (False, True):
            validation = build_site(root, root / _MANIFEST, preview, check=check)
            if not validation["ok"]:
                raise ValueError(f"invalid preview: {validation['mismatches']}")
        for path, content in drafts.items():
            target = preview / path.relative_to("site/sources")
            if not target.is_file() or target.read_bytes() != content:
                raise ValueError(f"draft missing from preview: {path}")
        refs = _receipts(report, drafts, verify)
        return dict(workspace=str(workspace), staged_root=str(root), preview=str(preview),
                    validation=validation, evidence=refs, command_final="launch" in refs,
                    available="release" in refs, published="publication" in refs)
    except BaseException:
        shutil.rmtree(workspace)
        raise
