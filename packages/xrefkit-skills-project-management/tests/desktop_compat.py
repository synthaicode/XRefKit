"""Recognize only legacy PM 0.1.15 and 0.1.16 builds without the Desktop API."""

from hashlib import sha256
from importlib import import_module
from importlib.metadata import version
from importlib.util import find_spec
from pathlib import Path

from xrefkit_skills_project_management import progress_screen


def _published_legacy():
    modules = (
        "xrefkit_skills_project_management.desktop_documents",
        "xrefkit_skills_project_management.desktop_continuity",
        "xrefkit_skills_project_management.desktop_permissions",
        "xrefkit_skills_project_management.desktop_status",
        "xrefkit_skills_project_management.chat_intake",
    )
    if any(find_spec(name) is not None for name in modules):
        # A partial installation or broken dependency must fail collection.
        for name in modules:
            import_module(name)
        return False

    if version("xrefkit-skills-project-management") not in {"0.1.15", "0.1.16"}:
        raise ImportError("Missing Desktop APIs outside legacy PM 0.1.15 or 0.1.16")
    source = Path(progress_screen.__file__).read_bytes().replace(b"\r\n", b"\n")
    published = "080a8b87f1e04f38f97dab4c50384b9ba4b28d95d6e927b3cb990000fe7185bb"
    if sha256(source).hexdigest() != published:
        raise ImportError("Missing Desktop APIs with an unrecognized PM progress_screen.py")
    return True


PUBLISHED_LEGACY = _published_legacy()
