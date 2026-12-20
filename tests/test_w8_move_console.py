"""Offline contract for ordinary cmd_dashboard(serve).

dashboard.startup_provider defaults to None. Only trusted process code sets it.
serve_dashboard passes it to DashboardServer, which calls provider(root) once.
management_resume calls the returned authenticate(handler) independently on
each request for None or (principal, session, ManagementResume(intake, projects,
scope, operation)). Only provider-backed resume uses a server-secret data-csrf
token bound to principal, session, repository, PM key, Desktop project, scope
and operation. Send it in X-XRefKit-CSRF with the existing selection JSON.
"""

from argparse import Namespace
from dataclasses import replace
from html.parser import HTMLParser
import json
import os
import socket
from unittest.mock import Mock
from urllib.parse import urlencode
from uuid import uuid4

import pytest

import test_w8_pre_console as pre
import test_w8_ready_ui as ui
from xrefkit import dashboard
from xrefkit.management_resume import ManagementResume

http, native, projects, inputs = ui.http, ui.native, ui.projects, ui.inputs
case, pending, server = ui.case, ui.pending, ui.server
desktop, mv = ui.desktop, ui.mv


@pytest.fixture
def serve(http, server, monkeypatch):
    # ui.server installs the synthetic request and guards operation/dispatch.
    root = http.root.resolve()
    args = Namespace(dashboard_cmd="serve", root=str(root), sessions_dir=None,
                     mcp_audit_log=None, host="127.0.0.1", port=8123, open_browser=False)
    monkeypatch.setattr(os, "environ", {})

    def run(drive, authenticate=None, **flags):
        starts, served = [], []

        def provider(path):
            starts.append(path)
            return authenticate

        def bind(live):
            # TCPServer creates its socket before calling server_bind.
            sockets.undo()
            live.server_port = live.server_address[1]

        def loop(live):
            assert live.RequestHandlerClass is dashboard.DashboardHandler
            assert live.root == root and live.server_address == ("127.0.0.1", 8123)
            assert live.sessions_dir == root / "work/sessions"
            assert live.mcp_audit_log == root / "work/mcp/xid_audit.jsonl"
            assert starts == expected
            drive(live)
            served.append(True)

        assert dashboard.startup_provider is None
        expected = [] if authenticate is None else [root]
        if authenticate is not None:
            monkeypatch.setattr(dashboard, "startup_provider", provider)
        cls = dashboard.DashboardServer
        monkeypatch.setattr(cls, "server_bind", bind)
        monkeypatch.setattr(cls, "server_activate", lambda live: None)
        monkeypatch.setattr(cls, "serve_forever", loop)
        with monkeypatch.context() as sockets:
            sockets.setattr(socket, "socket", lambda *a, **kw: Mock(spec=["close"]))
            assert dashboard.cmd_dashboard(Namespace(**vars(args), **flags)) == 0
        assert served == [True] and starts == expected

    return run


def denied(live, pending, payload, **headers):
    before = pre.state(live, pending)
    status, response = ui.exchange(live, payload, **headers)
    assert 400 <= status < 500
    assert pre.state(live, pending) == before
    pending.api.confirm_resume.assert_not_called()
    return status, response


def capture(page, payload, token, status, response):
    query = dict(area="runtime", scope="request", pm_project=payload["pm_project"],
                 request_id=payload["question"], revision=payload["version"])
    record = dict(url=ui.ORIGIN + "/?" + urlencode(query), html=page.body,
                  payload=payload, csrf=token, status=status, response=response)
    print("W8MOVE " + json.dumps(record, ensure_ascii=True))


class NoResumeForm(HTMLParser):
    def handle_starttag(self, tag, attrs):
        if tag == "form":
            assert "data-resume" not in dict(attrs)


@pytest.mark.parametrize("anonymous", [False, True])
def test_no_http_or_startup_override(serve, pending, monkeypatch, anonymous):
    path = str(pending.path)
    monkeypatch.setenv("XREFKIT_MANAGEMENT_RESUME", path)
    monkeypatch.setenv("XREFKIT_STARTUP_PROVIDER", path)
    calls = []

    def authenticate(handler):
        calls.append(handler.command)
        return None

    def drive(live):
        before = pre.state(live, pending)
        assert not ui.Page(live, pending.ref).forms
        question, version = pending.ref
        query = dict(area="runtime", scope="request", pm_project=mv.A, request_id=question,
                     revision=version, principal="owner", session=pending.host.context.session,
                     management_resume=path, startup_provider=path)
        status, body = ui.exchange(live, path="/?" + urlencode(query))
        if status == 200:
            parser = NoResumeForm()
            parser.feed(body)
            parser.close()
        else:
            assert 400 <= status < 500
        payload = dict(pm_project=mv.A, question=question, version=version)
        denied(live, pending, payload, csrf=live.csrf_token)
        assert pre.state(live, pending) == before
        if anonymous:
            assert "GET" in calls and "POST" in calls

    serve(drive, authenticate if anonymous else None, management_resume=path, startup_provider=path)


@pytest.fixture
def identity(pending):
    ctx = pending.host.context
    auth = Namespace(principal=ctx.caller, session=ctx.session, intake=pending.api,
                     projects={mv.A: desktop.PROJECT}, scope=desktop.SCOPE,
                     operation=desktop.APPLY, calls=[])

    def authenticate(handler):
        assert isinstance(handler, dashboard.DashboardHandler)
        auth.calls.append(handler.command)
        if auth.principal is None:
            return None
        adapter = ManagementResume(auth.intake, auth.projects, auth.scope, auth.operation)
        return auth.principal, auth.session, adapter

    auth.authenticate = authenticate
    return auth


def form(live, pending, ref, goal):
    page = pre.read(live, pending)
    row, = page.forms
    token = row["data-csrf"]
    assert token and token != live.csrf_token and row["data-project"] == mv.A
    assert row["method"].lower() == "post" and row["action"] == ui.ENDPOINT
    select, = page.selects
    assert "required" in select and not {"multiple", "disabled"} & select.keys()
    (blank, _), (choice, label) = page.options
    assert blank["value"] == "" and "data-question" not in blank
    assert choice["value"] and not {"selected", "disabled"} & choice.keys()
    selected = choice["data-question"], int(choice["data-version"])
    assert (selected, label) == (ref, goal)
    pending.api.confirm_resume.assert_not_called()
    return dict(pm_project=mv.A, question=selected[0], version=selected[1]), token, page


def correct(pending, goal):
    correction = replace(desktop.target(pending.ref), goal=goal)
    updated, = pending.api.receive("fix", (correction,), selected=pending.ref)
    assert updated.status == "corrected"
    ref = updated.revision.question, updated.revision.version
    assert ref == (pending.ref[0], pending.ref[1] + 1)
    return ref


def test_interleaved_readers(serve, identity, pending):
    # The shared PM request already contains "upgrade". Keep both goals private.
    goal = "owner-only investigation"
    owner_ref = correct(pending, goal)
    other = desktop.Host(pending.repo, pending.clock)
    other.context = replace(other.context, caller="other")
    intake = desktop.client(other, pending.store, pending.clock)
    intake.confirm_resume = Mock(wraps=intake.confirm_resume)
    intake.operate = pending.api.operate
    result, = intake.receive("private", (replace(desktop.NEW, goal=pre.GOAL),), selected=None)
    assert result.status == "created"
    ref = result.revision.question, result.revision.version

    def drive(live):
        payload, token, first = form(live, pending, owner_ref, goal)
        assert pre.GOAL not in first.text and ref[0] not in first.body
        identity.principal, identity.session = other.context.caller, other.context.session
        identity.intake = intake
        second_payload, second_token, second = form(live, pending, ref, pre.GOAL)
        assert goal not in second.text and token not in second.body
        denied(live, pending, second_payload, csrf=token)
        denied(live, pending, payload, csrf=token)
        ctx = pending.host.context
        identity.principal, identity.session, identity.intake = ctx.caller, ctx.session, pending.api
        _, _, again = form(live, pending, owner_ref, goal)
        assert pre.GOAL not in again.text and second_token not in again.body
        intake.confirm_resume.assert_not_called()
        other.confirm.assert_not_called()
        other.execute.assert_not_called()

    serve(drive, identity.authenticate)


@pytest.mark.parametrize("change", [
    "principal", "session", "logout", "mapping", "pm", "scope", "operation", "revoked",
    "corrected", "origin", "no_origin", "peer", "host", "csrf", "missing", "global", "path", "identity",
])
def test_revalidate(serve, identity, pending, change):
    if change == "mapping":
        pending.host.allowed_projects = frozenset({desktop.PROJECT, pre.OTHER})
        question = replace(desktop.NEW, project=pre.OTHER, goal=pre.GOAL)
        other, = pending.api.receive("other", (question,), selected=None)
        assert other.status == "created"
        other_ref = other.revision.question, other.revision.version

    def drive(live):
        payload, token, page = form(live, pending, pending.ref, desktop.NEW.goal)
        assert "GET" in identity.calls
        identity.calls.clear()
        headers = dict(csrf=token)
        if change == "principal":
            identity.principal = "different"  # Same eligible Desktop reader and session.
        elif change == "session":
            identity.session = str(uuid4())
        elif change == "logout":
            identity.principal = None
        elif change == "mapping":
            identity.projects[mv.A] = pre.OTHER
            denied(live, pending, payload, csrf=token)
            assert "POST" in identity.calls
            payload, _, _ = form(live, pending, other_ref, pre.GOAL)
            identity.calls.clear()
        elif change == "pm":
            identity.projects[mv.B] = desktop.PROJECT
            payload["pm_project"] = mv.B
        elif change == "scope":
            identity.scope = "different"
        elif change == "operation":
            identity.operation = "investigate"
        elif change == "revoked":
            pending.host.allowed_projects = frozenset()
        elif change == "corrected":
            revised = correct(pending, "revised goal")
        elif change == "path":
            payload["path"] = str(pending.path)
        elif change == "identity":
            payload.update(principal=identity.principal, session=identity.session)
        else:
            headers.update({
                "origin": dict(origin="http://foreign.invalid"), "no_origin": dict(origin=None),
                "peer": dict(peer="192.0.2.1"),
                "host": dict(host="foreign.invalid:8123", origin="http://foreign.invalid:8123"),
                "csrf": dict(csrf="wrong"), "missing": dict(csrf=None),
                "global": dict(csrf=live.csrf_token),
            }[change])
        status, response = denied(live, pending, payload, **headers)
        if change in {"corrected", "revoked"}:
            if change == "corrected":
                form(live, pending, revised, "revised goal")
            else:
                refreshed = pre.read(live, pending)
                assert not refreshed.forms and not refreshed.options
                pending.api.confirm_resume.assert_not_called()
            capture(page, payload, token, status, response)
        if change in {"principal", "session", "logout", "mapping", "scope", "operation"}:
            assert "POST" in identity.calls

    serve(drive, identity.authenticate)


def test_fresh_session_resume(serve, identity, pending):
    identity.session = str(uuid4())
    pending.host.context = replace(pending.host.context, session=identity.session)

    def drive(live):
        payload, token, page = form(live, pending, pending.ref, desktop.NEW.goal)
        before = pre.state(live, pending)
        status, body = ui.exchange(live, payload, csrf=token)
        assert status == 200 and json.loads(body) == dict(status="resumed", ref=list(pending.ref))
        pending.api.confirm_resume.assert_called_once_with("再開", desktop.PROJECT, selected=pending.ref)
        pre.check_writes(live, pending, before)
        saved = pre.state(live, pending)
        assert ui.exchange(live, payload, csrf=token) == (status, body)
        assert pre.state(live, pending) == saved
        assert identity.calls == ["GET", "POST", "POST"]
        capture(page, payload, token, status, body)

    serve(drive, identity.authenticate)
