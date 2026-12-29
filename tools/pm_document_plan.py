"""Learn declarative Markdown workflows and propose a pinned native PM plan."""

import json
import posixpath
import re
from collections import Counter
from collections.abc import Mapping
from datetime import datetime
from graphlib import TopologicalSorter
from hashlib import sha256


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _text(value):
    _require(isinstance(value, str) and value.strip(), "Expected nonblank text")
    return value


def _json(value):
    try:
        return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
                          allow_nan=False).encode()
    except (TypeError, RecursionError) as exc:
        raise ValueError("Invalid JSON") from exc


def _seal(**body):
    return dict(body, digest=sha256(_json(body)).hexdigest())


def _flowchart(block):
    lines = [(n, s) for n, s in block if s and not s.startswith("%%")]
    if not lines or not re.fullmatch(r"flowchart\s+TD;?", lines[0][1]):
        return None
    labels, parents = {}, {}
    token = re.compile(r'([\w]+)(?:\["([^"]*)"\])?')
    for number, line in lines[1:]:
        if re.fullmatch(r"style\s+\w+\s+[\w#:%,. -]+;?", line):
            continue
        previous = None
        rest = line.removesuffix(";").strip()
        while True:
            match = token.match(rest)
            _require(match, f"Unsupported Mermaid node at line {number}")
            key, label = match.groups()
            if label is not None:
                _require(key not in labels, f"Duplicate label for {key}")
                labels[key] = (_text(label.strip()), number)
            deps = parents.setdefault(key, [])
            if previous is not None:
                _require(previous not in deps, "Duplicate edge")
                deps.append(previous)
            rest = rest[match.end():].strip()
            if not rest:
                break
            _require(rest.startswith("-->"), f"Unsupported edge at line {number}")
            previous, rest = key, rest[3:].strip()

    _require(parents and parents.keys() == labels.keys(), "Missing flowchart labels")
    nodes = []
    for key in TopologicalSorter(parents).static_order():
        label, number = labels[key]
        human = re.search(r"(?:人[がはのに]|人間|担当者|責任者|利用者|ユーザー|有識者|人手)"
                          r".*(?:判断|判定|承認|決裁|決定|確認)"
                          r"|(?:human|manual).*?(?:decision|approval|review|judgment)", label, re.I)
        nodes.append(dict(id=key, depends=parents[key], line=number, work=label,
                          outputs=[label], completion=f"要人間確認「{label}」",
                          order="Mermaid -->", human_required=bool(human)))
    return nodes


_PHASE = {"Phase", "主な作業", "アウトプット", "人間の判定"}
_PROJECT = {"順", "担当・対象", "変更と確認", "完了の証拠"}


def _ordered_table(header, rows, chains):
    phase = _PHASE.issubset(header)
    _require(rows and len(header) == len(set(header)), "Empty or ambiguous workflow table")
    nodes = {}
    for number, cells in rows:
        _require(len(cells) == len(header), f"Malformed row at line {number}")
        row = dict(zip(header, cells))
        if phase:
            key = _text(row["Phase"].strip("`").strip())
            outputs = [_text(name.strip()) for name in row["アウトプット"].split("、")]
            node = dict(work=_text(row["主な作業"]), outputs=outputs,
                        completion=_text(row["人間の判定"]), order="→")
        else:
            key = row["順"]
            evidence = _text(row["完了の証拠"])
            node = dict(owner=_text(row["担当・対象"]), work=_text(row["変更と確認"]),
                        completion=evidence, outputs=[evidence], order={"順": key})
        _require(key not in nodes, f"Duplicate workflow key {key}")
        nodes[key] = dict(node, id=key, line=number)
    if phase:
        _require(len(chains) == 1, "Expected one phase chain")
        order = chains[0]
    else:
        order = [str(i + 1) for i in range(len(nodes))]
    _require(len(order) == len(nodes) and set(order) == nodes.keys(), "Invalid workflow order")
    return [dict(nodes[key], depends=order[max(0, i - 1):i]) for i, key in enumerate(order)]


def _cells(line):
    if line.startswith("|"):
        return [part.strip() for part in re.split(r"(?<!\\)\|", line[1:].removesuffix("|"))]
    return []


def _scan(path, body, links):
    lines = body.splitlines()
    sections, chains, authorities = [], [], []
    visible = {}
    fence = None
    for number, raw in enumerate(lines, 1):
        line = raw.strip()
        if fence:
            if re.fullmatch(fence[0] + "{" + str(len(fence)) + ",}", line):
                if language == "mermaid":
                    nodes = _flowchart(block)
                    if nodes:
                        authorities.append(nodes)
                fence = None
                continue
            block.append((number, line))
            if language != "text":
                continue
        else:
            opening = re.match(r"(`{3,}|~{3,})(.*)", line)
            if opening:
                fence, language = opening.groups()
                language, block = language.strip().lower(), []
                continue
        if re.fullmatch(r"[`\w.-]+(?:\s*→\s*[`\w.-]+)+", line):
            chains.append([s.strip().strip("`") for s in line.split("→")])
        if fence:
            continue
        heading = re.fullmatch(r"(#{1,6})\s+(.+)", line)
        if heading:
            if sections:
                sections[-1]["lines"][1] = number - 1
            sections.append(dict(heading=heading[2], level=len(heading[1]),
                                 lines=[number, len(lines)], numbered_steps=0, table_rows=0))
        if sections and re.match(r"\d+[.)]\s+", line):
            sections[-1]["numbered_steps"] += 1
        for target in re.findall(r"(?<!!)\[[^\]]*\]\(([^\s)#?]+\.md)(?:[?#][^)]*)?\)", line, re.I):
            if not re.match(r"^(?:/|[\w+.-]+:)", target):
                resolved = posixpath.normpath(posixpath.join(posixpath.dirname(path), target))
                links.append(dict(source=path, target=resolved, line=number))
        if line.startswith("|"):
            visible[number] = (_cells(line), sections[-1] if sections else None)
    _require(not fence or language != "mermaid", "Unclosed Mermaid block")

    for number, (header, section) in visible.items():
        if number + 1 not in visible:
            continue
        separator = visible[number + 1][0]
        if not all(re.fullmatch(r":?-+:?", cell) for cell in separator):
            continue
        rows = []
        cursor = number + 2
        while cursor in visible:
            rows.append((cursor, visible[cursor][0]))
            cursor += 1
        if section:
            section["table_rows"] += len(rows)
        if _PHASE.issubset(header) or _PROJECT.issubset(header):
            _require(len(separator) == len(header) and
                     not (_PHASE | _PROJECT).issubset(header), "Invalid authority")
            authorities.append(_ordered_table(header, rows, chains))
    _require(len(authorities) <= 1, f"Conflicting workflows in {path}")
    return sections, authorities[0] if authorities else []


def learn(files):
    """Index observations separately from explicit workflow authorities."""
    _require(isinstance(files, Mapping), "Expected document mapping")
    for path, body in files.items():
        _require(_text(path) != "*" and not path.startswith("/") and "\\" not in path
                 and posixpath.normpath(path) == path and ".." not in path.split("/")
                 and isinstance(body, str), "Invalid document")
    indexed, workflows, links, patterns = {}, {}, [], Counter()
    for path in sorted(files):
        body = files[path]
        sections, nodes = _scan(path, body, links)
        indexed[path] = dict(sha256=sha256(body.encode()).hexdigest(), sections=sections)
        patterns.update(sorted({s["heading"] for s in sections}))
        if nodes:
            workflows[path] = nodes
    return _seal(files=indexed, workflows=workflows, links=links, patterns=dict(patterns),
                 originals=dict(sorted(files.items())))


def _matches(node, text):
    key = node["id"]
    if re.search(r"(?<![\w-])" + re.escape(key) + r"(?![\w-])", text):
        return True
    if any(len(name) >= 2 and name in text for name in node["outputs"]):
        return True
    return "owner" in node and len(text) >= 3 and text in node["work"]


def _select(workflows, request):
    matches = [(path, node["id"]) for path, nodes in workflows.items()
               if request["source"] in ("*", path)
               for node in nodes if _matches(node, request["text"].strip())]
    _require(len(matches) == 1, "Expected exactly one workflow target")
    source, target = matches[0]
    graph = workflows[source]
    needed = {target}
    # Every parser emits topological order, so one reverse pass closes the set.
    for node in reversed(graph):
        if node["id"] in needed:
            needed.update(node["depends"])
    return source, target, [node for node in graph if node["id"] in needed]


def _receipts(receipts, project, graph):
    _require(isinstance(receipts, list), "Expected receipt list")
    fields = {"id", "project", "version", "profile", "approval", "evidence"}
    known = {node["id"] for node in graph}
    result = {}
    for row in receipts:
        _require(isinstance(row, dict) and row.keys() == fields, "Invalid receipt fields")
        for field, value in row.items():
            if field in {"approval", "evidence"} and value is None:
                continue
            _text(value)
        key = row["id"]
        _require(row["project"] == project and key in known and key not in result,
                 "Foreign, unknown or repeated receipt")
        result[key] = dict(row)
    return result


def _action(receipt, version, digest, dependencies_reused):
    if receipt is None:
        return "create", "No receipt"
    if receipt["version"] != version or receipt["profile"] != digest:
        return "revise", "Version or learned profile changed"
    if not receipt["approval"] or not receipt["evidence"]:
        return "revise", "Incomplete approval or evidence"
    if not dependencies_reused:
        return "revise", "Dependency requires work"
    return "reuse", "Approved bundle and dependencies match"


def _ready(outputs, completed):
    _require(isinstance(completed, list) and all(isinstance(k, str) for k in completed),
             "Expected completed IDs")
    pending = {r["id"]: r["depends"] for r in outputs if r["action"] != "reuse"}
    done = set(completed)
    _require(len(done) == len(completed) and done <= pending.keys(), "Invalid completed IDs")
    remaining = pending.keys() - done
    _require(all(remaining.isdisjoint(pending[k]) for k in done), "Incomplete dependencies")
    return sorted(k for k in remaining if remaining.isdisjoint(pending[k]))


def plan(profile, request, receipts):
    """Relearn the profile and schedule only the requested dependency closure."""
    _require(isinstance(profile, dict), "Expected learned profile")
    rebuilt = learn(profile.get("originals"))
    _require(_json(profile) == _json(rebuilt) and profile == rebuilt, "Invalid profile")
    _require(isinstance(request, dict) and request.keys() == {"project", "version", "source", "text"},
             "Invalid request fields")
    for value in request.values():
        _text(value)
    source, target, selected = _select(rebuilt["workflows"], request)
    records = _receipts(receipts, request["project"], rebuilt["workflows"][source])
    reused, outputs = set(), []
    for node in selected:
        key = node["id"]
        action, reason = _action(records.get(key), request["version"], rebuilt["digest"],
                                 reused.issuperset(node["depends"]))
        if action == "reuse":
            reused.add(key)
        outputs.append(dict(node, action=action, reason=reason, source=source,
                            sha256=rebuilt["files"][source]["sha256"], theme=node["work"],
                            skill="brownfield", verification=node["completion"]))
    return _seal(request=dict(request), profile=rebuilt, target=target,
                 receipts=[records[k] for k in sorted(records)],
                 outputs=outputs, start=_ready(outputs, []))


def _validate(value, pin):
    _require(isinstance(value, dict) and _text(pin) == value.get("digest"), "Invalid plan pin")
    rebuilt = plan(value.get("profile"), value.get("request"), value.get("receipts"))
    _require(_json(value) == _json(rebuilt) and value == rebuilt, "Plan differs from sources")
    return rebuilt


def ready(plan, completed):
    """Return available tasks after validating the supplied completion set."""
    _require(isinstance(plan, dict), "Expected plan")
    return _ready(_validate(plan, plan.get("digest"))["outputs"], completed)


def _proposal(canonical, start):
    from tools.pm_output_plan import _pm_records

    pm_ids = {
        node["id"]: f"step_{node['id']}" if node.get("order") == {"順": node["id"]} else node["id"]
        for node in canonical["outputs"]
    }
    rows = {}
    for node in canonical["outputs"]:
        evidence = dict(source=node["source"], heading=f"L{node['line']}", sha256=node["sha256"])
        key = pm_ids[node["id"]]
        rows[key] = dict(node, id=key, depends=[pm_ids[d] for d in node["depends"]], evidence=evidence)
    target = rows[pm_ids[canonical["target"]]]
    request = dict(canonical["request"], goal=target["id"],
                   ref=f"{target['source']}#L{target['line']}")
    detail, master = _pm_records(dict(canonical, request=request, outputs=list(rows.values())), start)
    receipts = {pm_ids[r["id"]]: r for r in canonical["receipts"] if r["id"] in pm_ids}
    for item in master["reuse"]:
        receipt = receipts[item["id"]]
        item["evidence_ref"] = receipt["evidence"]
    for task in master["work_groups"][0]["tasks"]:
        node = rows[task["id"]]
        task["outputs"] = node["outputs"]
        if "owner" in node:
            task["owner"] = node["owner"]
    for task in detail["tasks"]:
        node = rows[task["id"]]
        if node.get("human_required"):
            task["hold_refs"].append(task["evidence_refs"][0])
        for dep in node["depends"]:
            if rows[dep]["action"] == "reuse":
                task["decision_refs"].append(receipts[dep]["approval"])
    return detail, master


def import_plan(root, plan, expected_digest, metadata):
    """Save an externally approved detail schedule and propose its master."""
    canonical = _validate(plan, expected_digest)
    if not canonical["start"]:
        return None
    approval = metadata.get("approval") if isinstance(metadata, dict) else None
    _require(isinstance(approval, dict) and approval.get("status") == "approved",
             "Approved detail metadata required")
    _text(approval.get("actor"))
    _text(approval.get("record_ref"))
    created = datetime.fromisoformat(_text(metadata.get("created_at")))
    from xrefkit_skills_project_management import process, schedule

    detail, master = _proposal(canonical, created.date().isoformat())
    revision = schedule.save(root, detail, metadata)
    master["detail_plans"] = [dict(id=detail["plan_id"], source=revision["source"],
                                   plan_hash=revision["plan_hash"])]
    return process.record(root, "propose", master)
