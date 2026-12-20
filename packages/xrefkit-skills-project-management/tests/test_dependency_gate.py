"""W05 integration contract using the existing process history and scheduler."""
import hashlib
import json
import os
import subprocess
import sys
from importlib.metadata import version
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from threading import Barrier, Event

import pytest

from packaging.version import Version

if Version(version("xrefkit-skills-project-management")) < Version("0.1.15"):
    pytest.skip("W05 targets the PM 0.1.15 fixture APIs", allow_module_level=True)

from xrefkit.skillrun import _render_artifact_line
from xrefkit_skills_project_management import process, schedule

DAY = "2026-12-03"
POLICY = hashlib.sha256(b"offline test policy").hexdigest()


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    install_npm(monkeypatch)


def install_npm(monkeypatch):
    monkeypatch.setenv("XREFKIT_PM_OPEN_PROGRESS", "0")

    def run(args, **kw):
        assert Path(args[0]).stem.lower() == "npm"
        value = "11.21.3"
        if "--version" not in args:
            assert {"sbom", "--offline", "--ignore-scripts", "--package-lock-only"} <= set(args)
            packages = json.loads((Path(kw["cwd"]) / "package-lock.json").read_bytes())["packages"]
            components = []
            for path, row in packages.items():
                if path:
                    name = path.split("/")[-1]
                    components.append({"name": name, "version": "1.0.0", "type": "library",
                                       "bom-ref": name, "purl": f"pkg:npm/{name}@1.0.0",
                                       "licenses": [{"license": {"id": row["license"]}}] if "license" in row else []})
            value = json.dumps({
                "bomFormat": "CycloneDX", "specVersion": "1.5", "version": 1,
                "metadata": {"component": {"bom-ref": "root", "type": "application",
                                           "name": packages[""]["name"], "version": "1.0.0"}},
                "components": components,
                "dependencies": [{"ref": "root", "dependsOn": [c["name"] for c in components]}]
                                + [{"ref": c["name"], "dependsOn": []} for c in components]})
        if kw.get("text") or kw.get("encoding"):
            return subprocess.CompletedProcess(args, 0, value, "")
        return subprocess.CompletedProcess(args, 0, value.encode(), b"")

    monkeypatch.setattr(subprocess, "run", run)


def package(folder, names=("a",), *, unknown=False):
    folder.mkdir(exist_ok=True)
    manifest = dict(name=folder.name, version="1.0.0", dependencies={n: "1.0.0" for n in names})
    packages = {"": manifest}
    for name in names:
        packages["node_modules/" + name] = dict(version="1.0.0", license="MIT")
    if unknown:
        del packages["node_modules/b"]["license"]
    lock = dict(name=folder.name, version="1.0.0", lockfileVersion=3, packages=packages)
    for filename, data in (("package.json", manifest), ("package-lock.json", lock)):
        (folder / filename).write_text(json.dumps(data), encoding="utf-8")


def ref(task):
    return {"detail_plan": "delivery", "task": task}


@pytest.fixture(params=[1, 2], ids=["serial", "blocks"])
def schema(request):
    return request.param


@pytest.fixture
def fixtures(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parent))
    import test_process
    assert Path(test_process.__file__).resolve() == Path(__file__).with_name("test_process.py").resolve()
    return test_process


def plan_for(root, fixtures, schema, *, both=False, declared=True):
    package(root / "app")
    (root / "app/main.ts").write_bytes(b"export const version = 1;")
    plan = fixtures.block_plan(root) if schema == 2 else fixtures.plan_fixture(root, chain=True)
    if declared:
        producers = ["build", "assemble"] if both else ["build"]
        for task in plan["work_groups"][0]["tasks"]:
            if task["id"] in producers:
                task["source_change"] = True
        plan["dependency_checks"] = [
            dict(producer=ref(key), roots=["app"], baseline_ref="dispatch_start",
                 reviews=[ref("publish" if schema == 2 else "assemble")], milestone="acceptance")
            for key in producers]
    return plan


def start(root, fixtures, schema, **options):
    plan = plan_for(root, fixtures, schema, **options)
    digest = process.record(root, "propose", plan)["plan_hash"]
    fixtures.approve(root, digest)
    fixtures.review(root, digest, "design")
    return digest


def checks(root):
    return process.status(root, DAY)["dependency_checks"]


def build_check(root):
    row, = [c for c in checks(root) if c["producer"] == ref("build")]
    return row


def artifact(root, row, name):
    item = row["artifacts"][name]
    path = root / item["path"]
    assert path.resolve().is_relative_to(root.resolve())
    assert hashlib.sha256(path.read_bytes()).hexdigest() == item["sha256"]
    return path


@pytest.fixture
def policy(monkeypatch):
    return install_policy(monkeypatch)


def install_policy(monkeypatch):
    from xrefkit_skills_project_management import dependency_gate

    config = {"state": "passed", "seen": [], "digest": POLICY}

    def evaluate(root, report, binding):
        config["seen"].append(deepcopy(binding))
        assert report["schema_version"] == 1
        assert binding["current"]["source_sha256"] == report["source_sha256"]
        return {"state": config["state"], "policy_sha256": config["digest"],
                "reason": "fixture-policy", "decision_ref": "rules/fixture",
                "source_sha256": config.get("source", report["source_sha256"])}

    monkeypatch.setattr(dependency_gate, "evaluate", evaluate)
    # Proposed host boundary for reading the policy revision before collection.
    monkeypatch.setattr(dependency_gate, "policy_sha256", lambda root: config["digest"])
    return config


def receipt(root, request, fault=None):
    key = request["task"]
    dispatch = request["dispatch_id"]
    result = dict(dispatch_id=dispatch, status="done", finished_on=DAY, evidence_refs=["verification/task"])
    if request.get("stage") != "skill_run":
        return result

    def field(name, value):
        return f"- {name}: `{value}`"

    lines = ["# Skill Run Log", field("skill_id", request["work"]["skill"]),
             field("work_item_id", "other" if fault == "work_item_id" else dispatch),
             field("executor_context", "isolated_subagent_required"),
             "## Skill Load Gate", "", field("status", "opened_by_xrefkit_skill_run")]
    for section in ("Execution Role", "Check Role", "Quality Gate", "Closure Gate", "Handoff"):
        lines.extend(["", f"## {section}", "", field("status", "in_progress" if fault == section else "done")])
    lines.extend(["", "## Runtime Artifacts", _render_artifact_line(
        artifact_id=key, kind="output", status="done", role="executor",
        target=key, item_id="work", note="fixture output")])

    def evidence(path, data):
        (root / path).write_bytes(data)
        return {"path": path, "sha256": hashlib.sha256(data).hexdigest()}

    log = evidence(key + ".md", ("\n".join(lines) + "\n").encode())
    product = evidence(key, key.encode())
    if fault == "product":
        product["sha256"] = "0" * 64
    if fault == "skill_run":
        log["sha256"] = "0" * 64
    result.update(evidence_refs=[log["path"]], skill_run=log, products={key: product})
    return result


class Host:
    def __init__(self, root, schema, action=None):
        self.root = root
        self.review = "publish" if schema == 2 else "assemble"
        self.calls = []
        self.action = action
        self.results = {}

    def __call__(self, request):
        key = request["task"]
        self.calls.append(key)
        assert key in {"build", "assemble", self.review}
        if self.action:
            self.action(request)
        result = self.results[key] = receipt(self.root, request)
        return result

    def advance(self, **kwargs):
        return process.advance(self.root, DAY, self, **kwargs)


@pytest.mark.parametrize("revision", [False, True])
@pytest.mark.parametrize("fault", ["absent", "roots", "escape", "baseline", "producer", "reviews", "order", "milestone"])
def test_p1_invalid_plans(tmp_path, fixtures, schema, fault, revision):
    plan = plan_for(tmp_path, fixtures, schema)
    process.validate(plan)
    if revision:
        digest = process.record(tmp_path, "propose", deepcopy(plan))["plan_hash"]
        fixtures.approve(tmp_path, digest)
    check, = plan["dependency_checks"]
    if fault == "absent":
        del plan["dependency_checks"]
    elif fault == "roots":
        check["roots"] = []
    elif fault == "escape":
        check["roots"] = ["../outside"]
    elif fault == "baseline":
        del check["baseline_ref"]
    elif fault == "producer":
        check["producer"] = ref("assemble")
    elif fault == "reviews":
        check["reviews"] = []
    elif fault == "order":
        if schema == 2:
            check["reviews"] = [ref("assemble")]
        else:
            plan["execution_order"].reverse()
    else:
        check["milestone"] = "design"
    with pytest.raises(schedule.ScheduleError):
        process.validate(plan)
    with pytest.raises(schedule.ScheduleError):
        process.record(tmp_path, "propose", plan)
    if revision:
        assert process.current(tmp_path)["plan_hash"] == digest


@pytest.mark.parametrize("revision", [False, True])
def test_p1_later_review_must_consume_build(tmp_path, fixtures, revision):
    plan = plan_for(tmp_path, fixtures, 2)
    process.validate(plan)
    if revision:
        digest = process.record(tmp_path, "propose", deepcopy(plan))["plan_hash"]
        fixtures.approve(tmp_path, digest)
    publish, = [t for t in plan["work_groups"][0]["tasks"] if t["id"] == "publish"]
    publish["inputs"].remove("build")
    with pytest.raises(schedule.ScheduleError, match="(?i)dependency|producer"):
        process.validate(plan)
    with pytest.raises(schedule.ScheduleError, match="(?i)dependency|producer"):
        process.record(tmp_path, "propose", plan)
    if revision:
        assert process.current(tmp_path)["plan_hash"] == digest


@pytest.mark.parametrize("declared", [True, False])
def test_p1_generated_source_plan(tmp_path, fixtures, schema, declared):
    plan = plan_for(tmp_path, fixtures, schema, declared=declared)
    background = "The application is outdated."
    purpose = "Change source code in app/main.ts in the build task."
    submission = dict(trigger="request", text=f"{background} {purpose}", source_ref="request/1")
    stages = []

    def analyze(task):
        stages.append(task["stage"])
        if task["stage"] == "requirements_analysis":
            return dict(status="analyzed", findings=purpose, overview_version=1,
                        overview=dict(background=background, purpose=purpose))
        assert task["stage"] == "planning"
        assert "source_change" in json.dumps(task) and "dependency_checks" in json.dumps(task)
        return dict(status="ready", operation="propose", record=plan)

    def generate():
        return process.intake(tmp_path, submission, DAY, analyze, lambda _: pytest.fail("unapproved"))

    if declared:
        assert generate()["stop"] == "awaiting_plan_approval"
        proposal, = process._events(tmp_path)
        assert proposal["value"]["dependency_checks"] == plan["dependency_checks"]
    else:
        with pytest.raises(schedule.ScheduleError, match="(?i)source_change|dependency"):
            generate()
        assert process._events(tmp_path) == []
    assert stages == ["requirements_analysis", "planning"]


def test_p1_write_permission_needs_revision_before_dispatch(tmp_path, fixtures, schema):
    start(tmp_path, fixtures, schema, declared=False)
    host = Host(tmp_path, schema)
    # Proposed callable capability, scoped to a single producer.
    host.source_write_tasks = [ref("build")]
    outcome = host.advance()
    assert outcome["stop"] == "dependency_check_required"
    assert not host.calls and not process.current(tmp_path)["executions"]
    assert build_check(tmp_path)["reason"] == "plan_revision_required"


def test_p1_approval_hash_and_stale_master(tmp_path, fixtures, schema):
    plan = plan_for(tmp_path, fixtures, schema)
    first = process.record(tmp_path, "propose", deepcopy(plan))["plan_hash"]
    fixtures.approve(tmp_path, first)
    package(tmp_path / "other")
    plan["dependency_checks"][0]["roots"].append("other")
    second = process.record(tmp_path, "propose", plan)["plan_hash"]
    assert first != second
    fixtures.approve(tmp_path, second, first)
    host = Host(tmp_path, schema)
    assert host.advance(expected_revision=first)["stop"] == "master_changed"
    assert not host.calls


def test_p1_recheck_candidate_at_approval(tmp_path, fixtures, schema):
    plan = plan_for(tmp_path, fixtures, schema)
    del plan["dependency_checks"]
    process._save_events(tmp_path, [{"operation": "propose", "value": plan}])
    with pytest.raises(schedule.ScheduleError):
        fixtures.approve(tmp_path, process._hash(process._bytes(plan)))


@pytest.mark.parametrize("change", ["dependency", "source", "none"])
def test_p2_p3_host_checks_before_review(tmp_path, fixtures, schema, policy, change):
    digest = start(tmp_path, fixtures, schema)
    app = tmp_path / "app"
    baseline = []

    def action(request):
        if request["task"] == "build":
            row = build_check(tmp_path)
            assert row["dispatch_id"] == request["dispatch_id"]
            baseline.append(deepcopy(row["baseline"]))
            assert baseline[0]["source_sha256"] and baseline[0]["inputs"]
            if change == "dependency":
                package(app, ("a", "b"))
            elif change == "source":
                (app / "main.ts").write_bytes(b"export const version = 2;")
        elif request["task"] == host.review:
            row = build_check(tmp_path)
            assert row["plan_hash"] == digest and row["roots"] == ["app"]
            assert row["baseline"] == baseline[0]
            unchanged = row["current"]["source_sha256"] == baseline[0]["source_sha256"]
            assert unchanged == (change == "none")
            if change == "none" and row["state"] == "not_applicable":
                assert row["reason"]
                return
            assert row["state"] == "passed" and row["policy_sha256"] == POLICY
            assert row["decision_ref"] == "rules/fixture"
            snap = json.loads(artifact(tmp_path, row, "snapshot.json").read_bytes())
            assert snap["source_sha256"] == row["current"]["source_sha256"]
            artifact(tmp_path, row, "components.csv")
            diff = json.loads(artifact(tmp_path, row, "diff.json").read_bytes())
            assert diff["before_sha256"] == baseline[0]["source_sha256"]
            if change == "dependency":
                added, = diff["changes"]
                assert added["kind"] == "added" and added["after"]["name"] == "b"
            else:
                assert diff["changes"] == []

    host = Host(tmp_path, schema, action)
    host.advance()
    assert host.calls[-1] == host.review
    assert host.calls.count("build") == host.calls.count(host.review) == 1
    assert host.advance()["results"] == []
    assert host.calls.count(host.review) == 1
    fixtures.review(tmp_path, digest, "acceptance")


@pytest.mark.parametrize("case", ["outside", "undeclared"])
def test_p3_unplanned_dependency_changes(tmp_path, fixtures, schema, policy, case):
    start(tmp_path, fixtures, schema, declared=case != "undeclared")
    target = "extra" if case == "outside" else "app"

    def action(request):
        if request["task"] == "build":
            if case == "outside":
                package(tmp_path / target, ("a", "b"))
            else:
                lock = tmp_path / "app/package-lock.json"
                data = json.loads(lock.read_bytes())
                data["packages"]["node_modules/a"]["license"] = "ISC"
                lock.write_text(json.dumps(data), encoding="utf-8")

    host = Host(tmp_path, schema, action)
    assert host.advance()["stop"] == "dependency_check_required"
    assert host.review not in host.calls
    row = build_check(tmp_path)
    assert row["state"] == "pending" and row["reason"]
    assert row["reason"] == "plan_revision_required"
    expected = {"extra/package.json", "extra/package-lock.json"} if case == "outside" else {
        "app/package-lock.json"}
    assert set(row["affected_paths"]) == expected
    assert host.advance()["stop"] == "dependency_check_required"
    assert host.calls.count("build") == 1 and host.review not in host.calls


def test_p4_no_dispatch_without_baseline(tmp_path, fixtures, schema, policy):
    start(tmp_path, fixtures, schema)
    (tmp_path / "app/package-lock.json").unlink()
    host = Host(tmp_path, schema)
    assert host.advance()["stop"] == "dependency_check_required"
    assert "build" not in host.calls and host.review not in host.calls
    assert build_check(tmp_path)["reason"]
    package(tmp_path / "app")
    host.advance()
    assert host.calls.count("build") == host.calls.count(host.review) == 1


def route_gate(root, host, digest, route):
    if route == "dispatch":
        group = process.current(root)["groups"]["implementation"]
        return process.record(root, "dispatch", dict(
            ref(host.review), plan_hash=digest, as_of=DAY, confirmation_inputs=group["confirmation_inputs"]))
    review = dict(plan_hash=digest, milestone="acceptance", actor="owner", result="approved",
                  date=DAY, record_ref="decisions/acceptance/2", findings=[],
                  artifacts=[dict(id="report", version_ref="report/2", verification_ref="verification/2")])
    if route == "receive":
        return process.receive(root, "review", review, DAY, host)
    return process.record(root, "review", review)


def reject_route(root, host, digest, route):
    history = (root / "process-history.json").read_bytes()
    calls = host.calls.copy()
    with pytest.raises(schedule.ScheduleError, match="(?i)dependency[ _-]check"):
        route_gate(root, host, digest, route)
    assert (root / "process-history.json").read_bytes() == history
    assert calls == host.calls


def assert_held(root, host, fixtures, digest, builds=1):
    outcome = host.advance()
    assert outcome["stop"] == "dependency_check_required"
    assert outcome["progress"]["dependency_checks"] == checks(root)
    row = build_check(root)
    assert row["state"] in {"pending", "failed"} and row["reason"]
    assert host.calls.count("build") == builds and host.review not in host.calls
    master = process.current(root)
    assert master["executions"][row["dispatch_id"]]["status"] == "done"
    overview = fixtures.render_overview(root, DAY)
    for value in (row["reason"], row["decision_ref"], row["artifacts"]["snapshot.json"]["path"]):
        assert value and value in overview
    for route in ("dispatch", "review", "receive"):
        reject_route(root, host, digest, route)
    assert host.review not in host.calls
    return row


@pytest.mark.parametrize("fault", ["broken", "unknown", "pending", "wrong_source", "unconfigured"])
def test_p4_policy_and_collection_failure(tmp_path, fixtures, schema, request, fault):
    digest = start(tmp_path, fixtures, schema)
    if fault != "unconfigured":
        policy = request.getfixturevalue("policy")
        if fault == "pending":
            policy["state"] = "pending"
        if fault == "wrong_source":
            policy["source"] = "0" * 64

    def action(req):
        if req["task"] == "build":
            package(tmp_path / "app", ("a", "b"), unknown=fault == "unknown")
            if fault == "broken":
                (tmp_path / "app/package-lock.json").write_bytes(b"{")

    host = Host(tmp_path, schema, action)
    held = assert_held(tmp_path, host, fixtures, digest)
    if fault in ("pending", "unconfigured"):
        assert held["state"] == "pending"
        assert process.status(tmp_path, DAY)["human_decision_required"]
        artifact(tmp_path, held, "snapshot.json")
    if fault == "unconfigured":
        policy = request.getfixturevalue("policy")
    policy.update(state="passed")
    policy.pop("source", None)
    package(tmp_path / "app", ("a", "b"))
    host.advance()
    assert host.calls.count("build") == host.calls.count(host.review) == 1
    row = build_check(tmp_path)
    assert row["state"] == "passed" and row["baseline"] == held["baseline"]


def submit(root, route, result):
    if route == "reconcile":
        return process.reconcile(root, result)
    return process.record(root, "task_result", result)


class Interrupted(BaseException):
    """End the scheduler session while allowing its file locks to unwind."""


def stop_after_save(patch, predicate):
    save = process._save_events

    def checkpoint(root, events):
        save(root, events)
        if predicate(root, events):
            raise Interrupted

    patch.setattr(process, "_save_events", checkpoint)


def values(root, operation):
    return [e["value"] for e in process._events(root) if e["operation"] == operation]


def lock_hash(root):
    return hashlib.sha256((root / "app/package-lock.json").read_bytes()).hexdigest()


def assert_lock(binding, digest):
    item, = [i for i in binding["inputs"] if i["path"] == "app/package-lock.json"]
    assert item["sha256"] == digest


def assert_history(root, host, dispatch):
    revision = build_check(root)["plan_hash"]
    builds = [d for d in values(root, "dispatch") if d["task"] == "build" and d["plan_hash"] == revision]
    assert len(builds) == 1 and process._hash(process._bytes(builds[0])) == dispatch
    result, = [r for r in values(root, "task_result") if r["dispatch_id"] == dispatch]
    assert result["status"] == "done"
    review, = [d for d in values(root, "dispatch") if d["task"] == host.review]
    assert review["plan_hash"] == build_check(root)["plan_hash"]
    assert build_check(root)["state"] == "passed"
    commits = [event["value"] for event in process._events(root)
               if event["value"].get("dispatch_id") == dispatch and event["value"].get("state") == "passed"]
    commit, = commits
    assert commit["current"] == build_check(root)["current"]
    assert commit["baseline"] == build_check(root)["baseline"]
    assert commit["plan_hash"] == revision


def interrupt_session(root, schema, point):
    # Executed only in the disposable interpreter. Return runner evidence over
    # stdout so no handoff files become part of the source under test.
    with pytest.MonkeyPatch.context() as patch:
        install_npm(patch)
        install_policy(patch)
        npm = subprocess.run
        saved = {}

        def action(req):
            if req["task"] == "build":
                saved["baseline"] = build_check(root)["baseline"]
                package(root / "app", ("a", "b"))
                saved["dispatch"] = req["dispatch_id"]
                if point == "lost":
                    saved["result"] = receipt(root, req)
                    raise OSError("lost response")

        def crash():
            assert host.calls.count("build") == 1 and host.review not in host.calls
            print(json.dumps(saved), flush=True)
            os._exit(73)

        def after_receipt(root, events):
            return any(e["operation"] == "task_result" and e["value"]["dispatch_id"] == saved.get("dispatch")
                       for e in events)

        def collect(args, **kw):
            if "sbom" in args and "dispatch" in saved:
                assert after_receipt(root, process._events(root))
                crash()
            return npm(args, **kw)

        if point == "receipt":
            stop_after_save(patch, lambda root, events: after_receipt(root, events) and crash())
        elif point == "collection":
            patch.setattr(subprocess, "run", collect)
        host = Host(root, schema, action)
        outcome = host.advance()
        assert point == "lost" and outcome["stop"] == "reconciliation_required"
        crash()


def restart(root, schema, point):
    script = (
        "import json,runpy,sys,pathlib\n"
        "sys.path[:] = json.loads(sys.argv[1])\n"
        "runpy.run_path(sys.argv[2])['interrupt_session'](pathlib.Path(sys.argv[3]),"
        "int(sys.argv[4]), sys.argv[5])"
    )
    # subprocess.run is the offline npm boundary in the parent.
    with subprocess.Popen([sys.executable, "-B", "-c", script, json.dumps(sys.path),
                           str(Path(__file__).resolve()), str(root), str(schema), point],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
        try:
            out, err = child.communicate(timeout=60)
        except subprocess.TimeoutExpired:
            child.kill()
            child.communicate()
            raise
        assert child.returncode == 73, err.decode(errors="replace")
    # The sole writer in this isolated tmp_path is confirmed dead. Recover
    # only schedule._lock's empty exclusive markers, never history or claims.
    for marker in (root / ".schedule.lock", root / ".process-runner/.schedule.lock"):
        if marker.exists():
            assert marker.read_bytes() == b""
            marker.unlink()
    return json.loads(out.splitlines()[-1])


@pytest.mark.parametrize("route", ["reconcile", "record"])
def test_p5_durable_claim_and_manual_receipt(tmp_path, fixtures, schema, policy, route):
    digest = start(tmp_path, fixtures, schema)
    original = lock_hash(tmp_path)
    session = restart(tmp_path, schema, "lost")
    saved = session["result"]
    host = Host(tmp_path, schema)
    policy["state"] = "pending"
    assert host.advance()["stop"] == "reconciliation_required"
    assert not host.calls
    assert_lock(session["baseline"], original)
    for forged in (dict(saved, dispatch_id="f" * 64), dict(saved, dependency_check="passed")):
        history = process._events(tmp_path)
        with pytest.raises(schedule.ScheduleError):
            submit(tmp_path, route, forged)
        assert process._events(tmp_path) == history
    saved["evidence_refs"].append("dependency-license/passed")
    submit(tmp_path, route, saved)
    held = assert_held(tmp_path, host, fixtures, digest, builds=0)
    assert held["baseline"] == session["baseline"]
    policy["state"] = "passed"
    host.advance()
    assert host.calls == [host.review]
    assert_history(tmp_path, host, saved["dispatch_id"])
    assert_fresh(tmp_path, build_check(tmp_path))


@pytest.mark.parametrize("point", ["receipt", "collection"])
def test_p6_resume_in_another_interpreter(tmp_path, fixtures, schema, policy, point):
    start(tmp_path, fixtures, schema)
    original = lock_hash(tmp_path)
    session = restart(tmp_path, schema, point)
    assert_lock(session["baseline"], original)
    assert process.current(tmp_path)["executions"][session["dispatch"]]["status"] == "done"
    host = Host(tmp_path, schema)
    assert not any(d["task"] == host.review for d in values(tmp_path, "dispatch"))
    host.advance()
    host.advance()
    assert host.calls == [host.review]
    assert_history(tmp_path, host, session["dispatch"])
    row = build_check(tmp_path)
    assert row["baseline"] == session["baseline"]
    assert_lock(row["current"], lock_hash(tmp_path))
    assert row["current"] == policy["seen"][-1]["current"]
    assert_fresh(tmp_path, row)


def assert_fresh(root, row):
    from xrefkit import dependency_license
    fresh = dependency_license.collect(root, roots=tuple(row["roots"]))
    snap = json.loads(artifact(root, row, "snapshot.json").read_bytes())
    assert snap["source_sha256"] == fresh["source_sha256"] == row["current"]["source_sha256"]
    assert snap["targets"] == fresh["targets"]
    assert {i["path"]: i["sha256"] for i in snap["inputs"]} == {
        i["path"]: i["sha256"] for i in fresh["inputs"]}
    artifact(root, row, "components.csv")
    diff = json.loads(artifact(root, row, "diff.json").read_bytes())
    assert diff["before_sha256"] == row["baseline"]["source_sha256"]
    assert diff["after_sha256"] == fresh["source_sha256"]


@pytest.mark.parametrize("filename", ["snapshot.json", "components.csv", "diff.json"])
@pytest.mark.parametrize("damage", ["delete", "modify"])
def test_p6_verify_saved_evidence_before_release(tmp_path, fixtures, schema, policy, filename, damage):
    digest = start(tmp_path, fixtures, schema)
    policy["state"] = "pending"

    def action(req):
        if req["task"] == "build":
            package(tmp_path / "app", ("a", "b"))
        elif req["task"] == host.review:
            current = build_check(tmp_path)
            assert current["state"] == "passed"
            assert artifact(tmp_path, current, filename).read_bytes() != b"forged"

    host = Host(tmp_path, schema, action)
    row = assert_held(tmp_path, host, fixtures, digest)
    file = artifact(tmp_path, row, filename)
    if damage == "delete":
        file.unlink()
    else:
        file.write_bytes(b"forged")
    policy["state"] = "passed"
    host.advance()
    assert host.calls.count("build") == host.calls.count(host.review) == 1
    assert build_check(tmp_path)["baseline"] == row["baseline"]


@pytest.mark.parametrize("mutation", ["source", "lock", "targets", "policy", "plan"])
def test_p6_discard_late_decision(tmp_path, fixtures, schema, policy, monkeypatch, mutation):
    digest = start(tmp_path, fixtures, schema)
    original = lock_hash(tmp_path)
    waiting, resume = Event(), Event()
    npm = subprocess.run
    baseline, attempts = {}, []
    app = tmp_path / "app"
    revision = digest

    def pause(args, **kwargs):
        response = npm(args, **kwargs)
        if "sbom" in args and baseline and Path(kwargs["cwd"]) == app:
            attempts.append(policy["digest"])
            if len(attempts) == 1:
                waiting.set()
                assert resume.wait(30)
        return response

    monkeypatch.setattr(subprocess, "run", pause)

    def action(req):
        if req["task"] == "build":
            if not baseline:
                baseline.update(build_check(tmp_path)["baseline"])
                package(app, ("a", "b"))
            else:
                assert mutation == "plan" and req["plan_hash"] == revision != digest
                (app / "main.ts").write_bytes(b"export const version = 4;")
        elif req["task"] == host.review:
            assert len(attempts) >= 2
            row = build_check(tmp_path)
            assert row["plan_hash"] == req["plan_hash"] == revision
            assert row["policy_sha256"] == policy["digest"] == attempts[-1]
            assert row["state"] == "passed" and row["current"] == policy["seen"][-1]["current"]
            assert_fresh(tmp_path, row)

    host = Host(tmp_path, schema, action)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(host.advance, expected_revision=digest)
        try:
            assert waiting.wait(20)
            assert_lock(baseline, original)
            assert host.review not in host.calls
            assert build_check(tmp_path)["state"] == "collecting"
            if mutation == "source":
                (app / "main.ts").write_bytes(b"export const version = 3;")
            elif mutation == "lock":
                lock = app / "package-lock.json"
                data = json.loads(lock.read_bytes())
                data["packages"]["node_modules/b"]["license"] = "ISC"
                lock.write_text(json.dumps(data), encoding="utf-8")
            elif mutation == "targets":
                package(app / "nested", ("c",))
            elif mutation == "policy":
                policy["digest"] = hashlib.sha256(b"revised policy").hexdigest()
            else:
                plan = deepcopy(process.current(tmp_path)["plan"])
                plan["goal"] = "Deliver revised upgrade"
                revision = process.record(tmp_path, "propose", plan)["plan_hash"]
                fixtures.approve(tmp_path, revision, digest)
                fixtures.review(tmp_path, revision, "design")
        finally:
            resume.set()
        outcome = future.result(timeout=30)
    if mutation == "plan":
        assert outcome["stop"] == "master_changed"
        assert host.advance(expected_revision=digest)["stop"] == "master_changed"
        assert host.review not in host.calls
        assert not any(e["value"].get("state") == "passed" for e in process._events(tmp_path))
    host.advance(expected_revision=revision)
    host.advance(expected_revision=revision)
    assert host.calls.count(host.review) == 1
    row = build_check(tmp_path)
    assert_lock(row["current"], lock_hash(tmp_path))
    if mutation == "targets":
        snap = json.loads(artifact(tmp_path, row, "snapshot.json").read_bytes())
        assert {t["project"] for t in snap["targets"]} == {"app/package.json", "app/nested/package.json"}
    if mutation != "plan":
        assert row["baseline"] == baseline
    else:
        assert host.calls.count("build") == 2
        prior, = [d for d in values(tmp_path, "dispatch") if d["task"] == "build" and d["plan_hash"] == digest]
        prior_id = process._hash(process._bytes(prior))
        assert [r["status"] for r in values(tmp_path, "task_result") if r["dispatch_id"] == prior_id] == ["done"]
    assert_history(tmp_path, host, row["dispatch_id"])


@pytest.mark.parametrize("first", ["build", "assemble"])
@pytest.mark.parametrize("failure", [None, "blocked", "unknown"])
def test_p7_parallel_writers_share_pre_dispatch_baseline(tmp_path, fixtures, policy, first, failure):
    start(tmp_path, fixtures, 2, both=True)
    original = lock_hash(tmp_path)
    barrier, written = Barrier(2), Event()
    calls = []

    def runner(req):
        key = req["task"]
        calls.append(key)
        rows = checks(tmp_path)
        assert len(rows) == 2
        assert {r["producer"]["task"] for r in rows} == {"assemble", "build"}
        assert len({r["baseline"]["source_sha256"] for r in rows}) == 1
        for row in rows:
            assert_lock(row["baseline"], original)
        if key == "publish":
            assert all(r["state"] == "passed" for r in rows)
            assert len({r["current"]["source_sha256"] for r in rows}) == 1
            for row in rows:
                snap = json.loads(artifact(tmp_path, row, "snapshot.json").read_bytes())
                target, = snap["targets"]
                assert sorted(c["name"] for c in target["components"]) == ["a", "b", "c"]
        else:
            barrier.wait(timeout=10)
            if key == first:
                package(tmp_path / "app", ("a", "b"))
                result = receipt(tmp_path, req)
                written.set()
                return result
            assert written.wait(10)
            package(tmp_path / "app", ("a", "b", "c"))
            if failure == "unknown":
                raise OSError("lost writer response")
            if failure == "blocked":
                return dict(dispatch_id=req["dispatch_id"], status="blocked",
                            reason="cannot verify output", evidence_refs=["verification/writer"])
        return receipt(tmp_path, req)

    outcome = process.advance(tmp_path, DAY, runner)
    assert sorted(calls[:2]) == ["assemble", "build"]
    if failure is None:
        assert calls[2:] == ["publish"]
        return
    executions = process.current(tmp_path)["executions"]
    failed, = [k for k, v in executions.items() if v["task"] != first]
    assert [v["status"] for v in executions.values() if v["task"] == first] == ["done"]
    if failure == "blocked":
        assert outcome["stop"] == "requirements_analysis"
        assert outcome["recovery"]["blocked_dispatches"] == [failed]
        assert executions[failed]["status"] == "blocked"
    else:
        assert outcome["stop"] == "reconciliation_required"
        assert outcome["dispatch_ids"] == [failed] and executions[failed]["status"] == "running"
    assert process.advance(tmp_path, DAY, runner)["stop"] == outcome["stop"]
    assert len(calls) == 2
    assert not any(d["task"] == "publish" for d in values(tmp_path, "dispatch"))


@pytest.mark.parametrize("fault", ["product", "skill_run", "work_item_id", "Quality Gate", "Closure Gate"])
@pytest.mark.parametrize("route", ["runner", "record", "reconcile"])
def test_p8_invalid_receipt_cannot_unlock_publish(tmp_path, fixtures, policy, fault, route):
    start(tmp_path, fixtures, 2)
    invalid = {}
    calls = []

    def runner(req):
        calls.append(req["task"])
        if req["task"] == "build":
            assert "public_skill_lock" not in req["work"]
            invalid.update(receipt(tmp_path, req, fault))
            if route == "runner":
                return invalid
            raise OSError("response unavailable")
        return receipt(tmp_path, req)

    outcome = process.advance(tmp_path, DAY, runner)
    assert invalid
    if route != "runner":
        assert outcome["stop"] == "reconciliation_required"
        with pytest.raises(schedule.ScheduleError):
            submit(tmp_path, route, invalid)
    else:
        assert outcome["stop"] == "requirements_analysis"
    process.advance(tmp_path, DAY, runner)
    assert "publish" not in calls and calls.count("build") == 1
    assert not any(row["state"] == "passed" for row in checks(tmp_path))
    assert process.current(tmp_path)["executions"][invalid["dispatch_id"]]["status"] != "done"


def passed_before_dispatch(root, fixtures, schema):
    digest = start(root, fixtures, schema)

    def change(req):
        if req["task"] == "build":
            package(root / "app", ("a", "b"))

    host = Host(root, schema, change)

    def passed(root, events):
        return any(row["state"] == "passed" for row in checks(root))

    with pytest.MonkeyPatch.context() as patch:
        stop_after_save(patch, passed)
        with pytest.raises(Interrupted):
            host.advance()
    assert build_check(root)["state"] == "passed"
    assert host.review not in host.calls
    assert not any(d["task"] == host.review for d in values(root, "dispatch"))
    return digest, host


@pytest.mark.parametrize("route", ["dispatch", "review", "receive"])
@pytest.mark.parametrize("stale", [False, True])
def test_p4_p5_direct_routes_require_current_evidence(tmp_path, fixtures, schema, policy, route, stale):
    digest, host = passed_before_dispatch(tmp_path, fixtures, schema)
    if route != "dispatch":
        host.advance()
        assert host.calls.count(host.review) == 1
        assert all(v["status"] == "done" for v in process.current(tmp_path)["executions"].values())
    if stale:
        (tmp_path / "app/main.ts").write_bytes(b"export const version = 5;")
        policy["state"] = "pending"
        reject_route(tmp_path, host, digest, route)
    else:
        route_gate(tmp_path, host, digest, route)
        if route == "dispatch":
            assert values(tmp_path, "dispatch")[-1]["task"] == host.review
        else:
            assert "acceptance" in process.current(tmp_path)["confirmed"]
            assert values(tmp_path, "review")[-1]["record_ref"] == "decisions/acceptance/2"


def test_p5_schedule_finish_alone_cannot_release_review(tmp_path, fixtures, policy):
    digest = start(tmp_path, fixtures, 1)
    master = process.current(tmp_path)
    doc = process._read(tmp_path / master["plan"]["detail_plans"][0]["source"])
    metadata = {key: doc["record"][key] for key in (
        "created_at", "reason", "requirement_xids", "evidence_refs", "decision_refs", "judgment", "approval")}
    snapshot = dict(as_of=DAY, tasks={
        "build": dict(actual_start=DAY, actual_finish=DAY, remaining=0, evidence_refs=["report/1"]),
        "assemble": dict(actual_start=None, actual_finish=None, remaining=2, evidence_refs=[])})
    schedule.save(tmp_path, doc["plan"], metadata, snapshot=snapshot)
    assert process.current(tmp_path)["groups"]["implementation"]["observations"]["build"] == "finished"
    host = Host(tmp_path, 1)
    assert host.advance()["stop"] == "dependency_check_required"
    assert not host.calls and not values(tmp_path, "dispatch")
    reject_route(tmp_path, host, digest, "dispatch")


@pytest.mark.parametrize("restriction", ["product", "hold", "weekend"])
def test_p8_pass_does_not_override_existing_restrictions(tmp_path, fixtures, policy, restriction):
    digest, host = passed_before_dispatch(tmp_path, fixtures, 2)
    day = DAY
    if restriction == "product":
        (tmp_path / "build").write_bytes(b"changed after verification")
    elif restriction == "hold":
        fixtures.review(tmp_path, digest, "acceptance", result="held", version="2")
    else:
        day = "2026-12-05"
    outcome = process.advance(tmp_path, day, host)
    assert "publish" not in host.calls
    assert host.calls.count("build") == host.calls.count("assemble") == 1
    if restriction == "product":
        assert outcome["stop"] == "requirements_analysis"
        failed, = outcome["results"]
        assert failed["status"] == "blocked" and "product version mismatch: build" in failed["reason"]
        assert outcome["recovery"]["blocked_dispatches"] == [failed["dispatch_id"]]
    else:
        assert outcome["stop"] == "no_eligible_task"
        publish, = [t for t in outcome["progress"]["tasks"] if t["task"] == "publish"]
        assert publish["status"] == "waiting"
        reason = ("Stakeholder hold at milestone acceptance." if restriction == "hold"
                  else "The run date is outside the task working calendar.")
        assert reason in publish["reasons"]
        assert not any(d["task"] == "publish" for d in values(tmp_path, "dispatch"))


def test_w06_pre_gate_approved_history_remains_readable(tmp_path, fixtures, schema):
    plan = fixtures.block_plan(tmp_path) if schema == 2 else fixtures.plan_fixture(tmp_path, chain=True)
    digest = process._hash(process._bytes(plan))
    approval = {"plan_hash": digest, "previous": None, "reason": "reviewed",
                "decisions": [{"id": "owner", "record_ref": "decisions/process"}]}
    events = [{"operation": "propose", "value": plan}, {"operation": "approve", "value": approval},
              {"operation": "review", "value": fixtures.confirmation(digest)["decision"]["record"]}]
    request = dict(ref("build"), plan_hash=digest, as_of=DAY)
    dispatch = process._hash(process._bytes(request))
    task, = [t for t in plan["work_groups"][0]["tasks"] if t["id"] == "build"]
    result = receipt(tmp_path, dict(request, dispatch_id=dispatch, work=task,
                                    stage="skill_run" if schema == 2 else "task"))
    events.extend([{"operation": "dispatch", "value": request}, {"operation": "task_result", "value": result}])
    process._save_events(tmp_path, events)
    before = (tmp_path / "process-history.json").read_bytes()
    assert process.current(tmp_path)["executions"][dispatch]["status"] == "done"
    assert process.status(tmp_path, DAY)["plan_hash"] == digest
    assert (tmp_path / "process-history.json").read_bytes() == before
    revised = deepcopy(plan)
    revised["goal"] = "Revised upgrade"
    assert process.record(tmp_path, "propose", revised)["plan_hash"] != digest
    assert process._events(tmp_path)[:len(events)] == events
