"""Brownfield owns stage rationale up to the serialized PM handoff."""

import ast
import importlib.util
import inspect
import json
import re
import sys
from copy import deepcopy
from types import SimpleNamespace

import pytest
import test_pm_domain_runner as domain
from test_pm_quality_plan import (
    DOMAINS, DOSSIER, NEED, advance, approve, assert_report, assert_stopped,
    case, digest, events, forbidden, gates, inputs, metadata, pin, process, publication,
    quality, receipt, reply, repo, runner, startup, task_runner, tree, understanding,
    validate_understanding,
)

from integration.brownfield_project_management import quality_plan as brownfield


A, B, C, D = DOMAINS["migration"][1]
E = "final_summary"
PARENTS = {A: [], B: [A], C: [A], D: [B, C], E: [D]}
SCOPES = {"all": [], "target": [E], "left": [B], "right": [C], "both": [B, C]}
APPLIES = {
    A: ("all", "target"),
    B: ("all", "target", "left", "both"),
    C: ("all", "target", "right", "both"),
    D: tuple(SCOPES),
    E: tuple(SCOPES),
}


def branching(publication, repo, monkeypatch, *, final):
    # Preserve the real four migration routes for dispatch. Planning alone
    # also exercises inheritance one step beyond the join.
    mapping = DOMAINS["migration"][1].copy()
    if final == E:
        mapping[E] = "summarize"

    def learn(domain, rows):
        for row in rows:
            row["depends"] = PARENTS[row["id"]].copy()
        return original(domain=domain, rows=rows)

    original = domain.learn
    with monkeypatch.context() as patch:
        patch.setattr(domain, "learn", learn)
        plan = domain.publish(publication, "migration", mapping=mapping)
    assert plan["target"] == final
    snapshot = understanding(plan)
    snapshot["evidence_refs"] = ["audit/full-snapshot-only"]
    snapshot["knowledge_requirements"][0]["decision_refs"] = ["decisions/exports"]
    for section in ("confirmations", "approach"):
        template, = snapshot[section]
        rows = []
        for scope, ids in SCOPES.items():
            marker = f"{section}_{scope}"
            rows.append(dict(deepcopy(template), id=marker, text=f"Apply {marker}",
                             reason=f"Reason for {marker}", evidence_refs=[f"exports/{marker}"],
                             decision_refs=[f"decisions/{marker}"],
                             affected_task_ids=[final] if scope == "target" else ids.copy()))
        snapshot[section] = rows
    return SimpleNamespace(root=publication[0], repo=repo, domain="migration", plan=plan,
                           need=NEED.copy(), snapshot=snapshot, materials=DOSSIER)


def build(b):
    return brownfield.build(b.root, b.domain, b.plan["revision"], b.need, b.snapshot, b.materials)


def test_planning_boundary(monkeypatch):
    assert runner.quality_plan is brownfield.quality_plan
    assert inspect.getmodule(runner.quality_plan) is brownfield
    # Reload the planner itself even when the base suite already imported it.
    with monkeypatch.context() as patch:
        patch.setitem(sys.modules, "xrefkit_skills_brownfield.understanding", None)
        spec = importlib.util.spec_from_file_location("tools._offline_planner", brownfield.__file__)
        spec.loader.exec_module(importlib.util.module_from_spec(spec))

    # PM may use requirement XIDs for headers, but must not interpret scope
    # or assemble the rationale from the underlying understanding.
    literals = {n.value for n in ast.walk(ast.parse(inspect.getsource(runner)))
                if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    assert literals.isdisjoint({"affected_task_ids", "confirmations", "approach",
                                "knowledge_requirements", "lineage"})


def test_sealed_stages_before_selection(publication, repo, monkeypatch):
    b = branching(publication, repo, monkeypatch, final=E)
    snapshot = validate_understanding(deepcopy(b.snapshot))
    before = tree(b.root)
    monkeypatch.setattr(runner, "select_methods", forbidden)
    monkeypatch.setattr(runner, "bind", forbidden)
    base = quality(b)
    q = build(b)
    assert tree(b.root) == before
    assert q == dict(base, stages=q["stages"], digest=digest(q))
    assert q["plan"] == b.plan
    assert q["context"] == dict(request=NEED, snapshot=snapshot, domain=b.domain,
                                revision=b.plan["revision"], target=E)
    assert q["stages"].keys() == PARENTS.keys() == q["goals"].keys()
    order = [node["id"] for node in b.plan["outputs"]]
    ancestors = {A: [], B: [A], C: [A], D: order[:3], E: order[:4]}
    for node in b.plan["outputs"]:
        key = node["id"]
        scoped = {}
        for section in ("confirmations", "approach"):
            by_id = {row["id"]: row for row in snapshot[section]}
            scoped[section] = [by_id[f"{section}_{scope}"] for scope in APPLIES[key]]
        assert q["stages"][key] == dict(
            request=NEED, background=snapshot["reason"], target=E, output=key,
            purpose=node["purpose"], sources=node["evidence"], goals=base["goals"][key],
            depends=PARENTS[key], lineage=ancestors[key], requirements=snapshot["requirements"],
            knowledge_requirements=snapshot["knowledge_requirements"], **scoped)


@pytest.mark.parametrize("section", ["confirmations", "approach"])
def test_final_scope_does_not_hide_unknown_output(publication, repo, monkeypatch, section):
    b = branching(publication, repo, monkeypatch, final=E)
    b.snapshot[section][1]["affected_task_ids"] = [E, "unknown_output"]
    before = tree(b.root)
    with pytest.raises(ValueError, match="(?i)unknown_output|affected|unknown.*task") as error:
        build(b)
    assert re.search(r"owner\s*[:= ]\s*\S+|steward", str(error.value), re.I)
    assert tree(b.root) == before


@pytest.fixture
def staged(publication, repo, monkeypatch):
    b = branching(publication, repo, monkeypatch, final=D)
    b.q = json.loads(json.dumps(build(b)))
    return b


def select(b, q):
    return runner.select_methods(b.root, b.repo, deepcopy(q), q["digest"])


def test_selection_verifies_serialized_stages_in_brownfield(staged):
    b = staged
    # Observe calls even through imported aliases, without prescribing a
    # private verifier name or requiring a second public API.
    calls = []

    def observe(frame, event, arg):
        if event == "call" and frame.f_code is validate_understanding.__code__:
            caller = frame.f_back
            while caller and caller.f_globals is not vars(runner):
                if caller.f_globals is vars(brownfield):
                    calls.append(caller.f_code.co_name)
                    break
                caller = caller.f_back

    before = tree(b.root)
    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        binding = select(b, b.q)
    finally:
        sys.setprofile(previous)
    assert calls
    assert binding["quality"] == b.q
    assert binding["digest"] == digest(binding)
    assert tree(b.root) == before


@pytest.mark.parametrize("change", ["missing", "extra", "lineage", "rationale", "confirmation", "goals"])
def test_resealed_stage_forgery(staged, change):
    q = deepcopy(staged.q)
    stages = q["stages"]
    if change == "missing":
        del stages[B]
    elif change == "extra":
        stages[E] = dict(stages[D], output=E)
    elif change == "lineage":
        stages[C]["lineage"].append(B)
    elif change == "confirmation":
        right, = (row for row in stages[C]["confirmations"] if row["id"] == "confirmations_right")
        stages[B]["confirmations"].append(deepcopy(right))
    elif change == "rationale":
        stages[B]["approach"][0]["reason"] = "Unrecorded exception"
    else:
        stages[D]["goals"]["identity"] = "Accept any header"
    q["digest"] = digest(q)
    before = tree(staged.root)
    with pytest.raises(ValueError):
        select(staged, q)
    assert tree(staged.root) == before


@pytest.fixture
def ready(staged, metadata, gates):
    staged.binding = select(staged, staged.q)
    approve(staged, metadata)
    return staged


def test_workers_receive_only_their_stored_context(ready):
    b = ready
    calls = {}

    def invoke(role, payload):
        key = payload["definition"]["id"]
        assert (key, role) not in calls
        calls[key, role] = deepcopy(payload)
        return reply(role, payload)

    advance(b, invoke)
    stages = b.q["stages"]
    assert calls.keys() == {(key, role) for key in stages for role in ("create", "review")}
    assert b.binding["quality"]["context"]["snapshot"] == validate_understanding(b.snapshot)
    for (key, role), payload in calls.items():
        assert payload["context"] == payload["stage_context"] == stages[key]
        serialized = json.dumps(payload)
        assert "audit/full-snapshot-only" not in serialized
        assert "brownfield.understanding/v1" not in serialized
        for scope in SCOPES.keys() - set(APPLIES[key]):
            for section in ("confirmations", "approach"):
                assert f"{section}_{scope}" not in serialized

    results = events(b.root, "task_result")
    assert len(results) == len(stages)
    for result in results:
        _, record = receipt(b.root, result)
        key = record["task"]
        review = calls[key, "review"]
        assert record["binding"] == b.binding["digest"]
        assert_report(b, result, key, review["content"].splitlines()[0],
                      review["prior"], reply("review", review))
    advance(b, forbidden)


def test_stage_context_does_not_bypass_independent_review(ready):
    calls = []

    def invoke(role, payload):
        answer = reply(role, payload)
        if role == "review":
            next(iter(answer["checks"].values()))["verdict"] = "fail"
        calls.append((role, deepcopy(answer)))
        return answer

    advance(ready, invoke)
    assert [role for role, _ in calls] == ["create", "review"]
    assert_stopped(ready, calls)


def test_replayed_quality_report_from_another_valid_stage_plan(inputs, metadata, gates, monkeypatch):
    # Use the linear fixture so a blocked predecessor has no independent sibling.
    b = inputs
    old = deepcopy(build(b))
    b.snapshot["confirmations"][0]["reason"] = "Reconfirmed after export audit"
    b.q = build(b)
    assert old["plan"] == b.q["plan"] and old["goals"] == b.q["goals"]
    assert old["stages"][A] != b.q["stages"][A]
    assert old["digest"] != b.q["digest"]
    b.binding = select(b, b.q)
    approve(b, metadata)
    record = process.record
    calls = []

    def invoke(role, payload):
        answer = reply(role, payload)
        calls.append((role, deepcopy(answer)))
        return answer

    def replay(root, operation, value, **kwargs):
        if operation == "task_result" and value["status"] == "done" and len(calls) == 2:
            # Keep both enclosing file hashes valid so only the wrong
            # quality digest distinguishes this report from a current one.
            path, accepted = receipt(root, value)
            report = path.with_name("quality.json")
            data = json.loads(report.read_bytes())
            assert data["quality_digest"] == b.q["digest"]
            data["quality_digest"] = old["digest"]
            report.write_bytes(task_runner._encode(data).encode())
            accepted["quality"]["sha256"] = pin(report)
            path.write_bytes(task_runner._encode(accepted).encode())
            value = dict(value, evidence_refs=[path.relative_to(root).as_posix() + "@sha256:" + pin(path)])
        return record(root, operation, value, **kwargs)

    monkeypatch.setattr(process, "record", replay)
    advance(b, invoke)
    assert [role for role, _ in calls] == ["create", "review"]
    assert_stopped(b, calls, completed=1)
