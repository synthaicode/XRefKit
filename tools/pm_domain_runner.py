"""Run published domain document tasks through PM with separate Core Skill runs.

Keep the returned binding digest and the separately approved master hash as
trusted inputs. Document checks never confer project or external authority.
"""

import json
import re
from copy import deepcopy
from datetime import datetime
from hashlib import sha256
from pathlib import Path

from xrefkit import skillrun
from xrefkit.operations_cli import _build_parser
from xrefkit.skill_definition import load_skill_definition
from xrefkit_skills_project_management import process, schedule, task_runner, task_skill

from tools import pm_domain_outputs as outputs
from tools.pm_document_plan import _json, _require, _seal, _text


_QA = "qa_gate_review"
_DOMAINS = {
    "migration": ("legacy_flow_skill_migration", {
        "legacy_inventory": "legacy_asset_analysis",
        "migration_work_items": "migration_work_design",
        "baseline_record": "baseline_evidence_analysis",
        "verification_handoff": "migration_evidence_reporting",
    }),
    "azure": ("azure_work_item_integration", {
        "delivery_inventory": "delivery_record_analysis",
        "historical_correlation": "historical_evidence_mapping",
        "current_difference": "revision_difference_analysis",
        "reconciliation_report": "reconciliation_report_drafting",
    }),
}


def _source(skill):
    base = Path("skills") if skill == _QA else Path("skills/os")
    return base / skill / "SKILL.v1.md"


def _definition(repo, skill):
    path = Path(repo).resolve() / _source(skill)
    _require(path.resolve() == path, "Redirected Skill definition")
    definition = load_skill_definition(path)
    _require(definition["metadata"]["skill_id"] == skill, "Wrong Skill identity")
    return definition


def _section_markdown(section):
    return f"## {section['title']}\n{section['body']}"


def _fixed_checks(sections):
    _require(isinstance(sections, list) and sections, "Expected nonempty fixed_sections")
    checks, titles = {}, set()
    for section in sections:
        _require(isinstance(section, dict) and set(section) == {"section_id", "title", "body"},
                 "Invalid fixed section fields")
        section_id = _text(section["section_id"])
        title = _text(section["title"])
        body = _text(section["body"])
        _require(re.fullmatch(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*", section_id),
                 "Invalid fixed section ID")
        _require(title.splitlines() == [title] and "\x00" not in title,
                 "Invalid fixed section title")
        _require("\r" not in body and "\x00" not in body, "Invalid fixed section body")
        key = f"fixed.{section_id}"
        _require(key not in checks and title.strip() not in titles, "Duplicate fixed section")
        titles.add(title.strip())
        checks[key] = _section_markdown(section)
    return checks


def _definition_goals(plan):
    fixed = any("fixed_sections" in node["extensions"] for node in plan["outputs"])
    goals = {}
    for node in plan["outputs"]:
        checks = {f"contents.{i}": text for i, text in enumerate(node["contents"])}
        checks["completion"] = node["completion"]
        if fixed:
            checks.update(_fixed_checks(node["extensions"].get("fixed_sections")))
        goals[node["id"]] = checks
    return goals


def _inherit_requirements(snapshot, revision):
    states = {"requirements": "confirmed", "confirmations": "answered",
              "approach": "approved", "knowledge_requirements": "satisfied"}
    for section, expected in states.items():
        rows = snapshot[section]
        _require(rows or section == "knowledge_requirements", f"Missing {section}")
        for row in rows:
            _require(row["status"] == expected,
                     f"{section} {row['id']} must be {expected}, owner={row['owner']}")

    inherited = {}
    for row in snapshot["requirements"]:
        for xid in row["requirement_xids"]:
            inherited.setdefault(xid, []).append(row["text"])
    covered = {x for row in snapshot["approach"] for x in row["requirement_xids"]}
    _require(covered == inherited.keys(), "Approved approach must cover all requirement XIDs")
    _require(len(snapshot["artifacts"]) == 1, "Expected one target artifact mapping")
    artifact = snapshot["artifacts"][0]
    _require(artifact["revision"] == revision, "Stale artifact revision")
    _require(artifact["evidence_refs"], "Missing artifact evidence")
    _require(set(artifact["requirement_xids"]) == inherited.keys(),
             "Target artifact must cover all requirement XIDs")
    return artifact["ref"], {f"requirement.{x}": "\n".join(v) for x, v in inherited.items()}


def quality_plan(root, domain, revision, request, snapshot, materials):
    """Resolve explicit Brownfield scope against published Knowledge without scheduling."""
    from xrefkit_skills_brownfield.understanding import validate_understanding

    try:
        _require(isinstance(request, dict) and set(request) == {"project", "version", "text"},
                 "Expected project, version and original request text")
        request = deepcopy(request)
        for value in request.values():
            _text(value)
        _text(materials)
        snapshot = validate_understanding(snapshot)
        _require(snapshot["project_id"] == request["project"], "Project mismatch")
        _require(snapshot["reason"] == "background", "Expected background reason")
        target, requirements = _inherit_requirements(snapshot, revision)
        plan = outputs.plan(root, _text(domain), revision, dict(request, text=target), [])
        _require(plan["target"] == target, "Artifact ref must be an output ID")
        context = dict(request=request, snapshot=snapshot, domain=domain,
                       revision=revision, target=target)
        goals = _definition_goals(plan)
        for checks in goals.values():
            checks.update(
                identity="The exact first-line header identifies domain, Knowledge revision, "
                         "output ID, original request digest, requirement XIDs and target.",
                dependency="Direct predecessor evidence must match accepted PM receipts.")
            checks.update(requirements)
        return _seal(plan=plan, context=context, materials=materials, goals=goals)
    except ValueError as exc:
        raise ValueError(f"Brownfield understanding or target mapping (owner=Brownfield): {exc}") from exc


def bind(root, repo, plan, pin, materials):
    """Freeze the Knowledge plan pinned by pin, synthetic dossier and fixed checks."""
    canonical = outputs._rederive(root, plan, pin)
    _text(materials)
    domain = canonical["domain"]
    _require(domain in _DOMAINS, "Unsupported domain")
    creator, capabilities = _DOMAINS[domain]
    hashes, criteria, routes = {}, {}, {}
    for skill in (creator, _QA):
        definition = _definition(repo, skill)
        hashes[skill] = definition["content_hash"]
        for item in definition["metadata"]["criteria"]:
            criteria[f"{skill}.{item['id']}"] = item["statement"] + "\n" + item["verification"]
    goals = _definition_goals(canonical)
    for node in canonical["outputs"]:
        key = node["id"]
        _require(capabilities.get(key) == node["capability"]
                 and node["review_ref"] == f"candidate/{key}", "Unsupported route")
        _require(node["approval_policy"] == "automatic", "Human review required")
        _require(node["action"] != "reuse", "Reuse requires verified approved bytes")
        checks = goals[key] | criteria
        routes[key] = dict(skill=creator, reviewer=_QA, runner="native",
                           hashes=hashes.copy(), checks=checks)
    return _seal(plan=canonical, materials=materials, routes=routes)


def select_methods(root, repo, quality, pin):
    """Bind verified goals and both Skill criteria to host or reviewer checks."""
    _require(isinstance(quality, dict) and isinstance(quality.get("context"), dict),
             "Missing Quality context")
    ctx = quality["context"]
    canonical = quality_plan(root, ctx.get("domain"), ctx.get("revision"), ctx.get("request"),
                             ctx.get("snapshot"), quality.get("materials"))
    _require(canonical["digest"] == pin and _json(canonical) == _json(quality), "Quality changed")
    plan = canonical["plan"]
    binding = bind(root, repo, plan, plan["digest"], canonical["materials"])
    methods = {}
    for key, route in binding["routes"].items():
        criteria = route["checks"] | canonical["goals"][key]
        selected = dict.fromkeys(criteria, "independent_review")
        selected.update(identity="exact_header", dependency="pm_receipts")
        selected.update({k: "exact_section" for k in criteria if k.startswith("fixed.")})
        methods[key] = selected
        route["checks"] = {k: v for k, v in criteria.items() if selected[k] == "independent_review"}
    return _seal(plan=plan, materials=canonical["materials"], routes=binding["routes"],
                 quality=canonical, methods=methods)


def _validate(root, repo, binding, pin):
    _require(isinstance(binding, dict) and isinstance(binding.get("plan"), dict),
             "Expected domain binding")
    plan = binding["plan"]
    if "quality" in binding:
        quality = binding["quality"]
        _require(isinstance(quality, dict), "Invalid Quality plan")
        frozen = select_methods(root, repo, quality, quality.get("digest"))
    else:
        frozen = bind(root, repo, plan, plan.get("digest"), binding.get("materials"))
    _require(frozen["digest"] == pin and _json(frozen) == _json(binding), "Binding changed")
    return frozen


def _proposal(binding, start):
    detail, master = outputs._proposal(binding["plan"], start)
    rules = "sha256:" + binding["digest"]
    if "quality" in binding:
        rules += " quality:sha256:" + binding["quality"]["digest"]
    detail["rules_ref"] = master["rules_ref"] = rules
    for task in master["work_groups"][0]["tasks"]:
        route = binding["routes"][task["id"]]
        skill = route["skill"]
        task.update(skill=skill, skill_version=route["hashes"][skill])
        if "quality" in binding:
            goals = "\nQuality goals: " + ", ".join(binding["quality"]["goals"][task["id"]])
            task["purpose"] += goals
            task["verification"] += goals
    return detail, master


def propose(root, repo, binding, pin, metadata):
    """Save approved detail metadata and return a PM proposal awaiting approval."""
    frozen = _validate(root, repo, binding, pin)
    approval = metadata.get("approval") if isinstance(metadata, dict) else None
    _require(isinstance(approval, dict) and approval.get("status") == "approved",
             "Approved detail metadata required")
    _text(approval.get("actor"))
    _text(approval.get("record_ref"))
    created = datetime.fromisoformat(_text(metadata.get("created_at")))
    detail, master = _proposal(frozen, created.date().isoformat())
    saved = schedule.save(root, detail, metadata)
    master["detail_plans"] = [dict(id=detail["plan_id"], source=saved["source"],
                                   plan_hash=saved["plan_hash"])]
    return process.record(root, "propose", master)


def _open(repo, log, dispatch, skill, digest, task, capability, responsibility):
    _require(not log.exists() and not log.is_symlink(), "Existing Skill log")
    args = _build_parser().parse_args([
        "skill", "run", "--root", str(repo), "--definition", _source(skill).as_posix(),
        "--out", str(log), "--work-item-id", dispatch, f"--task={task}",
        f"--capability={capability}", "--tuning=Only supplied synthetic evidence and fixed checks",
        f"--responsibility={responsibility}", "--execution-mode", "subagent_required", "--json",
    ])
    result = skillrun.run_skill(args)
    _require(result.ok, "; ".join(result.errors))
    text = log.read_text(encoding="utf-8")
    _require(skillrun._has_opened_run_gate(text) and skillrun._log_skill_id(text) == skill
             and skillrun._log_field(text, "work_item_id") == dispatch
             and skillrun._log_field(text, "definition_sha256") == digest, "Unverified Skill run")
    return log


def _finish(root, log, products, check, evidence):
    return task_skill.finish(root, log, products, check, evidence)


def _read(root, ref):
    path = root / ref["path"]
    _require(path.resolve() == path and path.is_relative_to(root / "work"), "Unsafe evidence")
    raw = path.read_bytes()
    _require(sha256(raw).hexdigest() == ref["sha256"], "Changed evidence")
    return raw.decode("utf-8")


def _prior(root, request, binding, dependencies):
    executions = process.current(root)["executions"]
    prior = {}
    for key in dependencies:
        matches = [(dispatch, run) for dispatch, run in executions.items()
                   if run["plan_hash"] == request["plan_hash"] and run["task"] == key
                   and run["detail_plan"] == request["detail_plan"] and run["status"] == "done"]
        _require(len(matches) == 1, "Missing or ambiguous predecessor result")
        dispatch, run = matches[0]
        path = f"work/domain/{dispatch}/accepted.json"
        ref, = run["evidence_refs"]
        prefix = path + "@sha256:"
        _require(ref.startswith(prefix), "Missing PM acceptance reference")
        record = json.loads(_read(root, dict(path=path, sha256=ref[len(prefix):])))
        _require(record["dispatch_id"] == dispatch and record["task"] == key
                 and record["plan_hash"] == request["plan_hash"]
                 and record["binding"] == binding["digest"]
                 and record["revision"] == binding["plan"]["revision"], "Wrong predecessor")
        draft = _read(root, record["create"])
        review = _read(root, record["review"])
        for name in ("creator_log", "reviewer_log"):
            _read(root, record[name])
        prior[key] = _read(root, record["product"])
        if "quality" in binding:
            ref = record.get("quality")
            _require(isinstance(ref, dict) and ref.get("path") == f"work/domain/{dispatch}/quality.json",
                     "Missing predecessor Quality reference")
            report = json.loads(_read(root, ref))
            node = next(n for n in binding["plan"]["outputs"] if n["id"] == key)
            expected = _quality_report(binding, node, prior[key], json.loads(draft),
                                       record["inputs"], json.loads(review))
            _require(report == expected, "Wrong predecessor Quality report")
    return prior


_FORMATS = {
    "create": 'Draft the document. Return exactly {"status":"done","content":"complete Markdown"}.',
    "review": 'Independently verify the saved document. Return exactly {"status":"pass",'
              '"checks":{"<id>":{"verdict":"pass","evidence":"specific supporting reason"}}} '
              'with every supplied check ID exactly once. Block if any check fails or is uncertain.',
}


def _call(root, folder, stage, invoke, payload):
    instructions = (task_runner.INSTRUCTIONS + "No tools, Azure access or external operations. "
                    "Document review only. Stakeholder acceptance remains separate. "
                    "Follow the supplied Skill procedure within these limits. " + _FORMATS[stage] + "\n")
    if stage == "create" and "fixed_sections" in payload["definition"]["extensions"]:
        instructions += ("Omit the reserved headings and bodies listed in extensions.fixed_sections. "
                         "The host will append them in order before review.\n")
    if "methods" in payload:
        instructions += ("The host supplies and verifies the exact first-line header, fixed sections "
                         "and PM receipts. Do not draft the header. Only checks are semantic criteria "
                         "for independent review. Never report verdicts for host checks.\n")
    data = deepcopy(dict(payload, instructions=instructions))
    name = "execution" if stage == "create" else "quality"
    try:
        answer = (invoke(stage, data) if invoke is not None else
                  task_runner._ask("codex", folder, name, instructions, data))
    except Exception as exc:
        raise OSError("Uncertain worker outcome") from exc
    ref = task_runner._save(root, folder / (stage + ".json"), task_runner._encode(answer))
    reply = json.loads(_read(root, ref))
    _require(isinstance(reply, dict), "Expected worker record")
    if set(reply) == {"status", "reason"} and reply["status"] == "blocked":
        raise ValueError(_text(reply["reason"]))
    if stage == "create":
        _require(set(reply) == {"status", "content"} and reply["status"] == "done",
                 "Invalid creator reply")
        _require("\x00" not in _text(reply["content"]), "Invalid Markdown")
    else:
        _review(reply, payload["checks"])
    return reply, ref


def _review(reply, checks):
    rows = reply.get("checks")
    _require(set(reply) == {"status", "checks"} and reply["status"] == "pass"
             and isinstance(rows, dict) and rows.keys() == checks.keys(), "Incomplete review")
    for row in rows.values():
        _require(isinstance(row, dict) and set(row) == {"verdict", "evidence"}
                 and row["verdict"] == "pass", "Review did not pass")
        # Reject terse acknowledgements. The independent reviewer judges substance.
        reason = _text(row["evidence"]).strip()
        _require(sum(c.isalnum() for c in reason) >= 12 and len(set(reason.casefold())) >= 5,
                 "Insufficient review evidence")


def _render(content, sections):
    if not sections:
        return content
    titles = {section["title"].strip() for section in sections}
    for line in content.splitlines():
        heading = re.fullmatch(r"\s*##\s+(.+)", line)
        if heading:
            title = heading.group(1).strip()
            _require(title not in titles and re.sub(r"\s+#+$", "", title) not in titles,
                     "Creator supplied a reserved heading")
    return content + "".join("\n\n" + _section_markdown(section) for section in sections)


def _header(context, key):
    xids = sorted({x for row in context["snapshot"]["requirements"] for x in row["requirement_xids"]})
    request_digest = sha256(_json(context["request"])).hexdigest()
    return (f"# Domain {context['domain']} | Knowledge revision {context['revision']} | "
            f"Output {key} | Request SHA-256 {request_digest} | "
            f"Requirement XIDs {', '.join(xids)} | Target {context['target']}")


def _quality_report(binding, node, document, draft, inputs, review):
    key = node["id"]
    quality = binding["quality"]
    _review(review, binding["routes"][key]["checks"])
    header, newline, body = document.partition("\n")
    _require(newline and header == _header(quality["context"], key), "Incorrect document header")
    sections = node["extensions"].get("fixed_sections")
    _require(body == _render(draft["content"], sections), "Changed draft or fixed sections")
    _require(inputs.keys() == set(node["depends"]), "Wrong direct predecessor receipts")
    evidence = {"identity": header, "dependency": inputs or "No direct predecessors required"}
    # The full byte-equivalent render above verifies each section in its reserved position.
    if sections:
        evidence.update(_fixed_checks(sections))
    evidence.update({k: row["evidence"] for k, row in review["checks"].items()})
    methods = binding["methods"][key]
    _require(evidence.keys() == methods.keys(), "Missing Quality evidence")
    results = {k: dict(method=m, verdict="pass", evidence=evidence[k]) for k, m in methods.items()}
    return dict(output=key, quality_digest=quality["digest"], results=results)


def _run(root, repo, folder, request, binding, node, invoke):
    dispatch, key = request["dispatch_id"], node["id"]
    pin = binding["digest"]
    _require(request["task"] == request["work"]["id"] == key, "Changed task ID")
    route = binding["routes"][key]
    prior = _prior(root, request, binding, node["depends"])
    common = dict(definition=node, materials=binding["materials"], prior=prior,
                  checks=route["checks"], task=request["work"])
    quality = binding.get("quality")
    if quality:
        common.update(context=quality["context"], goals=quality["goals"][key],
                      methods=binding["methods"][key])

    def start(stage, skill, capability, responsibility):
        digest = route["hashes"][skill]
        log = _open(repo, folder / (stage + ".md"), dispatch, skill, digest,
                    f"{stage} {key}: {node['name']}", capability, responsibility)
        definition = _definition(repo, skill)
        _require(definition["content_hash"] == digest, "Skill changed")
        return log, dict(common, skill=skill, procedure=definition["method"])

    author, assignment = start("create", route["skill"], node["capability"], "Draft document only")
    draft, create = _call(root, folder, "create", invoke, assignment)
    content = _render(draft["content"], node["extensions"].get("fixed_sections"))
    if quality:
        header = _header(quality["context"], key)
        _require(not content.startswith(header), "Creator supplied reserved header")
        content = header + "\n" + content
    product = task_runner._save(root, folder / "document.md", content)
    reviewer, review_task = start("review", _QA, "quality_review", "Review fixed checks independently")
    review_task["content"] = _read(root, product)
    review_task["creator_procedure"] = assignment["procedure"]
    verdict, review = _call(root, folder, "review", invoke, review_task)
    for ref in (product, create, review):
        _read(root, ref)
    _validate(root, repo, binding, pin)
    _require(request["task"] == request["work"]["id"] == node["id"] == key, "Changed task ID")
    _require(prior == _prior(root, request, binding, node["depends"]), "Inputs changed")
    inputs = {k: sha256(v.encode()).hexdigest() for k, v in prior.items()}
    if quality:
        report = _quality_report(binding, node, _read(root, product), draft, inputs, verdict)
    logs = [_finish(root, log, {key: product}, review, create) for log in (author, reviewer)]
    for ref in (product, create, review, *logs):
        _read(root, ref)
    record = dict(dispatch_id=dispatch, task=key, plan_hash=request["plan_hash"],
                  binding=binding["digest"], revision=binding["plan"]["revision"],
                  materials=sha256(binding["materials"].encode()).hexdigest(),
                  inputs=inputs,
                  product=product, create=create, review=review, creator_log=logs[0], reviewer_log=logs[1])
    if quality:
        record["quality"] = task_runner._save(root, folder / "quality.json", task_runner._encode(report))
        _read(root, record["quality"])
    saved = task_runner._save(root, folder / "accepted.json", task_runner._encode(record))
    _read(root, saved)
    return dict(dispatch_id=dispatch, status="done", finished_on=request["as_of"],
                evidence_refs=[saved["path"] + "@sha256:" + saved["sha256"]])


def advance(root, repo, binding, pin, master_hash, day, *, invoke=None):
    """Advance approved PM work. Optional invoke(stage, payload) must isolate each call."""
    root, repo = Path(root).resolve(), Path(repo).resolve()
    frozen = _validate(root, repo, binding, pin)
    current = process.current(root)
    _require(current["plan_hash"] == master_hash, "Master changed")
    master = current["plan"]
    detail_ref, = master["detail_plans"]
    detail = process._read(root / detail_ref["source"])["plan"]
    expected, proposal = _proposal(frozen, detail["start"])
    _require(detail == expected and master == dict(proposal, detail_plans=[detail_ref]),
             "Approved master differs from domain binding")
    nodes = {node["id"]: node for node in frozen["plan"]["outputs"]}

    def runner(request):
        dispatch = request["dispatch_id"]
        folder = root / "work" / "domain" / dispatch
        _require(folder.resolve() == folder, "Redirected task directory")
        folder.mkdir(parents=True, exist_ok=False)
        try:
            return _run(root, repo, folder, request, frozen, nodes[request["task"]], invoke)
        except ValueError as exc:
            reason = str(exc).strip() or "Domain gate failed"
            ref = task_runner._save(root, folder / "blocked.txt", reason)
            return dict(dispatch_id=dispatch, status="blocked", reason=reason,
                        evidence_refs=[ref["path"]])

    return process.advance(root, day, runner, expected_revision=master_hash)
