"""Collect tests for APIs present in the installed PM package version."""

import os
from importlib.metadata import version

from packaging.version import Version


# Also inherited by CLI workers and subprocesses spawned during collection.
os.environ["XREFKIT_PM_OPEN_PROGRESS"] = "0"


def pytest_ignore_collect(collection_path, config):
    introduced = {
        "test_task_runner.py": "0.1.13",
        "test_plan_criteria.py": "0.1.11",
        "test_agreement_handoff.py": "0.1.10",
        "test_artifact_sources.py": "0.1.10",
        "test_domain_agreements.py": "0.1.10",
        "test_human_report.py": "0.1.4",
        "test_next_step_readiness.py": "0.1.4",
        "test_process.py": "0.1.6",
        "test_progress_log_newlines.py": "0.1.8",
        "test_progress_observations.py": "0.1.8",
        "test_public_binding.py": "0.1.7",
    }.get(collection_path.name)
    if introduced is not None:
        return Version(version("xrefkit-skills-project-management")) < Version(introduced)
    return None
