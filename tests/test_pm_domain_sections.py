"""Offline fixed-section contracts for published PM domain plans."""

import json
import re
from copy import deepcopy
from hashlib import sha256
from types import SimpleNamespace

import pytest
import test_pm_domain_runner as base
from test_pm_domain_runner import (
    DOMAINS, DOSSIER, advance, approved, assert_no_acceptance, assert_no_pm,
    case, digest, events, forbidden, gates, metadata, product, publication,
    reply, repo, startup,
)
from xrefkit_skills_project_management import process, task_runner

from tools import pm_domain_runner as runner


NOTE = dict(section_id="z_note", title="注意", body=" first  \n次\n")
REF = dict(section_id="a_ref", title="Reference", body="R2")


def sections(key):
    return [NOTE.copy(), dict(REF, body=f"R2 {key}")]


def publish(publication, monkeypatch, domain, values):
    rows = base.definitions()
    for row, value in zip(rows, values):
        if value is not Ellipsis:
            row["extensions"]["fixed_sections"] = deepcopy(value)
    with monkeypatch.context() as patch:
        patch.setattr(base, "definitions", lambda: rows)
        return base.publish(publication, domain)


@pytest.fixture
def bound(publication, repo, monkeypatch, request):
    domain, fixed = getattr(request, "param", ("migration", True))
    skill, keys = DOMAINS[domain]
    if fixed:
        plan = publish(publication, monkeypatch, domain, map(sections, keys))
    else:
        plan = base.publish(publication, domain)
    root = publication[0]
    binding = runner.bind(root, repo, plan, plan["digest"], DOSSIER)
    return SimpleNamespace(root=root, repo=repo, plan=plan, binding=binding,
                           pin=binding["digest"], skill=skill, fixed=fixed)


@pytest.mark.parametrize("invalid", [
    None, [], NOTE, [42], [dict(NOTE, extra=True)],
    *[[{k: v for k, v in NOTE.items() if k != field}] for field in NOTE],
    *[[dict(NOTE, **{field: value})] for field in NOTE for value in (42, " \t")],
    *[[dict(NOTE, section_id=value)] for value in ("Bad", "bad-id", "bad__id", "café")],
    *[[dict(NOTE, title=value)] for value in ("one\ntwo", "one\rtwo")],
    *[[dict(NOTE, body=value)] for value in ("one\r\ntwo", "one\rtwo")],
    [NOTE, dict(REF, section_id="z_note")], [NOTE, dict(REF, title="注意")],
    "first-only", "last-only", "null-only",
])
def test_invalid_published_sections(publication, repo, monkeypatch, invalid):
    values = list(map(sections, DOMAINS["migration"][1]))
    if isinstance(invalid, str):
        values = [Ellipsis] * len(values)
        values[0 if invalid == "first-only" else -1] = None if invalid == "null-only" else [NOTE]
    else:
        values[-1] = invalid
    plan = publish(publication, monkeypatch, "migration", values)
    with pytest.raises(ValueError):
        runner.bind(publication[0], repo, plan, plan["digest"], DOSSIER)
    assert_no_pm(publication[0])


def test_fixed_checks_sealed_and_rederived(bound, metadata):
    b = bound
    assert b.pin == digest(b.binding)
    criteria = {}
    for skill in (b.skill, base.QA):
        definition = base.load_skill_definition(base.source(b.repo, skill))
        for item in definition["metadata"]["criteria"]:
            criteria[f"{skill}.{item['id']}"] = item["statement"] + "\n" + item["verification"]
    for node in b.plan["outputs"]:
        key = node["id"]
        checks = b.binding["routes"][key]["checks"].copy()
        for section in sections(key):
            check = checks.pop("fixed." + section["section_id"])
            assert section["title"] in check and section["body"] in check
        contents = {f"contents.{i}": text for i, text in enumerate(node["contents"])}
        assert checks == criteria | contents | {"completion": node["completion"]}
    forged = deepcopy(b.binding)
    forged["routes"][b.plan["start"][0]]["checks"]["fixed.a_ref"] += " altered"
    forged["digest"] = digest(forged)
    with pytest.raises(ValueError):
        runner.propose(b.root, b.repo, forged, forged["digest"], metadata)
    assert_no_pm(b.root)


def draft(key):
    return product(key) + "\nReference in prose\n## Reference notes  \n"


def rendered(key):
    return draft(key) + "\n\n## 注意\n first  \n次\n\n\n## Reference\nR2 " + key


def answer(stage, payload):
    result = reply(stage, payload)
    key = payload["definition"]["id"]
    if stage == "create":
        result["content"] = draft(key)
    else:
        for section in sections(key):
            check = result["checks"]["fixed." + section["section_id"]]
            check["evidence"] = f"{key} contains the approved section ## {section['title']}\n{section['body']}"
    return result


def pin(path):
    return sha256(path.read_bytes()).hexdigest()


def receipt(root, result):
    path = root / "work" / "domain" / result["dispatch_id"] / "accepted.json"
    assert result["status"] == "done"
    assert result["evidence_refs"] == [path.relative_to(root).as_posix() + "@sha256:" + pin(path)]
    return path, json.loads(path.read_bytes())


@pytest.mark.parametrize("bound", [(d, fixed) for d in DOMAINS for fixed in (False, True)],
                         indirect=True)
def test_document_review_and_inputs(approved, gates):
    b = approved
    final = rendered if b.fixed else draft
    calls = []
    raw = {}
    nodes = b.plan["outputs"]

    def invoke(stage, payload):
        key = payload["definition"]["id"]
        calls.append((key, stage))
        node = next(n for n in nodes if n["id"] == key)
        assert payload["prior"] == {dep: final(dep) for dep in node["depends"]}
        assert payload["checks"] == b.binding["routes"][key]["checks"]
        if stage == "create":
            instructions = payload["instructions"].lower()
            if b.fixed:
                assert re.search(r"omit|do not|don't|must not|exclude|leave out", instructions)
                assert "heading" in instructions and "host" in instructions and "append" in instructions
            else:
                assert not any(k.startswith("fixed.") for k in payload["checks"])
                assert payload["instructions"] == (
                    task_runner.INSTRUCTIONS + "No tools, Azure access or external operations. "
                    "Document review only. Stakeholder acceptance remains separate. "
                    "Follow the supplied Skill procedure within these limits. "
                    'Draft the document. Return exactly {"status":"done","content":"complete Markdown"}.\n')
        else:
            folder = base.archived(b.root, json.loads(raw[key, "create"])).parent
            assert (folder / "create.json").read_bytes() == raw[key, "create"]
            assert (folder / "document.md").read_bytes() == final(key).encode()
            assert payload["content"] == final(key)
        result = answer(stage, payload) if b.fixed or stage == "create" else reply(stage, payload)
        raw[key, stage] = task_runner._encode(result).encode()
        return result

    advance(b, invoke)
    advance(b, forbidden)
    assert calls == [(n["id"], stage) for n in nodes for stage in ("create", "review")]
    results = events(b.root, "task_result")
    assert len(results) == len(nodes)
    for i, (node, result) in enumerate(zip(nodes, results)):
        key = node["id"]
        path, record = receipt(b.root, result)
        assert record["task"] == key and record["dispatch_id"] == result["dispatch_id"]
        assert record["inputs"] == {k: sha256(final(k).encode()).hexdigest() for k in node["depends"]}
        folder = path.parent
        for stage in ("create", "review"):
            assert (folder / f"{stage}.json").read_bytes() == raw[key, stage]
        files = dict(create=folder / "create.json", review=folder / "review.json",
                     product=folder / "document.md", creator_log=gates.logs[2*i],
                     reviewer_log=gates.logs[2*i+1])
        assert files["product"].read_bytes() == final(key).encode()
        for name, artifact in files.items():
            assert record[name] == dict(path=artifact.relative_to(b.root).as_posix(), sha256=pin(artifact))


@pytest.mark.parametrize("failure", [
    "## Reference", "  ##   Reference  \t", "missing", "omitted", "blank", "weak",
    "conditional", "mutation",
])
def test_reject_without_acceptance(approved, failure):
    b = approved
    duplicate = failure.strip().startswith("##")
    replies = []

    def invoke(stage, payload):
        result = answer(stage, payload)
        if stage == "create" and duplicate:
            result["content"] += failure + "\nmore"
        elif stage == "review":
            checks = result["checks"]
            row = checks["fixed.a_ref"]
            if failure == "missing":
                del checks["fixed.a_ref"]
            elif failure == "omitted":
                del row["evidence"]
            elif failure in ("blank", "weak"):
                row["evidence"] = "  " if failure == "blank" else "ok"
            elif failure == "conditional":
                row["verdict"] = failure
            elif failure == "mutation":
                base.candidate(b.root, payload["content"]).write_bytes(b"changed during review")
        replies.append((stage, deepcopy(result)))
        return result

    advance(b, invoke)
    assert_no_acceptance(b)
    assert [s for s, _ in replies] == (["create"] if duplicate else ["create", "review"])
    for stage, result in replies:
        path = base.archived(b.root, result)
        assert path.name == stage + ".json" and path.read_bytes() == task_runner._encode(result).encode()


@pytest.mark.parametrize("tamper", [
    "pm_digest", "receipt", "product", "create", "review", "creator_log", "reviewer_log",
])
def test_rendered_predecessor_tampering(approved, gates, monkeypatch, tamper):
    b = approved
    record = process.record

    class Pause(RuntimeError):
        pass

    def pause(root, operation, value, **kwargs):
        if operation != "task_result":
            return record(root, operation, value, **kwargs)
        path, body = receipt(root, value)
        if tamper == "pm_digest":
            ref, = value["evidence_refs"]
            value = dict(value, evidence_refs=[ref.replace(pin(path), base.BAD)])
        record(root, operation, value, **kwargs)
        if tamper != "pm_digest":
            target = path if tamper == "receipt" else root / body[tamper]["path"]
            target.write_bytes(target.read_bytes() + b" ")
        raise Pause

    with monkeypatch.context() as patch:
        patch.setattr(process, "record", pause)
        with pytest.raises(Pause):
            advance(b, answer)
    before = gates.events.copy()
    advance(b, forbidden)
    advance(b, forbidden)
    assert gates.events == before
    assert len(events(b.root, "dispatch")) == 2
    assert [r["status"] for r in events(b.root, "task_result")].count("done") == 1
    assert len(list((b.root / "work/domain").glob("*/accepted.json"))) == 1
