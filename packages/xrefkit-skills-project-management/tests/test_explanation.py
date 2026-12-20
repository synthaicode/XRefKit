"""Offline W4 integration. All commands and human evidence are synthetic."""

from hashlib import sha256
import json
from pathlib import Path
import socket
from unittest.mock import Mock

import pytest

from tools.site_build import build_site
from xrefkit.skill_definition import load_skill_definition
from xrefkit.skill_definition_governance import load_governance_record, match_definition
from xrefkit_skills_project_management import explanation, site_update
from .test_role_registry import Case, forbidden, offline, task  # reuse W3 offline fixture

PACKAGE = Path(__file__).resolve().parents[1]
SOURCE = PACKAGE / "src/xrefkit_skills_project_management"
SKILL = Path("skills/packs/project-management/site_update/SKILL.v1.md")
MANIFEST = Path("site/source_manifest.json")
OLD, NEW = "pm start Host ROOT", "pm start ROOT"
LABELS = {"ja": "起動手順", "en": "Startup instructions"}


@pytest.fixture(autouse=True)
def isolated(monkeypatch, offline):
    for name in ("create_connection", "getaddrinfo"):
        monkeypatch.setattr(socket, name, forbidden)
    for name in ("connect", "connect_ex", "bind", "sendto"):
        monkeypatch.setattr(socket.socket, name, forbidden)


@pytest.fixture
def change():
    return dict(feature_xid="A01234567890", requirement_xid="B01234567890",
                from_version="1.2.0", to_version="1.3.0", audience="PM operators",
                before=OLD, after=NEW, evidence=[{"ref": "checks/startup-contract"}],
                rationale="Operators no longer supply Host.")


@pytest.fixture
def inventory(change):
    return [dict(feature_xid=change["feature_xid"], requirement_xid=change["requirement_xid"],
                 language=lang, path=f"site/sources/{lang}/index.html", command=OLD,
                 diagram=f"startup-{lang}", channel="Site",
                 reason="Operators follow the Site quickstart during setup.")
            for lang in LABELS]


def review(change, inventory, owner="explanation", skill="site_update"):
    case = Case(("draft", "launch", "final"))
    role = explanation.role(owner, case.scope, skill)
    report = explanation.assess(role, change, inventory, case.revision)
    case.roles = [role]
    case.answers = {owner: report}
    case.decision["policy"] = "Draft locally and verify launch before finalizing examples"
    case.tasks = [
        dict(task(key, owner, skill, deps), goal=goal)
        for key, goal, deps in [
            ("draft", "Draft Site sources", []),
            ("launch", "Verify ROOT-only launch", []),
            ("final", "Finalize startup command", ["draft", "launch"]),
        ]
    ]
    return case, report


def test_operator_change(change, inventory):
    case, report = review(change, inventory)
    assert not case.collect().unanswered
    assert (report["status"], report["outcome"]) == ("answered", "update_needed")
    for field in ("audience", "before", "after", "feature_xid", "requirement_xid",
                  "from_version", "to_version"):
        assert report[field] == change[field]
    assert change["evidence"][0] in report["evidence"]
    assert len(report["coverage"]) == 2
    for expected in inventory:
        assert any(expected.items() <= row.items() for row in report["coverage"])


def test_internal_refactor(change, inventory):
    change.update(after=OLD, rationale="Only parser internals changed. Arguments are identical.")
    case, report = review(change, inventory)
    assert not case.collect().unanswered
    assert (report["status"], report["outcome"]) == ("answered", "no_impact")
    assert report["rationale"] == change["rationale"]
    assert change["evidence"][0] in report["evidence"]


@pytest.mark.parametrize("new_feature", [False, True])
def test_unanswered_blocks_proposal(change, inventory, new_feature):
    if new_feature:
        change.update(feature_xid="C01234567890", requirement_xid="D01234567890",
                      before="", after="pm inspect ROOT")
    else:
        change.update(after=OLD, rationale="")
    case, report = review(change, inventory)
    assert report["status"] == "unanswered" and report["question"].strip()
    if new_feature:
        assert report["outcome"] == "missing_explanation"
    assert case.collect().unanswered == ("explanation",)
    with pytest.raises(ValueError, match="unanswered"):
        case.propose()


def test_isolated_draft():
    definition = load_skill_definition(SOURCE / SKILL)
    record = load_governance_record(SOURCE / "governance/skills/site_update.json")
    match_definition(record, definition)
    assert definition["metadata"]["skill_id"] == "site_update"
    assert record["maturity"] == "draft"
    assert record["promotion"]["decision"] == "not_requested"
    for name in ("package_manifest.yaml", "source_manifest.json"):
        assert "site_update" not in (SOURCE / name).read_text(encoding="utf-8")


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def site(tmp_path, inventory):
    project = tmp_path / "project"
    data = json.loads((PACKAGE.parents[1] / MANIFEST).read_bytes())
    data.update(files=[], trees=data["trees"][:1])
    (project / MANIFEST).parent.mkdir(parents=True)
    (project / MANIFEST).write_bytes(json.dumps(data).encode())
    edits = {}
    for row in inventory:
        path = project / row["path"]
        path.parent.mkdir(parents=True)
        page = (f'<code>{OLD}</code><figure id="{row["diagram"]}">'
                'Host + ROOT → PM</figure>')
        path.write_bytes(page.encode())
        draft = f'<h1>{LABELS[row["language"]]}</h1>' + page.replace("Host ", "").replace("+ ", "")
        edits[row["path"]] = dict(before_sha256=digest(path), text=draft)
    return project, edits


def pending(kind, subject):
    return None


def test_registration_checks_definition_identity(tmp_path):
    local = tmp_path / "SKILL.v1.md"
    local.write_bytes((SOURCE / SKILL).read_bytes())
    procedure = dict(skill_id="guide_update", version="1", path=local.name)
    with pytest.raises(ValueError):
        site_update.register(tmp_path, procedure)("guide_update")


@pytest.mark.parametrize("owner,skill", [
    ("explanation", "site_update"), ("reader_support", "guide_update"),
])
@pytest.mark.parametrize("tamper", [False, True])
def test_local_dispatch(site, change, inventory, owner, skill, tamper):
    project, edits = site
    local = project / str(SKILL).replace("site_update", skill)
    local.parent.mkdir(parents=True)
    local.write_bytes((SOURCE / SKILL).read_bytes().replace(b"site_update", skill.encode()))
    procedure = dict(skill_id=skill, version="1", path=local.relative_to(project).as_posix())
    case, report = review(change, inventory, owner, skill)
    case.resolve = site_update.register(project, procedure)
    assert not case.collect().unanswered
    envelope = case.propose()
    snapshot = json.loads(envelope.evidence_bytes)
    pin = snapshot["pins"][skill]
    assert (pin["skill_id"], pin["version"], pin["definition_sha256"]) == (skill, "1", digest(local))
    tasks = {t["id"]: t for t in snapshot["plan"]["work_groups"][0]["tasks"]}
    assert tasks["draft"]["depends_on"] == []
    assert "launch" in tasks["final"]["depends_on"]
    assert set(snapshot["pins"]) == {skill}
    case.current["eligible"] = [(envelope.digest, "draft")]

    def handle(payload):
        assert payload["work"] == tasks["draft"]
        return site_update.stage(project, report, edits, pending)

    host = Mock(side_effect=handle)
    with pytest.raises(ValueError):
        case.reg.dispatch(envelope, "final", host)
    if tamper:
        local.write_bytes(local.read_bytes() + b"\nChanged procedure.\n")
        with pytest.raises(ValueError):
            case.reg.dispatch(envelope, "draft", host)
        host.assert_not_called()
    else:
        result = case.reg.dispatch(envelope, "draft", host)
        host.assert_called_once()
        assert result["validation"]["ok"] and not result["published"]


def originals(project):
    return {p.relative_to(project): p.read_bytes()
            for p in (project / "site").rglob("*") if p.is_file()}


@pytest.mark.parametrize("proofs,final,available,published", [
    ({}, False, False, False),
    ({"launch": (NEW, "1.2.0")}, False, False, False),
    ({"launch": (OLD, "1.3.0")}, False, False, False),
    ({"launch": (NEW, "1.3.0")}, True, False, False),
    ({"launch": (NEW, "1.3.0"), "release": "1.3.0"}, True, True, False),
    ({"launch": (NEW, "1.3.0"), "release": "1.3.0", "publication": "1.3.0"},
     True, True, True),
])
def test_preview_and_evidence(site, change, inventory, proofs, final, available, published):
    project, edits = site
    before = originals(project)
    _, report = review(change, inventory)

    def verify(kind, subject):
        if kind not in proofs:
            return None
        version = subject["version"]
        key = (subject["command"], version) if kind == "launch" else version
        if proofs[kind] == key:
            return "human/site-receipt" if kind == "publication" else f"checks/{kind}"
        return None

    result = site_update.stage(project, report, edits, verify)
    assert result["command_final"] is final
    assert result["available"] is available
    assert result["published"] is published
    assert result["validation"]["ok"] is True
    root, preview = Path(result["staged_root"]), Path(result["preview"])
    assert root.resolve() != project.resolve()
    assert preview.resolve() != (project / "site").resolve()
    assert build_site(root, root / MANIFEST, preview, check=True)["ok"]
    for row in inventory:
        lang, path = row["language"], row["path"]
        draft = (root / path).read_bytes()
        assert draft != before[Path(path)]
        assert (preview / lang / "index.html").read_bytes() == draft
        assert LABELS[lang] in draft.decode()
        if final:
            assert f"<code>{NEW}</code>" in draft.decode()
            assert f'<figure id="{row["diagram"]}">ROOT → PM</figure>' in draft.decode()
            assert b"Host" not in draft
    assert originals(project) == before


@pytest.mark.parametrize("fault", [
    "absolute", "traversal", "redirect", "manifest", "stale", "broken", "publication",
])
def test_invalid_stage(site, change, inventory, monkeypatch, fault):
    project, edits = site
    outside = project.parent / "outside.html"
    outside.write_bytes(b"untouched")
    _, report = review(change, inventory)
    second = inventory[1]["path"]
    if fault in ("absolute", "traversal"):
        path = str(outside) if fault == "absolute" else "../outside.html"
        edits[path] = dict(before_sha256=digest(outside), text="overwrite")
    elif fault == "redirect":
        # Simulate the resolved destination of an escaping link without creating one.
        resolve = Path.resolve

        def redirected(self, *args, **kwargs):
            if self == project / second:
                return outside
            return resolve(self, *args, **kwargs)

        monkeypatch.setattr(Path, "resolve", redirected)
    elif fault == "manifest":
        manifest = project / MANIFEST
        data = json.loads(manifest.read_bytes())
        data["trees"][0]["target"] = "../escape"
        manifest.write_bytes(json.dumps(data).encode())
    elif fault == "stale":
        (project / second).write_bytes(b"concurrent change")
    elif fault == "broken":
        edits[second]["text"] += '<a href="missing.html">missing</a>'
    else:
        report["published"] = True

    before = originals(project)
    with pytest.raises(ValueError):
        site_update.stage(project, report, edits, pending)
    assert originals(project) == before
    assert outside.read_bytes() == b"untouched"
    assert not list(project.parent.rglob("escape"))
