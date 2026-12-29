"""Offline acceptance through verified review, governed local publication and PM."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_decision_handoff import pair, request_protocol
from test_governance_entry import case, _overlay_credentials, startup
from test_pm_mechanism_v2 import REV, Script
from test_skill_edits import _repo
from tools import pm_review_podman
from tools.pm_mechanism import aggregate_verified
from xrefkit.decision_handoff import RESUME_CHECKS, REVISION_FIELDS, apply_transition, special_review
from xrefkit.mcp.catalog import XRefCatalog
from xrefkit.mcp.knowledge_edits import load_registry
from xrefkit.mcp.knowledge_runtime import KnowledgeReader, KnowledgeUpdater
from xrefkit.runtime_control.ledger import digest
from xrefkit.special_host import SpecialHost
from xrefkit.special_judgment import SpecialJudgment


SCOPE = "org/project/team"
KEY = SCOPE + "/causality/old-version"
RULE = "Require an explicit link to the failed inquiry"
QUESTION = "When do separate descriptions of refusal and failed inquiry establish causality?"
MATERIALS = {
    "spec@1#4": "旧版の通常拒否。ロールバック後は再照会不能。".encode(),
    "spec@2#4": b"Updated recovery evidence requires a trace ID",
    "code@1#8": b"rollback(); query()",
    "rule@1#2": b"Check whether the explanation identifies the cause",
}
ROLES = {
    "implementation": dict(ask="Trace operation order", refs=["code@1#8"]),
    "quality": dict(ask="Check explanation sufficiency", refs=["rule@1#2"]),
}


def clock():
    return 1000


class Trial:
    principal = "reviewer"
    allowed = True
    replay = False
    malformed = False
    rule = RULE
    evidence = "spec@1#4"

    def __init__(self, root, binding):
        self.root, self.binding = root, binding
        self.trusted = dict(input_rev="i", rules_rev="p1", manifest={SCOPE: "1"})
        self.requests, self.operations = {}, {}
        self.refreshes = []
        self.calls, self.notifications, self.restarts, self.assertions = [], [], [], []
        self.open()

    def open(self, database="judgment.sqlite"):
        self.catalog = XRefCatalog.build(self.root)
        self.reader = KnowledgeReader(self.catalog, inputs=lambda q: self.trusted)
        self.admin = KnowledgeUpdater(
            self.catalog, authorize=self.check,
            gate_request=lambda p: dict(log="work/run.md", binding_request=self.binding,
                                        specialist_evidence=["work/specialist.md"]),
            approval=self.credentials,
        )
        args = SimpleNamespace(model="fixture-model", probe=False, mr02=False,
                               cli_dir=self.root / "cli", auth=self.root / "auth",
                               output=self.root / "out", question=QUESTION)
        host = SpecialHost(reader=self.reader, updater=self.admin, services=self,
                           runner_args=args, materials=MATERIALS.__getitem__, clock=clock)
        self.s = SpecialJudgment(self.root / database, host, clock=clock)

    def check(self, proposal):
        op = proposal["operation_id"]
        assert self.operations.setdefault(op, deepcopy(proposal)) == proposal
        return self.allowed

    def credentials(self, packet):
        xid, row = next(iter(load_registry(self.root).items()))
        if self.assertions:
            assert RULE in self.catalog.expand_knowledge(xid)["content"]
            assert row["active"]
        else:
            assert xid not in {r["xid"] for r in self.catalog.list_knowledge_catalog()}
        creds = _overlay_credentials(self.root, xid, packet)
        self.assertions.append(creds["approval_assertion"])
        if self.replay:
            creds["approval_assertion"] = self.assertions[0]
        return creds

    def items(self, trial, revision, summary):
        return [deepcopy(self.requests[trial])]

    def current(self, request_id):
        self.refreshes.append(request_id)
        return dict(deepcopy(self.requests[request_id]), active=True, permitted=True, deadline=2000)

    def authorize(self, operation, resource):
        return self.principal

    def notify(self, event_id, card):
        self.notifications.append((event_id, card["decision_id"]))

    def restart(self, effect_id, item, card):
        self.restarts.append((effect_id, item["request_id"]))

    def resolve(self, call_id):
        return None

    def step(self, args, sources, prompt, record, hashes):
        folder = Path(sources)
        files = {p.relative_to(folder).as_posix(): p.read_bytes()
                 for p in folder.rglob("*") if p.is_file()}
        data = json.loads(prompt.encode("utf-8"))
        self.calls.append((deepcopy(args), folder, data, deepcopy(record), dict(hashes), files))
        if self.malformed:
            return "{"
        if data["phase"] == "compare":
            return json.dumps(dict(outcome="agreement", disputed=[], reason="same scope"))
        packet = data["packet"]
        return json.dumps(dict(claim="link", position="agree", proposal={"rule": self.rule},
                               conditions=packet["facts"], refs=packet["refs"],
                               reason="Order alone is ambiguous for " + data["role"],
                               counterexample=None, reservations=[], unknowns=[], tokens=12))

    def submit(self, name, **changes):
        self.requests[name] = dict(
            request_id=name, run_id=name, case_id="case-" + name, scope=SCOPE, stage="review",
            kind="causality", target="old-version", operation="rollback", policy="p1",
            normalizer="n1", revision=REV, important=True, gate="allow", trigger=None,
            required=["query"], facts={"query": "failed"}, evidence=[self.evidence],
            question=QUESTION, roles=deepcopy(ROLES), knowledge_key=KEY,
            manifest={SCOPE: "1"}, input_rev="i",
        ) | changes
        receipt = Script(self.root / ("review-" + name)).run(trial=name, limit=2)
        result = aggregate_verified(["reader"], {"reader": receipt}, name, REV, judgment=self.s)
        assert result["verdict"] == "pass" and result["actions"] == {"reader": {"e1": "verified"}}
        row, = result["judgments"]
        assert row["request_id"] == name
        print(name, row, self.s.metrics(), "runner", len(self.calls), "events", len(self.notifications),
              "restarts", len(self.restarts), "active", sum(bool(r.get("active"))
              for r in load_registry(self.root).values()))
        return row


@pytest.fixture
def trial(case, monkeypatch):
    root, _, binding = case
    _repo(root)
    t = Trial(root, binding)
    monkeypatch.setattr(pm_review_podman, "_step", t.step)
    return t


def check_calls(calls):
    assert len(calls) == 3
    assert len({data["call_id"] for _, _, data, *_ in calls}) == 3
    assert len({folder for _, folder, *_ in calls[:2]}) == 2
    assert {c[2]["role"] for c in calls[:2]} == set(ROLES)
    for args, _, data, record, hashes, files in calls:
        assert args.model == "fixture-model" and args.probe is False
        assert not getattr(args, "mr02", False)
        assert isinstance(record, dict)
        assert hashes == {name: sha256(body).hexdigest() for name, body in files.items()}
    for _, _, data, _, _, files in calls[:2]:
        role, packet = data["role"], data["packet"]
        assert data["phase"] == "initial" and not packet["differences"]
        assert packet["question"] == QUESTION and packet["scope"] == SCOPE
        assert packet["revision"] == REV and packet["facts"] == {"query": "failed"}
        assert packet["ask"] == ROLES[role]["ask"] and packet["refs"] == ROLES[role]["refs"]
        assert packet["evidence"] == ["spec@1#4"]
        paths = packet["files"]
        assert set(paths) == {"spec@1#4", *ROLES[role]["refs"]}
        assert len(set(paths.values())) == len(paths)
        assert files == {path: MATERIALS[ref] for ref, path in paths.items()}
        assert "Order alone" not in json.dumps(packet)
        for other, spec in ROLES.items():
            if other != role:
                assert spec["refs"][0] not in json.dumps(packet)
    compare = calls[-1][2]
    assert compare["phase"] == compare["role"] == "compare"
    for role in ROLES:
        assert "Order alone is ambiguous for " + role in json.dumps(compare["packet"])


def approval(card):
    return dict(decision_id=card["decision_id"], version=card["version"], digest=card["digest"],
                action="approve", reason="Require this link for the stated path")


def approve(t, card):
    assert special_review(t.s, "respond", **approval(card))["status"] == "applying"


def absent(t):
    assert t.reader.resolve_knowledge_identity({"key": KEY})["status"] == "absent"
    assert not t.restarts


def publish(t):
    t.submit("A")
    card, = special_review(t.s, "list")
    approve(t, card)
    t.s.recover()
    assert [name for _, name in t.restarts] == ["A"]
    return card


def publication(t, card, previous=None):
    identity = t.reader.resolve_knowledge_identity({"key": KEY})
    assert identity["status"] == "found" and identity["catalog"] == "local"
    xid, rev = identity["xid"], identity["revision"]
    current = t.reader.readback(xid)
    assert current["revision"] == rev and current["xid"] == xid
    verdict = t.reader.check_knowledge_validity(dict(
        xid=xid, scope=[SCOPE], rules_rev="p1", input_rev="i", evaluated_at=clock()))
    assert verdict["verdict"] == "reusable" and verdict["reuse"] == [SCOPE]
    assert verdict["pins"][0]["revision"] == rev
    stage, = [op for op, p in t.operations.items()
              if op.endswith("/stage") and p["expected_revision"] == previous]
    effect = stage.removesuffix("/stage")
    proposal = t.operations[stage]
    candidate = proposal["candidate"]
    assert candidate["key"] == KEY and candidate["scope"] == [SCOPE]
    assert candidate["manifest"] == t.trusted["manifest"]
    assert candidate["evidence"][SCOPE] and candidate["links"] == []
    assert candidate["conditions"]["rules_rev"] == "p1"
    for field in ("scope", "manifest", "evidence", "conditions", "links"):
        assert current[field] == candidate[field]
    content = t.catalog.expand_knowledge(xid)["content"]
    assert candidate["content"] in content
    for value in (card["decision_id"], card["digest"], str(card["version"]), t.rule, "rule"):
        assert value in candidate["content"]
    for suffix, status in (("/stage", "staged"), ("/gate", "prepared"), ("/activate", "applied")):
        op = effect + suffix
        p = t.operations[op]
        assert p["candidate"] == candidate and p["request_hash"] == digest(candidate)
        result = t.admin.get_knowledge_operation(op)
        assert (result["status"], result["xid"], result["revision"]) == (status, xid, rev)
        if suffix == "/stage":
            assert result["action"] == ("revision" if previous else "new")
        else:
            assert (p["xid"], p["revision"]) == (xid, rev)
    gate = t.admin.get_knowledge_operation(effect + "/gate")["gate_id"]
    assert gate and gate == t.operations[effect + "/activate"]["gate_id"]
    assert gate == load_registry(t.root)[xid]["governance_packet_hash"]
    print("published", card["decision_id"], xid, rev)
    return xid, rev


def reuse(t, card, previous=None):
    closed = special_review(t.s, "detail", decision_id=card["decision_id"])
    t.open("clean.sqlite")
    pin = publication(t, card, previous)
    assert (closed["xid"], closed["revision"]) == pin
    before = len(t.calls)
    row = t.submit("C", question="Can the two passages be read as a causal explanation?")
    assert row["status"] == "reused" and (row["xid"], row["revision"]) == pin
    assert len(t.calls) == before and not t.s.queue()
    assert t.s.metrics()["started"] == 0 and t.s.metrics()["reused"] == 1
    return pin


def test_review_through_fresh_catalog(trial):
    t = trial
    a = t.submit("A")
    did = a["decision_id"]
    assert did and a["status"] == "review"
    check_calls(t.calls)
    card, = special_review(t.s, "list")
    assert card["decision_id"] == did and card["waiting"] == 1
    assert card["question"] == QUESTION and card["reason"] and card["scope"] == SCOPE
    assert card["outcome"] == "agreement" and card["proposal"]["rule"] == RULE
    assert "options" in card and "Order alone" in json.dumps(card)
    print("review", {k: card[k] for k in ("question", "reason", "proposal", "options", "scope", "waiting")})
    absent(t)
    b = t.submit("B", question="When can separated statements show the same causal link?")
    assert b["decision_id"] == did and not b["xid"]
    detail = special_review(t.s, "detail", decision_id=did)
    assert detail["digest"] == card["digest"] and detail["waiting"] == 2
    assert sorted(detail["request_ids"]) == ["A", "B"]
    assert t.notifications == [(card["event_id"], did)]
    metrics = t.s.metrics()
    assert all(metrics[k] == 1 for k in ("started", "decisions", "tickets", "events", "joined"))
    assert metrics["requests"] == 2 and metrics["resumes"] == 0
    absent(t)

    t.principal = None
    assert not special_review(t.s, "list")
    with pytest.raises(PermissionError):
        special_review(t.s, "detail", decision_id=did)
    with pytest.raises(PermissionError):
        approve(t, card)
    t.principal = "reviewer"
    for field in ("actor", "current", "approval"):
        with pytest.raises(ValueError):
            special_review(t.s, "respond", **approval(card), **{field: "forged"})
    with pytest.raises(ValueError):
        approve(t, dict(card, digest="0" * 64))
    t.allowed = False
    approve(t, card)
    approve(t, card)
    absent(t)
    assert not t.operations
    t.s.recover()
    assert len(t.operations) == 1 and not load_registry(t.root)
    absent(t)
    t.allowed = True
    t.open()
    t.s.recover()
    t.open()
    t.s.recover()
    assert len(t.operations) == 3 and len(t.assertions) == 1
    assert len(load_registry(t.root)) == 1
    assert sorted(name for _, name in t.restarts) == ["A", "B"]
    assert len({effect for effect, _ in t.restarts}) == t.s.metrics()["resumes"] == 2
    assert len(t.calls) == 3 and len(t.notifications) == 1
    assert not special_review(t.s, "list")
    reuse(t, card)
    d = t.submit("D", operation="refusal")
    assert d["status"] == "review" and d["decision_id"] != did and not d["xid"]
    assert len(t.calls) == 6 and len(t.notifications) == len(t.restarts) == 2
    assert len(t.operations) == 3


def test_malformed_runner_response(trial):
    trial.malformed = True
    assert trial.submit("A")["status"] == "hold"
    assert trial.calls and not trial.operations
    absent(trial)


@pytest.mark.parametrize("failure", ["inputs", "integrity"])
def test_unverifiable_is_not_absent(trial, failure):
    t = trial
    publish(t)
    t.open("empty.sqlite")
    row, = load_registry(t.root).values()
    if failure == "inputs":
        t.trusted = None
    else:
        (t.root / row["path"]).write_bytes(b"tampered")
    result = t.submit("C")
    assert result["status"] == "hold" and result["reason"]
    assert t.s.metrics()["started"] == 0 and len(t.calls) == 3
    assert len(t.notifications) == len(t.restarts) == 1


@pytest.mark.parametrize("replay", [True, False])
def test_replacement_requires_fresh_gate(trial, replay):
    t = trial
    xid, old = publication(t, publish(t))
    path = t.root / load_registry(t.root)[xid]["path"]
    original = path.read_bytes()
    t.rule, t.evidence, t.replay = "Require a shared trace ID", "spec@2#4", replay
    assert t.submit("B", trigger="recheck")["status"] == "review"
    card, = special_review(t.s, "list")
    assert card["proposal"]["rule"] == t.rule
    approve(t, card)
    t.s.recover()
    assert len(t.assertions) == 2 and path.read_bytes() == original
    registry = load_registry(t.root)
    assert list(registry) == [xid]
    if replay:
        assert t.reader.readback(xid)["revision"] == old
        assert t.catalog.expand_knowledge(xid)["content"].encode() == original
        assert [name for _, name in t.restarts] == ["A"]
    else:
        assert "pending_revision" not in registry[xid]
        assert [name for _, name in t.restarts] == ["A", "B"]
        new_xid, new = reuse(t, card, old)
        assert new_xid == xid and new != old


@pytest.mark.parametrize("blocked", ["acknowledge", "assess"])
def test_pm_revalidates_each_delivery(trial, pair, request_protocol, blocked):
    t = trial
    parent, source, pm, *_ = pair
    _, request, initial = request_protocol
    journal = t.root / "delivery.sqlite"
    states = {name: deepcopy(initial) for name in ("A", "B")}
    refused = []

    def transition(name, action, data=None):
        actor = pm if action in {"receive", "route", "return"} else source
        return apply_transition(t.root, journal, dict(
            schema_version=1, request_id=name, action=action, parent_log=str(parent),
            run_log=str(actor), current=deepcopy(states[name]), data=data or {}))

    for name in states:
        transition(name, "create", request)
        transition(name, "send")
        transition(name, "receive")
        assert transition(name, "route", dict(owner=initial["decision_owner"],
                          reason="Reserved judgment", evidence=["routing"]))["state"] == "waiting"
        t.submit(name)
    card, = special_review(t.s, "list")
    assert card["waiting"] == 2
    with pytest.raises(ValueError, match="unsupported decision handoff action"):
        transition("A", "approve", approval(card))

    # Separate PM authority, granted against the precise returned decision before publication.
    decision = dict(disposition="decided", decision=card["proposal"]["rule"],
                    approval_ref=card["digest"], evidence=[card["decision_id"]])
    for name, state in states.items():
        state["approval"] = dict(
            {k: request[k] for k in REVISION_FIELDS}, request_id=name,
            authority=initial["decision_owner"], status="approved",
            reference=card["digest"], decision_sha256=digest(decision))
        state["resume_checks"] = dict.fromkeys(RESUME_CHECKS, True)
    assessment = dict(outcome="resume", evidence=["impact review"],
                      resolved_unknowns={u: "verified " + u for u in request["unknowns"]})

    def restart(effect_id, item, published):
        name = item["request_id"]
        assert t.refreshes and t.refreshes[-1] == name
        assert published["digest"] == card["digest"]
        assert t.reader.resolve_knowledge_identity({"key": KEY})["status"] == "found"
        receipt = t.root / ("restart-" + digest(effect_id) + ".json")
        if receipt.exists():
            assert json.loads(receipt.read_text(encoding="utf-8"))["request_id"] == name
            return
        for action, data in (("return", decision), ("acknowledge", {}), ("assess", assessment)):
            if name == "B" and action == blocked:
                if blocked == "acknowledge":
                    states[name]["decision_owner"] = "replacement"
                else:
                    states[name]["resume_checks"]["work_start_authority"] = False
            try:
                result = transition(name, action, data)
            except ValueError as exc:
                refused.append((name, action, str(exc)))
                raise OSError("PM delivery held") from exc
        assert result["state"] == "assessed" and result["receipt"]["data"]["outcome"] == "resume"
        receipt.write_text(json.dumps(result["receipt"]), encoding="utf-8")
        t.restarts.append((effect_id, name))

    t.restart = restart
    approve(t, card)
    t.open()
    t.refreshes.clear()
    t.s.recover()
    t.open()
    t.s.recover()
    expected = "scoped approval" if blocked == "acknowledge" else "resume prerequisites"
    assert refused and all(n == "B" and op == blocked and expected in msg for n, op, msg in refused)
    assert transition("B", "send")["state"] == ("returned" if blocked == "acknowledge" else "acknowledged")
    assert transition("A", "send")["state"] == "assessed"
    assert [name for _, name in t.restarts] == ["A"]
    assert t.s.metrics()["resumes"] == 1 and len(t.calls) == 3
