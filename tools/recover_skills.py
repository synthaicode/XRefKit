"""Publish only missing 0.8.0 Skills from the original coordinated artifact."""

import argparse
import hashlib
import os
import time
import urllib.error
from http.client import HTTPException
from pathlib import Path

if __package__:
    from . import coordinated_release as c
    from . import skill_release_dispatch as dispatcher
else:
    # Direct script execution puts the sibling tools on the import path.
    import coordinated_release as c
    import skill_release_dispatch as dispatcher


SOURCE = "379ec8688a53a42083caaa4292bf4103f3a037f4"
RUN = "52739411050"
MANIFEST = "9cc531e6d9c5688c6147272ffa9bf25e12171668fc329e5708fc439e99dcb363"
REPO = "synthaicode/XRefKit"
SKILLS = c.PROJECTS[1:]


def _check_manifest(root: Path) -> None:
    path = root / c.MANIFEST
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Expected regular file: {path}")
    if hashlib.sha256(path.read_bytes()).hexdigest() != MANIFEST:
        raise ValueError(f"{path} does not match the pinned manifest for run {RUN}")


def prepare(root: Path, name: str) -> None:
    if name not in SKILLS:
        raise ValueError(f"Invalid recovery Skill: {name}")
    _check_manifest(root)
    c.verify(root, SOURCE)
    for predecessor in c.PROJECTS[:c.PROJECTS.index(name)]:
        c.confirm(root, SOURCE, predecessor)

    url = f"https://pypi.org/pypi/{name}/0.8.0/json"
    try:
        with c.urllib.request.urlopen(url, timeout=10):
            raise ValueError(f"{name} 0.8.0 already exists on PyPI. Reconcile before resuming.")
    except urllib.error.HTTPError as exc:
        if exc.code != 404 or exc.geturl() != url:
            raise
    except HTTPException as exc:
        raise ValueError(f"Could not check {name} on PyPI: {exc}") from exc

    # Predecessor checks can take minutes. Check the pin again before copying.
    _check_manifest(root)
    c.stage(root, SOURCE, name, Path("upload"))


def _check_ref(api, ref: str, expected: str) -> None:
    response = api(f"git/ref/{ref}")
    obj = response.get("object") if isinstance(response, dict) else None
    if not isinstance(obj, dict) or obj.get("sha") != expected:
        raise ValueError(f"Expected {ref} at {expected}")


def dispatch(sha, start, api, sleep):
    dispatcher._check_source(REPO, sha, RUN)
    if start not in SKILLS:
        raise ValueError(f"Invalid recovery Skill: {start}")
    for name in SKILLS[SKILLS.index(start):]:
        _check_ref(api, "heads/main", sha)
        _check_ref(api, "tags/v0.8.0", SOURCE)
        skill = name.removeprefix("xrefkit-skills-")
        dispatcher._dispatch_skill(REPO, sha, RUN, skill, api, sleep, recovery=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prep = commands.add_parser("prepare")
    prep.add_argument("name", choices=SKILLS)
    operator = commands.add_parser("dispatch")
    operator.add_argument("sha", metavar="HEAD_SHA")
    operator.add_argument("--start", choices=SKILLS, default=SKILLS[0])
    args = parser.parse_args()
    if args.command == "prepare":
        prepare(Path("train"), args.name)
        return

    token = os.getenv("GH_TOKEN", "").strip()
    if not token:
        raise ValueError("GH_TOKEN is required")
    dispatch(args.sha, args.start, dispatcher._github(REPO, token), time.sleep)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        raise SystemExit(str(error)) from None
