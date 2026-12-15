"""Decision cycle integration suite for the installed PM package."""
from copy import deepcopy
import json

import pytest

from xrefkit_skills_project_management.cycle import (
    AREAS, CycleError, load_schedule_record, option_digest,
    prepare_next_cycle, validate_cycle,
)
from xrefkit_skills_project_management import schedule


def fixture():
    source = {"artifact": "existing-project-notes", "revision": "r7", "section": "scope",
              "authority": "project-owner", "selection": {"mode": "current", "conditions": ["in-scope"]},
              "resolver": "document-owner"}
    sources = {name: {**deepcopy(source), "section": name} for name in ("scope", "checks", "cost", "schedule", "evidence", "decision", "authority", "choice")}
    cycle = {"schema": "project_management.decision_cycle/v1", "cycle_id": "cycle-1", "revision": 2,
             "sources": sources, "areas": {
                 area: {"applicability": {"status": "applicable", "reason": "existing project records cover this review"},
                        "source_refs": ["scope"], "unknowns": []} for area in AREAS},
             "options": [{"id": "keep-and-connect", "label": "Keep local viewing and add connection verification",
                          "retained_functionality": ["scope"], "added_connection_checks": ["checks"],
                          "cost_basis": ["cost"], "schedule_effects": ["schedule"],
                          "evidence_refs": ["evidence"], "decision_refs": ["decision"]}], "choice_ref": "choice"}
    contents = {name: f"Existing {name} section, exact revision r7" for name in sources}
    contents["choice"] = {"cycle_id": "cycle-1", "cycle_revision": 2, "status": "adopted",
                          "option_id": "keep-and-connect", "option_digest": option_digest(cycle, "keep-and-connect"),
                          "actor": "named-human", "authority_ref": "authority", "conditions": []}

    def resolve(ref):
        return {key: ref[key] for key in ("artifact", "revision", "section", "authority")} | {
            "current_revision": "r7", "condition_results": {"in-scope": "met"}, "content": contents[ref["section"]]}
    return cycle, contents, resolve


def _prepare(cycle, content, resolve):
    original = deepcopy((cycle, content))
    result = prepare_next_cycle(cycle, resolve)
    assert (cycle, content) == original
    assert result["plan_changed"] is False
    assert result["readiness"] == "not_evaluated"
    assert result["authority_assessment"] == "not_performed"
    return result


def test_existing_sections_feed_conditional_next_review_without_mutation():
    cycle, content, resolve = fixture()
    content["choice"]["conditions"] = [{"id": "quote", "status": "unknown", "evidence_refs": [],
                                        "resolver": "commercial-owner", "next_action": "Obtain usage basis and quote"}]
    original = deepcopy((cycle, content))
    result = _prepare(cycle, content, resolve)
    assert result["status"] == "review_proposal_with_conditions"
    assert result["scope_review"]["retained_functionality"] == ["scope"]
    assert result["scope_review"]["added_connection_checks"] == ["checks"]
    assert result["scope_review"]["cost_basis"] == ["cost"]
    assert result["schedule_review"] == {"status": "proposal", "source_refs": ["schedule"], "comparison": None, "plan_comparison": None}
    assert result["conditions"][0]["resolver"] == "commercial-owner"
    assert result["authority_assessment"] == "not_performed"
    assert result["readiness"] == "not_evaluated" and result["plan_changed"] is False
    assert (cycle, content) == original
    result["resolved_sources"]["choice"]["content"]["actor"] = "mutated-output"
    assert (cycle, content) == original


@pytest.mark.parametrize("status", ["unmet", "unknown", "met"])
def test_choice_conditions_are_carried_not_converted_to_clearance(status):
    cycle, content, resolve = fixture()
    evidence = ["evidence"] if status == "met" else []
    content["choice"]["conditions"] = [{"id": "quality", "status": status, "evidence_refs": evidence,
                                        "resolver": "quality-owner", "next_action": "Review connection evidence"}]
    result = _prepare(cycle, content, resolve)
    assert result["status"] == ("review_proposal" if status == "met" else "review_proposal_with_conditions")
    assert "evidence" in result["resolved_sources"]
    assert result["conditions"] == content["choice"]["conditions"]
    assert result["readiness"] == "not_evaluated"


@pytest.mark.parametrize("damage", ["missing", "artifact", "revision", "section", "authority", "stale", "unknown_head", "missing_condition", "unmet_condition"])
def test_source_gaps_preserve_owner_and_do_not_guess(damage):
    cycle, content, resolve = fixture()
    def broken(ref):
        if ref["section"] != "cost":
            return resolve(ref)
        if damage == "missing":
            raise FileNotFoundError("quote unavailable")
        value = resolve(ref)
        if damage == "revision":
            value["revision"] = "r6"
        elif damage in ("artifact", "section", "authority"):
            value[damage] = "different"
        elif damage == "stale":
            value["current_revision"] = "r8"
        elif damage == "unknown_head":
            value["current_revision"] = None
        elif damage == "missing_condition":
            value["condition_results"] = {}
        else:
            value["condition_results"]["in-scope"] = "unmet"
        return value
    result = _prepare(cycle, content, broken)
    assert result["status"] == "needs_resolution"
    assert len(result["source_gaps"]) == 1 and result["source_gaps"][0]["source_ref"] == "cost"
    assert result["source_gaps"][0]["resolver"] == "document-owner"
    assert result["source_gaps"][0]["reason"].strip()
    assert result["source_gaps"][0]["next_action"].strip()
    assert "cost" not in result["resolved_sources"]


def test_exact_historical_version_does_not_silently_become_current():
    cycle, content, resolve = fixture()
    cycle["sources"]["cost"]["selection"]["mode"] = "exact"
    content["choice"]["option_digest"] = option_digest(cycle, "keep-and-connect")
    def newer(ref):
        return resolve(ref) | {"current_revision": "r8" if ref["section"] == "cost" else "r7"}
    result = _prepare(cycle, content, newer)
    assert result["status"] == "review_proposal"
    assert result["resolved_sources"]["cost"]["revision"] == "r7"


@pytest.mark.parametrize("mode,expected", [("exact", "review_proposal"), ("current", "needs_resolution")])
def test_unknown_current_head_only_blocks_a_current_selector(mode, expected):
    cycle, content, resolve = fixture()
    cycle["sources"]["cost"]["selection"]["mode"] = mode
    content["choice"]["option_digest"] = option_digest(cycle, "keep-and-connect")
    def unknown_head(ref):
        return resolve(ref) | {"current_revision": None if ref["section"] == "cost" else "r7"}
    result = _prepare(cycle, content, unknown_head)
    assert result["status"] == expected


@pytest.mark.parametrize("choice", [None, "proposed", "rejected"])
def test_absent_or_unadopted_choice_cannot_feed_plan_review(choice):
    cycle, content, resolve = fixture()
    if choice is None:
        cycle["choice_ref"] = None
    else:
        content["choice"]["status"] = choice
    result = _prepare(cycle, content, resolve)
    assert result["selected_option"] is None and result["scope_review"] is None and result["schedule_review"] is None
    assert result["status"] == ("choice_rejected" if choice == "rejected" else "awaiting_choice")


@pytest.mark.parametrize("field,value", [("cycle_id", "other-cycle"), ("cycle_revision", 1), ("option_id", "absent"), ("authority_ref", "absent"), ("actor", "")])
def test_choice_must_match_exact_cycle_and_readable_authority(field, value):
    cycle, content, resolve = fixture()
    content["choice"][field] = value
    result = _prepare(cycle, content, resolve)
    _assert_invalid_choice(result)


@pytest.mark.parametrize("change", ["label", "refs", "selector", "selection_mode"])
def test_same_revision_option_change_invalidates_recorded_choice(change):
    cycle, content, resolve = fixture()
    if change == "label":
        cycle["options"][0]["label"] = "New option with old ID"
    elif change == "refs":
        cycle["options"][0]["cost_basis"] = ["checks"]
    elif change == "selection_mode":
        selection = cycle["sources"]["cost"]["selection"]
        assert selection["mode"] == "current"
        selection["mode"] = "exact"
    else:
        cycle["sources"]["cost"]["authority"] = "different-owner"
    result = _prepare(cycle, content, resolve)
    _assert_invalid_choice(result)


@pytest.mark.parametrize("change", ["scope_ref", "unknown", "applicability", "area_selector"])
def test_same_revision_area_context_change_invalidates_recorded_choice(change):
    cycle, content, resolve = fixture()
    cycle["sources"]["role-basis"] = deepcopy(cycle["sources"]["authority"]) | {"section": "role-basis"}
    cycle["areas"]["roles"]["source_refs"] = ["role-basis"]
    content["role-basis"] = "Existing organization role allocation"
    content["choice"]["option_digest"] = option_digest(cycle, "keep-and-connect")
    if change == "scope_ref":
        cycle["areas"]["scope_difference"]["source_refs"] = ["checks"]
    elif change == "unknown":
        cycle["areas"]["scope_difference"]["unknowns"] = [{"question": "Additional retained scope?", "resolver": "scope-owner", "next_action": "Confirm coverage"}]
    elif change == "applicability":
        cycle["areas"]["external_commitments"]["applicability"] = {"status": "not_applicable", "reason": "Changed applicability after choice"}
    else:
        cycle["sources"]["role-basis"]["authority"] = "different-role-owner"
    result = _prepare(cycle, content, resolve)
    _assert_invalid_choice(result)
    assert result["scope_review"] is None and result["schedule_review"] is None


def _assert_invalid_choice(result):
    assert result["status"] == "needs_resolution"
    assert any(gap["source_ref"] == "choice" for gap in result["source_gaps"])
    assert result["selected_option"] is None
    assert result["scope_review"] is None and result["schedule_review"] is None


@pytest.mark.parametrize("missing_ref", ["choice", "authority"])
def test_missing_authority_source_is_not_authenticated_from_actor_string(missing_ref):
    cycle, content, resolve = fixture()
    def missing(ref):
        if ref["section"] == missing_ref:
            raise KeyError(missing_ref)
        return resolve(ref)
    result = _prepare(cycle, content, missing)
    _assert_invalid_choice(result)
    assert missing_ref not in result["resolved_sources"]
    assert {gap["source_ref"] for gap in result["source_gaps"]} == {"choice", missing_ref}
    assert result["authority_assessment"] == "not_performed"


@pytest.mark.parametrize("damage", ["missing_area", "unknown_owner", "no_applicability_reason", "extra_action", "choice_bool_revision", "unproven_met_condition"])
def test_contract_rejects_missing_continuity_and_injected_operations(damage):
    cycle, content, resolve = fixture()
    if damage == "missing_area":
        del cycle["areas"]["roles"]
    elif damage == "unknown_owner":
        cycle["areas"]["cost"]["unknowns"] = [{"question": "How much?", "resolver": "", "next_action": "Get quote"}]
    elif damage == "no_applicability_reason":
        cycle["areas"]["cost"]["applicability"]["reason"] = ""
    elif damage == "extra_action":
        cycle["options"][0]["approve_plan"] = True
    elif damage == "choice_bool_revision":
        content["choice"]["cycle_revision"] = True
    else:
        content["choice"]["conditions"] = [{"id": "acceptance", "status": "met", "evidence_refs": [],
                                            "resolver": "quality-owner", "next_action": "Retain evidence"}]
    if damage in ("choice_bool_revision", "unproven_met_condition"):
        _assert_invalid_choice(_prepare(cycle, content, resolve))
    else:
        with pytest.raises(CycleError):
            validate_cycle(cycle)


def plan(duration=2):
    return {"schema_version": 1, "plan_id": "P1", "kind": "execution", "start": "2026-11-20",
            "calendar": {"working_weekdays": [0, 1, 2, 3, 4], "holidays": []}, "rules_ref": "rules/r1",
            "tasks": [{"id": "a", "label": "Keep and check", "duration": duration, "depends_on": [],
                       "requirement_xids": [], "evidence_refs": [], "decision_refs": [], "hold_refs": [], "work_ref": "wbs/a"}]}


def test_history_reader_and_comparison_reuse_scheduler_without_writes(tmp_path):
    metadata = {"created_at": "2026-11-20T00:00:00Z", "reason": "approved example baseline", "requirement_xids": [],
                "evidence_refs": ["evidence"], "decision_refs": ["decision"], "judgment": "synthetic test only",
                "approval": {"status": "approved", "actor": "test-owner", "record_ref": "test-approval"}}
    saved = schedule.save(tmp_path, plan(), metadata, baseline=True)
    files = {p.relative_to(tmp_path): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    cycle, content, resolve = fixture()
    cycle["sources"]["after"] = deepcopy(cycle["sources"]["schedule"]) | {"section": "after"}
    cycle["options"][0]["schedule_effects"].append("after")
    cycle["options"][0]["schedule_comparison"] = {"before_ref": "schedule", "after_ref": "after"}
    content["schedule"] = load_schedule_record(tmp_path, saved["source"])
    content["after"] = {"plan": plan(3), "snapshot": None}
    content["choice"]["option_digest"] = option_digest(cycle, "keep-and-connect")
    result = _prepare(cycle, content, resolve)
    expected = schedule.compare(schedule.calculate(plan()), schedule.calculate(plan(3)))
    assert result["schedule_review"]["comparison"] == expected
    assert result["schedule_review"]["plan_comparison"] == schedule.compare_plans(plan(), plan(3))
    assert {p.relative_to(tmp_path): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == files
    with pytest.raises(CycleError, match="not in verified"):
        load_schedule_record(tmp_path, "../unindexed.json")
    (tmp_path / "unindexed.json").write_bytes((tmp_path / saved["source"]).read_bytes())
    with pytest.raises(CycleError, match="not in verified"):
        load_schedule_record(tmp_path, "unindexed.json")
    (tmp_path / saved["source"]).write_text("changed", encoding="utf-8")
    with pytest.raises(schedule.ScheduleError, match="immutable"):
        load_schedule_record(tmp_path, saved["source"])


def test_option_can_record_no_added_connection_without_inventing_one():
    cycle, content, resolve = fixture()
    cycle["options"][0]["added_connection_checks"] = []
    content["choice"]["option_digest"] = option_digest(cycle, "keep-and-connect")
    result = _prepare(cycle, content, resolve)
    assert result["status"] == "review_proposal"
    assert result["selected_option"] == "keep-and-connect"
    assert result["scope_review"]["status"] == result["schedule_review"]["status"] == "proposal"
    assert result["scope_review"]["retained_functionality"] == ["scope"]
    assert result["scope_review"]["cost_basis"] == ["cost"]
    assert result["scope_review"]["evidence_refs"] == ["evidence"]
    assert result["scope_review"]["decision_refs"] == ["decision"]
    assert result["scope_review"]["added_connection_checks"] == []
    assert result["readiness"] == "not_evaluated"


def test_schedule_review_preserves_same_date_plan_trace_changes():
    cycle, content, resolve = fixture()
    cycle["sources"]["after"] = deepcopy(cycle["sources"]["schedule"]) | {"section": "after"}
    cycle["options"][0]["schedule_effects"].append("after")
    cycle["options"][0]["schedule_comparison"] = {"before_ref": "schedule", "after_ref": "after"}
    changed = plan()
    changed["tasks"][0]["evidence_refs"] = ["new-connection-evidence"]
    content["schedule"] = {"plan": plan(), "snapshot": None}
    content["after"] = {"plan": changed, "snapshot": None}
    content["choice"]["option_digest"] = option_digest(cycle, "keep-and-connect")
    result = _prepare(cycle, content, resolve)
    assert result["schedule_review"]["comparison"]["finish_delta_calendar_days"] == 0
    assert result["schedule_review"]["plan_comparison"]["task_changes"]["a"]["evidence_refs"] == [[], ["new-connection-evidence"]]


@pytest.mark.parametrize("broken_refs", [
    ("schedule",), ("after",), ("schedule", "after"),
], ids=["before", "after", "both"])
@pytest.mark.parametrize("damage", ["missing_plan", "non_object", "invalid_plan", "bad_snapshot"])
def test_malformed_schedule_reports_each_failing_source(broken_refs, damage):
    cycle, content, resolve = fixture()
    cycle["sources"]["after"] = deepcopy(cycle["sources"]["schedule"]) | {"section": "after"}
    option = cycle["options"][0]
    option["schedule_effects"].append("after")
    option["schedule_comparison"] = {"before_ref": "schedule", "after_ref": "after"}
    content["schedule"] = {"plan": plan(), "snapshot": None}
    content["after"] = {"plan": plan(3), "snapshot": None}
    cycle["sources"]["schedule"]["resolver"] = "baseline-owner"
    cycle["sources"]["after"]["resolver"] = "proposal-owner"
    content["choice"]["option_digest"] = option_digest(cycle, "keep-and-connect")

    for ref in broken_refs:
        record = content[ref]
        if damage == "missing_plan":
            del record["plan"]
        elif damage == "non_object":
            content[ref] = []
        elif damage == "invalid_plan":
            record["plan"]["tasks"][0]["duration"] = -1
        else:
            record["snapshot"] = {"as_of": "invalid-date", "tasks": {}}

    result = _prepare(cycle, content, resolve)
    assert result["status"] == "needs_resolution"
    gaps = result["source_gaps"]
    assert sorted(gap["source_ref"] for gap in gaps) == sorted(broken_refs)
    for gap in gaps:
        assert gap["resolver"] == cycle["sources"][gap["source_ref"]]["resolver"]
        assert gap["reason"].strip()
        assert gap["next_action"].strip()
    assert result["schedule_review"]["comparison"] is None
    assert result["schedule_review"]["plan_comparison"] is None


def test_area_unknown_alone_keeps_the_proposal_conditional():
    cycle, content, resolve = fixture()
    unknown = {"question": "Usage volume?", "resolver": "PM", "next_action": "Obtain estimate"}
    cycle["areas"]["cost"]["unknowns"] = [unknown]
    content["choice"]["option_digest"] = option_digest(cycle, "keep-and-connect")
    result = _prepare(cycle, content, resolve)
    assert result["status"] == "review_proposal_with_conditions"
    assert result["conditions"] == []
    assert result["unknowns"] == [{"area": "cost", **unknown}]
