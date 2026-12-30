"""Exercise the installed Brownfield contract with the actual Core runtime."""
import hashlib
import json
import re
import shutil
from importlib.metadata import distribution, metadata, version

import pytest
import yaml
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import Version

from xrefkit.discovery import discover_skill_packages
from xrefkit.models import LocalDomainSkill
from xrefkit.resolver import EffectiveSkillResolver
from xrefkit.workspace import CORE_PROTOCOL_VERSION, build_registry


def installed_package():
    package = next(p for p in discover_skill_packages()
                   if p.package_id == "xrefkit.skills.brownfield")
    assert package.version == Version(version("xrefkit-skills-brownfield")).public
    return package


def wrapper(package):
    provided = package.manifest.provides.skills[0]
    return LocalDomainSkill.model_validate({
        "skill_id": "project.brownfield.compatibility",
        "xid": "xid-project-brownfield-compatibility",
        "type": "domain_skill_wrapper",
        "xrefkit": {"extends": [{
            "ref": package.package_id + "::" + provided.id,
            "xid": provided.xid, "version": "==" + package.version,
            "mode": "contract_inheritance",
        }]},
    })


def test_installed_distribution_dependency_matches_core():
    requirements = [Requirement(value) for value in
                    metadata("xrefkit-skills-brownfield").get_all("Requires-Dist", [])]
    core = next(req for req in requirements if req.name == "xrefkit")
    assert version("xrefkit") in core.specifier
    assert "0.6.0" not in core.specifier
    # The published gate also runs this suite against the previous release.
    installed = Version(version("xrefkit-skills-brownfield"))
    supports_core_07 = installed >= Version("0.1.6")
    mixed_package = installed >= Version("0.2.0")
    assert ("0.7.0" in core.specifier) is (supports_core_07 and not mixed_package)
    if mixed_package:
        assert ("0.7.10" in core.specifier) is (installed < Version("0.3.2"))
        assert ("0.7.13" in core.specifier) is (installed < Version("0.4.1"))
        if installed < Version("0.8.0"):
            assert "0.7.18" in core.specifier
        else:
            assert core.marker is None
            assert core.specifier == SpecifierSet(">=0.8.0,<0.9.0")
            for req in requirements:
                if canonicalize_name(req.name) == "xrefkit-skills-project-management":
                    assert req.marker and not req.marker.evaluate({"extra": ""})
    if installed < Version("0.8.0"):
        assert "0.8.0" not in core.specifier
    assert CORE_PROTOCOL_VERSION == "2.0.0"


def test_installed_workflow_resolves_contract_and_all_required_assets(tmp_path):
    package = installed_package()
    registry = build_registry(package_manifests=[], discover_entry_points=True,
                              enabled_package_ids={package.package_id})
    provided = package.manifest.provides.skills[0]
    base = registry.skills.require(provided.id)
    local = wrapper(package)
    path = tmp_path / "brownfield.yaml"
    path.write_text(yaml.safe_dump(local.model_dump()), encoding="utf-8")
    registry.add_local_skill(skill=local, path=path, root=tmp_path,
                             local_id="project.compatibility")
    bundle = EffectiveSkillResolver(registry).resolve_entry(local.skill_id)
    assert not bundle.conflicts
    assert bundle.source_trace
    assert set(bundle.required_outputs) == set(provided.required_outputs)
    assert set(base.definition.must_not) == set(provided.must_not)
    assert set(bundle.references.knowledge) == set(provided.required_knowledge)
    assert set(bundle.references.review_axes) == set(provided.required_review_axes)
    for xid in [*bundle.references.knowledge, *bundle.references.review_axes,
                *bundle.references.schemas]:
        asset = registry.xids.require_asset(xid)
        text = asset.path.read_text(encoding="utf-8")
        assert text.strip()
        if asset.asset_type == "knowledge":
            assert "<!-- xid: " + xid.removeprefix("xid-") + " -->" in text
    assert {item.xid for item in bundle.available_domain_knowledge if item.selected} == set(provided.required_knowledge)


def test_workflow_entry_references_are_packaged_and_readable():
    package = installed_package()
    entry = package.package_root / "skills/brownfield_workflow/entry.md"
    text = entry.read_text(encoding="utf-8")
    references = re.findall(r"`(references/[^`]+\.md)`", text)
    from packaging.version import Version
    assert len(set(references)) == (11 if Version(package.version) >= Version("0.3.0") else 10)
    for relative in references:
        path = entry.parent / relative
        assert path.resolve().is_relative_to(package.package_root.resolve())
        assert path.read_text(encoding="utf-8").strip()
    phase_text = (entry.parent / "references/phase-workflow.md").read_text(encoding="utf-8")
    assert "requirements -> planning -> design -> manufacturing ->" in phase_text
    assert "testing" in phase_text
    for path in package.package_root.rglob("*.yaml"):
        yaml.safe_load(path.read_text(encoding="utf-8"))
    for path in package.package_root.rglob("*.json"):
        json.loads(path.read_text(encoding="utf-8"))


def test_incompatible_protocol_is_rejected(tmp_path):
    package = installed_package()
    root = tmp_path / "package"
    shutil.copytree(package.package_root, root)
    path = root / "package_manifest.yaml"
    manifest = yaml.safe_load(path.read_text(encoding="utf-8"))
    manifest["requires"]["xrefkit_core"] = ">=3.0.0"
    path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="current core is 2.0.0"):
        build_registry(package_manifests=[path])


def test_missing_workflow_entry_fails_resolution(tmp_path):
    package = installed_package()
    root = tmp_path / "package"
    shutil.copytree(package.package_root, root)
    (root / "skills/brownfield_workflow/entry.md").unlink()
    registry = build_registry(package_manifests=[root / "package_manifest.yaml"])
    local = wrapper(package)
    path = tmp_path / "local.yaml"
    path.write_text(yaml.safe_dump(local.model_dump()), encoding="utf-8")
    registry.add_local_skill(skill=local, path=path, root=tmp_path,
                             local_id="project.compatibility")
    with pytest.raises(FileNotFoundError):
        EffectiveSkillResolver(registry).resolve_entry(local.skill_id)


def test_incompatible_local_package_version_is_rejected(tmp_path):
    package = installed_package()
    registry = build_registry(package_manifests=[package.manifest_path])
    local = wrapper(package)
    local.xrefkit.extends[0].version = ">=1.0.0"
    path = tmp_path / "local.yaml"
    path.write_text(yaml.safe_dump(local.model_dump()), encoding="utf-8")
    registry.add_local_skill(skill=local, path=path, root=tmp_path,
                             local_id="project.compatibility")
    with pytest.raises(ValueError, match="does not satisfy"):
        EffectiveSkillResolver(registry).resolve_entry(local.skill_id)


def test_installed_native_skills_are_discoverable_and_bound_to_evidence(tmp_path):
    from packaging.version import Version


    from xrefkit.mcp.catalog import XRefCatalog
    from xrefkit.skill_definition import load_skill_definition
    from xrefkit.skill_definition_governance import load_governance_record, match_definition

    package = installed_package()
    expected = {"investigation_flow", "requirements_flow", "design_flow", "db_current_state_analysis"}
    native = [item for item in package.manifest.provides.skills if item.governance_path]
    if Version(package.version) < Version("0.2.0"):
        assert not native
        assert [item.id for item in package.manifest.provides.skills] == ["brownfield.workflow"]
        return
    stable = {"design_flow", "test_flow"} if Version(package.version) >= Version("0.4.0") else set()
    if Version(package.version) >= Version("0.8.0"):
        stable.add("domain_agreement_learning")
    assert {item.id for item in native} == expected | stable
    assert len(native) == len(expected | stable)
    catalog = XRefCatalog.build(tmp_path, discover_packages=True)
    owners = [entry.package_id for entry in catalog.skills
              if entry.skill_id == "domain_agreement_learning" or entry.definition_xid == "9C85E6DA37F1"]
    assert owners == ([package.package_id] if "domain_agreement_learning" in stable else [])
    for item in native:
        definition = load_skill_definition(package.package_root / item.path)
        governance = load_governance_record(package.package_root / item.governance_path)
        match_definition(governance, definition)
        expected_maturity = "stable" if item.id in stable else "trial"
        assert governance["maturity"] == expected_maturity
        assert governance["promotion"]["decision"] == "approved"
        for ref in governance["observation_refs"]:
            assert (package.package_root / ref).is_file()
        entry = catalog.get_skill(item.id)
        assert entry["package_id"] == package.package_id
        assert entry["maturity"] == expected_maturity
        if item.id == "domain_agreement_learning":
            _check_historical_learning(package.package_root, item, entry, governance)
        for need in definition["metadata"]["knowledge_needs"]:
            for xid in need["seed_xids"]:
                assert catalog.get_document_by_xid(xid)["content"], xid


def _check_historical_learning(root, item, entry, governance):
    # SHA-256 of the original PM definition, approval record and promotion evidence.
    definition = "f939fc53773ccec593dc2e7a5717e2a8d80c99c06774a50f0d3c7123217dae49"
    approval = "b94d8137f61d695f25e7c0f3da91f382a9884c35d769a8e70aaed40df17486eb"
    observation = "observations/2026-12-05_domain_agreement_learning_stable.md"
    assert item.xid == entry["definition_xid"] == governance["definition_xid"] == "9C85E6DA37F1"
    assert governance["definition_content_hash"] == definition
    assert governance["observation_refs"] == governance["promotion"]["basis_refs"] == [observation]
    assert entry["skill_content"].encode() == (root / item.path).read_bytes()
    for path, digest in (
        (item.path, definition),
        (item.governance_path, approval),
        (observation, "a232eaf35eed88035c3c57634e226d687299039fb441210c9646c9c242e792eb"),
    ):
        assert hashlib.sha256((root / path).read_bytes()).hexdigest() == digest


def test_learning_wheel_contents():
    dist = distribution("xrefkit-skills-brownfield")
    files = {path.as_posix() for path in dist.files}
    modules = {"xrefkit_skills_brownfield/" + name + ".py"
               for name in ("domain_agreements", "artifact_sources", "agreement_cli")}
    if Version(dist.version) < Version("0.8.0"):
        assert files.isdisjoint(modules)
        assert not any("domain_agreement_learning" in path for path in files)
    else:
        assert modules <= files
        assert "xrefkit/knowledge_ports.py" in {path.as_posix() for path in distribution("xrefkit").files}
        assert "xrefkit_skills_brownfield/knowledge_ports.py" not in files
