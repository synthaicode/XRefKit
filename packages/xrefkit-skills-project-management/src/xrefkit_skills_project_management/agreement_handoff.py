"""Prepare version-pinned learned agreements for the receiving Skill Run."""
import argparse
import json
from pathlib import Path

from .schedule import _fields, _require


def prepare(root, domain, revisions):
    """Return a Core domain catalog and the exact evidence bodies for the executor."""
    try:
        from xrefkit_skills_brownfield.domain_agreements import read_agreement
    except ImportError as exc:
        raise ValueError("Install xrefkit-skills-brownfield>=0.8.0 for domain agreements") from exc

    _require(isinstance(revisions, list) and revisions, "select at least one agreement revision")
    entries, points = [], []
    selected = set()
    for ref in revisions:
        _fields(ref, ("xid", "content_hash"))
        point = read_agreement(root, domain, ref)
        _require(point["domain"] == domain and point["basis"] == "agreed",
                 "only a documented agreement in the requested domain can guide a decision")
        _require(ref["xid"] not in selected, "select only one revision for each agreement")
        selected.add(ref["xid"])
        entries.append({**ref, "domain": domain, "kind": "domain_agreement",
                        "title": point["decision"], "summary": point["rule"],
                        "validity_conditions": point["condition"]})
        points.append({**ref, **point})
    return {"entries": entries, "agreements": points}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="Project containing learned Knowledge")
    parser.add_argument("revisions", type=Path, help="JSON array of selected {xid, content_hash} pairs")
    parser.add_argument("--domain", required=True)
    args = parser.parse_args()
    try:
        refs = json.loads(args.revisions.read_text(encoding="utf-8-sig"))
        print(json.dumps(prepare(args.root.resolve(), args.domain, refs), indent=2, ensure_ascii=False))
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
