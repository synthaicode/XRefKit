"""W6c offline HTTP acceptance. Browser history, races and layout are separate.

Proposed observation contract: read_inputs(root, project_key) returns a dict
with trace (rebuild kwargs except authorization), versions and roles (raw
report/decision and process evidence per request revision). Server-rendered
data-management="<scope>" encloses the projection, with data-request-count
on the repository view and data-state on status elements. Execution source
is the scoped trace path. No extra HTTP endpoint is needed.
"""

from contextlib import closing
from copy import deepcopy
from html.parser import HTMLParser
from importlib import import_module, metadata
from io import BytesIO
import json
from pathlib import Path
import shutil
import sqlite3
import sys
import tomllib
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qsl, urlencode, urlsplit

import pytest

from xrefkit import dashboard

# Reuse the package's synthetic fixture (including real PM replay and chart
# generation). Its sibling test_process reads distribution metadata on import.
PM = Path(__file__).resolve().parents[1] / "packages/xrefkit-skills-project-management"
VERSION = tomllib.loads((PM / "pyproject.toml").read_text("utf-8"))["project"]["version"]
installed_version = metadata.version


def source_version(name):
    return VERSION if name == PM.name else installed_version(name)


with patch.object(sys, "path", [str(PM / "src"), *sys.path]), patch.object(
    metadata, "version", source_version
):
    history = import_module(f"packages.{PM.name}.tests.test_trace_history")
    roles = import_module(f"packages.{PM.name}.tests.test_role_process")
    from xrefkit_skills_project_management import request_ledger as ledger

native = history.native
A, B = "work/A", "work/B"
PANELS = "plans overview attention missing-information analysis xids decision-trace flows evidence closure handoff recovery"
ROUTES = [dict(area="runtime", panel=p) for p in PANELS.split()] + [
    dict(area="quality", issue_id="synthetic"), dict(area="evaluation"), dict(area="governance")
]


class MemoryHandler(dashboard.DashboardHandler):
    def setup(self):
        self.rfile, self.wfile = self.request

    def finish(self):
        pass

    def log_message(self, *args):
        pass


@pytest.fixture
def http(tmp_path, monkeypatch):
    monkeypatch.setattr(roles.public_skill, "urlopen", roles.forbidden)
    root = tmp_path / "repo"
    sessions = root / "work/sessions"
    sessions.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
    server = SimpleNamespace(root=root, sessions_dir=sessions, mcp_audit_log=root / "audit.jsonl",
                             server_address=("127.0.0.1", 8123), server_port=8123,
                             csrf_token="fixture", approval_verifier=None, governance_host_verifier=None)

    def send(path="/", *, method="GET", **params):
        url = path + ("?" + urlencode(params, doseq=True) if params else "")
        request = (f"{method} {url} HTTP/1.0\r\nHost: localhost:8123\r\n"
                   "X-XRefKit-CSRF: fixture\r\nContent-Length: 2\r\n\r\n{}")
        output = BytesIO()
        MemoryHandler((BytesIO(request.encode()), output), ("127.0.0.1", 1), server)
        headers, body = output.getvalue().split(b"\r\n\r\n", 1)
        return int(headers.split()[1]), body.decode()

    send.root = root
    return send


def ok(response):
    status, body = response
    assert status == 200, body[:300]
    return body


class View(HTMLParser):
    """Ignore the console's other panels and inline templates."""

    def __init__(self, body):
        super().__init__()
        self.tags, self.links, self.words = [], [], []
        self.container, self.depth = None, 0
        self.feed(body)
        self.close()
        self.text = " ".join(self.words)

    def handle_starttag(self, tag, attrs):
        row = dict(attrs)
        if "data-management" in row:
            self.container = tag
        if tag == self.container:
            self.depth += 1
        if self.depth:
            self.tags.append(row)
            if tag == "a" and "href" in row:
                url = urlsplit(row["href"])
                assert not url.scheme and not url.netloc
                pairs = parse_qsl(url.query, keep_blank_values=True)
                assert len(dict(pairs)) == len(pairs)
                if url.path in ("", "/"):
                    self.links.append(dict(pairs))

    def handle_endtag(self, tag):
        if tag == self.container and self.depth:
            self.depth -= 1
            if not self.depth:
                self.container = None

    def handle_data(self, data):
        if self.depth:
            self.words.append(data)

    def matching(self, **query):
        return [link for link in self.links if query.items() <= link.items()]


def view(http, scope="repository", pm_project=A, **params):
    page = View(ok(http(area="runtime", scope=scope, pm_project=pm_project, **params)))
    assert page.tags[0]["data-management"] == scope and page.text.strip()
    return page


def request_view(http, revision=2, **params):
    return view(http, "request", request_id="Q", revision=revision, **params)


def files(root):
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.fixture
def projects(native, tmp_path, http):
    for key in (A, B):
        shutil.copytree(tmp_path / "native", http.root / key)
    return native["mappings"][0]


@pytest.fixture
def inputs(projects, native, http, monkeypatch):
    from xrefkit import management_views

    data = {}
    for key in (A, B):
        trace = deepcopy(native)
        trace.pop("authorized_workspaces")
        scope = dict(trace["scope"], workspace=".", project=key)
        trace["scope"] = scope
        for row in trace["sources"]:
            row.update(scope)
        trace["steps"], trace["mappings"] = [], []
        versions = []
        with closing(sqlite3.connect(":memory:")) as db:
            for rid, rev in (("Q", 1), ("Q", 2), ("S", 1)):
                req = ledger.Request(rid, "owner", (f"criterion-{key}-{rid}-{rev}",), (), ())
                versions.append(ledger.save(db, scope["repository"], req, expected=rev - 1))
                if (rid, rev) == ("Q", 1):
                    continue
                step = dict(native["steps"][0], **scope, request_id=rid, request_revision=rev)
                trace["steps"].append(step)
                trace["mappings"].append(dict(projects, **step, mapping_id=rid, source_ref=f"ledger/{rid}"))
        trace["mappings"].append(dict(scope, mapping_id="C", relationship="repository_common",
                                      run_id="A1", source_ref="ledger/common"))
        report = dict(role="design", recipient="pm", status="answered", impact=f"impact-{key}",
                      consequence="update callers", evidence=[{"ref": "checks/design"}],
                      uncertainty="legacy clients", dissent="", investigated_scope=["design"])
        journal = [dict(request_id="Q", request_revision=2, reports=[report], decision=None)]
        data[key] = dict(trace=trace, versions=versions, roles=journal)

    def read_inputs(root, project_key):
        assert root == http.root and project_key in data
        return deepcopy(data[project_key])

    monkeypatch.setattr(management_views, "read_inputs", read_inputs)
    return data


@pytest.mark.parametrize("route", ROUTES)
def test_original_console(http, route):
    body = ok(http(**route))
    assert f'data-console-area="{route["area"]}"' in body
    if "panel" in route:
        assert f'data-panel="{route["panel"]}"' in body
        assert f'id="{route["panel"]}"' in body
    assert "<pm-progress-board" in body
    assert not View(body).tags


def test_disk_projection_and_original_apis(http, projects):
    source = "work/sessions/other.md"
    (http.root / source).write_bytes(history.markdown("R", "different-dispatch", "other_skill"))
    before = files(http.root)
    assert set(json.loads(ok(http("/api/pm-projects")))["projects"]) == {A, B}
    core, = json.loads(ok(http("/api/runs")))["runs"]
    assert (core["run_id"], core["path"]) == ("R", source)
    for key in (A, B):
        progress = json.loads(ok(http("/api/pm-progress", project=key)))
        assert progress["plan_hash"] == projects["plan_hash"] and progress["stages"]
        identity = {k: projects[k] for k in ("plan_hash", "dispatch_id", "run_id")}
        log = ok(http("/api/pm-run", project=key, **identity))
        assert log == (http.root / key / history.RUN).read_text("utf-8")
        for field in identity:
            assert http("/api/pm-run", project=key, **dict(identity, **{field: "wrong"}))[0] == 409
        assert view(http, "execution", key).matching(
            pm_project=key, scope="execution", run_id="R", source=history.RUN)
        detail = view(http, "execution", key, source=history.RUN, run_id="R")
        assert "other_skill" not in detail.text
    assert files(http.root) == before


def test_shared_execution_and_withdrawal(http, inputs):
    before = files(http.root)
    repo = view(http)
    assert repo.tags[0]["data-request-count"] == "2"
    assert "impact-work/B" not in repo.text
    assert "impact-work/B" in view(http, pm_project=B).text
    for rid, revision in (("Q", "1"), ("Q", "2"), ("S", "1")):
        assert repo.matching(scope="request", request_id=rid, revision=revision, pm_project=A)
    old = request_view(http, 1)
    assert "criterion-work/A-Q-1" in old.text and "criterion-work/A-Q-2" not in old.text
    assert not old.matching(run_id="R")
    current = request_view(http)
    assert "criterion-work/A-Q-2" in current.text and "impact-work/A" in current.text
    assert current.matching(panel="plans", pm_project=A, plan_hash=inputs[A]["trace"]["steps"][0]["plan_hash"])
    run = dict(scope="execution", pm_project=A, source=history.RUN, run_id="R")
    assert current.matching(**run)
    listing = view(http, "execution")
    assert len(listing.matching(**run)) == 1
    detail = view(http, **run)
    assert {(q["request_id"], q["revision"]) for q in detail.matching(scope="request")} == {
        ("Q", "2"), ("S", "1")}
    trace = inputs[A]["trace"]
    trace["withdrawals"].append(dict(trace["scope"], mapping_id="Q", status="withdrawn",
                                     source_ref="decisions/remove"))
    assert not request_view(http).matching(**run)
    remaining = view(http, **run).matching(scope="request")
    assert [(q["request_id"], q["revision"]) for q in remaining] == [("S", "1")]
    assert files(http.root) == before


def test_management_links_and_styles(http, inputs):
    body = ok(http(area="runtime", scope="repository"))
    assert Path(dashboard.__file__).with_name("dashboard.css").read_text("utf-8").strip() in body
    pages = [View(body), view(http), request_view(http),
             view(http, "execution", source=history.RUN, run_id="R")]
    assert pages[0].tags[0]["data-management"] == "repository"
    assert View(ok(http(area="runtime", scope="execution"))).tags[0]["data-management"] == "execution"
    destinations = {(q.get("area"), q.get("panel")) for page in pages for q in page.links
                    if "scope" not in q}
    for route in ROUTES:
        assert (route["area"], route.get("panel")) in destinations


def test_reports_precede_plans_and_survive_without_them(http, inputs):
    row = inputs[A]["roles"][0]
    text = "</script><img src=x onerror=oops>" + "長" * 400
    row["reports"][0]["impact"] = text
    page = request_view(http)
    assert text in page.text
    assert not any("onerror" in tag for tag in page.tags)
    report, = [i for i, tag in enumerate(page.tags) if "data-first-reports" in tag]
    assert report < next(i for i, tag in enumerate(page.tags) if "data-plans" in tag)
    row["reports"][0]["impact"] = "updated finding"
    trace = inputs[A]["trace"]
    trace.update(sources=[], steps=[], mappings=[])
    (http.root / A / history.PROCESS).write_text('{"schema_version":1,"events":[]}', "utf-8")
    page = request_view(http)
    assert "updated finding" in page.text and text not in page.text
    assert not any("plan_hash" in link for link in page.links)
    assert any(tag.get("data-policy") == "unknown" for tag in page.tags)


@pytest.mark.parametrize("evidence,state", [
    ({"decision_request": {"status": "pending", "recipient": "human"}}, "human_pending"),
    ({"process": {"status": "halted"}}, "halted"),
    ({"process": {"status": "failed"}}, "failed"),
])
def test_permission_is_independent(http, inputs, evidence, state):
    role = inputs[A]["roles"][0]
    role.update(evidence, permission={"status": "denied", "source_ref": "authority/7"})
    page = request_view(http)
    statuses = {tag.get("data-state") for tag in page.tags}
    assert statuses & {"human_pending", "halted", "failed", "unlinked"} == {state}
    assert any(tag.get("data-permission") == "denied" for tag in page.tags)
    assert "authority/7" in page.text


def test_common_then_unmatched_has_no_parent(http, inputs):
    for state in ("repository_common", "unlinked"):
        page = view(http, "execution", source=history.ASK, run_id="A1")
        assert not page.matching(scope="request")
        states = {tag.get("data-state") for tag in page.tags}
        assert state in states and not states & {"halted", "failed"}
        if state == "repository_common":
            inputs[A]["trace"]["mappings"].pop()


@pytest.mark.parametrize("field", ["revision_source", "plan_hash", "digest"])
def test_invalid_evidence_drops_join(http, inputs, field):
    trace = inputs[A]["trace"]
    assert request_view(http).matching(run_id="R")
    if field == "digest":
        history.source(trace, history.RUN)["content"] += b"changed"
    else:
        trace["mappings"][0][field] = "0" * 64
    page = request_view(http)
    assert not page.matching(run_id="R")
    assert page.matching(scope="execution") or page.matching(panel="plans")
    assert not view(http, "execution", source=history.RUN, run_id="R").matching(request_id="Q")


def test_all_verified_plans(http, inputs):
    root = http.root / A
    trace = inputs[A]["trace"]
    first = trace["steps"][0]
    master = history.process._events(root)[0]["value"]
    detail = history.process._read(root / first["revision_source"])["plan"]
    detail["tasks"][0]["duration"] += 1
    entry = history.schedule.read_history(root)["entries"][0]
    meta = {k: entry[k] for k in history.META}
    meta["approval"]["record_ref"] = "decisions/detail/2"
    second = history.publish(root, master, detail, meta, first["plan_hash"])
    trace["steps"].append(dict(second, **trace["scope"], request_revision=2))
    trace["sources"] = [dict(row, **trace["scope"]) for row in history.capture(root)]
    plans = request_view(http).matching(panel="plans", pm_project=A)
    assert {q["plan_hash"] for q in plans if "plan_hash" in q} == {first["plan_hash"], second["plan_hash"]}


def test_fail_closed_and_recheck_on_reload(http, inputs):
    query = dict(area="runtime", scope="request", request_id="Q", revision="2", pm_project=A)
    assert "impact-work/A" in ok(http(**query))
    for override in (dict(pm_project="../work/A"), dict(pm_project=[A, B]),
                     dict(revision=[]), dict(revision=["1", "2"]), dict(revision="3"),
                     dict(request_id=["Q", "S"]), dict(scope=["request", "repository"])):
        status, body = http(**(query | override))
        assert status in (400, 403, 404) and "impact-work/" not in body and "criterion-" not in body
    for source in ([], history.ASK, "../receipt.md", [history.RUN, history.ASK]):
        status, body = http(area="runtime", scope="execution", pm_project=A, source=source, run_id="R")
        assert status in (400, 403, 404) and "ledger/Q" not in body
    absent = http(**(query | dict(pm_project="private/A")))
    assert absent[0] in (403, 404)
    shutil.copytree(http.root / A, http.root / "private/A")
    assert http(**(query | dict(pm_project="private/A"))) == absent
    (http.root / A / history.PROCESS).unlink()
    assert http(**query) == absent


def test_inaccessible_sources_are_indistinguishable_from_absent(http, inputs):
    before = view(http)
    trace = inputs[A]["trace"]
    trace["sources"].append(dict(trace["scope"], workspace="private", kind="skill_run",
                                 path="secret.md", content=history.markdown("CANARY", "x", "inquiry")))
    trace["mappings"].append(dict(trace["scope"], workspace="private", mapping_id="hidden",
                                  relationship="inquiry", request_id="SECRET", request_revision=1,
                                  run_id="CANARY", source_ref="hidden/ref"))
    after = view(http)
    assert (after.tags, after.text) == (before.tags, before.text)
    for scope in ("repository", "execution"):
        body = ok(http(area="runtime", scope=scope, pm_project=A))
        assert all(token not in body for token in ("SECRET", "CANARY", "secret.md", "hidden/ref"))


def test_role_journal_and_write_guards(http):
    root = http.root / A
    root.mkdir()
    host = roles.Host(root)
    host.reports[0]["impact"] = "disk-only finding"
    host.records["p1"]["reports"] = deepcopy(host.reports)
    host.decision = deepcopy(host.records["p1"])
    client, issue = roles.approved(host)
    before = files(root)
    assert "disk-only finding" in view(http).text
    for path in ("/?area=runtime&scope=execution", "/api/pm-run", "/api/management"):
        assert http(path, method="POST")[0] in (404, 405)
    assert files(root) == before
    denied = host.grant(issue, "start", "denied")
    host.allowed.remove(denied)
    stale = host.grant(issue, "start", "stale")
    host.records[stale]["plan_hash"] = "0" * 64
    for key in (None, denied, stale):
        with pytest.raises(ValueError):
            client.start(issue, roles.ref(), key, roles.DAY, roles.forbidden)
    roles.no_dispatch(root)

    def interrupt(request):
        raise roles.Interrupted()

    with pytest.raises(roles.Interrupted):
        client.start(issue, roles.ref(), host.grant(issue, "start", "once"), roles.DAY, interrupt)
    before = files(root)
    view(http)
    assert files(root) == before
    client, restored = roles.reopen(host, issue)
    result = client.start(restored, roles.ref(), host.grant(issue, "start", "retry"),
                          roles.DAY, roles.forbidden)
    assert result["stop"] == "reconciliation_required"
    assert len(roles.events(root, "dispatch")) == 1
