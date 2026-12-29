"""Exercise prompt visibility and the durable PM restart adapter offline."""
from contextlib import closing
import json
import sqlite3

import pytest

from test_special_host import (
    MATERIALS, ROLES, approve, case, check_calls, pair, request_protocol, startup, trial,
)
from xrefkit.decision_handoff import (
    RESUME_CHECKS, REVISION_FIELDS, apply_transition, pm_restart, special_review,
)
from xrefkit.runtime_control.ledger import digest


def test_prompt_contains_only_authorized_text(trial):
    trial.submit("A")
    check_calls(trial.calls)
    texts = {ref: body.decode("utf-8") for ref, body in MATERIALS.items()}
    for _, _, prompt, *_ in trial.calls:
        allowed = set()
        if prompt["phase"] == "initial":
            allowed = {trial.evidence, *ROLES[prompt["role"]]["refs"]}
            assert prompt["materials"] == {ref: texts[ref] for ref in allowed}
        serialized = json.dumps(prompt, ensure_ascii=False)
        for ref in texts.keys() - allowed:
            assert texts[ref] not in serialized


@pytest.mark.parametrize("blocked", ["acknowledge", "assess"])
def test_pm_restart_rechecks_authority_and_deduplicates_receipt(
        trial, pair, request_protocol, blocked):
    parent, source, pm, *_ = pair
    _, request, initial = request_protocol
    journal = trial.root / "delivery.sqlite"
    for name in ("A", "B"):
        route = dict(owner=initial["decision_owner"], reason="Reserved judgment", evidence=["routing"])
        for action, actor, data in (("create", source, request), ("send", source, {}),
                                    ("receive", pm, {}), ("route", pm, route)):
            apply_transition(trial.root, journal, dict(
                schema_version=1, request_id=name, action=action, parent_log=str(parent),
                run_log=str(actor), current=initial, data=data))
        trial.submit(name)

    card, = special_review(trial.s, "list")
    assert card["waiting"] == 2
    decision = dict(disposition="decided", decision=card["proposal"]["rule"],
                    approval_ref=card["digest"], evidence=[card["decision_id"]])
    assessments = {"A": [], "B": []}
    stop_state = "returned" if blocked == "acknowledge" else "acknowledged"
    denied = set()

    def history(name):
        with closing(sqlite3.connect(journal)) as db:
            return [json.loads(raw) for raw, in db.execute(
                "SELECT receipt FROM decision_handoff_event WHERE request_id=? ORDER BY sequence",
                (name,))]

    def receipts():
        with closing(sqlite3.connect(journal)) as db:
            return db.execute("SELECT effect_id, receipt FROM special_restart "
                              "WHERE receipt IS NOT NULL").fetchall()

    def current(name):
        approval = dict({k: request[k] for k in REVISION_FIELDS}, request_id=name,
                        authority=initial["decision_owner"], status="approved",
                        reference=card["digest"], decision_sha256=digest(decision))
        state = dict(initial, approval=approval, resume_checks=dict.fromkeys(RESUME_CHECKS, True))
        if name == "B" and history(name)[-1]["state"] == stop_state:
            denied.add(name)
            if blocked == "acknowledge":
                state["decision_owner"] = "replacement"
            else:
                state["resume_checks"]["work_start_authority"] = False
        return state

    def assessment(effect_id, item, published):
        assessments[item["request_id"]].append((effect_id, item, published))
        return dict(outcome="resume", evidence=["impact review"],
                    resolved_unknowns={u: "verified " + u for u in request["unknowns"]})

    def open_delivery():
        trial.restart = pm_restart(root=trial.root, journal=journal, parent_log=parent,
                                   pm_log=pm, source_log=source, current=current, assessment=assessment)
        trial.open()

    approve(trial, card)
    open_delivery()
    trial.s.recover()
    assert trial.s.metrics()["resumes"] == 1
    assert denied == {"B"}
    a, b = history("A"), history("B")
    actions = ["create", "send", "receive", "route", "return", "acknowledge", "assess"]
    assert [event["action"] for event in a] == actions
    assert [event["action"] for event in b] == actions[:actions.index(blocked)]
    assert b[-1]["state"] == stop_state
    assert a[-1]["request_id"] == "A"
    assert a[-1]["state"] == "assessed" and a[-1]["data"]["outcome"] == "resume"

    saved = receipts()
    (effect_id, raw), = saved
    replay, = assessments["A"]
    refused = assessments["B"][0]
    assert effect_id == replay[0] != refused[0]
    assert json.loads(raw) == a[-1]

    # Replay directly so the judgment store cannot mask a lost or premature receipt.
    open_delivery()
    trial.restart(*replay)
    with pytest.raises(OSError):
        trial.restart(*refused)
    for _ in range(2):
        trial.s.recover()
        assert trial.s.metrics()["resumes"] == 1
        assert assessments["A"] == [replay]
        assert history("A") == a
        assert history("B") == b
        assert receipts() == saved
