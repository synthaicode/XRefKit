"""Brownfield 0.8+ packages agreement learning and XDDP Design."""

from importlib.metadata import version

from packaging.version import Version


def pytest_ignore_collect(collection_path, config):
    if collection_path.name in {"test_domain_agreements.py", "test_artifact_sources.py", "test_xddp_design.py"}:
        return Version(version("xrefkit-skills-brownfield")) < Version("0.8.0")
    return None
