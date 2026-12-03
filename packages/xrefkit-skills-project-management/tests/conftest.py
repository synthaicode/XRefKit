"""Select process feature cases only for distributions that introduced that API."""
from importlib.metadata import version

from packaging.version import Version

collect_ignore = ["test_process.py"] if Version(version("xrefkit-skills-project-management")) < Version("0.1.6") else []
