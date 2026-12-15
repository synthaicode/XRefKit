"""Actual installed BF/PM handoff through existing source sections and a next cycle."""
from copy import deepcopy
import importlib.util
import json
from pathlib import Path

import pytest

from xrefkit_skills_project_management.cycle import (
    CycleError, load_schedule_record, option_digest, prepare_next_cycle,
)
from xrefkit_skills_project_management.schedule import save


EXAMPLE = Path(__file__).resolve().parents[1]/"examples/external_service_cycle.py"
spec = importlib.util.spec_from_file_location("synthetic_external_cycle",EXAMPLE)
example = importlib.util.module_from_spec(spec)
spec.loader.exec_module(example)


def _prepare(cycle, records):
    original = deepcopy((cycle, records))
    result = prepare_next_cycle(cycle, example.resolver_for(records))
    assert (cycle, records) == original
    assert result["plan_changed"] is False
    assert result["readiness"] == "not_evaluated"
    assert result["authority_assessment"] == "not_performed"
    return result


def test_brownfield_sources_feed_all_seven_areas_and_conditional_next_cycle():
    cycle, records, observations = example.fixture()
    untouched_cycle, untouched_records = deepcopy(cycle), deepcopy(records)
    result = _prepare(cycle, records)
    assert result["status"] == "review_proposal_with_conditions"
    assert result["selected_option"] == "external"
    assert set(result["areas"]) == {"scope_difference","schedule","cost","roles","quality","external_commitments","risks_issues_changes"}
    # One existing artifact provides four independently selectable sections.
    assert {cycle["sources"][ref]["artifact"] for ref in ("scope","roles","quality","risks")} == {"project-records.md"}
    assert "Retain local document search and image viewing" in result["resolved_sources"]["scope"]["content"]
    assert result["scope_review"]["retained_functionality"] == ["scope"]
    assert result["scope_review"]["added_connection_checks"] == ["connection"]
    assert result["scope_review"]["cost_basis"] == ["cost"]
    assert "External usage-dependent cost: unknown" in result["resolved_sources"]["cost"]["content"]
    cost_content = result["resolved_sources"]["cost"]["content"]
    assert "2026-11-23 through 2026-11-30; actual observation as of 2026-11-24" in cost_content
    assert "OCR option evaluation and connection-verification pilot" in cost_content
    assert "ongoing production operation and retained search/view maintenance are excluded" in cost_content
    assert "Synthetic budget authority: service-owner, recorded in illustrative budget BUDGET-R7" in cost_content
    assert "does not establish real spending permission" in cost_content
    assert result["unknowns"] == [{"area":"cost","question":"Usage-dependent cost has no volume evidence",
                                    "resolver":"PM","next_action":"Obtain usage estimate; retain unknown meanwhile"}]
    assert [condition["id"] for condition in result["conditions"]] == ["connection-evidence","usage-cost"]
    assert all(condition["status"] == "unknown" for condition in result["conditions"])
    assert result["schedule_review"]["comparison"]["finish_delta_calendar_days"] == 5
    assert result["schedule_review"]["comparison"]["changed"]["verify"]["duration"] == [1,4]
    assert observations["impact"]["direct_tasks"] == ["adapter"]
    assert observations["impact"]["dependent_tasks"] == ["verify"]
    assert observations["analysis"]["notification"]["decision_activities"][0]["knowledge_requirement_id"] == "connection-evidence"
    assert [line for line in observations["brownfield_report"].splitlines() if line.startswith("## ")] == ["## 要求事項","## 確認事項","## 進め方"]
    assert result["readiness"] == "not_evaluated" and result["authority_assessment"] == "not_performed"
    assert result["plan_changed"] is False
    assert cycle == untouched_cycle and records == untouched_records
    result["scope_review"]["retained_functionality"].append("output-only")
    result["resolved_sources"]["proposed"]["content"]["plan"]["tasks"][1]["duration"] = 99
    assert cycle == untouched_cycle and records == untouched_records


@pytest.mark.parametrize("mutate",[
    lambda c,r: r["choice"]["content"].update(cycle_revision=2),
    lambda c,r: r["choice"]["content"].update(option_id="missing"),
    lambda c,r: c["options"][1].update(label="Different scope at same cycle revision"),
    lambda c,r: c["options"][1].update(retained_functionality=["quality"]),
    lambda c,r: c["sources"]["scope"].update(authority="different-owner"),
    lambda c,r: c["sources"]["proposed"]["selection"].update(mode="exact"),
    lambda c,r: c["areas"]["quality"].update(unknowns=[{"question":"Acceptance criteria changed", "resolver":"quality-owner", "next_action":"Review changed acceptance"}]),
])
def test_stale_or_altered_choice_is_not_used_for_next_scope(mutate):
    cycle, records, _ = example.fixture()
    mutate(cycle,records)
    result = _prepare(cycle, records)
    assert result["status"] == "needs_resolution"
    assert result["selected_option"] is None
    assert result["scope_review"] is None and result["schedule_review"] is None
    assert any(gap["source_ref"] == "choice" for gap in result["source_gaps"])
    assert result["plan_changed"] is False


@pytest.mark.parametrize("mutate",[
    lambda r: r["proposed"].update(current_revision="r3"),
    lambda r: r["proposed"].update(current_revision=None),
    lambda r: r["proposed"].update(condition_results={}),
    lambda r: r["proposed"]["condition_results"].update({"estimate-scope-current":"unknown"}),
    lambda r: r["proposed"].update(section="different-section"),
    lambda r: r.pop("proposed"),
])
def test_current_or_conditional_source_not_available_becomes_owned_gap(mutate):
    cycle, records, _ = example.fixture()
    mutate(records)
    result = _prepare(cycle, records)
    assert result["status"] == "needs_resolution"
    gap = next(g for g in result["source_gaps"] if g["source_ref"] == "proposed")
    assert gap["resolver"] == "existing-record-owner" and gap["next_action"]
    assert gap["reason"].strip()
    assert "proposed" not in result["resolved_sources"]
    assert result["schedule_review"]["comparison"] is None
    assert result["schedule_review"]["plan_comparison"] is None
    assert result["readiness"] == "not_evaluated"


@pytest.mark.parametrize("head", ["r9", None])
def test_pinned_baseline_remains_exact_while_latest_revision_exists(head):
    cycle, records, _ = example.fixture()
    records["baseline"]["current_revision"] = head
    result = _prepare(cycle, records)
    assert not result["source_gaps"]
    assert result["resolved_sources"]["baseline"]["revision"] == "r1"
    assert result["schedule_review"]["comparison"]["finish_delta_calendar_days"] == 5


def test_unmet_choice_condition_is_returned_not_resolved_or_approved():
    cycle, records, _ = example.fixture()
    records["choice"]["content"]["conditions"][0]["status"] = "unmet"
    result = _prepare(cycle, records)
    assert result["status"] == "review_proposal_with_conditions"
    condition = result["conditions"][0]
    assert condition["status"] == "unmet"
    assert condition["next_action"] == "Return connection results to scope and schedule review"
    assert result["scope_review"]["status"] == result["schedule_review"]["status"] == "proposal"
    assert result["plan_changed"] is False


def test_not_applicable_external_promises_reuse_local_option_without_new_form():
    cycle, records, _ = example.fixture()
    cycle["areas"]["external_commitments"] = {"applicability":{"status":"not_applicable","reason":"Synthetic local-only option has no external promise"},"source_refs":[],"unknowns":[]}
    records["choice"]["content"].update(option_id="internal",option_digest=option_digest(cycle,"internal"),conditions=[])
    result = _prepare(cycle, records)
    assert result["selected_option"] == "internal"
    assert result["areas"]["external_commitments"]["source_refs"] == []
    assert result["scope_review"]["added_connection_checks"] == []
    assert result["schedule_review"]["comparison"] is None


def test_reader_loads_verified_history_without_revising_approved_baseline(tmp_path):
    cycle, records, observations = example.fixture()
    def metadata(reason):
        return {"created_at":"2026-11-20T00:00:00Z","reason":reason,"requirement_xids":["ABCDEF123456"],
                "evidence_refs":["synthetic-plan-estimate"],"decision_refs":["synthetic-project-owner-record"],
                "judgment":"illustrative existing record, not real approval",
                "approval":{"status":"approved","actor":"synthetic-plan-owner","record_ref":"synthetic-approval"}}
    baseline = save(tmp_path,observations["baseline"],metadata("synthetic initial baseline"),baseline=True)
    proposed_metadata = metadata("synthetic external option")
    proposed_metadata["approval"] = {"status":"proposed","actor":None,"record_ref":None}
    proposed = save(tmp_path,observations["proposed"],proposed_metadata)
    before_bytes = {p.relative_to(tmp_path).as_posix():p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    records["baseline"]["content"] = load_schedule_record(tmp_path,baseline["source"])
    records["proposed"]["content"] = load_schedule_record(tmp_path,proposed["source"])
    result = _prepare(cycle, records)
    assert result["schedule_review"]["comparison"]["finish_delta_calendar_days"] == 5
    assert result["schedule_review"]["plan_comparison"] == observations["comparison"]
    assert result["resolved_sources"]["proposed"]["content"]["record"]["approval"] == {
        "status": "proposed", "actor": None, "record_ref": None,
    }
    after_bytes = {p.relative_to(tmp_path).as_posix():p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert after_bytes == before_bytes
    history = json.loads((tmp_path/"gantt-history.json").read_text(encoding="utf-8"))
    assert history["baselines"]["execution/external-ocr"] == [baseline["source"]]
    assert history["approved"]["execution/external-ocr"] == baseline["source"]
    (tmp_path / "unindexed.json").write_bytes((tmp_path / baseline["source"]).read_bytes())
    with pytest.raises(CycleError, match="not in verified"):
        load_schedule_record(tmp_path, "unindexed.json")


@pytest.mark.parametrize("broken_refs", [
    ("baseline",), ("proposed",), ("baseline", "proposed"),
], ids=["before", "after", "both"])
@pytest.mark.parametrize("damage", ["missing_plan", "non_object", "invalid_plan", "bad_snapshot"])
def test_malformed_schedule_reports_each_failing_source(broken_refs, damage):
    cycle, records, _ = example.fixture()
    cycle["sources"]["baseline"]["resolver"] = "baseline-owner"
    cycle["sources"]["proposed"]["resolver"] = "proposal-owner"
    records["choice"]["content"]["option_digest"] = option_digest(cycle, "external")

    for ref in broken_refs:
        record = records[ref]["content"]
        if damage == "missing_plan":
            del record["plan"]
        elif damage == "non_object":
            records[ref]["content"] = []
        elif damage == "invalid_plan":
            record["plan"]["tasks"][0]["duration"] = -1
        else:
            record["snapshot"] = {"as_of": "invalid-date", "tasks": {}}

    result = _prepare(cycle, records)
    assert result["status"] == "needs_resolution"
    gaps = result["source_gaps"]
    assert sorted(gap["source_ref"] for gap in gaps) == sorted(broken_refs)
    for gap in gaps:
        assert gap["resolver"] == cycle["sources"][gap["source_ref"]]["resolver"]
        assert gap["reason"].strip()
        assert gap["next_action"].strip()
    assert result["schedule_review"]["comparison"] is None
    assert result["schedule_review"]["plan_comparison"] is None
