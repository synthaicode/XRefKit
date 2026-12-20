"""Offline trace contract for T16, T17 and T20.

All keys start with (repository, workspace, copy, project). Records use run
IDs, links use mapping IDs, and coverage uses revision-specific step keys.
Bad joins return reasons. Writes to frozen mappings raise TypeError.
"""

from copy import deepcopy
from hashlib import sha256
import json

import pytest

from xrefkit_skills_project_management.trace_index import diff, rebuild


SCOPE = dict(repository="repo", workspace="A", copy="main", project="orders")
A = ("repo", "A", "main", "orders")
PLAN = "execution/delivery"
PATH = "work/build.md"
DAY = "2026-12-03"
GENERATION = {"id": "g7", "sources": {"process": "commit-7"}}


def digest(value):
    wire = json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    return sha256(wire.encode()).hexdigest()


def revision(number, previous=None):
    source = f"{PLAN}/plan-r{number:03d}.json"
    task = dict(id="build", duration=number)
    detail = dict(kind="execution", plan_id="delivery", tasks=[task])
    entry = dict(**SCOPE, type="revision", plan=PLAN, revision=number,
                 source=source, plan_hash=digest(detail),
                 approval=dict(status="approved", actor="owner",
                               record_ref=f"decisions/detail/{number}"))
    proposal = dict(schema_version=2, detail_plans=[
        dict(id="delivery", source=source, plan_hash=entry["plan_hash"])
    ], work_groups=[dict(id="release", detail_plan="delivery", tasks=[dict(id="build")])])
    approval = dict(plan_hash=digest(proposal), previous=previous, reason="reviewed",
                    decisions=[dict(id="owner", record_ref=f"decisions/master/{number}")])
    events = [dict(**SCOPE, operation=op, value=value, source_ref=f"process/{number}/{op}")
              for op, value in (("propose", proposal), ("approve", approval))]
    step = dict(**SCOPE, request_id="Q", request_revision=1, plan_hash=digest(proposal),
                plan=PLAN, revision=number, revision_source=source,
                detail_plan="delivery", task="build", step_id="verify")
    return events, entry, step


def step_key(step):
    return (*A, "Q", 1, step["plan_hash"], PLAN, step["revision"],
            step["revision_source"], "delivery", "build", "verify")


def log(run_id, path=PATH):
    return dict(**SCOPE, run_id=run_id, path=path, skill_id="review",
                started_at=f"{DAY}T09:00:00Z", closure="done",
                sha256=sha256(run_id.encode()).hexdigest())


def inquiry(mid, request, run_id):
    return dict(**SCOPE, mapping_id=mid, request_id=request, request_revision=1,
                run_id=run_id, relationship="inquiry", source_ref=f"ledger/{mid}")


def build(data):
    return rebuild(*data, authorized_workspaces={"A"}, generation=deepcopy(GENERATION))


@pytest.fixture
def planned():
    events, entry, step = revision(1)
    dispatch = dict(plan_hash=step["plan_hash"], detail_plan="delivery",
                    task="build", as_of=DAY)
    dispatch_id = digest(dispatch)
    run = dict(log("R"), work_item_id=dispatch_id)
    result = dict(dispatch_id=dispatch_id, status="done", finished_on=DAY,
                  skill_run=dict(path=PATH, sha256=run["sha256"]),
                  evidence_refs=[PATH, "evidence/report"])
    events.extend([
        dict(**SCOPE, operation="dispatch", value=dispatch, source_ref="process/send"),
        dict(**SCOPE, operation="task_result", value=result, source_ref="process/result"),
    ])
    mapping = dict(step, mapping_id="M", dispatch_id=dispatch_id, run_id="R",
                   relationship="execution", source_ref="ledger/M")
    return events, [entry], [step], [run], [mapping]


M = (*A, "M")
R = (*A, "R")


def test_reapproval_does_not_rebind_historical_evidence(planned):
    events, entries, steps, _, mappings = planned
    before = build(planned)
    first = step_key(steps[0])
    later, entry, step = revision(2, steps[0]["plan_hash"])
    events.extend(later)
    entries.append(entry)
    steps.append(step)
    original = deepcopy(planned)
    after = build(planned)

    assert planned == original
    assert before.links == after.links == {M: mappings[0]}
    assert before.coverage == {first: "confirmed"}
    assert before.complete and not before.reasons
    assert after.coverage == {first: "confirmed", step_key(step): "uncovered"}
    assert not after.complete
    assert set(after.provenance[M]) == {
        "ledger/M", "process/1/propose", "process/1/approve", "process/send",
        "process/result", entries[0]["source"], PATH, "evidence/report",
    }


def test_explicit_ownership_before_planning_and_across_retries():
    logs = [log("shared"), log("retry", "work/retry.md"), log("common", "work/base.md")]
    rows = [inquiry("I", "Q", "shared"), inquiry("J", "other", "shared")]
    data = ([], [], [], logs[:1], rows)
    shared = build(data)
    assert set(shared.records) == {(*A, "shared")}
    assert shared.links == {(*A, "I"): rows[0], (*A, "J"): rows[1]}
    assert shared.coverage == {}
    assert not shared.complete

    rows.extend([inquiry("K", "Q", "retry"),
                 dict(**SCOPE, mapping_id="C", run_id="common",
                      relationship="repository_common", source_ref="ledger/C")])
    logs.append(log("lookalike"))
    snapshot = build(([], [], [], logs, rows))
    assert set(snapshot.records) == {(*A, row["run_id"]) for row in logs}
    assert snapshot.links == {(*A, row["mapping_id"]): row for row in rows}
    assert "request_id" not in snapshot.links[(*A, "C")]
    assert "plan_hash" not in snapshot.links[(*A, "I")]
    assert not snapshot.complete


def test_denied_workspace_cannot_supply_or_disclose_evidence(planned):
    allowed = build(planned)
    denied = deepcopy(planned)
    for group in denied:
        for row in group:
            row["workspace"] = "B"
    denied[0][-1]["value"]["evidence_refs"].append("private/report")
    denied[3][0]["skill_id"] = "private/skill"
    denied[4][0]["source_ref"] = "private/ledger"
    mixed = [a + b for a, b in zip(planned, denied)]
    snapshot = build(mixed)
    assert snapshot.records == allowed.records
    assert snapshot.links == allowed.links
    assert snapshot.provenance == allowed.provenance
    assert snapshot.coverage == allowed.coverage
    assert snapshot.reasons == {"inaccessible_workspace"}
    assert "private/" not in repr(snapshot)
    assert not snapshot.complete

    mixed[3] = denied[3]
    missing = build(mixed)
    assert not missing.links
    assert missing.coverage == {step_key(planned[2][0]): "uncovered"}
    assert missing.reasons == {"inaccessible_workspace", "missing_run_log"}
    assert not missing.complete


def test_missing_expected_step_is_distinct_from_empty_input(planned):
    planned[2].clear()
    missing = build(planned)
    assert missing.reasons == {"missing_expected_step"}
    assert not missing.links and not missing.coverage and not missing.complete
    empty = build(([], [], [], [], []))
    assert not empty.coverage and not empty.complete


@pytest.mark.parametrize(("field", "other", "reason"), [
    ("run_id", "wrong", "run_id_mismatch"),
    ("dispatch_id", "wrong", "dispatch_id_mismatch"),
    ("plan_hash", "wrong", "plan_hash_mismatch"),
    ("revision_source", f"{PLAN}/plan-r002.json", "revision_source_mismatch"),
    ("repository", "another", "scope_mismatch"),
    ("copy", "another", "scope_mismatch"),
    ("project", "another", "scope_mismatch"),
])
def test_mapping_must_agree_with_evidence(planned, field, other, reason):
    planned[4][0][field] = other
    assert_rejected(planned, reason)


def test_wrong_result_dispatch_preserves_independent_inquiry(planned):
    events, _, steps, logs, rows = planned
    events[-1]["value"]["dispatch_id"] = "other"
    logs.append(log("ask", "work/ask.md"))
    rows.append(inquiry("I", "other", "ask"))
    snapshot = build(planned)
    assert snapshot.links == {(*A, "I"): rows[-1]}
    assert snapshot.reasons == {"dispatch_id_mismatch"}
    assert snapshot.coverage == {step_key(steps[0]): "uncovered"}
    assert not snapshot.complete


def test_schedule_source_must_match_the_approved_detail(planned):
    planned[1][0]["source"] = f"{PLAN}/plan-r002.json"
    assert_rejected(planned, "revision_source_mismatch")


def assert_rejected(data, reason):
    snapshot = build(data)
    assert snapshot.reasons == {reason}
    assert not snapshot.links
    assert snapshot.coverage == {step_key(data[2][0]): "uncovered"}
    assert not snapshot.complete


@pytest.mark.parametrize(("case", "reason"), [
    ("absent", "missing_run_log"),
    ("identical", "duplicate_run_log"),
    ("conflict", "conflicting_run_logs"),
    ("contradiction", "contradictory_run_log"),
    ("embedded_id", "run_id_mismatch"),
    ("work_item", "dispatch_id_mismatch"),
])
def test_log_validation_is_order_independent(planned, case, reason):
    logs = planned[3]
    if case == "absent":
        logs.clear()
    elif case == "identical":
        logs.append(deepcopy(logs[0]))
    elif case == "conflict":
        logs.append(dict(logs[0], closure="blocked"))
    elif case == "contradiction":
        logs[0]["closure"] = "blocked"
    elif case == "embedded_id":
        logs[0]["run_id"] = "other"
    else:
        logs[0]["work_item_id"] = "other"
    assert_rejected(planned, reason)
    logs.reverse()
    assert_rejected(planned, reason)


def test_rebuild_is_deterministic_detached_and_immutable(planned):
    events, entries, steps, logs, mappings = planned
    later, entry, step = revision(2, steps[0]["plan_hash"])
    events.extend(later)
    entries.append(entry)
    steps.append(step)
    logs.append(log("ask", "work/ask.md"))
    mappings.append(inquiry("I", "other", "ask"))
    generation = deepcopy(GENERATION)
    original = deepcopy(planned)
    snapshot = rebuild(*planned, authorized_workspaces={"A"}, generation=generation)
    assert planned == original and generation == GENERATION
    reordered = (deepcopy(events), *(deepcopy(group[::-1]) for group in planned[1:]))
    expected = build(reordered)
    assert snapshot == expected
    assert snapshot.generation == GENERATION
    assert snapshot.links[M] == mappings[0]
    assert "ledger/M" in snapshot.provenance[M]
    assert snapshot.records[R]["path"] == PATH

    events[3]["value"]["evidence_refs"].clear()
    entries[0]["approval"]["status"] = "proposed"
    steps[0]["step_id"] = "edited"
    logs[0]["path"] = "edited"
    mappings[0]["source_ref"] = "edited"
    generation["sources"].clear()
    assert snapshot == expected
    with pytest.raises(TypeError):
        snapshot.links[M]["run_id"] = "edited"
    with pytest.raises(TypeError):
        snapshot.records[R]["path"] = "edited"
    with pytest.raises(TypeError):
        snapshot.coverage[step_key(original[2][0])] = "edited"
    with pytest.raises(TypeError):
        snapshot.generation["sources"]["process"] = "edited"


def test_diff_tracks_mapping_identity_and_lost_coverage(planned):
    logs, rows = planned[3:]
    logs.extend([log("ask", "work/ask.md"), log("retry", "work/retry.md")])
    rows.append(inquiry("N", "Q", "ask"))
    original = deepcopy(planned)
    before = build(planned)
    removed, old = original[4]
    new = inquiry("N", "Q", "retry")
    added = inquiry("P", "other", "ask")
    rows[:] = [new, added]
    after = build(planned)
    key = step_key(planned[2][0])
    assert after.links == {(*A, "N"): new, (*A, "P"): added}
    assert after.coverage == {key: "uncovered"}
    assert M not in after.provenance
    changes = diff(before, after)
    assert changes.removed == {("link", M): removed}
    assert changes.added == {("link", (*A, "P")): added}
    assert changes.changed == {
        ("link", (*A, "N")): (old, new),
        ("coverage", key): ("confirmed", "uncovered"),
    }
    same = diff(before, before)
    assert not same.added and not same.removed and not same.changed
    assert before == build(original)
    assert before.coverage == {key: "confirmed"}
