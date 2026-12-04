import json
from uuid import uuid4

from xrefkit_skills_project_management.progress_observations import observe_run


def _encoded_event(run_id, operation, at, facts):
    return "- event: " + json.dumps(dict(schema_version=1, event="operation.observed",
        operation=operation, operation_key=str(uuid4()), event_id=str(uuid4()),
        payload_sha256="a"*64, recorded_at=at, run_id=run_id, facts=facts))


def test_operation_history_preserves_report_time_and_dated_notes():
    run = str(uuid4())
    opened = "2026-12-04T01:00:00+00:00"
    start = _encoded_event(run, "run.opened", opened, {"local_root": "example"})
    rows = [_encoded_event(run, "workitem.state_recorded", f"2026-12-04T01:{m:02}:00+00:00",
                           {"subject_ref": "inspect", "status": "in_progress"}) for m in range(1, 7)]
    text = "\n".join([f"- run_id: `{run}`", "## Concrete Work Items", "",
        "- [ ] inspect status=`in_progress` role=`executor` criterion=`criterion` reason=`` supersedes=``: newest text",
        "## Operation Observations", "", start, *rows,
        "## Phase Events", "", "- 2026-12-04 earlier note"])
    record = observe_run((text, run, "later filesystem timestamp"))
    assert record["run_opened_at"] == opened
    assert record["last_report_at"] == "2026-12-04T01:06:00+00:00"
    assert len(record["operation_history"]) == 5
    assert record["operation_history"][0]["at"] == "2026-12-04T01:02:00+00:00"
    assert record["current_items"][0]["text"] == "newest text"
    assert all("newest text" not in row["text"] for row in record["operation_history"])
    assert record["phase_history"] == [{"date": "2026-12-04", "text": "earlier note", "source": "Runの日付付き記録"}]


def test_invalid_operation_does_not_hide_valid_date_only_record():
    text = "## Operation Observations\n\n- event: {}\n## Phase Events\n\n- 2026-12-04 available"
    record = observe_run((text, "r", "mtime"))
    assert record["observation_issue"]
    assert record["run_opened_at"] is record["last_report_at"] is None
    assert record["current_items"] == record["operation_history"] == []
    assert record["phase_history"][0]["text"] == "available"
