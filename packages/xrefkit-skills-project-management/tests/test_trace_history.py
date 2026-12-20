"""T16/T17/T20. Proposed v1 wire conventions for trace_history.rebuild.

Sources are scoped {kind, path, content: bytes} rows. Path is the explicit
source identity. Missing process refs use <identity>#events/<zero-based index>.
Withdrawals are scoped mapping decisions with status and source_ref.
"""
from copy import deepcopy
import builtins
import io
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from xrefkit import skillrun
from xrefkit_skills_project_management import (
    process, process_blocks, schedule, trace_history, trace_index,
)
from xrefkit_skills_project_management.schedule import _bytes, _hash
from .test_process import approve, block_plan, plan_fixture, review


SCOPE = dict(repository="repo", workspace="A", copy="main", project="example")
PREFIX = tuple(SCOPE.values())
DAY = "2026-12-03"
PROCESS, HISTORY = "process-history.json", "gantt-history.json"
RUN, ASK, PRODUCT = "receipt.md", "question.md", "output.txt"
PLAN = "execution/delivery"
M, I = (*PREFIX, "M"), (*PREFIX, "I")
META = ("created_at", "reason", "requirement_xids", "evidence_refs", "decision_refs",
        "judgment", "approval")


def markdown(run_id, work_id, skill):
    fields = dict(log_format="compact_v1", operating_contract_xid="B7A2C94F0E61",
                  run_id=run_id, date=DAY, skill_id=skill, work_item_id=work_id,
                  executor_context="isolated_subagent_required")
    lines = ["# Skill Run Log", "", *(f"- {k}: `{v}`" for k, v in fields.items()),
             "", "## Skill Load Gate", "", "- status: `opened_by_xrefkit_skill_run`"]
    for section in ("Execution Role", "Check Role", "Quality Gate", "Closure Gate", "Handoff"):
        lines.extend(["", f"## {section}", "", "- status: `done`"])
    if run_id == "R":
        lines.extend(["", "## Runtime Artifacts", skillrun._render_artifact_line(
            artifact_id="build", kind="output", status="done", role="executor",
            target=PRODUCT, item_id="work", note="synthetic")])
    return ("\n".join(lines) + "\n").encode()


def capture(root):
    history = schedule.read_history(root)
    paths = {PROCESS: "process", HISTORY: "schedule", RUN: "skill_run",
             ASK: "skill_run", PRODUCT: "product"}
    for entry in history["entries"]:
        paths[entry["source"]] = "detail"
        paths[entry["chart"]] = "chart"
    return [dict(SCOPE, kind=kind, path=path, content=(root / path).read_bytes())
            for path, kind in paths.items()]


def source(data, path):
    return next(row for row in data["sources"] if row["path"] == path)


def event_at(events, operation, index):
    event, = (row for row in events if row["operation"] == operation)
    assert events[index] is event
    return event


def key(step):
    return (*PREFIX, "Q", 1, step["plan_hash"], PLAN, step["revision"],
            step["revision_source"], "delivery", "build", "verify")


def publish(root, master, detail, metadata, previous=None):
    revision = schedule.save(root, detail, metadata)
    master["detail_plans"][0].update(source=revision["source"], plan_hash=revision["plan_hash"])
    digest = process.record(root, "propose", master)["plan_hash"]
    assert digest == _hash(_bytes(master))
    approve(root, digest, previous)
    return dict(SCOPE, request_id="Q", request_revision=1, plan_hash=digest,
                plan=PLAN, revision=revision["revision"], revision_source=revision["source"],
                detail_plan="delivery", task="build", step_id="verify")


@pytest.fixture
def native(tmp_path):
    seed = tmp_path / "seed"
    master = block_plan(seed)
    doc = process._read(seed / master["detail_plans"][0]["source"])
    metadata = {k: doc["record"][k] for k in META}
    detail = doc["plan"]
    detail["tasks"] = [t for t in detail["tasks"] if t["id"] == "build"]
    group = master["work_groups"][0]
    group["tasks"] = [t for t in group["tasks"] if t["id"] == "build"]
    task, = group["tasks"]
    master["execution_order"] = [[dict(detail_plan="delivery", task="build")]]
    root = tmp_path / "native"
    step = publish(root, master, detail, metadata)
    review(root, step["plan_hash"], "design")

    def runner(request):
        dispatch = request["dispatch_id"]
        log = markdown("R", dispatch, request["work"]["skill"])
        (root / RUN).write_bytes(log)
        (root / PRODUCT).write_bytes(b"synthetic")
        return dict(dispatch_id=dispatch, status="done", finished_on=DAY, evidence_refs=[RUN],
                    skill_run=dict(path=RUN, sha256=_hash(log)),
                    products={"build": dict(path=PRODUCT, sha256=_hash(b"synthetic"))})

    result, = process_blocks.advance(root, DAY, runner)["results"]
    assert result["status"] == "done" and result["finished_on"] == DAY
    assert result["evidence_refs"] == [RUN]
    assert set(result["skill_run"]) == set(result["products"]["build"]) == {"path", "sha256"}
    obs = dict(actual_start=DAY, actual_finish=DAY, remaining=0, evidence_refs=[RUN])
    schedule.save(root, detail, metadata, snapshot=dict(as_of=DAY, tasks={"build": obs}))
    history = schedule.read_history(root)
    revision, observation = history["entries"]
    assert revision["type"] == "revision" and revision["previous"] is None
    assert observation["type"] == "snapshot" and observation["previous"] == revision["source"]
    assert history["current"][PLAN] == observation["source"]
    assert history["approved"][PLAN] == revision["source"]
    assert revision["source"] == step["revision_source"]
    for entry in (revision, observation):
        assert {k: entry[k] for k in META} == metadata
        assert entry["plan_hash"] == _hash(_bytes(detail))
    events = process._events(root)
    assert process._read(root / PROCESS) == dict(schema_version=1, events=events)
    plans, current, _, executions = process._replay(events)
    assert plans[current] == master and master["schema_version"] == 2
    assert [e["operation"] for e in events] == [
        "propose", "approve", "review", "dependency_watch", "dispatch", "task_result"]
    assert event_at(events, "propose", 0)["value"] == master
    approval = event_at(events, "approve", 1)["value"]
    assert approval["plan_hash"] == current == step["plan_hash"]
    assert approval["previous"] is None and approval["decisions"] == [
        dict(id="owner", record_ref="decisions/process")]
    dispatch = event_at(events, "dispatch", -2)["value"]
    assert dispatch["confirmation_inputs"] == [events[2]["value"]]
    assert event_at(events, "task_result", -1)["value"] == result
    did = _hash(_bytes(dispatch))
    assert events[3]["value"] == dict(plan_hash=current, files={}, dispatches={
        did: dict(detail_plan="delivery", task="build")})
    assert result["dispatch_id"] == did and executions[did]["status"] == "done"
    process_blocks.validate_receipt(master, dispatch, result)
    process_blocks.verify_run(root, did, task, result)
    (root / ASK).write_bytes(markdown("A1", "question", "inquiry"))
    owners = [dict(step, mapping_id="M", relationship="execution", dispatch_id=did,
                   run_id="R", source_ref="ledger/M"),
              dict(SCOPE, mapping_id="I", relationship="inquiry", request_id="other",
                   request_revision=1, run_id="A1", source_ref="ledger/I")]
    return dict(version=1, scope=SCOPE.copy(), authorized_workspaces={"A"},
                sources=capture(root), steps=[step], mappings=owners, withdrawals=[],
                generation={"id": "g1", "sources": {"process": "synthetic"}})


def regenerate(data):
    fresh = deepcopy(data)
    for rows in ("sources", "steps", "mappings", "withdrawals"):
        fresh[rows].reverse()
    for row in fresh["sources"]:
        row["content"] = memoryview(row["content"]).tobytes()
    return trace_history.rebuild(**fresh)


def test_native_rebuild(native, tmp_path, monkeypatch):
    root = tmp_path / "native"
    assert capture(root) == native["sources"]
    check_native_rebuild(native, root, monkeypatch, (0, 1, 4, 5))


def test_pre_watch_native_rebuild(native, tmp_path, monkeypatch):
    root = tmp_path / "native"
    doc = json.loads(source(native, PROCESS)["content"])
    proposal, approval, review_event, watch, dispatch, result = doc["events"]
    assert watch["operation"] == "dependency_watch"
    doc["events"] = [proposal, approval, review_event, dispatch, result]
    historical = deepcopy(native)
    source(historical, PROCESS)["content"] = _bytes(doc)
    check_native_rebuild(historical, root, monkeypatch, (0, 1, 3, 4))
    assert capture(root) == native["sources"]


def check_native_rebuild(native, root, monkeypatch, indices):
    before = deepcopy(native)
    original = capture(root)
    spies = []

    def checked(reader, paths):
        def validate(*args, **kwargs):
            copy = Path(args[0] if args else kwargs["root"]).resolve()
            assert copy != root.resolve()
            for path in paths:
                assert (copy / path).read_bytes() == source(before, path)["content"]
            return reader(*args, **kwargs)
        return validate

    files = {"read_history": [row["path"] for row in native["sources"]
                              if row["kind"] in ("schedule", "detail", "chart")],
             "_events": [PROCESS], "verify_run": [RUN, PRODUCT]}
    with monkeypatch.context() as patch:
        for module, name in [(schedule, "read_history"), (process, "_events"), (process, "_replay"),
                             (process_blocks, "validate_receipt"), (process_blocks, "verify_run"),
                             (trace_index, "rebuild")]:
            real = getattr(module, name)
            spy = Mock(wraps=checked(real, files[name]) if name in files else real)
            patch.setattr(module, name, spy)
            if getattr(trace_history, name, None) is real:
                patch.setattr(trace_history, name, spy)
            spies.append(spy)
        snap = trace_history.rebuild(**native)
    for spy in spies:
        spy.assert_called()
    events = json.loads(source(before, PROCESS)["content"])["events"]
    assert any((call.args[0] if call.args else call.kwargs["events"]) == events
               for call in spies[2].call_args_list)
    assert native == before and capture(root) == original
    owner, inquiry = native["mappings"]
    records = {}
    for path, rid, skill, work in [(RUN, "R", "implementation_flow", owner["dispatch_id"]),
                                   (ASK, "A1", "inquiry", "question")]:
        body = source(native, path)["content"]
        assert skillrun._log_field(body.decode(), "run_id") == rid
        records[(*PREFIX, rid)] = dict(SCOPE, path=path, run_id=rid, skill_id=skill,
                                       work_item_id=work, closure="done", sha256=_hash(body))
    assert snap.records == records and snap.links == {M: owner, I: inquiry}
    step, = native["steps"]
    assert snap.coverage == {key(step): "confirmed"}
    assert snap.provenance == {
        M: {"ledger/M", RUN, step["revision_source"],
            *(f"{PROCESS}#events/{i}" for i in indices)},
        I: {"ledger/I", ASK},
    }
    assert snap.complete and not snap.reasons and snap.generation == before["generation"]
    again = regenerate(native)
    assert snap == again
    delta = trace_index.diff(snap, again)
    assert not (delta.added or delta.removed or delta.changed)
    for row, field in [(snap.links[M], "run_id"), (snap.records[(*PREFIX, "R")], "path"),
                       (snap.coverage, key(step)), (snap.generation["sources"], "process")]:
        with pytest.raises(TypeError):
            row[field] = "edited"
    owner.clear()
    step.clear()
    native["generation"]["sources"].clear()
    source(native, RUN).clear()
    assert snap == again and snap.generation == before["generation"]


def rejected(data, reason):
    snap = trace_history.rebuild(**data)
    assert not snap.complete and reason in snap.reasons
    assert snap.links == {I: data["mappings"][-1]} and M not in snap.provenance
    assert snap.coverage == {key(data["steps"][0]): "uncovered"}
    assert snap == regenerate(data)
    return snap


@pytest.mark.parametrize("case,reason", [
    ("projection", "invalid_process_history"), ("previous", "invalid_process_history"),
    ("watch", "invalid_process_history"),
    ("decision", "invalid_process_history"), ("receipt", "invalid_receipt"),
    ("finish", "invalid_process_history"), ("evidence", "missing_evidence"),
    ("order", "dispatch_id_mismatch"), ("duplicate", "duplicate_task_result"),
    ("dangling", "missing_task_result"), ("confirmation", "dispatch_id_mismatch"),
    ("mapping", "dispatch_id_mismatch"), ("missing", "missing_run_log"),
    ("conflict", "conflicting_run_logs"), ("duplicate_log", "duplicate_run_log"),
    ("pointer", "invalid_schedule_history"), ("chart", "invalid_schedule_history"),
    ("detail", "invalid_schedule_history"), ("product", "invalid_receipt"),
    ("hash", "invalid_receipt"), ("run_id", "run_id_mismatch"),
])
def test_reject_bad_history(native, case, reason):
    proc, sched = source(native, PROCESS), source(native, HISTORY)
    document, history = json.loads(proc["content"]), json.loads(sched["content"])
    events = document["events"]
    approval = event_at(events, "approve", 1)["value"]
    dispatch = event_at(events, "dispatch", -2)
    outcome = event_at(events, "task_result", -1)
    result = outcome["value"]
    log = source(native, RUN)
    if case == "projection":
        document = [dict(SCOPE, **event, source_ref="projection") for event in events]
    elif case == "previous":
        del approval["previous"]
    elif case == "watch":
        event_at(events, "dependency_watch", 3)["value"]["plan_hash"] = "0" * 64
    elif case == "decision":
        approval["decisions"][0]["id"] = "stranger"
    elif case == "receipt":
        result["skill_run"]["run_id"] = "R"
    elif case == "finish":
        del result["finished_on"]
    elif case == "evidence":
        result["evidence_refs"] = []
    elif case == "order":
        events[-2:] = [outcome, dispatch]
    elif case == "duplicate":
        events.append(outcome)
    elif case == "dangling":
        events.pop()
    elif case == "confirmation":
        dispatch["value"]["confirmation_inputs"].clear()
    elif case == "mapping":
        native["mappings"][0]["dispatch_id"] = "0" * 64
    elif case == "run_id":
        native["mappings"][0]["run_id"] = "invented"
    elif case == "missing":
        native["sources"].remove(log)
    elif case == "conflict":
        native["sources"].append(dict(log, path="other.md", content=log["content"] + b"\n"))
    elif case == "duplicate_log":
        native["sources"].append(log.copy())
    elif case == "pointer":
        history["approved"][PLAN] = history["current"][PLAN]
    elif case in ("chart", "detail"):
        entry = history["entries"][0]
        source(native, entry["chart" if case == "chart" else "source"])["content"] += b" "
    elif case == "product":
        source(native, PRODUCT)["content"] += b" "
    elif case == "hash":
        log["content"] += b"\n"
    proc["content"], sched["content"] = _bytes(document), _bytes(history)
    rejected(native, reason)


@pytest.mark.parametrize("old,new", [
    ("work_item_id: `{did}`", "work_item_id: `other`"),
    ("skill_id: `implementation_flow`", "skill_id: `other`"),
    ("isolated_subagent_required", "inline"),
    ("## Quality Gate\n\n- status: `done`", "## Quality Gate\n\n- status: `pending`"),
    ("target=`output.txt`", "target=`wrong.txt`"),
])
def test_rehashed_semantic_forgery(native, old, new):
    log, proc = source(native, RUN), source(native, PROCESS)
    doc = json.loads(proc["content"])
    result = event_at(doc["events"], "task_result", -1)["value"]
    needle = old.format(did=result["dispatch_id"]).encode()
    assert log["content"].count(needle) == 1
    log["content"] = log["content"].replace(needle, new.encode())
    result["skill_run"]["sha256"] = _hash(log["content"])
    proc["content"] = _bytes(doc)
    rejected(native, "invalid_receipt")


def test_legacy_log_without_identity_cannot_borrow_mapping_id(native):
    log, proc = source(native, RUN), source(native, PROCESS)
    doc = json.loads(proc["content"])
    body = log["content"].decode().splitlines()
    log["content"] = ("\n".join(line for line in body if not line.startswith(
        ("- log_format:", "- operating_contract_xid:", "- run_id:"))) + "\n").encode()
    result = event_at(doc["events"], "task_result", -1)["value"]
    result["skill_run"]["sha256"] = _hash(log["content"])
    proc["content"] = _bytes(doc)
    rejected(native, "missing_run_id")


def test_legacy_master_has_no_block_receipt(native, tmp_path):
    root = tmp_path / "legacy"
    plan = plan_fixture(root)
    digest = process.record(root, "propose", plan)["plan_hash"]
    approve(root, digest)
    review(root, digest, "design")
    dispatch = dict(plan_hash=digest, detail_plan="delivery", task="build", as_of=DAY)
    did = _hash(_bytes(dispatch))
    process.record(root, "dispatch", dispatch)
    process.record(root, "task_result", dict(dispatch_id=did, status="done",
                                            finished_on=DAY, evidence_refs=[RUN]))
    assert process._replay(process._events(root))[3][did]["status"] == "done"
    for path in (ASK, PRODUCT):
        (root / path).write_bytes(source(native, path)["content"])
    (root / RUN).write_bytes(markdown("R", did, "implementation_flow"))
    native["sources"] = capture(root)
    native["steps"][0]["plan_hash"] = digest
    native["mappings"][0].update(plan_hash=digest, dispatch_id=did)
    rejected(native, "unsupported_master_version")


@pytest.mark.parametrize("status", ["withdrawn", "revoked"])
def test_loss_of_evidence(native, status):
    before = trace_history.rebuild(**native)
    native["withdrawals"].append(dict(SCOPE, mapping_id="M", status=status,
                                      source_ref="decisions/remove"))
    after = rejected(native, status + "_evidence")
    delta = trace_index.diff(before, after)
    assert delta.removed["link", M] == native["mappings"][0]
    assert delta.changed["coverage", key(native["steps"][0])] == ("confirmed", "uncovered")


def test_reapproval(native, tmp_path):
    root = tmp_path / "native"
    master = event_at(process._events(root), "propose", 0)["value"]
    first = native["steps"][0]
    detail = process._read(root / first["revision_source"])["plan"]
    detail["tasks"][0]["duration"] += 1
    revision = schedule.read_history(root)["entries"][0]
    metadata = {k: revision[k] for k in META}
    metadata["approval"]["record_ref"] = "decisions/detail/2"
    second = publish(root, master, detail, metadata, first["plan_hash"])
    native["steps"].append(second)
    native["sources"] = capture(root)
    snap = trace_history.rebuild(**native)
    assert snap.links[M] == native["mappings"][0]
    assert snap.coverage == {key(first): "confirmed", key(second): "uncovered"}
    assert not snap.complete and not snap.reasons and snap == regenerate(native)


def test_same_ids_in_distinct_copies(native):
    original = trace_history.rebuild(**native)
    for row in [native["scope"], *native["sources"], *native["steps"], *native["mappings"]]:
        row["copy"] = "fork"
    fork = trace_history.rebuild(**native)
    assert original.complete and fork.complete
    for name in ("records", "links", "coverage", "provenance"):
        old, new = getattr(original, name), getattr(fork, name)
        assert set(new) == {(*k[:2], "fork", *k[3:]) for k in old}
    native["sources"].remove(source(native, RUN))
    missing = trace_history.rebuild(**native)
    assert "missing_run_log" in missing.reasons and not missing.complete
    assert set(missing.coverage.values()) == {"uncovered"}
    assert set(missing.links) == {("repo", "A", "fork", "example", "I")}


class Unreadable(dict):
    def __getitem__(self, name):
        if name == "content":
            pytest.fail("read before authorization")
        return super().__getitem__(name)

    def get(self, name, default=None):
        return self[name] if name in self else default


@pytest.mark.parametrize("case,reason", [
    ("absent", "missing_version"), (True, "unsupported_version"), (2, "unsupported_version"),
    ("denied", "inaccessible_workspace"), ("repository", "scope_mismatch"),
    ("workspace", "scope_mismatch"), ("copy", "scope_mismatch"), ("project", "scope_mismatch"),
])
def test_preflight(native, monkeypatch, case, reason):
    if case == "absent":
        del native["version"]
    elif case == "denied":
        native["authorized_workspaces"].clear()
    elif case in SCOPE:
        native["scope"][case] = "private"
        native["authorized_workspaces"].add("private")
    else:
        native["version"] = case
    native["sources"] = [Unreadable(row, path="private/" + row["path"]) for row in native["sources"]]
    for module, name in [(process, "_events"), (schedule, "read_history"),
                         (process_blocks, "verify_run")]:
        monkeypatch.setattr(module, name, lambda *a, **kw: pytest.fail("premature validation"))
    snap = trace_history.rebuild(**native)
    assert snap.reasons == {reason} and not snap.complete
    assert not (snap.records or snap.links or snap.provenance or snap.coverage)
    assert "private" not in repr(snap) and "implementation_flow" not in repr(snap)


@pytest.mark.parametrize("case", ["missing", "traversal", "absolute", "denied", "foreign"])
def test_no_ambient_dependencies(native, tmp_path, monkeypatch, case):
    root = tmp_path / "native"
    monkeypatch.chdir(root)  # The omitted file actually exists and matches the receipt.
    log = source(native, RUN)
    reason = "missing_run_log"
    if case == "missing":
        native["sources"].remove(log)
    elif case in ("denied", "foreign"):
        reason = "inaccessible_workspace" if case == "denied" else "scope_mismatch"
        log["workspace" if case == "denied" else "copy"] = "private"
        native["sources"][native["sources"].index(log)] = Unreadable(log, content=b"private-body")
    else:
        reason = "unsafe_path"
        proc = source(native, PROCESS)
        doc = json.loads(proc["content"])
        path = "../private.md" if case == "traversal" else str(tmp_path / "private.md")
        result = event_at(doc["events"], "task_result", -1)["value"]
        result["skill_run"]["path"] = path
        proc["content"] = _bytes(doc)
        log["path"] = path

    def forbid(*args, **kwargs):
        pytest.fail("discovered files outside the manifest")

    def guarded(original):
        def opened(file, *args, **kwargs):
            if not isinstance(file, int):
                path = Path(file)
                assert not path.resolve().is_relative_to(root) and path.name != "private.md"
            return original(file, *args, **kwargs)
        return opened

    with monkeypatch.context() as guard:
        for module in (io, builtins):
            guard.setattr(module, "open", guarded(module.open))
        guard.setattr(Path, "glob", forbid)
        guard.setattr(Path, "rglob", forbid)
        guard.setattr(Path, "iterdir", forbid)
        snap = trace_history.rebuild(**native)
    assert reason in snap.reasons and not snap.complete and "private" not in repr(snap)
    assert M not in snap.links and M not in snap.provenance
    assert "confirmed" not in snap.coverage.values()
    assert snap.links[I] == native["mappings"][-1]
