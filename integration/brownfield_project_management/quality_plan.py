"""Build Brownfield quality plans and stage context before PM method selection."""

import re
from copy import deepcopy

from tools import pm_domain_outputs as outputs
from tools.pm_document_plan import _require, _seal, _text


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


def build(root, domain, revision, request, snapshot, materials):
    """Seal the full audit context and each output's inherited rationale together."""
    quality = quality_plan(root, domain, revision, request, snapshot, materials)
    del quality["digest"]
    context = quality["context"]
    snapshot = context["snapshot"]
    target = context["target"]
    outputs_by_id = {node["id"]: node for node in quality["plan"]["outputs"]}
    scoped = ("confirmations", "approach")
    for section in scoped:
        for row in snapshot[section]:
            unknown = set(row["affected_task_ids"]) - outputs_by_id.keys()
            _require(not unknown, f"Unknown affected tasks {sorted(unknown)}, owner={row['owner']}")

    stages = {}
    for key, node in outputs_by_id.items():
        ancestors = set(node["depends"])
        for parent in node["depends"]:
            ancestors.update(stages[parent]["lineage"])
        # A decision about the final deliverable applies to every contributing output.
        scope = ancestors | {key, target}
        applicable = {
            section: [row for row in snapshot[section]
                      if not row["affected_task_ids"] or scope.intersection(row["affected_task_ids"])]
            for section in scoped
        }
        stages[key] = deepcopy(dict(
            request=context["request"], background=snapshot["reason"], target=target,
            output=key, purpose=node["purpose"], depends=node["depends"],
            lineage=[prior for prior in stages if prior in ancestors],
            requirements=snapshot["requirements"],
            knowledge_requirements=snapshot["knowledge_requirements"],
            sources=node["evidence"], goals=quality["goals"][key], **applicable))
    return _seal(**quality, stages=stages)

