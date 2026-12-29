"""Offline acceptance contract. Run pytest -s tests/test_special_judgment.py for MR02."""
import json
import multiprocessing as mp
import os
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from threading import Barrier

import pytest

from tools.pm_mechanism import aggregate_verified
from xrefkit.special_judgment import SpecialJudgment

SCOPE = "org/project/team"
SUMMARY = dict(verdict="pass", missing=[], actions={})
PROPOSAL = {"rule": "require explicit link"}
FORMAL = dict(xid="ABCDEF012345", revision=1)
RULE = dict(**FORMAL, approved=True, scope=SCOPE, kind="causality", target="old-version",
            operation="rollback", policy="p1", applies={"query": "failed"}, excludes={},
            expires=2000, priority=1, proposal=PROPOSAL)
CTX = mp.get_context("spawn")


def item(name, **changes):
    return dict(request_id=name, case_id="case-" + name, run_id="trial-" + name,
                chat_id="chat-" + name, scope=SCOPE, stage="review", kind="causality",
                target="old-version", operation="rollback", policy="p1", normalizer="n1",
                important=True, gate="allow", trigger=None, revision="rev1",
                required=["query"], facts={"query": "failed"}, evidence=["spec@1#4"],
                question="Can separate accounts of ordinary refusal and failed inquiry "
                         "after rollback establish one causal link?",
                roles=dict(implementation=dict(ask="Trace order", refs=["code@1#8"]),
                           quality=dict(ask="Check completeness", refs=["rule@1#2"]))) | changes


class Host:
    barrier = pause = fault = None
    principal = "local-reviewer"
    outcome = "agreement"

    def __init__(self, root):
        self.root = root
        self.rules, self.live, self.inputs = [], {}, []
        self.sql("CREATE TABLE IF NOT EXISTS log (kind, id, data)")

    def sql(self, query, *args):
        with closing(sqlite3.connect(self.root / "host.db", isolation_level=None)) as db:
            return db.execute(query, args).fetchall()

    def record(self, kind, key, value, unique=False):
        self.sql("INSERT INTO log SELECT ?,?,? WHERE ? OR NOT EXISTS "
                 "(SELECT 1 FROM log WHERE kind=? AND id=?)",
                 kind, key, json.dumps(value), int(not unique), kind, key)

    def rows(self, kind):
        return [(k, json.loads(v)) for k, v in
                self.sql("SELECT id,data FROM log WHERE kind=? ORDER BY rowid", kind)]

    @property
    def now(self):
        times = self.rows("clock")
        return times[-1][1] if times else 1000

    @now.setter
    def now(self, value):
        self.record("clock", "utc", value)

    def service(self, **kw):
        return SpecialJudgment(self.root / "service.db", self, clock=lambda: self.now, **kw)

    def items(self, trial, revision, summary):
        self.record("items", trial, summary)
        return deepcopy(self.inputs)

    def current(self, request_id):
        return dict(active=True, permitted=True, deadline=1900) | (
            dict(self.rows("item"))[request_id] | self.live.get(request_id, {}))

    def prepare(self, name, **kw):
        self.inputs = [item(name, **kw)]
        self.record("item", name, self.inputs[0])

    def ask(self, name="A", service=None, **kw):
        self.prepare(name, **kw)
        result, = (service or self.service()).assess("trial-" + name, "rev1", deepcopy(SUMMARY))
        assert result["request_id"] == name and result["reason"]
        return result

    def lookup(self, item):
        if self.fault == "offline":
            raise OSError("index unavailable")
        rules = deepcopy(self.rules) + [r for _, r in self.rows("published")]
        if self.barrier:
            barrier, self.barrier = self.barrier, None
            barrier.wait(15)
        return rules

    def invoke(self, call_id, role, phase, packet):
        self.record("call", call_id, [role, phase, packet])
        self.record("caller", call_id, os.getpid())
        if self.fault == "uncertain":
            self.record("lost", call_id, [role, phase])
            raise OSError("lost response")
        dissent = role == "operations"
        reply = dict(claim="link", position="disagree" if dissent else "agree",
                     proposal=PROPOSAL, conditions=packet["facts"], refs=packet["refs"],
                     reason=f"{role}-private-{phase}", reservations=[], unknowns=[], tokens=12,
                     counterexample="late reply after retry" if dissent else None)
        if self.fault == "citation":
            reply["refs"] = ["wrong@9#2"]
        if self.fault == "incomplete":
            del reply["claim"]
        # External completion is durable before the transport delivers the reply.
        self.record("reply", call_id, reply)
        if self.pause:
            entered, release = self.pause
            entered.set()
            assert release.wait(45)
            self.record("late", call_id, self.now)
        return reply

    def compare(self, call_id, opinions):
        self.record("compare", call_id, opinions)
        self.record("frozen", call_id, len(self.rows("reply")))
        result = dict(outcome=self.outcome, reason="check causal ordering",
                      disputed=[] if self.outcome == "agreement" else ["link"])
        self.record("comparison", call_id, result)
        return result

    def resolve(self, call_id):
        result = dict(self.rows("reply") + self.rows("comparison")).get(call_id)
        # Another initial may still be committing its reply when the first
        # reaches the pause. Only the takeover fixture expects durable replies.
        if self.fault == "takeover":
            until = time.monotonic() + 5
            while result is None and time.monotonic() < until:
                time.sleep(0.01)
                result = dict(self.rows("reply")).get(call_id)
        self.record("resolve", call_id, result)
        return result

    def authorize(self, operation, resource):
        if resource["scope"] == SCOPE:
            return self.principal

    def notify(self, event_id, card):
        self.record("attempt", event_id, card["decision_id"])
        if self.fault == "delivery":
            raise OSError("offline")
        self.record("sent", event_id, card, True)
        if self.fault == "notify":
            os._exit(71)

    def adopt(self, effect_id, card):
        self.record("adopt", effect_id, card["proposal"])
        if self.fault == "publication":
            raise OSError("busy")
        self.record("published", effect_id, RULE | dict(proposal=card["proposal"]), True)
        return FORMAL.copy()

    def resume(self, effect_id, item, card):
        self.record("dispatch", effect_id, [item["request_id"], card["decision_id"],
                                           card["xid"], card["revision"]])
        self.record("resume", effect_id, item["request_id"], True)


@pytest.fixture
def h(tmp_path):
    return Host(tmp_path)


def respond(s, card, action="approve", reason="verified scope", **kw):
    return s.respond(card["decision_id"], card["version"], card["digest"], action, reason, **kw)


def counts(s, **expected):
    metrics = s.metrics()
    assert {k: metrics[k] for k in expected} == expected


def single(h, n=1):
    s = h.service()
    counts(s, started=1, decisions=1, tickets=1, events=1, requests=n,
           calls={"implementation": 1, "quality": 1})
    assert sorted((r, p) for _, (r, p, _) in h.rows("call")) == [
        ("implementation", "initial"), ("quality", "initial")]
    assert len(h.rows("compare")) == len(h.rows("sent")) == 1
    card, = s.queue()
    assert card["waiting"] == n and sorted(card["request_ids"]) == list("AB"[:n])
    assert card["event_id"] == h.rows("sent")[0][0]
    assert "p1" in str(card["key"])
    assert card["reason"] and card["history"] and card["proposal"] == PROPOSAL
    assert card["outcome"] == "agreement" and card["status"] == "review"
    assert not h.rows("resume") and not h.lookup(item("A"))
    return card


def test_mr02(h):
    from test_pm_mechanism_v2 import REV, Script
    s = h.service()

    def run(name, **kw):
        h.prepare(name, revision=REV, **kw)
        trial = "trial-" + name
        receipt = Script(h.root / name).run(trial=trial)
        args = (["reader"], {"reader": receipt}, trial, REV)
        legacy = aggregate_verified(*args)
        result = aggregate_verified(*args, judgment=s)
        row, = result.pop("judgments")
        assert result == legacy == h.rows("items")[-1][1]
        print("MR02", name, json.dumps(dict(result=row, metrics=s.metrics(),
              published=len(h.rows("published")), resumed=h.rows("resume")), ensure_ascii=False))
        return row

    a = run("A")
    card = single(h)
    print("Review", {k: card[k] for k in ("question", "reason", "proposal", "options", "scope", "waiting")})
    b = run("B", question="Do the two statements imply causation?")
    assert len(h.rows("attempt")) == 1
    assert a["decision_id"] == b["decision_id"] == card["decision_id"]
    assert a["status"] == b["status"] == "review"
    assert single(h, 2)["digest"] == card["digest"]
    counts(s, joined=1)
    h.fault = "publication"
    for _ in range(2):
        assert respond(s, card)["status"] == "applying"
    s.recover()
    assert len(h.rows("adopt")) == 1 and not h.lookup(item("A")) and not h.rows("resume")
    h.fault = None
    s.recover()
    s.recover()
    assert sorted(v for _, v in h.rows("resume")) == ["A", "B"]
    assert len(h.rows("published")) == len(set(k for k, _ in h.rows("adopt"))) == 1
    closed = s.detail(a["decision_id"])
    c = run("C", question="Is the causal connection supported across sections?")
    assert c["status"] == "reused"
    for key, value in FORMAL.items():
        assert c[key] == closed[key] == value
    counts(s, started=1, events=1, resumes=2, reused=1, open=0)
    assert len(h.rows("call")) == 2
    d = run("D", operation="refusal")
    assert d["status"] == "review" and d["decision_id"] != a["decision_id"]
    counts(s, started=2, events=2, tickets=2, decisions=2, requests=4)


def test_receipt_boundary(h):
    from test_pm_mechanism_v2 import REV, TRIAL, Script
    s = h.service()
    path = h.root / "private"
    receipt = Script(path).run()
    args = (["reader"], {"reader": receipt}, TRIAL, REV)
    legacy = aggregate_verified(*args)
    assert aggregate_verified(*args, judgment=s) == legacy | {"judgments": []}
    h.prepare("A")
    missing = aggregate_verified(["reader"], {}, TRIAL, REV, judgment=s)
    assert missing["missing"] == ["reader"] and missing["verdict"] == "unknown"
    assert not h.rows("call")
    before = h.rows("items")
    (path / "initial.json").write_bytes(b"{}")
    with pytest.raises(ValueError):
        aggregate_verified(*args, judgment=s)
    assert h.rows("items") == before


@pytest.mark.parametrize("changes,rules,status", [
    (dict(gate="human", facts={}), None, "hold"), (dict(gate="stop"), None, "hold"),
    (dict(facts={}), [RULE], "hold"), (dict(facts={"query": None}), [RULE], "hold"),
    ({}, None, "hold"), (dict(important=False), [], "ordinary"),
    (dict(trigger="irreversible"), [RULE], "reused"), (dict(trigger="recheck"), [RULE], "review"),
    ({}, [RULE | dict(expires=999)], "review"), ({}, [RULE | dict(approved=False)], "review"),
    ({}, [RULE | dict(excludes={"query": "failed"})], "review"),
    ({}, [RULE, RULE | dict(xid="FFFFFFFFFFFF", proposal={"rule": "other"})], "review"),
    ({}, [RULE, RULE | dict(xid="FFFFFFFFFFFF", proposal={"rule": "other"}, priority=0)], "reused"),
])
def test_routing(h, changes, rules, status):
    h.rules = rules
    if rules is None:
        h.fault = "offline"
    row = h.ask(**changes)
    assert row["status"] == status
    if status == "reused":
        assert row["xid"] == RULE["xid"]
    counts(h.service(), started=int(status == "review"))
    if status != "review":
        assert not h.rows("call")


@pytest.mark.parametrize("change", [dict(operation="refusal"), dict(evidence=["spec@2#4"]),
    dict(facts={"query": "stopped"}), dict(facts={"query": "failed", "exception": True}),
    dict(facts={"query": "failed", "constraint": "local"}), dict(policy="p2")])
def test_identity(h, change):
    s = h.service()
    a = s.detail(h.ask()["decision_id"])
    b = s.detail(h.ask("B", **change)["decision_id"])
    assert a["key"] != b["key"] and a["decision_id"] != b["decision_id"]
    if "operation" not in change:
        assert b["previous_id"] == a["decision_id"] and b["generation"] > a["generation"]


def test_isolation(h):
    s = h.service()
    a = h.ask()["decision_id"]
    h.principal = None
    assert not s.queue()
    counts(s, open=0)
    with pytest.raises(PermissionError):
        s.detail(a)
    with pytest.raises(PermissionError):
        respond(s, h.rows("sent")[0][1], reason="I am local-reviewer")
    h.principal = "local-reviewer"
    with pytest.raises(ValueError):
        respond(s, s.detail(a) | dict(digest="0" * 64))
    other = Host(h.root)
    other.authorize = lambda op, resource: "foreign" if resource["scope"] == "foreign" else None
    assert other.ask("B", scope="foreign", question="foreign-secret")["decision_id"] != a
    assert [c["decision_id"] for c in s.queue()] == [a]
    counts(s, open=1)
    assert "foreign-secret" not in str(s.detail(a))


@pytest.mark.parametrize("outcome", ["conditional", "unresolved"])
def test_minority(h, outcome):
    h.outcome = outcome
    roles = item("A")["roles"] | dict(operations=dict(ask="Check recovery", refs=["ops@1#3"]))
    row = h.ask(roles=roles, parent="parent-secret")
    card = h.service().detail(row["decision_id"])
    assert card["status"] == "review" and card["outcome"] == outcome
    assert (card["proposal"] is None) == (outcome == "unresolved")
    assert card["options"] and "late reply after retry" in str(card)
    calls = [c for _, c in h.rows("call")]
    assert {r for r, phase, _ in calls[:3] if phase == "initial"} == set(roles)
    assert h.rows("frozen")[0][1] == 3
    assert calls[3:] and len(set(r for r, _, _ in calls[3:])) == len(calls[3:])
    for role, phase, packet in calls:
        assert packet["refs"] == roles[role]["refs"] and packet["ask"] == roles[role]["ask"]
        if phase == "initial":
            assert not packet["differences"] and "-private-" not in str(packet)
            assert "parent-secret" not in str(packet)
            assert all(v["refs"][0] not in str(packet) for r, v in roles.items() if r != role)
        else:
            assert phase == "recheck" and "link" in str(packet["differences"])
            assert role + "-private-recheck" in str(card)
    assert not h.rows("published")


# Proposed public recovery contract for the coordinator. detail(id) is available
# from reservation onward. request_ids retains all links, waiting counts active
# waiters. history is a list of event dicts. A failed invocation records
# {event: "hold", reason: <code>, call_id: ...}. The same code is exposed as
# card.reason and on assess replay. A hold has no candidate or review event.
# These projections require no access to the service's private storage.
def initial_calls(h):
    calls = [(key, role, phase) for key, (role, phase, _) in h.rows("call")]
    assert calls and len({key for key, _, _ in calls}) == len(calls)
    assert len({(r, p) for _, r, p in calls}) == len(calls)
    assert all(key and r in item("A")["roles"] and p == "initial" for key, r, p in calls)
    return calls


def no_candidate(s, h, card, resumes=0):
    assert card["proposal"] is card["outcome"] is card["event_id"] is None
    counts(s, tickets=0, events=0, open=0, resumes=resumes)
    assert not s.queue()
    for kind in ("attempt", "sent", "adopt"):
        assert not h.rows(kind)
    if not resumes:
        assert not h.rows("resume") and not h.rows("dispatch")


@pytest.mark.parametrize("fault,reason", [
    ("uncertain", "call_uncertain"), ("citation", "invalid_citation"),
    ("incomplete", "incomplete_opinion"),
])
def test_invalid_result(h, fault, reason):
    h.fault = fault
    row = h.ask()
    decision = row["decision_id"]
    assert decision and row["status"] in ("hold", "pending")
    s = h.service()
    no_candidate(s, h, s.detail(decision))
    before = initial_calls(h)
    if fault == "uncertain":
        assert dict(h.rows("lost")) == {k: [r, p] for k, r, p in before}

    for _ in range(2):
        h.now += 100
        h.service().recover()
        s = h.service()
        card = s.detail(decision)
        assert card["decision_id"] == decision and card["request_ids"] == ["A"]
        assert card["status"] == "hold" and card["reason"] == reason
        held = {e["call_id"] for e in card["history"]
                if e.get("event") == "hold" and e["reason"] == reason}
        assert held and held <= {k for k, _ in h.rows("call")}
        replay = h.ask()
        assert replay["decision_id"] == decision
        assert replay["status"] == "hold" and replay["reason"] == reason
        counts(s, requests=1, started=1)
        no_candidate(s, h, s.detail(decision))
        assert not h.rows("published")
        if fault == "uncertain":
            resolved = {k for k, answer in h.rows("resolve") if answer is None}
            after = initial_calls(h)
            assert set(before) <= set(after)
            for key, role, phase in after:
                assert key in resolved
                assert dict(h.rows("lost"))[key] == [role, phase]


@pytest.mark.parametrize("action", ["once", "return", "revise", "reject", "reopen"])
def test_response(h, action):
    s = h.service()
    h.ask()
    h.ask("B")
    old = single(h, 2)
    if action == "once":
        respond(s, old, action, request_ids=["B"])
        s.recover()
        assert [v for _, v in h.rows("resume")] == ["B"]
        assert s.queue()[0]["waiting"] == 1
    elif action in ("reject", "reopen"):
        rejected = respond(s, old, "reject", "use separate evidence instead")
        row = h.ask("C", question="Same link?")
        assert row["status"] == "rejected" and "separate evidence" in row["reason"]
        counts(s, suppressed=1, started=1)
        assert len(h.rows("call")) == 2
        if action == "reopen":
            assert respond(s, rejected, action)["status"] != "rejected"
        else:
            assert h.ask("D", evidence=["spec@2#4"])["status"] == "review"
    else:
        proposal = {"roles": ["quality"]} if action == "return" else {"rule": "only with logs"}
        respond(s, old, action, proposal=proposal)
        s.recover()
        new = s.detail(old["decision_id"])
        assert new["version"] > old["version"] and new["digest"] != old["digest"]
        with pytest.raises(ValueError):
            respond(s, old)
        if action == "return":
            assert [c[0] for _, c in h.rows("call")[2:]] == ["quality"]
        else:
            assert new["proposal"] == proposal and "require explicit link" in str(new["history"])
    assert not h.rows("published")


def test_competing_responses(h):
    card = h.service().detail(h.ask()["decision_id"])
    barrier = Barrier(2)

    def race(action):
        s = h.service()
        barrier.wait(10)
        try:
            return respond(s, card, action)["status"]
        except ValueError:
            return "stale"

    with ThreadPoolExecutor(2) as pool:
        assert list(pool.map(race, ["approve", "reject"])).count("stale") == 1


@pytest.mark.parametrize("change", [dict(deadline=999), dict(active=False), dict(permitted=False),
                                    dict(facts={"query": "stopped"}), None])
def test_applying(h, change):
    s = h.service()
    h.ask()
    card = single(h)
    respond(s, card)
    b = h.ask("B")
    assert b["status"] == "applying" and b["decision_id"] == card["decision_id"]
    assert len(h.rows("call")) == 2 and len(h.rows("sent")) == 1
    if change:
        h.live["B"] = change
    else:
        s.cancel("B")
    s.recover()
    s.recover()
    assert [v for _, v in h.rows("resume")] == ["A"]


def worker(root, name="A", fault=None, barrier=None, pause=None):
    host = Host(root)
    host.fault, host.barrier, host.pause = fault, barrier, pause

    def checkpoint(stage):
        if stage == fault:
            os._exit(71)

    service = host.service(checkpoint=checkpoint)
    if fault in ("approved", "resumed"):
        respond(service, service.queue()[0])
        service.recover()
    else:
        host.record("result", name, host.ask(name, service))


def finish(process, code=0):
    process.join(30)
    if process.is_alive():
        process.kill()
        process.join()
    assert process.exitcode == code


@pytest.mark.parametrize("second", ["A", "B"])
def test_race(h, second):
    h.service()
    barrier = CTX.Barrier(2)
    workers = [CTX.Process(target=worker, args=(h.root, n, None, barrier)) for n in ("A", second)]
    for p in workers:
        p.start()
    for p in workers:
        finish(p)
    single(h, 1 if second == "A" else 2)


@pytest.mark.parametrize("fault", ["reserved", "role_saved", "review_saved", "notify", "approved", "resumed"])
def test_restart(h, fault):
    approved = fault in ("approved", "resumed")
    if approved:
        h.ask()
        h.ask("B")
    p = CTX.Process(target=worker, args=(h.root, "A", fault))
    p.start()
    finish(p, 71)
    h.now += 120
    for _ in range(2):
        h.service().recover()
    if approved:
        assert sorted(v for _, v in h.rows("resume")) == ["A", "B"]
        assert len(h.rows("published")) == 1
        counts(h.service(), started=1, tickets=1, events=1, resumes=2)
    else:
        single(h)
    assert len(h.rows("call")) == 2
    assert {k for k, _ in h.rows("attempt")} == {h.rows("sent")[0][0]}


def test_delivery_retry(h):
    h.fault = "delivery"
    row = h.ask()
    failed = h.service().detail(row["decision_id"])
    assert failed["delivery"] and not h.rows("sent")
    h.fault = None
    h.now += 120
    h.service().recover()
    assert single(h)["delivery"] != failed["delivery"]
    assert [k for k, _ in h.rows("attempt")] == [failed["event_id"]] * 2


# Proposed recovery projection. A takeover appends {event: "lease_reclaimed"}
# before the replacement commits. With an applicable external rule, detail
# closes as resumed with its pin, no technical conclusion, and one history
# entry per eligible waiter {event: "resumed", request_id, xid, revision,
# effect_id}. Otherwise resolve saved replies and finish the original review.
# No process identifiers, lease tokens or SQLite table names enter the API.
def recovered(h, decision, generation, external):
    s = h.service()
    card = s.detail(decision)
    assert card["decision_id"] == decision and card["generation"] == generation
    assert sorted(card["request_ids"]) == ["A", "B"]
    assert sum(e.get("event") == "lease_reclaimed" for e in card["history"]) == 1
    counts(s, requests=2, started=1, joined=1)
    initial_calls(h)
    if external:
        no_candidate(s, h, card, resumes=2)
        assert card["status"] == "resumed" and card["waiting"] == 0
        assert (card["xid"], card["revision"]) == (FORMAL["xid"], FORMAL["revision"])
        assert h.rows("published") == [("external", RULE)]
        effects = h.rows("resume")
        assert sorted(name for _, name in effects) == ["A", "B"]
        assert len(dict(effects)) == 2
        assert sorted(h.rows("dispatch")) == sorted(
            (key, [name, decision, FORMAL["xid"], FORMAL["revision"]])
            for key, name in effects)
        assert sorted((e["effect_id"], e["request_id"], e["xid"], e["revision"])
                      for e in card["history"] if e.get("event") == "resumed") == sorted(
            (key, name, FORMAL["xid"], FORMAL["revision"]) for key, name in effects)
    else:
        assert single(h, 2)["decision_id"] == decision
        assert h.rows("attempt") == [(card["event_id"], decision)]
    return {k: card[k] for k in ("status", "version", "digest", "event_id", "opinions",
                                 "proposal", "outcome", "xid", "revision")}


@pytest.mark.parametrize("external", [True, False], ids=["fresh-rule", "takeover-only"])
def test_inflight(h, external):
    entered, release = CTX.Event(), CTX.Event()
    p = CTX.Process(target=worker, args=(h.root,), kwargs={"pause": (entered, release)})
    p.start()
    try:
        assert entered.wait(15)
        # Every invocation in A pauses. Serial and parallel starts are both legal.
        first = initial_calls(h)
        b = h.ask("B")
        decision = b["decision_id"]
        assert decision and b["status"] == "pending"
        pending = h.service().detail(decision)
        assert pending["decision_id"] == decision and pending["status"] == "pending"
        assert sorted(pending["request_ids"]) == ["A", "B"] and pending["waiting"] == 2
        generation = pending["generation"]
        assert set(first) <= set(initial_calls(h))
        assert all(pid == p.pid for _, pid in h.rows("caller"))
        assert not h.rows("attempt")
        if external:
            h.record("published", "external", RULE)
        else:
            h.fault = "takeover"
        h.now += 120
        for _ in range(2):
            h.service().recover()
        committed = recovered(h, decision, generation, external)
        assert not h.rows("late")
        if not external:
            resolved = dict(h.rows("resolve"))
            for key, pid in h.rows("caller"):
                if pid == p.pid:
                    assert resolved[key] == dict(h.rows("reply"))[key]
        calls = h.rows("call")
        comparisons = h.rows("compare")
    finally:
        release.set()
        finish(p)
    assert dict(h.rows("result"))["A"]["decision_id"] == decision
    assert sorted(h.rows("late")) == sorted(
        (key, h.now) for key, pid in h.rows("caller") if pid == p.pid)
    h.service().recover()
    assert recovered(h, decision, generation, external) == committed
    assert h.rows("call") == calls
    assert h.rows("compare") == comparisons
    if external:
        c = h.ask("C")
        assert c["status"] == "reused" and all(c[k] == v for k, v in FORMAL.items())
        assert h.rows("call") == calls and not h.rows("attempt")


def test_serial_replay_and_measurements(h):
    first = h.ask()
    h.now += 5
    assert h.ask()["decision_id"] == first["decision_id"]
    card = single(h)
    metrics = h.service().metrics()
    assert metrics["wait_seconds"][card["decision_id"]] == 5 and metrics["reasons"]
    for role in item("A")["roles"]:
        assert metrics["tokens"][role] == 12
        assert role in metrics["seconds"]
