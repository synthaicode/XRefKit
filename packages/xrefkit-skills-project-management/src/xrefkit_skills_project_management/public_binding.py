"""Pin the public Brownfield Skills selected by a new process proposal."""

from copy import deepcopy
import json
from pathlib import Path
import re
import tempfile

from xrefkit.public_skill import resolve_public_skill, validate_public_skill_lock

from .schedule import _require

BROWNFIELD_SKILLS = {"design_flow", "test_flow"}
DISTRIBUTION = "xrefkit-skills-brownfield"
PACKAGE_ID = "xrefkit.skills.brownfield"
DEFAULT_VERSION = "0.4.1"


def validate_task(task):
    lock = task["public_skill_lock"]
    validate_public_skill_lock(lock)
    _require(task["skill"] in BROWNFIELD_SKILLS and lock["skill_id"] == task["skill"]
             and lock["distribution"] == DISTRIBUTION and lock["package_id"] == PACKAGE_ID
             and lock["definition_sha256"] == task["skill_version"] and lock["maturity"] == "stable",
             "public Skill lock does not match the planned Brownfield task")


def prepare(plan):
    """Resolve before hashing a new proposal. Historical replay performs no lookup."""
    plan = deepcopy(plan)
    resolved = {}
    for group in plan["work_groups"]:
        for task in group["tasks"]:
            skill = task["skill"]
            if skill not in BROWNFIELD_SKILLS:
                continue
            _require(plan["schema_version"] == 2, "public Skill execution needs process schema 2")
            supplied = task.get("public_skill_lock")
            pin = task["skill_version"]
            version = supplied["version"] if supplied else pin
            if version == "public-stable" or re.fullmatch("[0-9a-f]{64}", version):
                version = DEFAULT_VERSION
            key = (skill, version)
            if key not in resolved:
                resolved[key] = resolve_public_skill(DISTRIBUTION, version, skill)
            lock = resolved[key]
            _require(supplied is None or supplied == lock, "supplied public Skill lock differs from PyPI")
            if re.fullmatch("[0-9a-f]{64}", pin):
                _require(pin == lock["definition_sha256"],
                         f"{skill}: requested {pin}, packaged definition is {lock['definition_sha256']}")
            task["public_skill_lock"] = lock
            task["skill_version"] = lock["definition_sha256"]
            validate_task(task)
    return plan


def label(lock):
    return f"{lock['skill_id']} · {lock['distribution']} {lock['version']} / {lock['maturity']}"


def open_run(root, task, dispatch_id, relative_log):
    """Open Core's verified envelope before handing control to the execution host."""
    log = (root / relative_log).resolve()
    _require(log.is_relative_to(root) and not log.exists(), "public Skill Run log exists or escapes root")
    from xrefkit.operations_cli import _build_parser
    from xrefkit.skillrun import run_skill

    with tempfile.TemporaryDirectory() as folder:
        pin = Path(folder) / "lock.json"
        pin.write_text(json.dumps(task["public_skill_lock"]), encoding="utf-8")
        args = _build_parser().parse_args([
            "skill", "run",
            "--public-skill-lock", str(pin), "--root", str(root), "--out", str(log),
            "--work-item-id", dispatch_id, f"--task={task['goal']}", f"--capability={task['capability']}",
            f"--tuning={task['verification']}", f"--responsibility={task['purpose']}",
            "--execution-mode", "subagent_required", "--json",
        ])
        result = run_skill(args)
    _require(result.ok, "; ".join(result.errors) or "public Skill startup failed")
    startup = result.to_dict()
    _require(startup.get("ok") and Path(startup["run_log"]).resolve() == log,
             "Core did not open the planned Skill Run")
    verify_log(log.read_text(encoding="utf-8"), task["public_skill_lock"])
    return startup


def verify_log(log, lock):
    fields = {
        "skill_id": lock["skill_id"], "maturity": lock["maturity"],
        "definition_sha256": lock["definition_sha256"],
        "definition_governance_sha256": lock["governance_sha256"],
    }
    fields.update({f"public_skill_{key}": value for key, value in lock.items()})
    for name, expected in fields.items():
        actual = re.findall(rf"^- {name}: `([^`\r\n]*)`[ \t]*$", log, re.MULTILINE)
        _require(actual == [expected], f"Skill Run {name}: expected {expected}, observed {actual}")
