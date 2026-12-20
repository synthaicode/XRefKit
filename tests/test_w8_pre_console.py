"""Offline Console preflight. pytest -s emits in-memory HTTP captures as W8CAP records."""

from collections import Counter
from dataclasses import asdict, replace
import json
from urllib.parse import urlencode
from uuid import uuid4

import pytest

import test_w8_ready_ui as ui

http, native, projects, inputs = ui.http, ui.native, ui.projects, ui.inputs
case, pending, server, enabled = ui.case, ui.pending, ui.server, ui.enabled
desktop, mv = ui.desktop, ui.mv
OTHER = "22222222-2222-4222-8222-222222222222"
GOAL = "別案件の調査"


def state(server, pending):
    return ui.state(server, pending) + (mv.files(pending.repo),)


def read(server, pending, project=mv.A):
    before = state(server, pending)
    page = ui.Page(server, pending.ref if project == mv.A else ("Q", 2), project)
    assert state(server, pending) == before
    return page


def submission(page, server, project, ref, goal):
    form, = page.forms
    assert form["method"].lower() == "post" and form["action"] == ui.ENDPOINT
    assert form["data-project"] == project
    assert form["data-csrf"] == server.csrf_token != ""
    select, = page.selects
    assert "required" in select and not {"multiple", "disabled"} & select.keys()
    (blank, _), (choice, label) = page.options
    assert blank["value"] == "" and "data-question" not in blank
    assert choice["value"] and "selected" not in choice and "disabled" not in choice
    selected = choice["data-question"], int(choice["data-version"])
    assert (selected, label) == (ref, goal)
    return dict(pm_project=project, question=selected[0], version=selected[1]), form["data-csrf"]


def test_default_read_only(server, pending):
    page = read(server, pending)
    assert "閲覧専用" in page.body and not page.forms
    payload = dict(pm_project=mv.A, question=pending.ref[0], version=pending.ref[1])
    before = state(server, pending)
    assert ui.exchange(server, payload, csrf=server.csrf_token)[0] in (403, 404, 405)
    assert state(server, pending) == before
    pending.api.confirm_resume.assert_not_called()


@pytest.fixture
def choices(enabled, pending):
    enabled.management_resume.projects[mv.B] = OTHER
    pending.host.allowed_projects = frozenset({desktop.PROJECT, OTHER})
    other, = pending.api.receive("other", (replace(desktop.NEW, project=OTHER, goal=GOAL),),
                                 selected=None)
    assert other.status == "created"
    return {mv.A: (pending.ref, desktop.NEW.goal),
            mv.B: ((other.revision.question, other.revision.version), GOAL)}


@pytest.mark.parametrize("project,foreign", [(mv.A, mv.B), (mv.B, mv.A)])
def test_scoped_form_requires_csrf(enabled, pending, choices, project, foreign):
    page = read(enabled, pending, project)
    payload, _ = submission(page, enabled, project, *choices[project])
    ref, goal = choices[foreign]
    assert ref[0] not in page.body and goal not in page.text
    before = state(enabled, pending)
    assert ui.exchange(enabled, payload)[0] == 403
    assert state(enabled, pending) == before
    pending.api.confirm_resume.assert_not_called()


def check_writes(server, pending, before):
    dump, changes, *files = before
    after, count, *current = state(server, pending)
    assert current == files and count == changes + 2
    assert not Counter(dump) - Counter(after)
    added = Counter(after) - Counter(dump)
    assert sorted(line.split()[2] for line in added.elements()) == [
        '"desktop_selections"', '"question_receipts"']
    ctx = pending.host.context
    rows = pending.db.execute("SELECT question,revision,project,context FROM desktop_selections")
    selections = [(q, v, project, json.loads(raw)) for q, v, project, raw in rows]
    expected = dict(asdict(ctx), repository=str(ctx.repository))
    assert [row for row in selections if row[3]["session"] == ctx.session] == [
        (*pending.ref, desktop.PROJECT, expected)]
    assert pending.db.execute(
        "SELECT repo,utterance,segment,project,status,question,version FROM question_receipts "
        "WHERE session=?", (ctx.session,)).fetchall() == [
            (str(ctx.repository), "再開", "resume", desktop.PROJECT, "resumed", *pending.ref)]


@pytest.mark.parametrize("change", ["valid", "swap", "revoked", "corrected"])
def test_resume(enabled, pending, choices, change):
    host = pending.host
    page = read(enabled, pending)
    payload, token = submission(page, enabled, mv.A, *choices[mv.A])
    question, version = pending.ref
    if change == "valid":
        host.context = replace(host.context, session=str(uuid4()))
    elif change == "swap":
        payload["pm_project"] = mv.B
    elif change == "revoked":
        host.allowed_projects = frozenset({OTHER})
    elif change == "corrected":
        correction = replace(desktop.target(pending.ref), goal="revised goal")
        result, = pending.api.receive("fix", (correction,), selected=pending.ref)
        assert result.status == "corrected"
        assert (result.revision.question, result.revision.version) == (question, 2)

    confirm = pending.api.confirm_resume
    confirm.assert_not_called()
    before = state(enabled, pending)
    status, response = ui.exchange(enabled, payload, csrf=token)
    if change == "valid":
        assert status == 200
        assert json.loads(response) == dict(status="resumed", ref=list(pending.ref))
        confirm.assert_called_once_with("再開", desktop.PROJECT, selected=pending.ref)
        check_writes(enabled, pending, before)
        saved = state(enabled, pending)
        assert ui.exchange(enabled, payload, csrf=token) == (status, response)
        assert state(enabled, pending) == saved
    else:
        assert status == 409 and json.loads(response) == {"status": "unavailable"}
        assert state(enabled, pending) == before
        refreshed = read(enabled, pending, payload["pm_project"])
        if change == "revoked":
            assert not refreshed.forms and not refreshed.options
        elif change == "corrected":
            submission(refreshed, enabled, mv.A, (question, 2), correction.goal)
        else:
            submission(refreshed, enabled, mv.B, *choices[mv.B])
        confirm.assert_not_called()

    # The forged cross-project POST cannot be produced by the unmodified form.
    if change != "swap":
        query = dict(area="runtime", scope="request", pm_project=mv.A,
                     request_id=question, revision=version)
        record = dict(url=ui.ORIGIN + "/?" + urlencode(query), html=page.body,
                      payload=payload, csrf=token, status=status, response=response)
        print("W8CAP "+json.dumps(record,ensure_ascii=True))
