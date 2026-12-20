"""Build Runtime distributions from the reviewed public files in a clean tree."""
from contextlib import chdir, contextmanager
from pathlib import Path
from shutil import copy2
from tempfile import TemporaryDirectory

from setuptools import build_meta

# Editable development installs must keep referring to the original source
# directory. A published sdist already has the same file set as its wheel.
build_editable = build_meta.build_editable
get_requires_for_build_editable = build_meta.get_requires_for_build_editable
prepare_metadata_for_build_editable = build_meta.prepare_metadata_for_build_editable


BUILD_FILES = ("pyproject.toml", "README.md", "MANIFEST.in", "runtime_build.py")
PACKAGE_FILES = (
    "__init__.py",
    "_windows_job.py",
    "acquisition.py",
    "contracts.py",
    "desktop_admission.py",
    "desktop_dispatch.py",
    "desktop_handoff.py",
    "desktop_host.py",
    "desktop_launcher.py",
    "desktop_policy.py",
    "desktop_reconcile.py",
    "desktop_responses.py",
    "desktop_setup.py",
    "desktop_stop_watch.py",
    "direct.py",
    "distribution.py",
    "runtime_bridge.py",
    "windows_profile/core-lock.json",
    "windows_profile/startup-contract.md",
    "codex_skills/xrefkit-runtime-assignment/SKILL.md",
)


@contextmanager
def _production_tree():
    root = Path(__file__).resolve().parent
    package = Path("src/xrefkit_openai_runtime")
    with TemporaryDirectory(prefix="xrefkit-dist-") as staging:
        for name in (*BUILD_FILES, *(package / name for name in PACKAGE_FILES)):
            target = Path(staging, name)
            target.parent.mkdir(parents=True, exist_ok=True)
            copy2(root / name, target)
        with chdir(staging):
            yield


def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    destination = str(Path(wheel_directory).resolve())
    metadata = str(Path(metadata_directory).resolve()) if metadata_directory else None
    with _production_tree():
        return build_meta.build_wheel(destination, config_settings, metadata)


def build_sdist(sdist_directory, config_settings=None):
    destination = str(Path(sdist_directory).resolve())
    with _production_tree():
        return build_meta.build_sdist(destination, config_settings)


def prepare_metadata_for_build_wheel(metadata_directory, config_settings=None):
    destination = str(Path(metadata_directory).resolve())
    with _production_tree():
        return build_meta.prepare_metadata_for_build_wheel(destination, config_settings)
