"""Installed native discovery, exact draft binding and portable references."""
import hashlib
import json
import re
import shutil
import subprocess
import sys
from importlib.metadata import distribution, version
from pathlib import Path

import pytest
import yaml
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import Version

from xrefkit.discovery import DiscoveredSkillPackage, discover_skill_packages
from xrefkit.loaders import load_package_manifest
from xrefkit.mcp.catalog import XRefCatalog, _build_package_skills
from xrefkit_skills_project_management import package_root


# Core compatibility runs this suite against published and candidate packages.
# Keep explicit release expectations so missing new assets cannot pass silently.
BASE_SKILLS = ('progress_rules_setup', 'requirements_discovery_coordination', 'work_progress_coordination')
RELEASE_SKILLS = {
    '0.1.11': BASE_SKILLS + ('pm_coordination_setup', 'pm_decision_coordination', 'domain_agreement_learning'),
    '0.1.10': BASE_SKILLS + ('pm_coordination_setup', 'pm_decision_coordination', 'domain_agreement_learning'),
    '0.1.0a1': BASE_SKILLS,
    '0.1.0a2': BASE_SKILLS + ('pm_coordination_setup', 'pm_decision_coordination'),
    '0.1.0': BASE_SKILLS + ('pm_coordination_setup', 'pm_decision_coordination'),
    '0.1.1': BASE_SKILLS + ('pm_coordination_setup', 'pm_decision_coordination'),
    '0.1.2': BASE_SKILLS + ('pm_coordination_setup', 'pm_decision_coordination'),
    '0.1.3': BASE_SKILLS + ('pm_coordination_setup', 'pm_decision_coordination'),
    '0.1.4': BASE_SKILLS + ('pm_coordination_setup', 'pm_decision_coordination'),
    '0.1.9': BASE_SKILLS + ('pm_coordination_setup', 'pm_decision_coordination'),
    '0.1.8': BASE_SKILLS + ('pm_coordination_setup', 'pm_decision_coordination'),
    '0.1.7': BASE_SKILLS + ('pm_coordination_setup', 'pm_decision_coordination'),
    '0.1.6': BASE_SKILLS + ('pm_coordination_setup', 'pm_decision_coordination'),
    '0.1.5': BASE_SKILLS + ('pm_coordination_setup', 'pm_decision_coordination'),
}
STAKEHOLDER_XIDS = {
    'current_artifact_assessment': '6E2A9D4C713B',
    'stakeholder_agreement_point_design': 'A7C51E9B2D64',
    'stakeholder_change_handoff': 'D3E96B4A817C',
}
RELEASE_SKILLS['0.1.12'] = RELEASE_SKILLS['0.1.11'] + tuple(STAKEHOLDER_XIDS)
STAKEHOLDER_REVIEW = 'observations/2026-12-13_pm_stakeholder_trial.md'
STAKEHOLDER_METHODS = {
    *STAKEHOLDER_XIDS, 'pm_coordination_setup', 'requirements_discovery_coordination',
}
INSTALLED_VERSION = Version(version('xrefkit-skills-project-management')).public
RELEASE_SKILLS['0.1.13'] = RELEASE_SKILLS['0.1.12']
RELEASE_SKILLS['0.1.14'] = RELEASE_SKILLS['0.1.13']
RELEASE_SKILLS['0.1.15'] = RELEASE_SKILLS['0.1.14']
RELEASE_SKILLS['0.8.0'] = RELEASE_SKILLS['0.1.9'] + tuple(STAKEHOLDER_XIDS)
IS_STAKEHOLDER_RELEASE = INSTALLED_VERSION in {'0.1.12', '0.1.13', '0.1.14', '0.1.15', '0.8.0'}
EXPECTED_SKILLS = RELEASE_SKILLS[INSTALLED_VERSION]
TRIAL_RELEASES = {'0.1.0', '0.1.1', '0.1.2', '0.1.3', '0.1.4', '0.1.5', '0.1.6', '0.1.7', '0.1.8', '0.1.9', '0.1.10', '0.1.11', '0.1.12', '0.1.13', '0.1.14', '0.1.15', '0.8.0'}
EXPECTED_MATURITY = 'trial' if INSTALLED_VERSION in TRIAL_RELEASES else 'draft'


def package():
    matches=[p for p in discover_skill_packages() if p.package_id=='xrefkit.skills.project_management']
    assert len(matches)==1
    return matches[0]


def test_installed_discovery_and_governance(tmp_path):
    candidate=package()
    catalog=XRefCatalog.build(tmp_path,discover_packages=True)
    entries={e.skill_id:e for e in catalog.skills if e.package_id==candidate.package_id}
    assert str(candidate.manifest.version)==INSTALLED_VERSION
    assert set(entries)==set(EXPECTED_SKILLS)
    if IS_STAKEHOLDER_RELEASE:
        assert sorted(p.id for p in candidate.manifest.provides.skills) == sorted(EXPECTED_SKILLS)
        assert sum(entry.maturity == 'trial' for entry in entries.values()) == 8
    for provided in candidate.manifest.provides.skills:
        entry=entries[provided.id]
        expected = "stable" if provided.id == "domain_agreement_learning" else EXPECTED_MATURITY
        assert entry.maturity == expected
        assert entry.maturity_governance['promotion']['decision']==('approved' if expected in {'trial', 'stable'} else 'not_requested')
        assert entry.definition_format=='skill_definition_v1'
        body=(package_root()/provided.path).read_bytes()
        governance=json.loads((package_root()/provided.governance_path).read_text())
        assert governance['definition_content_hash']==hashlib.sha256(body).hexdigest()
        assert catalog.get_skill(provided.id)['skill_content'].encode()==body
        if INSTALLED_VERSION == "0.1.15" and provided.id == "domain_agreement_learning":
            assert provided.xid == entry.definition_xid == "9C85E6DA37F1"
            assert governance["definition_content_hash"] == (
                "f939fc53773ccec593dc2e7a5717e2a8d80c99c06774a50f0d3c7123217dae49"
            )
        if IS_STAKEHOLDER_RELEASE:
            refs = governance['observation_refs']
            assert refs.count(STAKEHOLDER_REVIEW) == int(provided.id in STAKEHOLDER_METHODS), provided.id
            if provided.id in STAKEHOLDER_XIDS:
                xid = STAKEHOLDER_XIDS[provided.id]
                header = yaml.safe_load(body.decode('utf-8').split('---', 2)[1])
                assert header['skill_id'] == provided.id
                assert provided.xid == header['xid'] == governance['definition_xid'] == entry.definition_xid == xid


@pytest.mark.parametrize('sid',EXPECTED_SKILLS)
def test_packaged_readiness_matches_release(sid,tmp_path):
    provided=next(p for p in package().manifest.provides.skills if p.id==sid)
    command=[sys.executable,'-I','-m','xrefkit','skill','run','--root',str(package_root()),
             '--definition',provided.path,'--governance',provided.governance_path,
             '--task','readiness rejection test','--capability','coordination','--tuning','test',
             '--responsibility','refuse draft execution','--execution-mode','subagent_required',
             '--out',str(tmp_path/'must-not-exist.md'),'--json']
    result=subprocess.run(command,cwd=tmp_path,capture_output=True,text=True,encoding='utf-8')
    data=json.loads(result.stdout)
    if EXPECTED_MATURITY=='draft':
        assert result.returncode!=0 and not data['ok']
        assert any('draft' in e for e in data['errors'])
        assert data['run_log'] is None and not (tmp_path/'must-not-exist.md').exists()
    else:
        assert result.returncode==0 and data['ok'], (result.stdout,result.stderr)
        assert Path(data['run_log']).is_file()
        governance=json.loads((package_root()/provided.governance_path).read_text(encoding='utf-8'))
        for ref in governance['observation_refs'] + governance['promotion']['basis_refs']:
            assert (package_root()/ref).is_file()


@pytest.mark.parametrize('damage',['hash','identity','missing','escape'])
def test_damaged_governance_refuses_catalog(tmp_path,damage):
    root=tmp_path/'copy'
    shutil.copytree(package_root(),root)
    manifest=load_package_manifest(root/'package_manifest.yaml')
    provided=manifest.provides.skills[0]
    path=root/provided.governance_path
    if damage=='missing': path.unlink()
    elif damage=='escape': provided.governance_path='../outside.json'
    else:
        value=json.loads(path.read_text())
        value['definition_content_hash' if damage=='hash' else 'skill_id']='0'*64 if damage=='hash' else 'wrong_skill'
        path.write_text(json.dumps(value))
    candidate=DiscoveredSkillPackage('copy',root,root/'package_manifest.yaml',manifest)
    with pytest.raises((ValueError,FileNotFoundError)):
        _build_package_skills(candidate)


def test_packaged_links_are_local_or_explicit_navigation():
    for path in package_root().rglob('*.md'):
        for relative in re.findall(r'\]\(([^)#]+)(?:#[^)]*)?\)',path.read_text(encoding='utf-8')):
            if '://' in relative:
                assert relative.startswith('https://github.com/synthaicode/XRefKit/')
                continue
            target=(path.parent/relative).resolve()
            assert target.is_relative_to(package_root().resolve()) and target.is_file()


def test_package_contains_no_project_configuration_or_adapter():
    manifest=load_package_manifest(package_root()/'package_manifest.yaml')
    assert len(manifest.provides.skills)==len(EXPECTED_SKILLS)
    assert not manifest.provides.knowledge
    assert not list(package_root().rglob('*.skill.yaml'))
    source=json.loads((package_root()/'source_manifest.json').read_text())
    has_process_cli = any(ep.group == "console_scripts" and ep.name == "xrefkit-pm"
                          for ep in distribution("xrefkit-skills-project-management").entry_points)
    assert has_process_cli == (Version(INSTALLED_VERSION) >= Version("0.1.6"))
    assert ("docs/packs/project-management/process.md" in {row["source"] for row in source["sources"]}) == has_process_cli
    stage_methods = "skills/packs/project-management/work_progress_coordination/references/evaluation-methods.md"
    has_stage_methods = (package_root() / stage_methods).is_file()
    assert (stage_methods in {row["source"] for row in source["sources"]}) == has_stage_methods
    expected_count = (len(EXPECTED_SKILLS) + (5 if INSTALLED_VERSION in TRIAL_RELEASES else 3)
                      + int(has_process_cli) + int("domain_agreement_learning" in EXPECTED_SKILLS))
    # Earlier wheels of the same release predate this trial review.
    review = "observations/2026-12-13_pm_operating_results.md"
    has_review = (package_root() / review).is_file()
    assert (review in {row["source"] for row in source["sources"]}) == has_review
    if IS_STAKEHOLDER_RELEASE:
        assert has_review
        expected_count += 1
        assert len(source["sources"]) == (17 if INSTALLED_VERSION == "0.8.0" else 19)
        observations = sorted([
            "observations/2026-11-14_project_management_trial_authoring.md",
            review,
            STAKEHOLDER_REVIEW,
        ])
        if INSTALLED_VERSION != "0.8.0":
            observations.append("observations/2026-12-05_domain_agreement_learning_stable.md")
            observations.sort()
        else:
            assert all("domain_agreement_learning" not in row["source"] for row in source["sources"])
        assert sorted(row["source"] for row in source["sources"]
                      if row["source"].startswith("observations/")) == observations
        assert sorted(path.relative_to(package_root()).as_posix()
                      for path in (package_root() / "observations").rglob("*")
                      if path.is_file()) == observations
    assert len(source["sources"]) == expected_count + int(has_stage_methods) + int(has_review)
    if has_review:
        for sid, criterion in [
            ("requirements_discovery_coordination", "operating_requirements_traceability"),
            ("work_progress_coordination", "task_result_parent_reassessment"),
        ]:
            record = package_root() / "governance" / "skills" / f"{sid}.json"
            assert review in json.loads(record.read_text(encoding="utf-8"))["observation_refs"]
            definition = package_root() / "skills" / "packs" / "project-management" / sid / "SKILL.v1.md"
            assert f"- id: {criterion}\n" in definition.read_text(encoding="utf-8").split("---", 2)[1]


def _packaged_method(sid, *required_criteria):
    provided = next(p for p in package().manifest.provides.skills if p.id == sid)
    definition = (package_root() / provided.path).read_text(encoding='utf-8')
    _, header, method = definition.split('---', 2)
    criteria = {row['id'] for row in yaml.safe_load(header)['criteria']}
    assert set(required_criteria) <= criteria, sid
    return ' '.join(method.lower().split())


if IS_STAKEHOLDER_RELEASE:
    def test_discovery_preserves_operating_requirements_with_quality_cases():
        method = _packaged_method(
            'requirements_discovery_coordination',
            'operating_requirements_traceability',
            'quality_characteristic_requirements_decomposition',
        )
        assert 'for each characteristic in the adopted model' in method
        assert 'hold only dependent approval or use' in method
        goal = method.split('## goal finalization and planning handoff', 1)[1].split('##', 1)[0]
        for clause in (
            'who will use the result',
            'in what situation they will use it and what triggers or enables them to start',
            'what they will do',
            'what result they need or what decision they need to make',
            'what observable conditions will establish that the operation succeeds',
            "record the responsible owner's explicit agreement, its source, affected scope and the exact version agreed",
            'link each extracted feature candidate to the agreed operating requirement it supports',
            "carry those links, the agreement record, and the candidates' approval status into planning",
            'hold goal finalization and feature approval for that scope',
            'continue permitted discovery and independent work',
            'track feature acceptance against its agreed criteria separately from evidence of actual use',
            'passing feature acceptance does not establish actual use or operational success',
        ):
            assert clause in goal


    def test_stakeholder_authority_and_decision_ownership():
        setup = _packaged_method('pm_coordination_setup', 'stakeholder_authority_mapping')
        assert ('verify each assignment against applicable project rules and confirmation '
                'from the responsible organization') in setup
        assert 'neither the ai nor this setup assigns people or changes authority' in setup
        assert 'if authority is missing, expired or disputed' in setup
        assert 'hold only dependent decisions and work' in setup

        assessment = _packaged_method(
            'current_artifact_assessment', 'bounded_scope', 'versioned_observation', 'explicit_gap', 'declared_output',
        )
        assert 'use observed outputs or content as evidence of the stated observation only' in assessment
        assert 'saving a record confers no approval' in assessment
        assert 'agreement, applicability and acceptance remain with their assigned owners' in assessment

        design = _packaged_method(
            'stakeholder_agreement_point_design', 'current_artifact_basis', 'question_and_scope',
            'observable_evidence', 'independent_decisions',
        )
        assert 'leave a topic provisional if its authority' in design
        assert 'the decision owner supplies any actual answer' in design


    def test_stakeholder_change_handoff_requires_separate_authorization():
        method = _packaged_method(
            'stakeholder_change_handoff', 'effective_authority', 'decision_continuity', 'bounded_hold',
        )
        assert 'block disputed or unknown authority indications from advancing their dependent decisions' in method
        assert 'propose a bounded hold or consultation and explicit release condition' in method
        assert 'any changes to the master follow its recorded human approval route' in method
        # Keep each prohibited action in the scope of a denial about the handoff.
        assert 'the handoff cannot approve scope, revise plans, start work or authorize external actions.' in method
        assert 'changes require current, explicit human authorization for the affected scope.' in method


def test_shared_persistence_procedure_is_reachable_from_coordination_methods():
    root = package_root()
    reference = (root / (
        'skills/packs/project-management/progress_rules_setup/references/persistence_handoff.md'
    )).resolve(strict=True)
    for provided in package().manifest.provides.skills:
        if provided.id == "domain_agreement_learning":
            continue
        method = (root / provided.path).read_text(encoding='utf-8')
        matches = re.findall(r'\]\(([^)#]+)#xid-62A9D4E7B103\)', method)
        assert any(((root / provided.path).parent / target).resolve() == reference
                   for target in matches), provided.id
    procedure = ' '.join(reference.read_text(encoding='utf-8').split())
    if INSTALLED_VERSION in {'0.1.1', '0.1.2'}:
        for condition in (
            'label the baseline unknown',
            'explicit, attributable human decision',
            'without overwriting the existing body',
            'authoritative detailed records',
        ):
            assert condition in procedure
    if INSTALLED_VERSION in {'0.1.2', '0.1.3', '0.1.4', '0.1.5', '0.1.6', '0.1.7', '0.1.8'}:
        for condition in (
            'work or decision and its current status in plain language',
            'project-specific meaning for stage and status codes',
            'Preserve exact identifiers and enum values in formal records and fields',
        ):
            assert condition in procedure


def test_learning_ownership_and_core_dependency():
    dist = distribution("xrefkit-skills-project-management")
    files = {path.as_posix() for path in dist.files}
    modules = {"xrefkit_skills_project_management/" + name + ".py"
               for name in ("domain_agreements", "artifact_sources")}
    if INSTALLED_VERSION == "0.1.15":
        assert modules <= files
    if INSTALLED_VERSION == "0.8.0":
        assert files.isdisjoint(modules)
        assert "xrefkit_skills_project_management/knowledge_ports.py" not in files
        assert not any("domain_agreement_learning" in path for path in files)
        requirements = [Requirement(value) for value in dist.requires or ()]
        core, = [req for req in requirements if canonicalize_name(req.name) == "xrefkit"]
        assert core.marker is None
        assert core.specifier == SpecifierSet(">=0.8.0,<0.9.0")
        for req in requirements:
            if canonicalize_name(req.name) == "xrefkit-skills-brownfield":
                assert req.marker and not req.marker.evaluate({"extra": ""})
