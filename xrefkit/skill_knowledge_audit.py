"""Inspect repository Skill/Knowledge references."""
import argparse
from collections import Counter, defaultdict
import json
import os
from pathlib import Path
import re
from urllib.parse import quote, unquote

from xrefkit.resource_provider import XID_RE
from xrefkit.skill_definition import load_skill_definition

# The first alternative accepts angle-delimited destinations containing spaces.
REFERENCE = re.compile(r"\]\(<([^>]+)>\)|\]\(([^\s)]+)(?:\s+\"[^\"]*\")?\)|\x60([^\x60]+)\x60")
HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.+?)\s*$")
ANCHOR = re.compile(r"""<(?:a|span)\s+[^>]*(?:id|name)=["']([^"']+)["']""", re.I)
PACK_FIELD = re.compile(r"^-\s+([\w-]+):\s*(.*)$")
REASONS = {
    "missing_xid": "指定XIDを解決できません。",
    "missing_file": "参照先ファイルがありません。",
    "missing_anchor": "指定アンカーがありません。",
    "duplicate_xid": "複数の文書が同じXIDを宣言しています。",
}


def prose_lines(text):
    fence_char = ""
    fence_length = 0
    for line_number, line in enumerate(text.splitlines(), 1):
        marker = re.match(r"^ {0,3}(\x60{3,}|~{3,})(.*)$", line)
        if marker:
            token, tail = marker.groups()
            if not fence_char:
                fence_char, fence_length = token[0], len(token)
            elif token[0] == fence_char and len(token) >= fence_length and not tail.strip():
                fence_char = ""
            continue
        if not fence_char:
            yield line_number, line


def read_document(path):
    body = path.read_text(encoding="utf-8-sig")
    match = XID_RE.search(body[:512])
    headings, anchors, parents = [], [], []
    slug_counts = Counter()
    title = path.stem
    lines = body.splitlines()
    for number, line in prose_lines(body):
        anchors.extend(ANCHOR.findall(line))
        match_heading = HEADING.match(line)
        if not match_heading:
            continue
        marker, label = match_heading.groups()
        label = re.sub(r"\s+#+$", "", label)
        depth = len(marker)
        slug = re.sub(r"[^\w\s-]", "", label.lower()).replace(" ", "-")
        suffix = slug_counts[slug]
        slug_counts[slug] += 1
        anchors.append(f"{slug}-{suffix}" if suffix else slug)
        if not headings and depth == 1:
            title = label
        while parents and parents[-1][0] >= depth:
            parents.pop()
        parents.append((depth, label))
        headings.append(dict(title=label, line=number, depth=depth,
                             hierarchy=[name for _, name in parents]))
    for index, section in enumerate(headings):
        end = headings[index + 1]["line"] - 1 if index + 1 < len(headings) else len(lines)
        section["excerpt"] = " ".join(" ".join(lines[section["line"]:end]).split())[:600]
    sections = headings
    if headings and headings[0]["depth"] == 1:
        sections = headings[1:]
        if headings[0]["excerpt"] and sections:
            sections = [dict(headings[0], title="はじめに"), *sections]
    if not sections:
        sections = [dict(title="本文", line=1, depth=1, hierarchy=["本文"],
                         excerpt=(headings[0]["excerpt"] if headings else body.strip())[:600])]
    return dict(xid=match[1].upper() if match else "", title=title, sections=sections,
                anchors=sorted(set(anchors)), excerpt=next((s["excerpt"] for s in sections if s["excerpt"]), ""))


def occurrence(source, *, skill="", pack="", kind="", need="", context="", line=None, position=0):
    return dict(source=source, skill=skill, pack=pack, kind=kind, need=need, context=context,
                line=line, position=position, target="", anchor="", xid="", raw_xid="",
                xid_origin="", specified_path="", raw_reference="", reason_code="", reason="")


def failed(row, code, extra=""):
    return dict(row, status="broken", reason_code=code, reason=REASONS[code] + extra)


def bind_path(root, docs, index, row, reference):
    path_text, _, fragment = reference.partition("#")
    path_text = unquote(path_text)
    anchor = unquote(fragment)
    if not re.match(r"^(?:\.\.?/)*knowledge/.*\.md$", path_text, re.I):
        return None
    base = root if path_text.startswith("knowledge/") else (root / row["source"]).parent
    absolute = (base / path_text).resolve()
    key = absolute.relative_to(root).as_posix() if absolute.is_relative_to(root) else path_text
    doc = docs.get(key)
    explicit = re.fullmatch(r"xid-([0-9a-f]{12})", anchor, re.I)
    xid = explicit[1].upper() if explicit else (doc or {}).get("xid", "")
    row = dict(row, target=key, specified_path=key, anchor=anchor, raw_reference=reference,
               xid=xid, raw_xid=explicit[1] if explicit else xid,
               xid_origin="reference" if explicit else "document" if xid else "")
    if not doc:
        return failed(row, "missing_file")
    if anchor and anchor not in doc["anchors"]:
        return failed(row, "missing_anchor")
    if xid and len(index.get(xid, [])) > 1:
        return failed(row, "duplicate_xid", " / ".join(index[xid]))
    return dict(row, status="resolved")


def pack_skill_source(reference, definitions):
    """Match a manifest path to a scanned definition, then try removing its fragment."""
    path = reference
    while path:
        for candidate in (path, unquote(path)):
            candidate = candidate.rstrip("/")
            if not candidate.endswith("/SKILL.v1.md"):
                candidate += "/SKILL.v1.md"
            if candidate in definitions:
                return candidate
        path, separator, _ = path.rpartition("#")
        if not separator:
            break
    return None


def read_pack(path, root, docs, index, rows, definitions):
    source = path.relative_to(root).as_posix()
    body = path.read_text(encoding="utf-8-sig")
    pack_id = re.search(r"^- pack_id:\s*\x60?([\w.-]+)", body, re.M)
    pack = dict(id=pack_id[1] if pack_id else path.parent.name, source=source,
                owns_skills=[], uses_skills=[])
    field = ""
    for number, line in prose_lines(body):
        header = PACK_FIELD.match(line)
        if header:
            field = header[1]
            continue
        item = re.match(r"^\s+-\s+\x60([^\x60]+)\x60", line)
        if not item:
            if line.strip():
                field = ""
            continue
        value = item[1]
        if field in ("owns_skills", "uses_skills"):
            skill_path = pack_skill_source(value, definitions)
            if skill_path:
                pack[field].append(skill_path)
        elif field in ("owns_knowledge", "uses_knowledge"):
            base = occurrence(source, pack=pack["id"], kind=field, line=number, context=line.strip())
            row = bind_path(root, docs, index, base, value)
            if row:
                rows.append(row)
    return pack


def defects(rows):
    groups = defaultdict(lambda: defaultdict(list))
    no_xid = []
    affected = set()
    for row in rows:
        if row["status"] != "broken":
            continue
        if not row["xid"]:
            no_xid.append(row)
            continue
        key = row["specified_path"], row["anchor"], row["reason_code"]
        groups[row["xid"]][key].append(row)
        if row["skill"]:
            affected.add(row["skill"])
    issues = []
    for xid, events in sorted(groups.items()):
        issues.append(dict(xid=xid, events=[
            dict(path=path, anchor=anchor, code=code, reason=REASONS[code], occurrences=items)
            for (path, anchor, code), items in sorted(events.items())]))
    return dict(groups=issues, no_xid=no_xid, counts=dict(xids=len(groups),
                events=sum(len(g["events"]) for g in issues),
                occurrences=sum(len(e["occurrences"]) for g in issues for e in g["events"]),
                skills=len(affected)))


def audit(root):
    root = root.resolve()
    if not all((root / part).is_dir() for part in ("skills", "knowledge")):
        raise ValueError("repository must contain skills/ and knowledge/")
    docs, definitions, rows, errors = {}, {}, [], []
    index = defaultdict(list)
    for path in sorted((root / "knowledge").rglob("*.md")):
        if not path.is_file() or not path.resolve().is_relative_to(root):
            continue
        key = path.relative_to(root).as_posix()
        docs[key] = read_document(path)
        if docs[key]["xid"]:
            index[docs[key]["xid"]].append(key)
    for directory in ("docs", "sources", "skills", "agent", "governance", "capabilities"):
        for path in sorted((root / directory).rglob("*.md")):
            if not path.is_file() or not path.resolve().is_relative_to(root):
                continue
            try:
                with path.open(encoding="utf-8-sig", errors="replace") as handle:
                    match = XID_RE.search(handle.read(512))
            except OSError:
                continue
            if match:
                index[match[1].upper()].append(path.relative_to(root).as_posix())
    paths = sorted(p for p in (root / "skills").rglob("SKILL.v1.md") if p.resolve().is_relative_to(root))
    for path in paths:
        source = path.relative_to(root).as_posix()
        try:
            definition = load_skill_definition(path)
        except (OSError, ValueError) as exc:
            errors.append(dict(source=source, error=str(exc)))
            continue
        meta = definition["metadata"]
        skill = meta["skill_id"]
        definitions[source] = dict(id=skill, xid=meta["xid"], summary=meta["summary"])
        start = len(rows)
        for item in meta["knowledge_needs"]:
            row = occurrence(source, skill=skill, kind=item["id"], need=item["query"],
                             context=item["required_when"])
            if not item["seed_xids"]:
                rows.append(dict(row, status="dynamic", reason="実行時の検索条件"))
            for position, xid in enumerate(item["seed_xids"]):
                seed = dict(row, xid=xid, raw_xid=xid, xid_origin="reference", position=position)
                candidates = index.get(xid, [])
                if not candidates:
                    rows.append(failed(seed, "missing_xid"))
                elif len(candidates) > 1:
                    rows.append(failed(seed, "duplicate_xid", " / ".join(candidates)))
                else:
                    target = candidates[0]
                    rows.append(dict(seed, target=target, status="resolved" if target in docs else "external"))
        for line, content in prose_lines(path.read_text(encoding="utf-8-sig")):
            for link in REFERENCE.finditer(content):
                reference = next(x for x in link.groups() if x is not None)
                base = occurrence(source, skill=skill, kind="本文", line=line, position=link.start() + 1,
                                  context=content.strip(), need=meta["summary"])
                row = bind_path(root, docs, index, base, reference)
                if row:
                    rows.append(row)
        if len(rows) == start:
            rows.append(dict(occurrence(source, skill=skill, kind="Skill", need=meta["summary"]), status="none"))
    packs = [read_pack(path, root, docs, index, rows, definitions)
             for path in sorted((root / "skills").rglob("pack.md")) if path.resolve().is_relative_to(root)]
    referenced = {r["target"] for r in rows if r["status"] == "resolved"}
    for target in sorted(docs.keys() - referenced):
        rows.append(dict(occurrence("", kind="Knowledge"), xid=docs[target]["xid"], target=target, status="unused"))
    return dict(skills=[d["id"] for d in definitions.values()], definitions=definitions, docs=docs,
                rows=rows, errors=errors, packs=packs, defects=defects(rows),
                scope=dict(root=str(root), found=len(paths), parsed=len(definitions), unreadable=len(errors)))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--html", type=Path, default=Path("work/skill-knowledge-audit.html"))
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)
    data = audit(args.root)
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    paths = set(data["docs"]) | set(data["definitions"]) | {p["source"] for p in data["packs"]}
    paths.update(r["target"] for r in data["rows"] if r["status"] == "external")
    data["links"] = {}
    for path in sorted(paths):
        absolute = args.root.resolve() / path
        if not absolute.is_file() or not absolute.resolve().is_relative_to(args.root.resolve()):
            continue
        try:
            relative = os.path.relpath(absolute, args.html.resolve().parent)
            data["links"][path] = quote(Path(relative).as_posix(), safe="/")
        except ValueError:
            data["links"][path] = absolute.as_uri()
    payload = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    template = Path(__file__).with_suffix(".html").read_text(encoding="utf-8-sig")
    args.html.parent.mkdir(parents=True, exist_ok=True)
    args.html.write_text(template.replace("AUDIT_PAYLOAD", payload), encoding="utf-8")
    print(f'{len(data["skills"])} skills, {len(data["docs"])} knowledge documents, '
          f'{len(data["errors"])} unreadable definitions; {data["defects"]["counts"]}')
    print(args.html.resolve())
    return 0


if __name__ == "__main__":
    main()
