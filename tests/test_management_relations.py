"""W6c T18/T19. Proposed trusted relation rows and server-rendered state names."""

from contextlib import closing
from copy import deepcopy
from datetime import datetime
from hashlib import sha256
import json
import sqlite3
from unittest.mock import patch
from urllib.parse import parse_qsl, urlsplit

import pytest

from test_management_views import (
    A, B, View, files, history, http, inputs, ledger, native, ok, projects,
    request_view, roles, view,
)


ISSUE = dict(area="quality", pm_project=A, issue_id="J")
XID = dict(area="runtime", panel="xids", pm_project=A, xid="ABCDEF123456")
Q = dict(area="runtime", pm_project=A, scope="request", request_id="Q", revision="2")
S = dict(Q, request_id="S", revision="1")
ASK = dict(area="runtime", pm_project=A, scope="execution", source=history.ASK, run_id="A1")
RUN = dict(ASK, source=history.RUN, run_id="R")


def inquiry(scope):
    return dict(scope, mapping_id="I", relationship="inquiry", request_id="Q",
                request_revision=2, run_id="A1", source_ref="ledger/I")


def edges(trace):
    row = dict(trace["scope"], verified=True, source_ref="checks/relations")
    issues = [dict(row, issue_id="J", request_id=rid, request_revision=rev)
              for rid, rev in (("Q", 2), ("S", 1))]
    knowledge = [dict(row, xid=XID["xid"], path=path, run_id=rid,
                      sha256=sha256(history.source(trace, path)["content"]).hexdigest())
                 for path, rid in ((history.ASK, "A1"), (history.RUN, "R"))]
    return dict(issues=issues, knowledge=knowledge)


@pytest.fixture
def relations(inputs, native):
    data = inputs[A]
    trace = data["trace"]
    trace["mappings"] = [inquiry(trace["scope"]), trace["mappings"][1]]
    data.update(edges(trace))
    return data


class Console(View):
    """Collect local anchors outside the management view. Scripts are text."""

    def handle_starttag(self, tag, attrs):
        super().handle_starttag(tag, attrs)
        if tag == "a" and not self.depth:
            url = urlsplit(dict(attrs).get("href", ""))
            if not url.scheme and not url.netloc and url.path in ("", "/"):
                pairs = parse_qsl(url.query, keep_blank_values=True)
                assert len(dict(pairs)) == len(pairs)
                self.links.append(dict(pairs))


def targets(page, scope):
    key = "request_id" if scope == "request" else "run_id"
    fields = (key, "revision" if scope == "request" else "source", "pm_project")
    return {tuple(link.get(k) for k in fields)
            for link in page.matching(scope=scope) if key in link}


def test_round_trip(http, relations):
    def follow(page, route):
        links = page.matching(**route)
        assert links, route
        body = ok(http(**links[0]))
        if "scope" in route:
            result = View(body)
            assert result.tags[0]["data-management"] == route["scope"]
            return result
        assert f'data-console-area="{route["area"]}"' in body
        assert not View(body).tags
        return Console(body)

    page = request_view(http)
    for route in (ASK, XID, RUN, S, ISSUE, Q, ISSUE, S, RUN, XID, ASK, Q):
        page = follow(page, route)
        if route == ISSUE:
            assert targets(page, "request") == {("Q", "2", A), ("S", "1", A)}
        elif route == XID:
            assert targets(page, "execution") == {("A1", history.ASK, A), ("R", history.RUN, A)}
        elif route in (ASK, RUN):
            parent = Q if route == ASK else S
            assert targets(page, "request") == {(parent["request_id"], parent["revision"], A)}
        else:
            child = ASK if route == Q else RUN
            assert targets(page, "execution") == {(child["run_id"], child["source"], A)}
    old = request_view(http, 1)
    assert not old.matching(issue_id="J") and not targets(old, "execution")
    assert not request_view(http, pm_project=B).matching(issue_id="J")
    assert not view(http, "execution", B, source=history.RUN, run_id="R").matching(xid=XID["xid"])


@pytest.mark.parametrize("field", [
    "repository", "workspace", "copy", "project", "verified", "source_ref",
    "request_revision", "path", "run_id", "sha256", "content",
])
def test_recheck(http, relations, field):
    bad = dict(project=B, verified=False, source_ref="", request_revision=99,
               path=history.RUN, run_id="R", sha256="0" * 64)
    for kind, detail, legacy in (("issues", Q, ISSUE), ("knowledge", ASK, XID)):
        rows = relations[kind]
        if field not in rows[0] and not (kind == "knowledge" and field == "content"):
            continue
        assert View(ok(http(**detail))).matching(**legacy)
        assert Console(ok(http(**legacy))).matching(**detail)
        if field == "content":
            history.source(relations["trace"], history.ASK)["content"] += b"changed"
        else:
            rows[0][field] = bad.get(field, "foreign")
        assert not View(ok(http(**detail))).matching(**legacy)
        back = Console(ok(http(**legacy)))
        assert not back.matching(**detail)
        assert back.matching(**(S if kind == "issues" else RUN))


def test_hidden_and_unverified_inputs(http, relations):
    relations["roles"][0]["reports"][0]["impact"] = "issue_id=J xid=ABCDEF123456 A1"
    issue, knowledge = relations.pop("issues")[0], relations.pop("knowledge")[0]
    queries = (Q, ASK, ISSUE, XID, dict(area="runtime", scope="repository", pm_project=A))

    def responses():
        return [ok(http(**q)) for q in queries]

    with patch("xrefkit.dashboard.datetime", wraps=datetime) as clock:
        clock.now.return_value = datetime(2026, 12, 1)
        baseline = responses()
        assert not View(baseline[0]).matching(issue_id="J")
        assert not View(baseline[0]).matching(xid=XID["xid"])
        assert not View(baseline[1]).matching(xid=XID["xid"])
        assert not targets(Console(baseline[2]), "request")
        assert not targets(Console(baseline[3]), "execution")
        for route, detail in ((ISSUE, Q), (XID, ASK)):
            origin = {"from_" + k: v for k, v in detail.items() if k not in ("area", "pm_project")}
            assert not Console(ok(http(**route, **origin))).matching(**detail)
        relations.update(issues=[dict(issue, project=B, issue_id="SECRET"),
                                 dict(issue, request_id="PRIVATE")],
                         knowledge=[dict(knowledge, project=B, xid="123456ABCDEF"),
                                    dict(knowledge, run_id="HIDDEN")])
        assert responses() == baseline


def save_requests(root, repo):
    with closing(sqlite3.connect(root / "request-ledger.sqlite3")) as db:
        for rev in (1, 2):
            req = ledger.Request("Q", "owner", (f"criterion-{rev}",), (), ())
            ledger.save(db, repo, req, expected=rev - 1)
        db.commit()


def test_disk_states(http, projects):
    from xrefkit.management_views import read_inputs

    root = http.root / A
    scope = dict(history.SCOPE, workspace=".", project=A)
    trace = dict(version=1, scope=scope, generation={}, steps=[], withdrawals=[],
                 mappings=[inquiry(scope)], sources=[dict(scope, path=history.ASK, kind="skill_run")])
    (root / ".pm-trace.json").write_text(json.dumps(trace), "utf-8")
    save_requests(root, scope["repository"])
    sidecar = root / ".pm-relations.json"
    data = edges(read_inputs(http.root, A)["trace"])
    data["issues"].pop()  # Only Q is in this ledger.
    report = dict(role="design", recipient="pm", status="answered", impact="影響なし",
                  consequence="keep API", evidence=[dict(ref="checks/design")],
                  uncertainty="none", dissent="timing", investigated_scope=["design"])
    role = dict(scope, request_id="Q", request_revision=2, source_ref="roles/2",
                reports=[report, dict(role="ops", recipient="pm", status="unanswered", question="when?")],
                decision=None, decision_request=dict(status="pending", recipient="human"),
                conflict=dict(status="open", source_ref="conflicts/2"),
                process=dict(status="investigation_complete", source_ref=history.ASK))
    data["roles"] = [role]
    baseline = ok(http(**Q))

    def check(pending):
        sidecar.write_text(json.dumps(data), "utf-8")
        before = files(http.root)
        page = request_view(http)
        assert page.matching(**ISSUE) and page.matching(**ASK)
        assert View(ok(http(**ASK))).matching(**XID)
        assert all(s in page.text for s in ("checks/design", "影響なし", "conflicts/2"))
        assert "design　回答済み" in page.text and "ops　未回答" in page.text
        states = {tag.get("data-state") for tag in page.tags}
        assert {"conflict_open", "investigation_complete", "request_incomplete"} <= states
        assert "request_complete" not in states
        assert ("human_pending" in states) == pending
        assert any(t.get("data-policy") == ("unknown" if pending else "recorded") for t in page.tags)
        assert "checks/design" not in request_view(http, 1).text
        for path in ("/?area=quality&issue_id=J", "/?area=runtime&panel=xids", "/api/management"):
            assert http(path, method="POST")[0] in (404, 405)
        assert files(http.root) == before
        return page

    check(True)
    role.update(decision=dict(policy="retain interface", actor="owner", id="P2"), decision_request=None)
    assert "retain interface" in check(False).text
    sidecar.unlink()
    assert ok(http(**Q)) == baseline
    for invalid in (dict(role, project=B), dict(role, request_revision=3),
                    dict(role, request_revision="2"), {k: v for k, v in role.items() if k != "copy"}):
        sidecar.write_text(json.dumps(dict(roles=[invalid])), "utf-8")
        assert ok(http(**Q)) == baseline


def test_native_journal_has_no_request_parent(http):
    from xrefkit.management_views import read_inputs

    root = http.root / A
    root.mkdir()
    host = roles.Host(root)
    host.reports[0]["impact"] = "journal-only"
    host.records["p1"]["reports"] = deepcopy(host.reports)
    host.decision = deepcopy(host.records["p1"])
    roles.approved(host)
    save_requests(root, read_inputs(http.root, A)["trace"]["scope"]["repository"])
    assert "journal-only" in view(http).text
    for revision in (1, 2):
        assert "journal-only" not in ok(http(**dict(Q, revision=revision)))
