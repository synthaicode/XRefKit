"""W7 offline screen supplement. Browser layout and history belong to the coordinator.

Proposed T15 contract: server.management_answer is absent by default. On a
current request the enabled form exposes data-csrf and data-report-digest.
POST JSON to /api/management/answer. After local transport and current-view
checks call management_answer(project, request_id, revision, expected_digest,
text) once. The trusted host checks authority and compares the live digest
inside its write transaction, returning True only on commit. read_inputs
projects the stored plain text as role["answer"]. No approval authority.
"""

from collections import Counter
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
from importlib import import_module
from io import BytesIO
import json
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest

import test_management_views as mv

http, native, projects, inputs = mv.http, mv.native, mv.projects, mv.inputs
A, B, history = mv.A, mv.B, mv.history
desktop = import_module(f"packages.{mv.PM.name}.tests.test_desktop_intake")
case, pending = desktop.case, desktop.pending
TITLE = "複数の管理案件を切り替えた後も調査実行の停止理由とテスト失敗報告および実行ログの照合状況を要求ごとに追跡する（末尾確認）"
TARGET = dict(pm_project=A, request_id="Q", revision=2)
ANSWER = "<b>承認</b>"


def inquiry(trace, run, rid, rev):
    key = f"{run}-{rid}"
    trace["mappings"].append(dict(trace["scope"], relationship="inquiry", mapping_id=key,
                                  request_id=rid, request_revision=rev, run_id=run,
                                  source_ref=f"ledger/{key}"))


def seed_screen(root, data):
    """Coordinator seed for the same read_inputs adapter as mv.inputs."""
    for project in (A, B):
        row = data[project]
        row["trace"].update(sources=[], steps=[], mappings=[])
        (root / project / history.PROCESS).write_text('{"schema_version":1,"events":[]}', "utf-8")
        row["roles"][0]["reports"].append(
            dict(role="review", recipient="pm", status="unanswered", question=f"範囲確認 {project}"))
    a = data[A]
    old, current, other = a["versions"]
    a["versions"] = [old, replace(current, request=replace(current.request, criteria=(TITLE,))), other,
                     mv.ledger.Version(("T", 1), None, mv.ledger.Request("T", "owner", ("対象外調査",), (), ()))]
    data[B]["versions"] = data[B]["versions"][:2]
    role, = a["roles"]
    answered, question = role["reports"]
    answered["impact"] = "テスト失敗"
    role.update(process=dict(status="halted", source_ref="investigation/I", reason="調査中断"))
    inquiry(a["trace"], "I", "Q", 2)  # No corresponding log in the manifest.
    a["roles"].extend([
        dict(request_id="S", request_revision=1, reports=[dict(question, question="追加確認")]),
        dict(request_id="T", request_revision=1, reports=[dict(answered, impact="なし", consequence="変更不要")]),
    ])
    return a


def states(page):
    return {tag["data-state"] for tag in page.tags if "data-state" in tag}


class RequestPage(mv.View):
    def __init__(self, http, rid, rev):
        self.elements, self.opened = [], []
        super().__init__(mv.ok(http(area="runtime", scope="request", pm_project=A,
                                    request_id=rid, revision=rev)))
        assert self.tags[0]["data-management"] == "request"

    def handle_starttag(self, tag, attrs):
        super().handle_starttag(tag, attrs)
        if self.depth and tag in ("article", "span", "a", "button"):
            self.opened.append((tag, dict(attrs), len(self.words)))

    def handle_endtag(self, tag):
        if self.depth and self.opened and self.opened[-1][0] == tag:
            name, attrs, start = self.opened.pop()
            text = "".join(self.words[start:])
            self.elements.append((name, attrs, "".join(text.split())))
        super().handle_endtag(tag)

    def row(self, label):
        value, = [s for tag, _, s in self.elements if tag == "article" and s.startswith(label)]
        return value


def test_first_reports_without_progress_and_halted_investigation(http, inputs):
    seed_screen(http.root, inputs)
    repo = mv.view(http)
    assert repo.tags[0]["data-request-count"] == "3"
    assert mv.view(http, pm_project=B).tags[0]["data-request-count"] == "1"
    assert TITLE in repo.text and "実行 0件" in repo.text and "未着手" not in repo.text
    for rid, rev, label, finding in (("Q", "2", "design回答済み", "テスト失敗"),
                                     ("S", "1", "review未回答", "追加確認"),
                                     ("T", "1", "design回答済み", "影響なし")):
        link, = repo.matching(scope="request", pm_project=A, request_id=rid, revision=rev)
        page = mv.View(mv.ok(http(**link)))
        report = next(i for i, tag in enumerate(page.tags) if "data-first-reports" in tag)
        assert report < next(i for i, tag in enumerate(page.tags) if "data-plans" in tag)
        first = "".join(page.text.split()).split("第一報", 1)[1].split("判断と工程", 1)[0]
        assert label in first and finding in first
        assert "未着手" not in page.text and not any("plan_hash" in q for q in page.links)
    page = RequestPage(http, "Q", 2)
    assert TITLE in page.text
    assert "テスト失敗" in page.row("design回答済み")
    assert any(attrs.get("data-state") == "halted" and "停止" in text
               for _, attrs, text in page.elements)
    assert any(tag == "article" and "investigation/I" in text and "ログ未照合" in text
               for tag, _, text in page.elements)
    assert "halted" in states(page) and not states(page) & {"failed", "human_pending"}
    assert "人の判断待ち" not in page.text


def digest(reports):
    payload = [A, "Q", 2, reports]
    return sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":")).encode()).hexdigest()


def exchange(server, payload=None, *, host="localhost:8123", csrf="fixture", **query):
    path = "/?" + urlencode(dict(area="runtime", scope="request", **(TARGET | query)))
    method, body = "GET", b""
    if payload is not None:
        method, path = "POST", "/api/management/answer"
        body = json.dumps(payload, ensure_ascii=False).encode()
    headers = (f"{method} {path} HTTP/1.0\r\nHost: {host}\r\nX-XRefKit-CSRF: {csrf}\r\n"
               f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n")
    output = BytesIO()
    mv.MemoryHandler((BytesIO(headers.encode() + body), output), ("127.0.0.1", 1), server)
    head, response = output.getvalue().split(b"\r\n\r\n", 1)
    return int(head.split()[1]), response.decode()


def rendered(server, **query):
    return mv.View(mv.ok(exchange(server, **query)))


@pytest.fixture
def editor(http, inputs):
    row = seed_screen(http.root, inputs)["roles"][0]
    server = SimpleNamespace(root=http.root, sessions_dir=http.root / "work/sessions",
                             mcp_audit_log=http.root / "audit.jsonl", server_port=8123,
                             server_address=("127.0.0.1", 8123), csrf_token="fixture",
                             approval_verifier=None, governance_host_verifier=None)
    host = SimpleNamespace(calls=[], writes=[], allowed=True, race=lambda: None)

    def commit(project, request_id, revision, expected_digest, text):
        host.calls.append((project, request_id, revision, expected_digest, text))
        host.race()
        latest = max(v.ref[1] for v in inputs[A]["versions"] if v.ref[0] == "Q")
        if (not host.allowed or (project, request_id, revision) != (A, "Q", 2)
                or revision != latest or expected_digest != digest(row["reports"])):
            return False
        host.writes.append(text)
        row["answer"] = text
        return True

    assert not any("data-report-digest" in t for t in rendered(server).tags)
    server.management_answer = commit
    page = rendered(server)
    form, = [t for t in page.tags if "data-report-digest" in t]
    assert form["data-csrf"] == server.csrf_token
    assert form["data-report-digest"] == digest(row["reports"])
    payload = dict(TARGET, report_digest=form["data-report-digest"], text=ANSWER)
    return server, host, row, payload


def test_answer_guards_and_literal_commit(editor, inputs):
    server, host, row, payload = editor
    before, disk = deepcopy(inputs), mv.files(server.root)
    callback = server.management_answer
    del server.management_answer
    assert exchange(server, payload)[0] in (403, 404, 405)
    server.management_answer = callback
    for headers in (dict(host="remote.invalid"), dict(csrf="wrong")):
        assert exchange(server, payload, **headers)[0] == 403
    for change in (dict(pm_project=B), dict(request_id="S"), dict(revision=1),
                   dict(report_digest="0" * 64), dict(text={"policy": "go"}),
                   dict(policy="go"), dict(dispatch=True)):
        assert exchange(server, payload | change)[0] in (400, 403, 404, 409, 422)
    assert not host.calls and inputs == before and mv.files(server.root) == disk
    assert exchange(server, payload)[0] in (200, 201, 204)
    assert host.calls == [(A, "Q", 2, payload["report_digest"], ANSWER)]
    assert host.writes == [ANSWER] and row["answer"] == ANSWER
    before[A]["roles"][0]["answer"] = ANSWER
    body = mv.ok(exchange(server))
    assert "&lt;b&gt;承認&lt;/b&gt;" in body and ANSWER not in body
    assert ANSWER in mv.View(body).text and ANSWER not in rendered(server, pm_project=B).text
    assert inputs == before and mv.files(server.root) == disk


@pytest.mark.parametrize("when", ["reload", "version", "commit", "new_head", "permission", "scope"])
def test_stale_answer_never_commits(editor, inputs, when):
    server, host, row, payload = editor

    def revise():
        row["reports"][1]["question"] = "改訂済み"

    def new_head():
        current = inputs[A]["versions"][1]
        inputs[A]["versions"].append(replace(current, ref=("Q", 3), prior=2))

    if when == "reload":
        revise()
        fresh = rendered(server)
        assert "改訂済み" in fresh.text
        assert any(t.get("data-report-digest") == digest(row["reports"]) != payload["report_digest"]
                   for t in fresh.tags)
    elif when == "version":
        new_head()
        assert not any("data-report-digest" in t for t in rendered(server).tags)
    elif when in ("commit", "new_head"):
        host.race = revise if when == "commit" else new_head
    elif when == "permission":
        host.race = lambda: setattr(host, "allowed", False)
    else:
        (server.root / A / history.PROCESS).unlink()
    before = mv.files(server.root)
    assert exchange(server, payload)[0] in (403, 404, 409, 412)
    expected = [(A, "Q", 2, payload["report_digest"], ANSWER)]
    assert host.calls == (expected if when in ("commit", "new_head", "permission") else [])
    assert not host.writes and "answer" not in row and mv.files(server.root) == before


def test_history_scope_and_hidden_counts(editor, inputs, http):
    server, _, _, _ = editor
    current, old, other = rendered(server), rendered(server, revision=1), rendered(server, pm_project=B)
    assert len({p.tags[0]["data-identity"] for p in (current, old, other)}) == 3
    assert not any("data-report-digest" in t for t in old.tags)
    assert TITLE not in old.text and TITLE not in other.text and "範囲確認 work/B" in other.text
    assert any(t.get("id") == "draft" for t in current.tags)
    hidden = mv.ledger.Request("SECRET", "owner", ("private criterion",), (), ())
    inputs[B]["versions"].append(mv.ledger.Version(("SECRET", 1), None, hidden))
    (server.root / B / history.PROCESS).unlink()
    for revision in (1, 2):
        denied = exchange(server, pm_project=B, revision=revision)
        assert denied[0] in (403, 404)
        assert denied == exchange(server, pm_project="work/absent", revision=revision)
    overview = mv.ok(http(area="runtime", scope="repository"))
    assert all(token not in overview for token in ("work/B", "SECRET", "private criterion"))
    assert mv.View(overview).tags[0]["data-request-count"] == "3"
    assert rendered(server).tags[0]["data-request-count"] == "3"


def seed_mixed(data):
    trace = data[A]["trace"]
    for run in ("K", "U"):
        trace["sources"].append(dict(trace["scope"], kind="skill_run", path=f"{run}.md",
                                     content=history.markdown(run, f"attempt-{run}", "inquiry")))
    inquiry(trace, "K", "Q", 2)


def test_distinct_runs_and_memberships(http, inputs):
    seed_mixed(inputs)
    before = mv.files(http.root)
    listing = mv.view(http, "execution")
    links = [q for q in listing.matching(scope="execution") if "run_id" in q]
    assert "実行 4件" in listing.text
    assert Counter(q["run_id"] for q in links) == Counter(["R", "K", "A1", "U"])
    for q in links:
        assert q["pm_project"] == A
        page = mv.View(mv.ok(http(**q)))
        parents = [(p["request_id"], p["revision"]) for p in page.matching(scope="request")
                   if "request_id" in p]
        run = q["run_id"]
        assert sorted(parents) == {"R": [("Q", "2"), ("S", "1")], "K": [("Q", "2")],
                                   "A1": [], "U": []}[run]
        assert states(page) & {"repository_common", "unlinked"} == {
            "A1": {"repository_common"}, "U": {"unlinked"}}.get(run, set())
    for rid, rev, expected in (("Q", 2, ["R", "K"]), ("S", 1, ["R"]), ("Q", 1, [])):
        page = mv.view(http, "request", request_id=rid, revision=rev)
        assert Counter(q["run_id"] for q in page.links if "run_id" in q) == Counter(expected)
    assert mv.files(http.root) == before


def test_investigation_and_policy_do_not_resolve_conflict(http, inputs, pending):
    a = inputs[A]
    trace = a["trace"]
    step = trace["steps"][0]
    root = http.root / A
    sources = trace["sources"]
    trace["sources"] = [history.source(trace, history.ASK)]
    (root / history.PROCESS).write_text('{"schema_version":1,"events":[]}', "utf-8")
    trace["steps"] = []
    trace["mappings"] = []
    inquiry(trace, "A1", "Q", 1)
    row = a["roles"][0]
    row.update(request_revision=1, process=dict(status="investigation_complete"),
               conflict=dict(status="open", reason="調整条件未成立"),
               decision_request=dict(status="pending", recipient="human"))
    pending.collect("A")
    pending.collect("B")
    assert not pending.ready().planning
    page = mv.request_view(http, 1)
    assert {"request_incomplete", "conflict_open", "human_pending"} <= states(page)
    assert page.matching(run_id="A1") and not any("plan_hash" in q for q in page.links)
    policy = pending.decide()
    assert pending.ready().planning
    row.update(decision_request=None, decision=dict(id="D1", policy=policy.decision, actor=policy.actor))
    decided = mv.request_view(http, 1)
    assert "conflict_open" in states(decided) and "human_pending" not in states(decided)
    assert "調整条件未成立" in decided.text and "D1" in decided.text
    row["conflict"] = None
    for rid in ("R4", "R5", "R6"):
        request = mv.ledger.Request(rid, "owner", (f"criterion-{rid}",), (), ())
        a["versions"].append(mv.ledger.Version((rid, 1), None, request))
    a["lineage"] = [
        dict(trace["scope"], verified=True, source_ref=f"ledger/{parent}/{child}", kind=kind,
             parent_id=parent, parent_revision=1, child_id=child, child_revision=1)
        for branch in ("R4", "R5")
        for kind, parent, child in (("split", "Q", branch), ("merge", branch, "R6"))
    ]
    # S v1 exists but none of these rows establishes a verified edge to it.
    for i, change in enumerate((dict(project=B), dict(verified=False), dict(source_ref=""),
                                dict(kind="other"), dict(child_revision=99), dict(parent_revision=99))):
        a["lineage"].append(dict(a["lineage"][0], child_id="S", source_ref=f"ledger/Q/S/{i}") | change)
    trace["sources"] = sources
    (root / history.PROCESS).write_bytes(history.source(trace, history.PROCESS)["content"])
    trace["steps"].append(dict(step, request_revision=1))
    page = mv.request_view(http, 1)
    assert page.text.index("impact-work/A") < page.text.index("D1") < page.text.index(step["plan_hash"])
    assert page.matching(panel="plans", from_request_id="Q", from_revision="1", plan_hash=step["plan_hash"])
    assert page.matching(run_id="A1") and not mv.request_view(http).matching(run_id="A1")

    master = history.process._events(root)[0]["value"]
    detail = history.process._read(root / step["revision_source"])["plan"]
    detail["tasks"][0]["duration"] += 1
    entry = history.schedule.read_history(root)["entries"][0]
    metadata = {k: entry[k] for k in history.META}
    metadata["approval"]["record_ref"] = "decisions/detail/2"
    revised = history.publish(root, master, detail, metadata, step["plan_hash"])
    trace["sources"] = [dict(source, **trace["scope"]) for source in history.capture(root)]
    trace["steps"].append(dict(revised, **trace["scope"]))

    def follow(page, rid):
        link, = page.matching(scope="request", pm_project=A, request_id=rid, revision="1")
        return mv.View(mv.ok(http(**link)))

    original = follow(mv.view(http), "Q")
    assert not original.matching(scope="request", request_id="S")
    assert not mv.view(http, "request", request_id="S", revision=1).matching(scope="request", request_id="Q")
    merged = mv.view(http, "request", request_id="R6", revision=1)
    for branch in ("R4", "R5"):
        child = follow(original, branch)
        assert follow(child, "R6").tags[0]["data-identity"] == merged.tags[0]["data-identity"]
        back = follow(merged, branch)
        assert back.tags[0]["data-identity"] == child.tags[0]["data-identity"]
        source = follow(back, "Q")
        assert source.text.index("impact-work/A") < source.text.index("D1")
        plans = source.matching(panel="plans", from_request_id="Q", from_revision="1")
        assert revised["plan_hash"] != step["plan_hash"]
        assert {p["plan_hash"] for p in plans if "plan_hash" in p} == {step["plan_hash"], revised["plan_hash"]}
        assert source.matching(run_id="A1")
        assert "D1" not in child.text and not child.matching(run_id="A1")
    for other in (merged, mv.request_view(http)):
        assert "D1" not in other.text and not other.matching(run_id="A1")
    run, = original.matching(run_id="A1")
    parents = mv.View(mv.ok(http(**run))).matching(scope="request")
    assert [(p["request_id"], p["revision"]) for p in parents if "request_id" in p] == [("Q", "1")]


def test_four_intakes_three_tasks_one_confirmed_request(http, pending, monkeypatch):
    from xrefkit import management_views

    # pending created the first receipt. Explicitly confirm the same ledger
    # identity for each resume, without deriving it from a task or its title.
    receipts = [pending.ref]
    for turn in ("second", "third", "fourth"):
        result, = pending.api.receive(turn, (desktop.target(pending.ref, "resume"),), selected=pending.ref)
        assert result.status == "resumed"
        receipts.append((result.revision.question, result.revision.version))
    assert len(receipts) == 4 and set(receipts) == {pending.ref}
    rid, rev = pending.ref
    root = http.root / A
    root.mkdir()
    host = mv.roles.Host(root)
    client, issue = mv.roles.approved(host)
    data = management_views.read_inputs(http.root, A)
    trace = data["trace"]
    entry = history.schedule.read_history(root)["entries"][-1]
    for task in host.tasks():
        trace["steps"].append(dict(trace["scope"], request_id=rid, request_revision=rev,
                                   plan_hash=issue.plan_hash, plan=entry["plan"], revision=entry["revision"],
                                   revision_source=entry["source"], detail_plan=task["detail_plan"],
                                   task=task["id"], step_id="verify"))
    assert len({s["task"] for s in trace["steps"]}) == 3
    version = mv.ledger.Version(pending.ref, None, mv.ledger.Request(rid, "owner", ("upgrade",), (), ()))
    task = mv.roles.ref()
    key = "start/delivery/assemble"

    def read_inputs(base, project):
        assert base == http.root and project == A
        # Project the same preflight used by RoleProcess.start, without dispatch.
        try:
            client._start_check(issue, task, key, history.process._events(root))
        except ValueError as exc:
            assert "missing permission" in str(exc)
            status = "denied"
        else:
            status = "granted"
        row = dict(request_id=rid, request_revision=rev, reports=[], decision=None,
                   permission=dict(status=status, source_ref=key))
        return dict(deepcopy(data), versions=[version], roles=[row])

    monkeypatch.setattr(management_views, "read_inputs", read_inputs)
    before = mv.files(root)
    assert mv.view(http).tags[0]["data-request-count"] == "1"
    for permission in ("denied", "granted"):
        if permission == "granted":
            host.grant(issue, "start", key, task=task["task"])
        page = RequestPage(http, rid, rev)
        assert page.matching(panel="plans", plan_hash=issue.plan_hash)
        assert any(t.get("data-policy") == "unknown" for t in page.tags)
        assert any(t.get("data-permission") == permission for t in page.tags)
        assert "不明" in page.row("方針")
        assert permission in page.row("操作許可") and key in page.row("操作許可")
        controls = [label for tag, _, label in page.elements if tag in ("a", "button")]
        controls.extend(str(attrs) for attrs in page.tags if any(
            k in attrs for k in ("href", "action", "formaction", "onclick", "data-start",
                                 "data-action", "aria-label", "value", "role", "type")))
        assert not any("開始" in s or "start" in s.lower() for s in controls)
        mv.roles.no_dispatch(root)
        assert mv.files(root) == before
        if permission == "denied":
            with pytest.raises(ValueError, match="missing permission"):
                client.start(issue, task, key, mv.roles.DAY, mv.roles.forbidden)
            assert mv.files(root) == before
            for advance in (history.process.advance, history.process_blocks.advance):
                try:
                    outcome = advance(root, mv.roles.DAY, mv.roles.forbidden)
                except ValueError:
                    pass
                else:
                    assert outcome["stop"] and not outcome.get("results") and not outcome.get("dispatch_ids")
                mv.roles.no_dispatch(root)
                assert mv.files(root) == before


def test_request_query_is_not_a_post_route(http, inputs):
    assert http(method="POST", area="runtime", scope="request", **TARGET)[0] in (403, 404, 405)
