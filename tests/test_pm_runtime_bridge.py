"""Exercise PM's real dispatch journal, validators and replay with a scripted controller."""
from contextlib import nullcontext
import hashlib
import json
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

from xrefkit.skillrun import _render_artifact_line
from xrefkit_skills_project_management import confirmation_interpreter, process, schedule, task_runner
from xrefkit_skills_project_management.runtime_bridge import PMBridge


DAY = "2026-12-03"


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("XREFKIT_PM_OPEN_PROGRESS", "0")
    # Reuse the reviewed schedules without relying on tests being a package.
    fixtures = runpy.run_path(str(Path(__file__).resolve().parents[1] / "packages" / "xrefkit-skills-project-management" / "tests" / "test_process.py"))

    def create(version):
        plan = fixtures["block_plan" if version == 2 else "plan_fixture"](tmp_path)
        revision = process.record(tmp_path, "propose", plan)["plan_hash"]
        fixtures["approve"](tmp_path, revision)
        fixtures["review"](tmp_path, revision, "design")
        return tmp_path

    return create


def receipt(root, request):
    dispatch = request["dispatch_id"]
    done = dict(dispatch_id=dispatch, status="done", evidence_refs=["verification/1"], finished_on=DAY)
    if request.get("stage") != "skill_run":
        return done

    def save(name, data):
        (root / name).write_bytes(data)
        return dict(path=name, sha256=hashlib.sha256(data).hexdigest())

    task = request["work"]
    product, = task["outputs"]
    log = ["# Skill Run Log", f"- skill_id: `{task['skill']}`",
           f"- work_item_id: `{dispatch}`", "- executor_context: `isolated_subagent_required`",
           "## Skill Load Gate", "", "- status: `opened_by_xrefkit_skill_run`"]
    for section in ("Execution Role", "Check Role", "Quality Gate", "Closure Gate", "Handoff"):
        log.extend(["", f"## {section}", "", "- status: `done`"])
    log.extend(["", "## Runtime Artifacts", _render_artifact_line(
        artifact_id=product, kind="output", status="done", role="executor",
        target=product, item_id="work", note="fixture")])
    run = save(dispatch + ".md", ("\n".join(log) + "\n").encode())
    return done | dict(skill_run=run, evidence_refs=[run["path"]], products={product: save(product, b"ok")})


class Saved:
    """A synchronous submit can finish immediately. Unknown requires lookup."""
    def __init__(self):
        self.status = "absent"
        self.on_submit = "succeeded"
        self.trace = []
        self.hold = None
        self.answer = None
        self.submissions = []
        self.online = True
        self.continuations = []
        self.remaining_unknown = 2

    def get_status(self, key):
        self.trace.append(("get", key[1]))
        if not self.online:
            raise OSError("offline")
        return dict(status=self.status, execution_id="E1" if self.status != "absent" else None,
                    generation="g1", result=self.answer if self.status in ("succeeded", "blocked") else None)

    def submit(self, request):
        self.trace.append(("submit", request["dispatch_id"]))
        self.submissions.append(request)
        if self.status == "absent":
            self.status = self.on_submit
        return self.get_status([request["case_id"], request["dispatch_id"]])

    def reconcile(self, key):
        self.trace.append(("reconcile", key[1]))
        if self.status == "pending":
            self.continuations.append(("E1", key[1]))
            self.status = "unknown"
        if self.status == "unknown":
            if self.remaining_unknown:
                self.remaining_unknown -= 1
            else:
                self.status = "succeeded"
        return self.get_status(key)

    def check_acceptance(self, key):
        self.trace.append(("accept", key[1]))
        return dict(status="held" if self.hold else "eligible", reasons=[self.hold] if self.hold else [])


def history(root, dispatch, operation):
    events = json.loads((root / "process-history.json").read_text(encoding="utf-8"))["events"]
    return [e["value"] for e in events if e["operation"] == operation
            and e["value"].get("dispatch_id") == dispatch]


def claim(root, control, cut):
    bridge = PMBridge(control, root)
    selected = []

    def runner(req):
        # The v2 plan also schedules assemble. Keep its independent claim outstanding.
        if req["task"] != "build":
            raise OSError("separate worker")
        did = req["dispatch_id"]
        selected.append(did)
        assert process.current(root)["executions"][did]["status"] == "running"
        control.answer = receipt(root, req)
        if cut == "dispatch":
            raise OSError("before registration")
        if cut in ("unknown", "pending", "stopped", "blocked"):
            control.on_submit = cut
        if cut == "blocked":
            control.answer = dict(dispatch_id=did, status="blocked", evidence_refs=["proof"], reason="missing input")
        if cut in ("unknown", "pending", "stopped") or control.hold:
            with pytest.raises(OSError):
                bridge.runner(req)
            raise OSError("outcome uncertain")
        result = bridge.runner(req)
        if cut == "saved":
            assert result == control.answer
            raise OSError("reply lost")
        return result

    outcome = process.advance(root, DAY, runner)
    did, = selected
    if cut not in ("written", "blocked"):
        assert outcome["stop"] == "reconciliation_required"
        assert len(history(root, did, "dispatch_issue")) == 1
        assert not history(root, did, "task_result")
    return did


@pytest.mark.parametrize("version", [1, 2])
@pytest.mark.parametrize("cut", ["dispatch", "pending", "unknown", "saved", "written"])
def test_T01_recover(project, version, cut, monkeypatch):
    root = project(version)
    control = Saved()
    did = claim(root, control, cut)
    monkeypatch.setenv("CODEX_THREAD_ID", "replacement")
    control.trace.clear()
    if cut == "dispatch":
        control.online = False
        with pytest.raises(OSError):
            PMBridge(control, root).recover(did)
        assert not control.submissions
        control.online = True
        control.trace.clear()
    if cut in ("unknown", "pending"):
        for _ in range(2):
            PMBridge(control, root).recover(did)
            assert process.advance(root, DAY, pytest.fail)["stop"] == "reconciliation_required"
            assert not history(root, did, "task_result")
        assert control.trace.count(("reconcile", did)) == 2
        assert control.status == "unknown"
    for _ in range(2):
        PMBridge(control, root).recover(did)
    assert control.continuations == ([("E1", did)] if cut == "pending" else [])
    if cut in ("unknown", "pending"):
        assert control.trace.count(("reconcile", did)) == 3
    if cut != "written":
        assert control.trace[0] == ("get", did)
        assert ("accept", did) in control.trace
    assert [r["dispatch_id"] for r in control.submissions] == [did]
    assert history(root, did, "task_result") == [control.answer]
    assert process.current(root)["executions"][did]["status"] == "done"


@pytest.mark.parametrize("version", [1, 2])
def test_T01_confirmed_block(project, version):
    root = project(version)
    control = Saved()
    did = claim(root, control, "blocked")
    assert history(root, did, "task_result") == [control.answer]
    assert process.current(root)["executions"][did]["reason"] == "missing input"


def test_T08_revoked_result(project):
    root = project(1)
    control = Saved()
    did = claim(root, control, "unknown")
    control.status = "succeeded"
    control.hold = "revoked"
    PMBridge(control, root).recover(did)
    assert ("accept", did) in control.trace
    assert not history(root, did, "task_result")
    assert process.current(root)["executions"][did]["status"] == "running"


@pytest.mark.parametrize("reason", ["missing_B", "publication", "invalidated_Y"],
                         ids=["T11-collection", "T12-publication", "T18-invalidation"])
def test_T11_T12_T18_recheck(project, reason):
    root = project(2)
    control = Saved()
    control.hold = reason
    did = claim(root, control, "held")
    PMBridge(control, root).recover(did)
    assert control.trace.count(("accept", did)) >= 2
    assert not history(root, did, "task_result")
    control.hold = None
    PMBridge(control, root).recover(did)
    assert history(root, did, "task_result") == [control.answer]
    assert len(control.submissions) == 1


@pytest.mark.parametrize("publication", [False, True])
def test_T01_T12_reject_changed_product(project, publication):
    root = project(2)
    control = Saved()
    control.hold = "publication" if publication else "collection"
    did = claim(root, control, "held")
    control.hold = None
    (root / "build").write_bytes(b"changed after review")
    with pytest.raises(schedule.ScheduleError, match="product version mismatch: build"):
        PMBridge(control, root).recover(did)
    assert not history(root, did, "task_result")


STAGES = ("create", "review", "planning", "confirmation")


@pytest.mark.parametrize("refused", [None, *STAGES])
def test_T04_all_prompt_boundaries(tmp_path, monkeypatch, refused):
    """bind scopes existing PM prompt entry points to a dispatch for this worker."""
    from xrefkit import responses

    monkeypatch.setattr(responses, "respond", lambda *a, **kw: pytest.fail("Unexpected API fallback"))
    calls = []
    subprocess_entries = []
    replies = iter([dict(status="done", content="report"), dict(status="pass", reason="checked"),
                    dict(status="ready"), dict(status="analyzed", items=[])])
    control = Saved()
    dispatch = "a" * 64

    def reserve(key, call):
        assert key == ["C1", dispatch]
        calls.append(("reserve", call["stage"], call["call_id"]))
        if call["stage"] == refused:
            return dict(status="denied", reasons=["budget_exceeded"])
        return dict(status="allowed", generation="g1")

    def start(cid, gen):
        assert gen == "g1" and calls[-1][2] == cid
        calls.append(("start", calls[-1][1], cid))
        return dict(status="running", external_id="ext-" + cid)

    def record(cid, gen, result):
        assert calls[-1] == ("model", calls[-1][1], cid)
        calls.append(("result", calls[-1][1], cid))
        return dict(status="succeeded")

    def model(argv, **kwargs):
        subprocess_entries.append(argv)
        assert calls[-1][0] == "start"
        calls.append(("model", *calls[-1][1:]))
        answer = json.dumps(next(replies))
        if calls[-1][1] in ("planning", "confirmation"):
            Path(argv[argv.index("--output-last-message") + 1]).write_bytes(answer.encode())
            return subprocess.CompletedProcess(argv, 0)
        assert Path(argv[0]) == Path(sys.executable).resolve()
        assert "--json" in argv
        Path(argv[argv.index("-o") + 1]).write_bytes(answer.encode())
        events = [
            dict(type="thread.started", thread_id="12345678-1234-4321-8765-123456789abc"),
            dict(type="turn.started"),
            dict(type="item.completed", item=dict(type="agent_message", text=answer)),
            dict(type="turn.completed", usage=dict(input_tokens=12, output_tokens=3)),
        ]
        stream = "".join(json.dumps(event) + "\n" for event in events)
        return subprocess.CompletedProcess(argv, 0, stream.encode(), b"")

    control.reserve, control.start, control.record_result = reserve, start, record
    monkeypatch.setenv("XREFKIT_PM_CODEX_EXE", sys.executable)
    monkeypatch.setattr(confirmation_interpreter.shutil, "which", lambda _: "offline")
    monkeypatch.setattr(confirmation_interpreter.subprocess, "run", model)
    outcome = pytest.raises(OSError) if refused else nullcontext()
    with PMBridge(control, tmp_path).bind(["C1", dispatch]), outcome:
        result = task_runner.run(tmp_path, "codex", dict(dispatch_id=dispatch, as_of=DAY))
        assert result["status"] == "done"
        confirmation_interpreter.analyze_project({"stage": "planning"})
        confirmation_interpreter.interpret(dict(
            current=None, submission={"text": "confirmed"},
            confirmation_contract={"method": "Use approved routes only."}))
    completed = STAGES[:STAGES.index(refused)] if refused else STAGES
    assert len(subprocess_entries) == len(completed)
    assert [stage for kind, stage, _ in calls if kind == "model"] == list(completed)
    assert [(kind, stage) for kind, stage, _ in calls] == [
        (kind, stage) for stage in completed
        for kind in ("reserve", "start", "model", "result")
    ] + ([("reserve", refused)] if refused else [])
    assert len({cid for _, _, cid in calls}) == len(completed) + int(bool(refused))
