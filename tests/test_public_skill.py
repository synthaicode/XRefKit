"""Public binding checks exercise registry bytes, installed bytes, and the run receipt separately."""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from test_skill_definition import metadata, text_for
from test_skill_definition_governance import _record
from xrefkit import public_skill
from xrefkit.cli import main


@pytest.fixture
def release(tmp_path, monkeypatch, metadata):
    skill = "design_flow"
    prefix = "xrefkit_skills_brownfield"
    installed = tmp_path / "site"
    metadata["skill_id"] = skill
    source = tmp_path / "definition.md"
    source.write_bytes(text_for(metadata).encode())
    provided = dict(id=skill, xid=metadata["xid"], path=f"skills/{skill}/SKILL.v1.md",
                    governance_path=f"governance/skills/{skill}.json")
    manifest = dict(package_id="xrefkit.skills.brownfield", package_type="skill_package", version="0.4.0",
                    contract={}, requires=dict(xrefkit_core=">=2.0.0 <3.0.0"), provides=dict(skills=[provided]))
    contents = {
        f"{prefix}/package_manifest.yaml": json.dumps(manifest).encode(),
        f"{prefix}/{provided['path']}": source.read_bytes(),
        f"{prefix}/{provided['governance_path']}": json.dumps(_record(source, metadata)).encode(),
    }
    contents["test.dist-info/entry_points.txt"] = b"[xrefkit.skill_packages]\nbrownfield = test:package_root\n"
    wheel = BytesIO()
    with ZipFile(wheel, "w") as archive:
        for name, data in contents.items():
            archive.writestr(name, data)
            file = installed / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(data)
    payload = wheel.getvalue()
    filename = "xrefkit_skills_brownfield-0.4.0-py3-none-any.whl"
    url = "https://files.pythonhosted.org/" + filename
    index = dict(info=dict(name="xrefkit-skills-brownfield", version="0.4.0"),
                 urls=[dict(packagetype="bdist_wheel", filename=filename, url=url,
                            digests=dict(sha256=sha256(payload).hexdigest()))])
    monkeypatch.setattr(public_skill, "_download", lambda addr, host, limit:
                        payload if addr == url else json.dumps(index).encode())
    dist = SimpleNamespace(files=[Path(name) for name in contents], version="0.4.0",
                           entry_points=[SimpleNamespace(group="xrefkit.skill_packages")],
                           locate_file=lambda member: installed / member)
    monkeypatch.setattr(public_skill.metadata, "distribution", lambda distribution: dist)
    lock = public_skill.resolve_public_skill("xrefkit-skills-brownfield", "0.4.0", skill)
    return lock, installed / prefix, dist


def test_run_uses_pinned_distribution_even_with_same_named_local_skill(release, tmp_path, capsys):
    lock, package, _ = release
    root = tmp_path / "project"
    overlay = root / "skills/design_flow/SKILL.v1.md"
    overlay.parent.mkdir(parents=True)
    overlay.write_text("unrelated local Skill", encoding="utf-8")
    (root / "approved.json").write_text(json.dumps(lock), encoding="utf-8")
    result = main(["skill", "run", "--root", str(root), "--public-skill-lock", "approved.json",
                   "--task", "review design", "--capability", "design", "--tuning", "review",
                   "--responsibility", "design", "--execution-mode", "subagent_required", "--json"])
    assert result == 0
    receipt = json.loads(capsys.readouterr().out)
    assert Path(receipt["skill_doc"]) == package / "skills/design_flow/SKILL.v1.md"
    log = Path(receipt["run_log"]).read_text(encoding="utf-8")
    for key, value in lock.items():
        assert f"- public_skill_{key}: `{value}`" in log
    assert f"- definition_sha256: `{lock['definition_sha256']}`" in log
    assert f"- definition_governance_sha256: `{lock['governance_sha256']}`" in log


@pytest.mark.parametrize("member", ["governance/skills/design_flow.json", "skills/design_flow/SKILL.v1.md"])
def test_modified_installed_content_blocks_run(release, member):
    lock, package, _ = release
    with (package / member).open("ab") as f:
        f.write(b" ")
    with pytest.raises(ValueError, match="expected .*actual"):
        public_skill.verify_public_skill(lock)


def test_installed_version_and_approved_wheel_are_enforced(release):
    lock, _, dist = release
    with pytest.raises(ValueError, match="wheel_sha256: expected .*actual"):
        public_skill.verify_public_skill(dict(lock, wheel_sha256="0" * 64))
    dist.version = "0.4.1"
    with pytest.raises(ValueError, match="expected '0.4.0', actual '0.4.1'"):
        public_skill.verify_public_skill(lock)
