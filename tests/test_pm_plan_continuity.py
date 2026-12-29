"""Contracts for the independent Brownfield handoff and resumable PM store."""

import json
import sqlite3
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from threading import Event

import pytest
from test_pm_domain_runner import DOSSIER, case, publication, publish, startup
from test_pm_quality_plan import NEED, understanding

from integration.brownfield_project_management.continuity import Store, handoff, trace
from integration.brownfield_project_management.quality_plan import build


PROJECT = NEED["project"]
VERSION = sha256(b"export R2").hexdigest()
REFS = {"exports/R2": VERSION}
DIAMOND = {"join": ["left", "right"], "right": ["root"], "left": ["root"], "root": []}
STATES = {
    "confirmed": dict(value="R2", evidence="exports/R2"),
    "tentative": dict(value="R2", scope=["root"], recheck="Verify before comparison"),
    "undecided": dict(issue="Which rows?", affected=["root"]),
    "waiting": dict(owner="steward", question="Which export?", version=VERSION, affected=["root"]),
    "na": dict(reason="No personal data"),
}


def digest(data):
    payload = {k: v for k, v in data.items() if k != "digest"}
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256(raw.encode()).hexdigest()


def plan(graph=None):
    stages = {
        key: dict(depends=deps.copy(), purpose=f"Compare {key}", background="工房 export loss",
                  goals={"rows": "Account for each row", "owner": "Identify the owner"})
        for key, deps in (graph or {"root": []}).items()
    }
    data = dict(context=dict(request=NEED.copy()), stages=stages)
    return dict(data, digest=digest(data))


def inputs(data):
    return {key: dict(conditions=["source"], required=REFS.copy(), sent=REFS.copy(),
                      desired=None, deadline=None, approval="plan") for key in data["stages"]}


def proposal(graph=None, previous=None, state="confirmed", **changes):
    data = plan(graph)
    rows = inputs(data)
    rows["root"].update(changes)
    return handoff(data, previous, {"source": dict(state=state, **deepcopy(STATES[state]))}, rows)


@pytest.mark.parametrize("domain", ["migration", "faq"])
def test_domain_round_trip(publication, domain):
    mapping = {"questions": "collect_questions", "answers": "draft_answers"} if domain == "faq" else None
    published = publish(publication, domain, mapping=mapping)
    data = build(publication[0], domain, published["revision"], NEED.copy(),
                 understanding(published), DOSSIER)
    sealed = handoff(deepcopy(data), None, {"source": dict(state="confirmed", **STATES["confirmed"])},
                     inputs(data))
    restored = json.loads(json.dumps(sealed))
    assert restored["plan"] == data
    assert restored["plan"]["context"]["request"]["project"] == PROJECT
    assert restored["digest"] == digest(restored)


def test_canonical_seal_covers_every_input(tmp_path):
    store = Store(tmp_path, PROJECT)
    base = proposal()
    approve(store, base)
    item = proposal(previous=base["digest"], desired="2027-01-02", deadline="2027-01-03")
    assert item["previous"] == base["digest"] and item["digest"] == digest(item)
    reordered = json.loads(json.dumps(item), object_pairs_hook=lambda pairs: dict(reversed(pairs)))
    fields = ("plan", "previous", "conditions", "inputs")
    assert handoff(*(reordered[k] for k in fields))["digest"] == item["digest"]
    for field in fields:
        altered = deepcopy(item)
        if field == "plan":
            altered[field]["stages"]["root"]["purpose"] = "Substitute"
            altered[field]["digest"] = digest(altered[field])
        elif field == "previous":
            # Keep the link current but supply a seal computed for a null link.
            altered["digest"] = digest(dict(altered, previous=None))
        elif field == "conditions":
            altered[field]["source"]["value"] = "R1"
        else:
            altered[field]["root"]["approval"] = "human"
        assert digest(altered) != altered["digest"]
        with pytest.raises(ValueError):
            store.submit(altered)
    store.submit(item)


@pytest.mark.parametrize("state", STATES)
def test_typed_conditions(state):
    item = proposal(state=state)
    condition = item["conditions"]["source"]
    assert condition == dict(state=state, **STATES[state])
    for field in condition:
        broken = condition.copy()
        del broken[field]
        with pytest.raises(ValueError):
            handoff(item["plan"], None, {"source": broken}, item["inputs"])


@pytest.mark.parametrize("change", [
    lambda p, c, i: p["stages"]["root"].update(depends=["join"]),
    lambda p, c, i: p["stages"]["left"].update(depends=["missing"]),
    lambda p, c, i: i.pop("join"),
    lambda p, c, i: i["root"].update(conditions=["missing"]),
    lambda p, c, i: c.update(source=dict(state="tentative", **STATES["tentative"])),
    lambda p, c, i: c.update(source=dict(state="waiting", **dict(STATES["waiting"], affected=["bad"]))),
    lambda p, c, i: c.update(source=dict(state="undecided", issue="Scope?", affected=["bad"])),
    lambda p, c, i: c.update(source=dict(state="other")),
    lambda p, c, i: i["root"].update(desired="2027-02-29"),
    lambda p, c, i: i["root"].update(deadline="tomorrow"),
    lambda p, c, i: i["root"].update(approval="automatic"),
])
def test_invalid_graph_or_context(change):
    data = plan(DIAMOND)
    conditions = {"source": dict(state="confirmed", **STATES["confirmed"])}
    rows = inputs(data)
    change(data, conditions, rows)
    data["digest"] = digest(data)
    with pytest.raises(ValueError):
        handoff(data, None, conditions, rows)


@pytest.mark.parametrize("version", ["a" * 63, "a" * 65, "A" * 64, "z" * 64])
@pytest.mark.parametrize("field", ["required", "sent", "previous"])
def test_invalid_version(field, version):
    with pytest.raises(ValueError):
        proposal(**{field: version if field == "previous" else {"exports/R2": version}})


def approve(store, item):
    store.submit(item)
    store.approve(item["digest"], "planner", "verified export scope")


def create(run_id, key, stage):
    return b"\x00\xff" + key.encode()


def review(run_id, key, stage, body):
    assert body == create(run_id, key, stage)
    return {goal: dict(verdict="pass", evidence=f"Measured {text}")
            for goal, text in stage["goals"].items()}


def forbidden(*args):
    pytest.fail(f"Unexpected dispatch for {args[1]}")


def resume(store, make=create, check=review, session="session-17", graph=None):
    maps = {k: REFS.copy() for k in graph or ["root"]}
    return store.resume(session, maps, deepcopy(maps), deepcopy(maps), make, check)


@pytest.mark.parametrize("index,reason", enumerate(["test_design", "brownfield", "pm", "distribution"]))
@pytest.mark.parametrize("bad", [{}, {"exports/R2": "b" * 64}])
def test_first_gap_stops_review(tmp_path, index, reason, bad):
    chain = [REFS.copy() for _ in range(4)]
    chain[index] = bad
    assert trace(REFS, *chain) == reason
    assert trace(REFS, *chain[:index], *([bad] * (4 - index))) == reason
    prepared, sent, received, visible = chain
    store = Store(tmp_path, PROJECT)
    approve(store, proposal(sent=sent))
    report = store.resume("gap", {"root": prepared}, {"root": received}, {"root": visible},
                          create, forbidden)
    assert not report["done"] and reason in report["blocked"]["root"]
    assert Store(tmp_path, PROJECT).status()["blocked"] == report["blocked"]


def test_only_latest_linked_proposal_can_run(tmp_path):
    store = Store(tmp_path, PROJECT)
    first, second = proposal(), proposal(desired="2027-01-02")
    store.submit(first)
    store.submit(second)
    with pytest.raises(ValueError):
        store.approve(first["digest"], "planner", "superseded")
    try:
        assert not resume(store, forbidden, forbidden)["done"]
    except ValueError:
        pass  # No approved plan may also be reported as an error.
    store.approve(second["digest"], "planner", "current")
    other = Store(tmp_path, "other")
    data = plan()
    data["context"]["request"]["project"] = "other"
    data["digest"] = digest(data)
    separate = handoff(data, None, first["conditions"], inputs(data))
    approve(other, separate)
    assert other.status()["digest"] == separate["digest"]
    stale = proposal(deadline="2027-01-04")
    with pytest.raises(ValueError):
        approve(store, stale)
    assert store.status()["digest"] == second["digest"]
    replacement = proposal(previous=second["digest"])
    approve(store, replacement)
    assert resume(store)["digest"] == replacement["digest"]


def test_fixed_point_reopen_and_local_invalidation(tmp_path):
    assert trace(REFS, REFS, REFS, REFS, REFS) == "ready"
    item = proposal(DIAMOND)
    store = Store(tmp_path, PROJECT)
    approve(store, item)
    calls = []

    def generate(run_id, key, stage):
        assert set(DIAMOND[key]) <= set(calls)
        assert stage["goals"] == item["plan"]["stages"][key]["goals"]
        calls.append(key)
        return create(run_id, key, stage)

    result = resume(store, generate, graph=DIAMOND)
    assert Counter(calls) == Counter(DIAMOND.keys())
    reopened = Store(tmp_path, PROJECT)
    for report in (result, reopened.status()):
        assert report["digest"] == item["digest"]
        assert set(report["done"]) == set(DIAMOND)
        assert report["blocked"] == {} and report["next"] == [] and report["requests"] == []
        assert isinstance(report["reused"], list)
        for key, stage in item["plan"]["stages"].items():
            record = report["records"][key]
            path = Path(record["artifact"])
            assert path.is_absolute() and path.read_bytes() == create(None, key, stage)
            assert record["session"] == "session-17" and record["attempt"] == 1
            assert record["run_id"] and record["checks"] == review(record["run_id"], key, stage, path.read_bytes())
            assert record == result["records"][key]
    again = resume(reopened, forbidden, forbidden, "later", DIAMOND)
    assert set(again["reused"]) == set(DIAMOND)
    Path(again["records"]["left"]["artifact"]).write_bytes(b"tampered")
    assert set(Store(tmp_path, PROJECT).status()["done"]) == {"root", "right"}


def snapshot(root):
    """Probe writer availability and committed history without assuming table names."""
    def database(path):
        if path.is_file():
            with path.open("rb") as stream:
                return stream.read(16) == b"SQLite format 3\x00"
        return False

    path, = filter(database, root.rglob("*"))
    with closing(sqlite3.connect(path, timeout=0)) as db:
        db.execute("BEGIN IMMEDIATE")
        return "\n".join(db.iterdump())


def test_callback_boundaries_are_durable(tmp_path):
    store = Store(tmp_path, PROJECT)
    approve(store, proposal())
    before = snapshot(tmp_path)
    seen = []

    def inspect(run_id, key, stage, *body):
        history = snapshot(tmp_path)
        report = Store(tmp_path, PROJECT).status()
        current = report["records"][key]
        assert key not in report["done"]
        assert current["run_id"] == run_id
        assert current["session"] == "session-17" and current["attempt"] == 1
        if body:
            assert Path(current["artifact"]).read_bytes() == body[0]
        seen.append((run_id, history))
        return review(run_id, key, stage, *body) if body else create(run_id, key, stage)

    record = resume(store, inspect, inspect)["records"]["root"]
    (started, generating), (checking, reviewing) = seen
    after = snapshot(tmp_path)
    assert started == checking == record["run_id"]
    assert len({before, generating, reviewing, after}) == 4
    completed = Store(tmp_path, PROJECT).status()
    assert completed["done"] == ["root"]
    assert completed["records"]["root"] == record


def test_interrupted_create_is_unknown_and_never_resent(tmp_path):
    store = Store(tmp_path, PROJECT)
    approve(store, proposal())
    runs = []

    def crash(run_id, key, stage):
        runs.append(run_id)
        raise SystemExit

    with pytest.raises(SystemExit):
        resume(store, crash, forbidden)
    report = resume(Store(tmp_path, PROJECT), forbidden, forbidden, "recovery")
    assert "unknown" in report["blocked"]["root"].lower()
    assert not report["done"] and runs == [report["records"]["root"]["run_id"]]


def test_review_recovery_uses_durable_bytes(tmp_path):
    store = Store(tmp_path, PROJECT)
    approve(store, proposal())
    calls = []

    def interrupted(run_id, key, stage, body):
        calls.append((run_id, body))
        raise SystemExit

    with pytest.raises(SystemExit):
        resume(store, create, interrupted)
    reopened = Store(tmp_path, PROJECT)
    path = Path(reopened.status()["records"]["root"]["artifact"])
    assert path.read_bytes() == calls[0][1]

    def retry(run_id, key, stage, body):
        assert calls == [(run_id, body)]
        return review(run_id, key, stage, body)

    assert resume(reopened, forbidden, retry, "retry")["done"] == ["root"]


@pytest.mark.parametrize("phase", ["create", "review"])
def test_concurrent_resume_claims_each_stage_once(tmp_path, phase):
    approve(Store(tmp_path, PROJECT), proposal(DIAMOND))
    entered, second_entered, release = Event(), Event(), Event()
    calls = []

    def invoke(run_id, key, stage, *body):
        action = "review" if body else "create"
        calls.append((key, action))
        if key == "root" and action == phase:
            entered.set()
            assert release.wait(10)
        return review(run_id, key, stage, *body) if body else create(run_id, key, stage)

    def run(session):
        store = Store(tmp_path, PROJECT)
        if session == "second":
            second_entered.set()
        return resume(store, invoke, invoke, session, DIAMOND)

    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(run, "first")
        try:
            assert entered.wait(5)
            second = pool.submit(run, "second")
            assert second_entered.wait(5)
        finally:
            release.set()
        first.result(timeout=10)
        second.result(timeout=10)
    assert Counter(calls) == Counter((k, op) for k in DIAMOND for op in ("create", "review"))
    assert set(Store(tmp_path, PROJECT).status()["done"]) == set(DIAMOND)


@pytest.mark.parametrize("phase", ["create", "review"])
def test_late_result_stays_with_old_approval(tmp_path, phase):
    store = Store(tmp_path, PROJECT)
    old = proposal()
    new = proposal(previous=old["digest"], deadline="2027-03-01")
    approve(store, old)
    late = []

    def switch(run_id, key, stage, *body):
        late.append(run_id)
        approve(Store(tmp_path, PROJECT), new)
        return review(run_id, key, stage, *body) if body else create(run_id, key, stage)

    resume(store, switch if phase == "create" else create, switch if phase == "review" else review)
    current = Store(tmp_path, PROJECT)
    assert current.status()["digest"] == new["digest"] and not current.status()["done"]
    fresh = resume(current, session="fresh")
    assert fresh["done"] == ["root"] and fresh["records"]["root"]["run_id"] not in late
    assert late[0] in snapshot(tmp_path)


@pytest.mark.parametrize("defect", ["missing", "invalid", "blank", "absent"])
def test_malformed_checks_cannot_pass(tmp_path, defect):
    store = Store(tmp_path, PROJECT)
    approve(store, proposal())

    def malformed(*args):
        checks = review(*args)
        if defect == "missing":
            del checks["owner"]
        elif defect == "invalid":
            checks["owner"]["verdict"] = "approved"
        elif defect == "blank":
            checks["owner"]["evidence"] = "  "
        else:
            del checks["owner"]["evidence"]
        return checks

    try:
        resume(store, check=malformed)
    except ValueError:
        pass
    assert not Store(tmp_path, PROJECT).status()["done"]


@pytest.mark.parametrize("verdict", ["fail", "unknown"])
def test_independent_progress_and_limited_exception(tmp_path, verdict):
    item = proposal(DIAMOND)
    store = Store(tmp_path, PROJECT)
    approve(store, item)
    pin = item["digest"]
    audit = ("case-steward", "accept documented row discrepancy")

    def assess(run_id, key, stage, body):
        checks = review(run_id, key, stage, body)
        if key == "left":
            checks["rows"] = dict(verdict=verdict, evidence="R2 missing row 17")
        return checks

    def generate(run_id, key, stage):
        assert key != "join"
        return create(run_id, key, stage)

    report = resume(store, generate, assess, graph=DIAMOND)
    assert set(report["done"]) == {"root", "right"}
    assert report["blocked"]["left"] and "join" not in report["next"]
    assert report["records"]["left"]["checks"]["rows"]["verdict"] == verdict
    with pytest.raises(ValueError):
        store.exception(pin, "right", *audit)
    with pytest.raises(ValueError):
        store.exception("0" * 64, "left", *audit)
    if verdict == "unknown":
        with pytest.raises(ValueError):
            store.exception(pin, "left", *audit)
        assert "left" not in store.status()["done"]
        return
    store.exception(pin, "left", *audit)
    final = resume(Store(tmp_path, PROJECT), graph=DIAMOND)
    assert set(final["done"]) == set(DIAMOND)
    assert final["records"]["left"]["checks"]["rows"] == dict(verdict="fail", evidence="R2 missing row 17")
    history = snapshot(tmp_path)
    assert all(token in history for token in audit)


def test_human_gate_requires_audited_release_without_publication(tmp_path):
    item = proposal(approval="human")
    store = Store(tmp_path, PROJECT)
    approve(store, item)
    pending = resume(store)
    assert not pending["done"] and pending["blocked"]["root"]
    assert pending["requests"] and "root" in str(pending["requests"])
    reopened = Store(tmp_path, PROJECT)
    assert reopened.status()["requests"] == pending["requests"]
    audit = ("release-owner", "checked export against archive")
    with pytest.raises(ValueError):
        reopened.release("0" * 64, "root", *audit)
    reopened.release(item["digest"], "root", *audit)
    result = resume(reopened, forbidden, forbidden)
    assert result["done"] == ["root"] and not result["requests"]
    history = snapshot(tmp_path)
    assert all(token in history for token in audit)
    assert not hasattr(store, "publish")
    assert not any(p.name in {"public", "published"} for p in tmp_path.rglob("*"))
