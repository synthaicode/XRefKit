"""Offline console contract for the opt-in xrefkit.management_resume adapter.

ManagementResume(intake, projects, scope, operation) binds PM keys to trusted
Desktop project IDs. snapshot(pm_project) returns (ref, goal, Readiness) rows
using live choices and policy. confirm(pm_project, selected) returns the
Desktop confirmation dict. Only the test server installs this adapter.

The request view exposes a data-resume form with data-project and data-csrf.
Its required select starts empty. Real options carry data-question and
data-version and display the goal. Submit the selected pair as JSON.
"""

from collections import Counter
from dataclasses import replace
from io import BytesIO
import json
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urlencode

import pytest

import test_w7_screen as w7

http, native, projects, inputs = w7.http, w7.native, w7.projects, w7.inputs
case, pending = w7.case, w7.pending
desktop, mv = w7.desktop, w7.mv
ENDPOINT = "/api/management/resume"
ORIGIN = "http://localhost:8123"


def exchange(server, payload=None, *, path=None, peer="127.0.0.1", host="localhost:8123",
             origin=ORIGIN, csrf=None):
    method = "GET" if payload is None else "POST"
    body = b"" if payload is None else json.dumps(payload, ensure_ascii=False).encode()
    headers = [f"{method} {path or ENDPOINT} HTTP/1.0", f"Host: {host}",
               "Content-Type: application/json", f"Content-Length: {len(body)}"]
    if origin is not None:
        headers.append(f"Origin: {origin}")
    if csrf is not None:
        headers.append(f"X-XRefKit-CSRF: {csrf}")
    request = ("\r\n".join(headers) + "\r\n\r\n").encode() + body
    output = BytesIO()
    mv.MemoryHandler((BytesIO(request), output), (peer, 1), server)
    head, response = output.getvalue().split(b"\r\n\r\n", 1)
    return int(head.split()[1]), response.decode()


class Page(mv.View):
    def __init__(self, server, ref, project=mv.A):
        query = dict(area="runtime", scope="request", pm_project=project,
                     request_id=ref[0], revision=ref[1])
        self.body = mv.ok(exchange(server, path="/?" + urlencode(query)))
        self.forms, self.options, self.selects = [], [], []
        self.in_resume = False
        super().__init__(self.body)
        assert self.tags[0]["data-management"] == "request"

    def handle_starttag(self, tag, attrs):
        super().handle_starttag(tag, attrs)
        row = dict(attrs)
        if self.depth and tag == "form" and "data-resume" in row:
            self.forms.append(row)
            self.in_resume = True
        if self.in_resume and tag == "select":
            self.selects.append(row)
        if self.in_resume and tag == "option":
            self.option = row, len(self.words)

    def handle_endtag(self, tag):
        if self.in_resume and tag == "option":
            row, start = self.option
            self.options.append((row, "".join(self.words[start:]).strip()))
        if tag == "form":
            self.in_resume = False
        super().handle_endtag(tag)

    def submission(self, server, selected, expected):
        form, = self.forms
        assert form["data-project"] == mv.A
        assert form["data-csrf"] == server.csrf_token
        select, = self.selects
        assert "required" in select and "multiple" not in select
        (blank, _), *options = self.options
        assert blank["value"] == "" and "data-question" not in blank
        choices = []
        for row, goal in options:
            assert "selected" not in row and "disabled" not in row
            choices.append(((row["data-question"], int(row["data-version"])), goal))
        assert Counter(choices) == Counter(expected)
        ref, = [ref for ref, _ in choices if ref == selected]
        return dict(pm_project=form["data-project"], question=ref[0], version=ref[1]), form["data-csrf"]


def state(server, pending):
    return tuple(pending.db.iterdump()), pending.db.total_changes, mv.files(server.root)


@pytest.fixture
def server(http, inputs, pending, monkeypatch):
    rid, _ = pending.ref
    request = mv.ledger.Request(rid, "owner", ("upgrade",), (), ())
    inputs[mv.A]["versions"].append(mv.ledger.Version(pending.ref, None, request))
    pending.host.required_items = ("B", "A")
    api = pending.api
    monkeypatch.setattr(api, "confirm_resume", Mock(wraps=api.confirm_resume))
    monkeypatch.setattr(api, "operate", Mock(side_effect=AssertionError("unexpected operation")))
    pending.spies["run"].side_effect = AssertionError("unexpected dispatch")
    yield SimpleNamespace(root=http.root, sessions_dir=http.root / "work/sessions",
                          mcp_audit_log=http.root / "audit.jsonl", server_port=8123,
                          server_address=("127.0.0.1", 8123), csrf_token="fixture-w8",
                          approval_verifier=None, governance_host_verifier=None)
    api.operate.assert_not_called()
    pending.spies["run"].assert_not_called()
    pending.host.confirm.assert_not_called()
    pending.host.execute.assert_not_called()


@pytest.fixture
def enabled(server, pending):
    from xrefkit.management_resume import ManagementResume

    server.management_resume = ManagementResume(
        pending.api, {mv.A: desktop.PROJECT}, desktop.SCOPE, desktop.APPLY)
    return server


def test_default_read_only(server, pending):
    before = state(server, pending)
    page = Page(server, pending.ref)
    assert "閲覧専用" in page.body and not page.forms
    payload = dict(pm_project=mv.A, question=pending.ref[0], version=pending.ref[1])
    assert exchange(server, payload, csrf=server.csrf_token)[0] in (403, 404, 405)
    pending.api.confirm_resume.assert_not_called()
    assert state(server, pending) == before


def test_refresh_scoped_choices_and_live_reasons(enabled, pending):
    api, host = pending.api, pending.host
    before = state(enabled, pending)
    assert pending.ready().blockers == ("collect_report:B",)
    page = Page(enabled, pending.ref)
    assert "Bの報告を収集してください" in page.text
    page.submission(enabled, pending.ref, [(pending.ref, desktop.NEW.goal)])
    assert state(enabled, pending) == before
    pending.collect("B")
    pending.collect("A")
    assert pending.ready().blockers == ("obtain_decision",)
    refreshed = Page(enabled, pending.ref)
    assert "判断を取得してください" in refreshed.text
    assert "Bの報告を収集してください" not in refreshed.text
    pending.decide()

    goal = "<b>期限</b>"
    other, = api.receive("another", (replace(desktop.NEW, goal=goal),), selected=None)
    context = host.context
    host.context = replace(context, caller="private-owner")
    private, = api.receive("private", (replace(desktop.NEW, goal="private-goal"),), selected=None)
    host.context = context
    assert other.status == private.status == "created"
    before = state(enabled, pending)
    choices = api.resume_choices(desktop.PROJECT)
    assert set(choices) == {(pending.ref, desktop.NEW.goal), ((other.revision.question, 1), goal)}
    expected = [(ref, label, api.readiness(ref, desktop.SCOPE, host.current_policy, desktop.APPLY))
                for ref, label in choices]
    assert list(enabled.management_resume.snapshot(mv.A)) == expected
    assert not enabled.management_resume.snapshot(mv.B)
    for _ in range(2):
        page = Page(enabled, pending.ref)
        page.submission(enabled, pending.ref, choices)
        assert "&lt;b&gt;期限&lt;/b&gt;" in page.body and goal not in page.body
        assert private.revision.question not in page.body and "private-goal" not in page.body
    b = Page(enabled, ("Q", 2), mv.B)
    assert not b.forms
    for token in (pending.ref[0], other.revision.question, private.revision.question,
                  "期限", "private-goal", desktop.PROJECT):
        assert token not in b.body
    api.confirm_resume.assert_not_called()
    assert state(enabled, pending) == before


@pytest.fixture
def submission(enabled, pending):
    before = state(enabled, pending)
    result = Page(enabled, pending.ref).submission(
        enabled, pending.ref, [(pending.ref, desktop.NEW.goal)])
    pending.api.confirm_resume.assert_not_called()
    assert state(enabled, pending) == before
    return result


@pytest.mark.parametrize("headers", [
    dict(csrf=None), dict(csrf="wrong"), dict(origin="http://foreign.invalid"),
    dict(host="remote.invalid:8123", origin="http://remote.invalid:8123"),
    dict(peer="192.0.2.1"),
])
def test_transport_guards(enabled, pending, submission, headers):
    payload, token = submission
    before = state(enabled, pending)
    assert exchange(enabled, payload, **({"csrf": token} | headers))[0] == 403
    pending.api.confirm_resume.assert_not_called()
    assert state(enabled, pending) == before


@pytest.mark.parametrize("change", ["missing", "boolean", "extra", "swap", "revoked", "corrected"])
def test_revalidate_before_confirmation(enabled, pending, submission, change):
    payload, token = submission
    if change == "missing":
        payload = dict(pm_project=mv.A)
    elif change == "boolean":
        payload["version"] = True
    elif change == "extra":
        payload["dispatch"] = True
    elif change == "swap":
        payload["pm_project"] = mv.B
    elif change == "revoked":
        pending.host.allowed_projects = frozenset()
    elif change == "corrected":
        result, = pending.api.receive("fix", (desktop.target(pending.ref),), selected=pending.ref)
        assert (result.revision.question, result.revision.version) == (pending.ref[0], 2)
    before = state(enabled, pending)
    assert 400 <= exchange(enabled, payload, csrf=token)[0] < 500
    pending.api.confirm_resume.assert_not_called()
    assert state(enabled, pending) == before


def test_explicit_resume(enabled, pending, submission):
    payload, token = submission
    body = mv.ok(exchange(enabled, payload, csrf=token, origin=ORIGIN))
    assert json.loads(body) == dict(status="resumed", ref=list(pending.ref))
    pending.api.confirm_resume.assert_called_once_with("再開", desktop.PROJECT, selected=pending.ref)


def test_access_lost_at_delegation(enabled, pending, submission):
    payload, token = submission
    confirm = pending.api.confirm_resume
    delegate = desktop.DesktopIntake.confirm_resume

    def revoke(*args, **kwargs):
        pending.host.allowed_projects = frozenset()
        return delegate(pending.api, *args, **kwargs)

    confirm.side_effect = revoke
    before = state(enabled, pending)
    status, body = exchange(enabled, payload, csrf=token)
    assert 400 <= status < 500
    assert json.loads(body) == dict(status="unavailable")
    confirm.assert_called_once_with("再開", desktop.PROJECT, selected=pending.ref)
    assert state(enabled, pending) == before
