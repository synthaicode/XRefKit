"""Regression checks for the new-proposal and run-receipt boundaries."""

from copy import deepcopy
from importlib.metadata import version as installed_version

import pytest
from packaging.version import Version

from xrefkit_skills_project_management import public_binding as binding
from xrefkit_skills_project_management import process_blocks


def pin(skill, version="0.4.0"):
    return {"skill_id": skill, "distribution": binding.DISTRIBUTION, "version": version,
            "package_id": binding.PACKAGE_ID, "maturity": "stable", "wheel_filename": "sample.whl",
            "wheel_sha256": "a"*64, "definition_sha256": "b"*64, "governance_sha256": "c"*64}


def test_prepare_seals_before_approval_and_preserves_unrelated_tasks(monkeypatch):
    pm_version = Version(installed_version("xrefkit-skills-project-management")).public
    expected_default = {"0.1.15": "0.4.1", "0.8.0": "0.8.0"}[pm_version]
    calls = []

    def resolve(distribution, version, skill):
        calls.append((distribution, version, skill))
        return pin(skill, version)

    monkeypatch.setattr(binding, "resolve_public_skill", resolve)
    tasks = [{"skill": name, "skill_version": version} for name, version in [
        ("design_flow", "public-stable"), ("test_flow", "0.4.0"), ("test_flow", "0.4.0"),
        ("implementation_flow", "local-v1")]]
    plan = {"schema_version": 2, "work_groups": [{"tasks": tasks}]}
    before = deepcopy(plan)
    sealed = binding.prepare(plan)
    assert plan == before
    assert calls == [
        ("xrefkit-skills-brownfield", expected_default, "design_flow"),
        ("xrefkit-skills-brownfield", "0.4.0", "test_flow"),
    ]
    expected_locks = [pin("design_flow", expected_default), pin("test_flow"), pin("test_flow")]
    for task, expected in zip(sealed["work_groups"][0]["tasks"][:3], expected_locks, strict=True):
        assert task["public_skill_lock"] == expected
        assert task["skill_version"] == task["public_skill_lock"]["definition_sha256"]
    assert sealed["work_groups"][0]["tasks"][3] == tasks[3]
    tasks[0]["skill_version"] = "0"*64
    with pytest.raises(ValueError, match="requested"):
        binding.prepare(plan)


def test_startup_failure_stops_before_host(tmp_path, monkeypatch):
    def fail(*args):
        raise ValueError("expected stable, actual trial")
    monkeypatch.setattr(binding, "open_run", fail)
    task = {"inputs": [], "public_skill_lock": pin("design_flow")}
    result = process_blocks._run(tmp_path, {}, task, {}, {}, lambda _: pytest.fail("host called"), {})
    assert result["status"] == "blocked"
    assert "actual trial" in result["reason"]


def test_verify_log_rejects_wrong_missing_or_duplicate_provenance():
    lock = pin("test_flow")
    fields = {"skill_id": lock["skill_id"], "maturity": "stable",
              "definition_sha256": lock["definition_sha256"],
              "definition_governance_sha256": lock["governance_sha256"],
              **{f"public_skill_{k}": v for k, v in lock.items()}}
    log = "\n".join(f"- {k}: `{v}`" for k, v in fields.items())
    binding.verify_log(log, lock)
    for key in fields:
        line = f"- {key}: `{fields[key]}`"
        for bad in (log.replace(line, ""), log.replace(line, f"- {key}: `other`"), log+"\n"+line):
            with pytest.raises(ValueError, match=key):
                binding.verify_log(bad, lock)
