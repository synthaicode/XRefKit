"""Generate check specifications from a selected Skill's stage methods."""

import hashlib
import json
from pathlib import Path
import re

from .skill_definition import load_skill_definition


def stage_methods(skill_path: Path, derivation: dict, evaluator: str) -> list[dict]:
    definition = load_skill_definition(skill_path)
    path = skill_path.parent / "references" / "evaluation-methods.md"
    data = path.read_bytes()
    blocks = re.findall(r"^```json\s*\n(.*?)^```\s*$", data.decode("utf-8-sig"), re.M | re.S)
    if len(blocks) != 1:
        raise ValueError("Skill evaluation methods require one JSON block")
    methods = json.loads(blocks[0])
    stage = derivation["stage"]
    if stage not in methods or not isinstance(methods[stage], list) or not methods[stage]:
        raise ValueError(f"selected Skill has no evaluation method for stage {stage}")
    source = {"id": definition["metadata"]["xid"] + "/evaluation-methods",
              "revision": definition["content_hash"], "sha256": hashlib.sha256(data).hexdigest()}
    output = []
    for method in methods[stage]:
        for viewpoint in derivation["viewpoints"]:
            if all(s.get("applicability") == "not_applicable" for s in viewpoint["sources"]):
                continue
            identity = [definition["metadata"]["skill_id"], stage, method["id"], viewpoint["id"]]
            digest = hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()
            output.append({"id": "C-" + digest, "viewpoint_ids": [viewpoint["id"]],
                           "method": method["method"] + " — " + viewpoint["statement"],
                           "condition": viewpoint["condition"], "evidence_required": method["evidence_required"],
                           "method_source": source, "evaluator": evaluator})
    return output
