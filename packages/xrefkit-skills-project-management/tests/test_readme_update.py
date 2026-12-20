"""Offline contract for the project-local bilingual README procedure."""

from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
from unittest.mock import Mock

import pytest

from xrefkit.skill_definition import load_skill_definition
from xrefkit.skill_definition_governance import load_governance_record, match_definition
from xrefkit_skills_project_management import explanation, site_update
from .test_role_registry import Case, forbidden, offline, task


PACKAGE = Path(__file__).resolve().parents[1]
LOCAL = PACKAGE.parents[1] / "integration/brownfield_project_management"
DEFINITIONS = {
    "readme_update": LOCAL / "skills/readme_update/SKILL.v1.md",
    "site_update": (PACKAGE / "src/xrefkit_skills_project_management"
                    / "skills/packs/project-management/site_update/SKILL.v1.md"),
}
CHANNELS = {
    "README": ("readme_update", "Operators use repository setup instructions."),
    "Site": ("site_update", "Operators follow the hosted walkthrough."),
}
PATHS = {"en": "README.md", "ja": "ja/README.md"}
XIDS = dict(feature_xid="A01234567890", requirement_xid="B01234567890")
OLD, NEW = "pm start Host ROOT", "pm start ROOT"
TARGET = "1.3.0"
CHANGE = dict(**XIDS, from_version="1.2.0", to_version=TARGET, audience="PM operators",
              before=OLD, after=NEW, evidence=[{"ref": "checks/startup-contract"}],
              rationale="Operators no longer supply Host.")


@pytest.fixture
def readme(monkeypatch, offline):
    for module, names in (
        (socket, ("create_connection", "getaddrinfo")),
        (socket.socket, ("bind", "connect", "connect_ex", "sendto")),
        (subprocess, ("Popen", "run")), (os, ("system",)),
    ):
        for name in names:
            monkeypatch.setattr(module, name, forbidden)
    monkeypatch.syspath_prepend(str(PACKAGE.parents[1]))
    from integration.brownfield_project_management import readme_update
    return readme_update


def assessment(owner, missing_ja=False):
    skill, reason = CHANNELS[owner]
    role = explanation.role(owner, [owner], skill)
    rows = [dict(**XIDS, language=lang, command=OLD, channel=owner, reason=reason,
                 diagram=f"startup-{lang}",
                 path=path if owner == "README" else f"site/sources/{lang}/index.html")
            for lang, path in PATHS.items() if not missing_ja or lang != "ja"]
    report = explanation.assess(role, deepcopy(CHANGE), deepcopy(rows), "r1")
    if missing_ja:
        assert report["status"] == "unanswered" and report["question"].strip()
    else:
        assert (report["status"], report["outcome"]) == ("answered", "update_needed")
        assert report["coverage"] == rows
        assert report["rationale"] == CHANGE["rationale"]
    return role, report


@pytest.fixture
def procedures(tmp_path):
    result = {}
    for skill, source in DEFINITIONS.items():
        path = tmp_path / "skills" / skill / "SKILL.v1.md"
        path.parent.mkdir(parents=True)
        path.write_bytes(source.read_bytes())
        result[skill] = dict(skill_id=skill, version="1", path=path.relative_to(tmp_path).as_posix())
    return result


def test_draft_and_registration(tmp_path, procedures, readme):
    procedure = procedures["readme_update"]
    definition = load_skill_definition(tmp_path / procedure["path"])
    record = load_governance_record(LOCAL / "governance/skills/readme_update.json")
    match_definition(record, definition)
    assert definition["metadata"]["skill_id"] == "readme_update"
    assert record["maturity"] == "draft"
    assert record["promotion"]["decision"] == "not_requested"
    with pytest.raises(ValueError):
        readme.register(tmp_path, dict(procedure, definition_sha256="0" * 64))("readme_update")


@pytest.mark.parametrize("owners,missing", [
    (["README"], None), (["Site"], None), (["README", "Site"], None),
    (["README", "Site"], "README"), (["README", "Site"], "Site"),
])
def test_channel_selection(tmp_path, readme, procedures, owners, missing):
    resolvers = {name: module.register(tmp_path, procedures[name]) for name, module in
                 (("readme_update", readme), ("site_update", site_update))}
    case = Case(owners)
    case.resolve = lambda skill: resolvers[skill](skill)
    case.roles, case.answers, case.tasks = [], {}, []
    case.decision["policy"] = "Preview selected channels locally"
    policy = deepcopy(case.decision)
    case.verify = lambda decision: decision == policy
    for owner in CHANNELS:
        role, report = assessment(owner, owner == missing)
        case.roles.append(role)
        if owner in owners:
            case.answers[owner] = report
            case.tasks.append(dict(task(owner, owner, CHANNELS[owner][0]),
                                   skill_version="1", goal=f"Preview {owner}"))
    summary = case.collect()
    assert case.calls == owners
    if missing:
        assert summary.unanswered == (missing,)
        with pytest.raises(ValueError, match="unanswered"):
            case.propose()
        return
    assert not summary.unanswered
    env = case.propose()
    pins = json.loads(env.evidence_bytes)["pins"]
    assert set(pins) == {CHANNELS[owner][0] for owner in owners}
    for skill, pin in pins.items():
        path = tmp_path / procedures[skill]["path"]
        assert (pin["skill_id"], pin["version"]) == (skill, "1")
        assert pin["definition_sha256"] == sha256(path.read_bytes()).hexdigest()
    host = Mock(side_effect=forbidden)
    assert case.current["eligible"] == []
    for owner in owners:
        with pytest.raises(ValueError, match="missing or consumed"):
            case.reg.dispatch(env, owner, host)
    if "README" in owners:
        path = tmp_path / procedures["readme_update"]["path"]
        path.write_bytes(path.read_bytes() + b"\nChanged procedure.\n")
        with pytest.raises(ValueError, match="digest changed"):
            case.reg.dispatch(env, "README", host)
    host.assert_not_called()


def page(lang, state):
    title, pending = {"en": ("Startup", "pending"), "ja": ("起動", "未公開")}[lang]
    active = state == "released"
    version = TARGET if active else "1.2.0"
    command = NEW if active else OLD
    diagram = "ROOT → PM" if active else "Host + ROOT → PM"
    notice = f"\n1.3.0 {pending}\n" if state == "pending" else ""
    return (f"# {title}\n\n<!-- startup-{lang} -->\n"
            f"PM {version}\n\n```sh\n{command}\n```\n\n```text\n{diagram}\n```\n"
            f"{notice}<!-- /startup-{lang} -->\n\n"
            f"Archive 1.2.0: `{OLD}` (Host + ROOT → PM)  \r\n").encode()


@pytest.fixture
def draft(tmp_path, monkeypatch):
    project = (tmp_path / "project").resolve()
    inputs = {}
    for lang, name in PATHS.items():
        path = project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        original = page(lang, "original")
        path.write_bytes(original)
        inputs[name] = dict(**XIDS, language=lang, before_sha256=sha256(original).hexdigest(),
                            before=OLD, after=NEW, diagram=f"startup-{lang}")
    workspace = tmp_path / "previews"
    workspace.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(workspace))
    try:
        yield project, assessment("README")[1], inputs
    finally:
        shutil.rmtree(workspace)


def snapshot(project):
    return {p.relative_to(project): p.read_bytes() for p in project.rglob("*") if p.is_file()}


@pytest.mark.parametrize("launch,release,promote", [
    (None, None, False), (TARGET, None, False), (None, TARGET, False),
    ("1.3.01", TARGET, False), (TARGET, "1.3.01", False),
    ("1.2.0", TARGET, False), (TARGET, "1.2.0", False), (TARGET, TARGET, True),
])
def test_bilingual_preview(readme, draft, launch, release, promote):
    project, report, inputs = draft
    before = snapshot(project)
    proofs = {"launch": launch, "release": release}

    def verify(kind, subject):
        assert kind in proofs
        assert dict(**XIDS, command=NEW, version=TARGET).items() <= subject.items()
        return f"checks/{kind}" if proofs[kind] == subject["version"] else None

    try:
        result = readme.stage(project, report, inputs, verify)
        assert result["available"] is promote
        assert result["command_final"] is promote
        assert result["published"] is False
        preview = Path(result["preview"]).resolve()
        assert not preview.is_relative_to(project)
        for lang, name in PATHS.items():
            path = (preview / name).resolve()
            assert path.is_relative_to(preview)
            assert path.read_bytes() == page(lang, "released" if promote else "pending")
    finally:
        assert snapshot(project) == before


@pytest.mark.parametrize("fault", [
    "stale", "absolute", "traversal", "redirect", "swapped", "coverage", "input",
    "feature_xid", "requirement_xid", "before", "after", "command", "diagram",
    "text", "available", "command_final", "published", "receipts", "launch", "release",
    "launch_receipt", "release_receipt",
])
def test_reject_untrusted_stage(readme, draft, monkeypatch, fault):
    project, report, inputs = draft
    name = PATHS["ja"]
    source = project / name
    outside = project.parent / "outside.md"
    original = source.read_bytes()
    outside.write_bytes(original)
    row = report["coverage"][1]
    if fault == "stale":
        source.write_bytes(original + b"concurrent edit")
    elif fault in ("absolute", "traversal"):
        row["path"] = outside.as_posix() if fault == "absolute" else "../outside.md"
        inputs[row["path"]] = inputs.pop(name)
    elif fault == "redirect":
        # Model a link resolving outside the project without creating a link.
        resolve = Path.resolve

        def redirected(path, *args, **kwargs):
            return outside if path == source else resolve(path, *args, **kwargs)

        monkeypatch.setattr(Path, "resolve", redirected)
    elif fault == "swapped":
        inputs[name]["language"], inputs[PATHS["en"]]["language"] = "en", "ja"
    elif fault == "coverage":
        report["coverage"].pop()
    elif fault == "input":
        inputs.pop(name)
    elif fault in XIDS:
        report[fault] = "C01234567890"
        for item in report["coverage"]:
            item[fault] = report[fault]
    elif fault in ("before", "after"):
        report[fault] = "pm start OTHER"
    elif fault in ("command", "diagram"):
        row[fault] = "other"
    elif fault == "text":
        inputs[name]["text"] = "# Replace everything"
    elif fault in ("available", "command_final", "published"):
        report[fault] = True
    elif fault == "receipts":
        report["receipts"] = {"launch": "checks/launch", "release": "checks/release"}
    else:
        report[fault] = "checks/claimed"

    def pending(kind, subject):
        assert kind in ("launch", "release")
        return None

    before = snapshot(project)
    try:
        with pytest.raises(ValueError):
            readme.stage(project, report, inputs, pending)
    finally:
        assert snapshot(project) == before
        assert outside.read_bytes() == original
