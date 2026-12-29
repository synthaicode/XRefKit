"""Plan or run independent coverage audits from a PM-approved JSON allowlist."""

import argparse
from collections import defaultdict
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess

from . import pm_review_podman as podman
from . import pm_review_runner as runner


CRITERIA = {
    "T01": "Check that quotes and code-like input remain data where syntax is disallowed.",
    "T02": "Check equivalence classes, values on both sides of and at boundaries, "
           "and combinations of interacting inputs.",
    "T03": "Check ID and version mismatches, stale cache detection and refresh.",
    "T04": "Check actor authority and whether approval is limited to the authorized scope.",
    "T05": "Check legal and illegal transitions, reordered events and races.",
    "T06": "Check partial failure, atomic effects and recovery.",
    "T07": "Check calculations against an independent oracle and verify invariants.",
    "T08": "Trace displayed values and diagnostics to their original sources.",
    "T09": "Distinguish real platform or integration behavior from mock coverage.",
}


def _load_files(repo, revision, paths):
    if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-fA-F]{40}", revision):
        raise ValueError("full commit SHA required")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0")

    def git(*args):
        result = subprocess.run(
            ["git", "--no-replace-objects", "--literal-pathspecs", "-C", str(repo), *args],
            env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        if result.returncode:
            raise ValueError("cannot read pinned Git object")
        return result.stdout

    if git("cat-file", "-t", revision).strip() != b"commit":
        raise ValueError("expected commit")

    # Index metadata only. Include trees so aliases of any prefix are visible
    # even if their children have different names.
    entries = defaultdict(list)
    children = defaultdict(set)
    for entry in git("ls-tree", "-rzt", "--full-tree", revision).split(b"\0"):
        if not entry:
            continue
        header, raw = entry.split(b"\t", 1)
        name = raw.decode("utf-8", "surrogateescape")
        mode, kind, oid = header.decode("ascii").split()
        entries[name.casefold()].append((name, mode, kind, oid))
        children[name.rpartition("/")[0]].add(name)

    groups = defaultdict(set)
    blobs = {}
    for name in sorted(paths):
        path = PurePosixPath(name)
        for part in (path, *path.parents[:-1]):
            prefix = part.as_posix()
            matches = entries[prefix.casefold()]
            if len(matches) != 1 or matches[0][0] != prefix:
                raise ValueError("missing or ambiguous Git path")
            _, mode, kind, oid = matches[0]
            if prefix != name:
                if (mode, kind) != ("040000", "tree"):
                    raise ValueError("expected regular directory")
            elif mode in ("100644", "100755") and kind == "blob":
                blobs[name] = oid
            else:
                raise ValueError("expected regular file")
        groups[name.rpartition("/")[0]].add(name)

    files = {}
    for parent, names in groups.items():
        # select accepts only non-root subtrees. Never expand an approval
        # to include sibling blobs, even temporarily on the host.
        if parent and names == children[parent]:
            selected = runner.select(repo, revision, parent)
            files.update({f"{parent}/{key}": data for key, data in selected.items()})
        else:
            for name in sorted(names):
                data = git("cat-file", "blob", blobs[name])
                data.decode("utf-8")
                files[name] = data
    if files.keys() != paths:
        raise ValueError("unexpected Git selection")
    return files


def prepare(repo: Path, revision: str, plan: dict) -> dict:
    """Validate the complete batch before exposing any work to the dispatcher."""
    if not isinstance(plan, dict) or not plan or plan.keys() - CRITERIA.keys():
        raise ValueError("expected one or more known views")
    paths = set()
    for spec in plan.values():
        if not isinstance(spec, dict) or spec.keys() != {"requirement", "files"}:
            raise ValueError("expected requirement and files")
        requirement, names = spec["requirement"], spec["files"]
        if not isinstance(requirement, str) or not requirement.strip():
            raise ValueError("missing requirement")
        requirement.encode("utf-8")
        if not isinstance(names, list) or not names:
            raise ValueError("missing allowlist")
        runner._check_names(names)
        if len(set(names)) != len(names) or any(not n.endswith(".py") for n in names):
            raise ValueError("expected distinct Python paths")
        paths.update(names)

    files = _load_files(repo, revision, paths)
    prepared = {}
    for view, spec in sorted(plan.items()):
        question = (
            f"{view}: Do the tests verify this one requirement?\n{spec['requirement']}\n"
            f"{CRITERIA[view]} Cite a test assertion by file and line and explain "
            "what it covers or where coverage falls short. If an assertion is missing, "
            "cite the relevant test line and explain the gap. Return only a candidate "
            "assessment. Neither verdict grants approval."
        )
        prepared[view] = dict(files={n: files[n] for n in sorted(spec["files"])},
                              question=question)
    return prepared


def execute(prepared, output: Path, launch):
    """Give each launch its own absent destination, stopping on the first error."""
    if not prepared or prepared.keys() - CRITERIA.keys():
        raise ValueError("invalid prepared views")
    if output.absolute() != output.resolve():
        raise ValueError("unsafe output path")
    output.mkdir(mode=0o700)
    for view, item in sorted(prepared.items()):
        launch(view, item["files"], item["question"], output / view)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("repo", "plan", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--revision", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--plan-only", action="store_true")
    mode.add_argument("--probe", action="store_true")
    mode.add_argument("--auth", type=Path)
    parser.add_argument("--model")
    parser.add_argument("--cli-dir", type=Path)
    args = parser.parse_args(argv)
    if not args.plan_only and args.cli_dir is None:
        parser.error("--cli-dir is required for probe and live review")
    if args.auth is not None and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", args.model or ""):
        parser.error("live review requires a valid --model")
    if args.probe:
        args.model = "offline"

    plan = json.loads(args.plan.read_bytes().decode("utf-8"), object_pairs_hook=runner._unique,
                      parse_constant=runner._invalid)
    prepared = prepare(args.repo, args.revision, plan)

    def launch(view, files, question, destination):
        options = argparse.Namespace(**vars(args))
        options.output = destination
        options.question = question
        if options.plan_only:
            podman.write_manifest(options, files, view)
        else:
            podman.run_selected(options, files, view)

    execute(prepared, args.output, launch)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        raise SystemExit("Coverage audit failed. No batch approval.") from None
