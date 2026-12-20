"""Open and close the real Core run for a built-in PM text task."""
from importlib.metadata import version
import re

from xrefkit import skillrun
from xrefkit.operations_cli import _build_parser
from xrefkit.public_skill import verify_public_skill

from . import package_root
from .schedule import _hash, _require


def inputs(root, request):
    contents = {}
    for key, ref in request["inputs"].items():
        path = (root / ref["path"]).resolve()
        _require(path.is_relative_to(root) and path.is_file(), "input escapes project")
        data = path.read_bytes()
        _require(_hash(data) == ref["sha256"], "input changed before execution")
        contents[key] = data.decode("utf-8")
    return contents


def open_task(root, request):
    task = request["work"]
    dispatch = request["dispatch_id"]
    log = root / request["progress_log"]
    _require(log.resolve().is_relative_to(root) and not log.is_symlink(), "unsafe run log")
    skill = task["skill"]
    _require(re.fullmatch("[a-z][a-z0-9_]*", skill), "invalid Skill")
    if "public_skill_lock" in task:
        _require("skill_startup" in request, "public Skill not opened")
        definition, _ = verify_public_skill(task["public_skill_lock"])
    else:
        base = package_root()
        definition = base / "skills" / "packs" / "project-management" / skill / "SKILL.v1.md"
        _require(definition.is_file() and not log.exists(), "missing Skill or existing log")
        _require(task["skill_version"] in (version("xrefkit-skills-project-management"),
                                           _hash(definition.read_bytes())), "different Skill version")
        args = _build_parser().parse_args([
            "skill", "run", "--root", str(base), "--definition", str(definition.relative_to(base)),
            "--governance", f"governance/skills/{skill}.json", "--out", str(log),
            "--work-item-id", dispatch, f"--task={task['goal']}", f"--capability={task['capability']}",
            f"--tuning={task['verification']}", f"--responsibility={task['purpose']}",
            "--execution-mode", "subagent_required", "--json",
        ])
        result = skillrun.run_skill(args)
        _require(result.ok, "; ".join(result.errors))
    text = log.read_text(encoding="utf-8")
    body = definition.read_bytes()
    _require(skillrun._has_opened_run_gate(text) and skillrun._log_skill_id(text) == skill
             and skillrun._log_field(text, "work_item_id") == dispatch
             and skillrun._log_field(text, "definition_sha256") == _hash(body),
             "unverified Skill run")
    return log, body.decode("utf-8")


def finish(root, log, products, check, evidence):
    parser = _build_parser()
    text = log.read_text(encoding="utf-8")

    def update(action, method, *options):
        args = parser.parse_args(["skill", action, "--log", str(log), "--json", *options])
        result = method(args)
        _require(result.ok, "; ".join(result.errors))

    def phase(name):
        role = skillrun._assigned_role(text, skillrun.PHASE_REQUIRED_ROLES[name])
        update("phase", skillrun.update_skill_phase, "--phase", name, "--status", "done", "--role", role)

    def artifact(key, kind, ref, role):
        update("artifact", skillrun.update_artifact, f"--artifact={key}", "--kind", kind,
               "--status", "done", "--target", ref["path"], "--role", role, "--item", "delivery")

    executor = skillrun._assigned_role(text, "executor")
    update("workitem", skillrun.update_work_item, "--item", "delivery", "--text", "Deliver assigned products",
           "--completion-criterion", "Declared outputs produced and independently reviewed; review-sha256=" + check["sha256"],
           "--role", executor, "--status", "done")
    for key, ref in products.items():
        artifact(key, "output", ref, executor)
    artifact("pm-evidence", "evidence", evidence, executor)
    phase("execution")
    artifact("pm-quality", "check", check, skillrun._assigned_role(text, "quality_reviewer"))
    update("verify", skillrun.verify_progression_run)
    phase("quality")
    phase("handoff")
    update("close", skillrun.close_skill_run)
    return {"path": log.relative_to(root).as_posix(), "sha256": _hash(log.read_bytes())}
