"""Ground a host agent's proposed perspectives in two independently supplied source sets."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .skill_definition import load_skill_definition


def local_file(root: Path, relative: str) -> Path:
    path = (root / relative).resolve()
    if Path(relative).is_absolute() or not path.is_relative_to(root.resolve()):
        raise ValueError(f"path outside project: {relative}")
    return path


def digest(value):
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                         separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def resolve_skill(root: Path, specification: dict) -> Path:
    if "package_skill" not in specification:
        return local_file(root, specification["skill_path"])
    if "skill_path" in specification:
        raise ValueError("select exactly one Skill source")
    from .discovery import enabled_discovered_packages
    from .mcp.catalog import _build_package_skills

    package_id, separator, skill_id = specification["package_skill"].partition("::")
    if not separator or not package_id or not skill_id:
        raise ValueError("expected package_id::skill_id")
    packages = enabled_discovered_packages(enabled_package_ids={package_id})
    if len(packages) != 1:
        raise ValueError(f"expected one installed package for {package_id}")
    matches = [entry for entry in _build_package_skills(packages[0])
               if entry.skill_id == skill_id and entry.definition_format == "skill_definition_v1"]
    if len(matches) != 1:
        raise ValueError(f"no unique packaged SkillDefinition for {skill_id}")
    return local_file(packages[0].package_root, matches[0].path)


def knowledge_inputs(catalog, needs):
    """Preserve every retrieval route and missing need, including empty search results."""
    from .mcp.catalog import _native_xid_identity, _tokens
    snapshots = {}
    missing = []
    for need in needs:
        matches = [(xid, "explicit") for xid in need["seed_xids"]]
        query = need["query"]
        tokens = _tokens(query)
        hits = []
        for row in catalog.search_knowledge_catalog(query):
            searchable = " ".join(row.get(key, "") for key in ("title", "summary", "domain"))
            if query.casefold() in searchable.casefold() or tokens.intersection(_tokens(searchable)):
                hits.append(row)
        matches.extend((row["xid"], "search") for row in hits)
        if not hits:
            missing.append(f"{need['id']}: no search match for {need['query']}")
        for xid, route in matches:
            identity = _native_xid_identity(xid)
            try:
                item = catalog.expand_knowledge(xid)
            except KeyError:
                alias = identity if xid != identity else "xid-" + identity
                if _native_xid_identity(alias) != identity:
                    missing.append(f"{need['id']}: unavailable {xid}")
                    continue
                try:
                    item = catalog.expand_knowledge(alias)
                except KeyError:
                    missing.append(f"{need['id']}: unavailable {xid}")
                    continue
            entry = item["entry"]
            record = snapshots.setdefault(identity, {
                "id": identity, "revision": str(entry["version"]), "sha256": entry["content_hash"],
                "content": item["content"], "retrieved_for": [],
            })
            if (record["sha256"] != entry["content_hash"] or record["revision"] != str(entry["version"])
                    or record["content"] != item["content"]):
                raise ValueError(f"conflicting Knowledge snapshots for {identity}")
            record["retrieved_for"].append({"need": need["id"], "route": route,
                                            "condition": need["required_when"]})
    return list(snapshots.values()), missing


def prepare(root: Path, specification: dict) -> dict:
    request = dict(specification["request"])
    sources = {}
    for descriptor in specification["sources"]:
        route = descriptor["route"]
        if route not in {"requirement_design", "existing_system"}:
            raise ValueError("unknown source route")
        name = descriptor["id"]
        if not name or name in sources:
            raise ValueError("source identifiers must be distinct")
        data = local_file(root, descriptor["path"]).read_bytes()
        sources[name] = {**descriptor, "sha256": hashlib.sha256(data).hexdigest(),
                         "content": data.decode("utf-8-sig")}
    if "package_skill" in specification or "skill_path" in specification:
        request["skill_definition"] = load_skill_definition(resolve_skill(root, specification))
    needs = [*request.get("skill_definition", {}).get("metadata", {}).get("knowledge_needs", []),
             *specification.get("knowledge_needs", [])]
    knowledge, missing = [], []
    if needs:
        from .mcp.catalog import XRefCatalog
        from dataclasses import replace
        from .discovery import enabled_discovered_packages
        catalog = XRefCatalog.build(root, domain_knowledge_roots=specification.get("domain_knowledge_roots", []))
        packages = set(specification.get("knowledge_packages", []))
        if "package_skill" in specification:
            packages.add(specification["package_skill"].partition("::")[0])
        if packages:
            discovered = enabled_discovered_packages(enabled_package_ids=packages)
            if packages != {p.package_id for p in discovered}:
                raise ValueError("selected Knowledge package unavailable")
            catalog = replace(catalog, discovered_packages=tuple(discovered))
        knowledge, missing = knowledge_inputs(catalog, needs)
    for route in ("requirement_design", "existing_system"):
        if not any(source["route"] == route for source in sources.values()):
            missing.append(f"{route}: no source supplied")
    body = {"knowledge_needs": needs, "request": request, "sources": sources, "knowledge": knowledge, "unresolved": missing}
    packet = {"input": body, "instructions": AGENT_INSTRUCTIONS}
    return {**packet, "packet_sha256": digest(packet)}


AGENT_INSTRUCTIONS = """Read the supplied source contents as evidence. Examine requirement/design and
existing-system callers, behavior, dependencies, operations and test oracles independently.
Return JSON with packet_sha256, source_facts, findings, knowledge_decisions and unresolved.
In source_facts extract the explicit requirements or directly observed behavior that are not
already represented by a structured input, with id, source_id, quote (verbatim, one obligation
or observation), kind (requirement, design_fact, or observation) and criterion_ids (existing IDs only).
Only an explicitly requested outcome is a requirement. Design scope descriptions are design_fact.
Cover every applicable statement in the
supplied sources. Leave uninvestigated scope in unresolved. Keep this extraction separate
from additional inferred viewpoints. Each finding has
id, statement, source_id, quote (an exact excerpt), classification (establish/preserve/side_effect),
criterion_ids and condition. Supply only additional hypotheses. Omit direct restatements of a requirement, a supplied finding, or a passed comparison. Return an empty findings array when there is no additional unresolved impact. Group redundant observations about the same consequence. Cite the observed fact
and distinguish the unverified consequence. For each Knowledge XID return xid, applicability
(applies/not_applicable/unresolved), reason, quote, statement, route, classification and criterion_ids.
Use existing criterion IDs only. Missing evidence belongs in unresolved. Never decide acceptance."""


def incorporate(packet, response):
    body = packet["input"]
    expected = digest({"input": body, "instructions": packet["instructions"]})
    if packet["packet_sha256"] != expected or response["packet_sha256"] != expected:
        raise ValueError("agent response belongs to a different input snapshot")
    request = dict(body["request"])
    allowed_criteria = set()
    for field in ("requirements", "approved_criteria", "rules"):
        for row in request.get(field, []):
            allowed_criteria.update(row.get("criterion_ids", ()))
            if field == "approved_criteria":
                allowed_criteria.add(row.get("criterion_id", row.get("id")))
    for row in request.get("existing_system", {}).get("findings", []):
        allowed_criteria.update(row.get("criterion_ids", ()))
    facts = response.get("source_facts", [])
    for row in [*facts, *response["findings"], *response["knowledge_decisions"]]:
        ids = row["criterion_ids"]
        if not isinstance(ids, list) or set(ids) - allowed_criteria:
            raise ValueError("agent proposed an unknown criterion")
    requirements = list(request.get("requirements", []))
    existing = dict(request.get("existing_system", {}))
    observations = list(existing.get("findings", []))
    represented = {(row["source"]["id"], row["source"]["sha256"])
                   for row in [*requirements, *observations]}
    for fact in facts:
        source = body["sources"][fact["source_id"]]
        quote = fact["quote"]
        if not quote.strip() or quote not in source["content"]:
            raise ValueError("source fact lacks a matching passage")
        reference = {key: source[key] for key in ("id", "revision", "sha256")}
        row = {"id": fact["id"], "statement": quote, "source": reference, "quote": quote,
               "criterion_ids": fact["criterion_ids"]}
        kind = fact.get("kind")
        route = source["route"]
        if route == "requirement_design" and kind == "requirement":
            requirements.append(row)
        elif route == "requirement_design" and kind == "design_fact":
            request.setdefault("design_facts", []).append({**row, "required": False})
        elif route == "existing_system" and kind == "observation":
            observations.append({**row, "required": False})
        else:
            raise ValueError("source fact kind does not match its route")
        represented.add((source["id"], source["sha256"]))
    request["requirements"] = requirements
    existing["findings"] = observations
    findings = []
    for finding in response["findings"]:
        source = body["sources"][finding["source_id"]]
        if not finding["quote"].strip() or finding["quote"] not in source["content"]:
            raise ValueError("finding lacks a matching source passage")
        proposal = {key: finding[key] for key in ("stakeholder_state", "reason") if key in finding}
        findings.append({**proposal,
            "id": finding["id"], "statement": finding["statement"], "route": source["route"],
            "classification": finding["classification"], "condition": finding["condition"],
            "criterion_ids": finding["criterion_ids"], "quote": finding["quote"], "source": {
                key: source[key] for key in ("id", "revision", "sha256")},
        })
    catalog = {entry["id"]: entry for entry in body["knowledge"]}
    decisions = response["knowledge_decisions"]
    if len({d["xid"] for d in decisions}) != len(decisions):
        raise ValueError("duplicate Knowledge decision")
    knowledge = []
    missing = list(body["unresolved"])
    for source in body["sources"].values():
        if (source["id"], source["sha256"]) not in represented:
            missing.append(f"{source['id']}: explicit source coverage unverified")
    for decision in decisions:
        source = catalog.pop(decision["xid"])
        if not decision["quote"].strip() or decision["quote"] not in source["content"]:
            raise ValueError("Knowledge decision lacks a matching passage")
        for retrieval in source["retrieved_for"]:
            knowledge.append({**decision, "revision": source["revision"], "sha256": source["sha256"],
                              "need_id": retrieval["need"], "retrieval": retrieval["route"]})
    missing.extend(f"Knowledge applicability unresolved: {xid}" for xid in sorted(catalog))
    if not isinstance(response["unresolved"], list) or not all(isinstance(reason, str) and reason.strip()
                                                               for reason in response["unresolved"]):
        raise ValueError("unresolved must contain nonempty reasons")
    for need in body["knowledge_needs"]:
        if not any(k["need_id"] == need["id"] and k["applicability"] == "applies" for k in knowledge):
            missing.append(f"{need['id']}: no applicable Knowledge confirmed ({need['required_when']})")
    missing.extend(response["unresolved"])
    request["inferences"] = [*request.get("inferences", []), *findings]
    request["knowledge"] = [*request.get("knowledge", []), *knowledge]
    existing["unresolved"] = [*existing.get("unresolved", []), *missing]
    request["existing_system"] = existing
    return request
