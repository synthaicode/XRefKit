"""Offline README previews for the project-local explanation workflow.

Register a project-relative POSIX path to skills/readme_update/SKILL.v1.md
with skill_id readme_update and version "1". For a two-channel Registry use
resolvers = {"readme_update": register(root, readme_spec),
             "site_update": site_update.register(root, site_spec)}
and pass lambda skill: resolvers[skill](skill) as resolve. Collect each
selected explanation.role separately with explanation.assess, recording
the audience rationale and a reason per inventory row. Propose only answered
work and leave dispatch eligibility to Registry. Registration grants nothing.

Call stage(root, report, inputs, verify) on a private local snapshot with
the reviewed README assessment for the current revision. Supply inputs
independently from trusted inventory, keyed by README.md and ja/README.md.
Each record binds language, feature_xid, requirement_xid, before, after,
diagram (startup-en or startup-ja) and before_sha256 of the entire file.
The trusted offline verify(kind, subject) returns a nonempty reference only
for an exact subject match, otherwise None. The caller removes the returned
preview directory after review.
"""

from hashlib import sha256
from pathlib import Path
import re
import shutil
import tempfile

from xrefkit.skill_definition_governance import load_governance_record
from xrefkit_skills_project_management import explanation, site_update


_PAGES = {"en": "README.md", "ja": "ja/README.md"}
_PENDING = {"en": "pending", "ja": "未公開"}
_BEFORE = "pm start Host ROOT"
_AFTER = "pm start ROOT"


def register(project, procedure):
    """Use the existing local resolver with the reviewed draft as its pin."""
    record = load_governance_record(
        Path(__file__).parent / "governance/skills/readme_update.json"
    )
    digest = record["definition_content_hash"]
    if (procedure.get("skill_id") != "readme_update" or procedure.get("version") != "1"
            or procedure.get("definition_sha256", digest) != digest):
        raise ValueError("incorrect README registration")
    return site_update.register(project, dict(procedure, definition_sha256=digest))


def _validate(report, inputs):
    rows = report.get("coverage")
    revision = report.get("revision")
    if (not isinstance(rows, list) or len(rows) != 2
            or not all(isinstance(row, dict) for row in rows)
            or not isinstance(revision, str) or not revision.strip()
            or set(inputs) != set(_PAGES.values())):
        raise ValueError("missing README revision or bilingual coverage")

    role = explanation.role("README", ["README"], "readme_update")
    assessed = explanation.assess(role, report, rows, revision)
    if (assessed != report or assessed["status"] != "answered"
            or report["before"] != _BEFORE or report["after"] != _AFTER):
        raise ValueError("expected an answered README startup assessment")

    for key in ("from_version", "to_version"):
        if not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", report[key]):
            raise ValueError("expected a numeric PM version")
    if report["from_version"] == report["to_version"]:
        raise ValueError("missing version transition")

    links = {key: report[key] for key in ("feature_xid", "requirement_xid")}
    for lang, name in _PAGES.items():
        matches = [row for row in rows if row["language"] == lang]
        if len(matches) != 1:
            raise ValueError("expected one README per language")
        row = matches[0]
        diagram = f"startup-{lang}"
        if row != dict(**links, language=lang, path=name, channel="README",
                       reason=row["reason"], command=_BEFORE, diagram=diagram):
            raise ValueError(f"incorrect README coverage for {name}")
        item = inputs[name]
        if not isinstance(item, dict) or item != dict(
            **links, language=lang, before=_BEFORE, after=_AFTER,
            diagram=diagram, before_sha256=item.get("before_sha256")
        ):
            raise ValueError(f"incorrect README input for {name}")
    return dict(**links, command=_AFTER, version=report["to_version"], revision=revision)


def _read(root, name, expected):
    path = root / name
    if path.resolve() != path or path.is_symlink() or not path.is_file():
        raise ValueError(f"missing or redirected README: {name}")
    data = path.read_bytes()
    if sha256(data).hexdigest() != expected:
        raise ValueError(f"stale README: {name}")
    return data


def _render(data, lang, current, target, ready):
    opening = f"<!-- startup-{lang} -->".encode()
    closing = f"<!-- /startup-{lang} -->".encode()
    if data.count(opening) != 1 or data.count(closing) != 1:
        raise ValueError("missing or ambiguous startup markers")
    prefix, _, rest = data.partition(opening)
    body, end, suffix = rest.partition(closing)
    newline = b"\r\n" if body.startswith(b"\r\n") else b"\n"

    def block(version, command, diagram, notice=""):
        text = (f"\nPM {version}\n\n```sh\n{command}\n```\n\n"
                f"```text\n{diagram}\n```\n{notice}")
        return text.encode().replace(b"\n", newline)

    if not end or body != block(current, _BEFORE, "Host + ROOT → PM"):
        raise ValueError("unexpected startup version, command or diagram")
    if ready:
        replacement = block(target, _AFTER, "ROOT → PM")
    else:
        replacement = block(current, _BEFORE, "Host + ROOT → PM",
                            f"\n{target} {_PENDING[lang]}\n")
    return prefix + opening + replacement + closing + suffix


def stage(project, report, inputs, verify):
    """Stage only the two approved startup blocks outside the source tree."""
    root = Path(project).resolve()
    subject = _validate(report, inputs)
    current = report["from_version"]
    digests = {name: item["before_sha256"] for name, item in inputs.items()}
    originals = {name: _read(root, name, digest) for name, digest in digests.items()}
    evidence = {}
    for kind in ("launch", "release"):
        ref = verify(kind, subject.copy())
        if isinstance(ref, str) and ref.strip():
            evidence[kind] = ref
    ready = len(evidence) == 2

    parent = Path(tempfile.gettempdir()).resolve()
    if parent.is_relative_to(root):
        raise ValueError("temporary directory inside project")
    preview = Path(tempfile.mkdtemp(prefix="readme-", dir=str(parent)))
    try:
        for lang, name in _PAGES.items():
            draft = _render(originals[name], lang, current, subject["version"], ready)
            path = preview / name
            path.parent.mkdir(exist_ok=True)
            with path.open("xb") as output:
                output.write(draft)
            if path.read_bytes() != draft:
                raise ValueError(f"incomplete preview: {name}")
        for name, digest in digests.items():
            _read(root, name, digest)
        return dict(preview=str(preview), evidence=evidence, available=ready,
                    command_final=ready, published=False)
    except BaseException:
        shutil.rmtree(preview)
        raise
