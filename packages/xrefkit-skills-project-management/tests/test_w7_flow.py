"""W7 cross-gate acceptance flows using temporary repositories and synthetic hosts."""

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import closing, suppress
from copy import deepcopy
from dataclasses import replace
import json
import sqlite3
from threading import Barrier, Event
from unittest.mock import Mock
from uuid import uuid4

import pytest

from xrefkit_skills_project_management import (
    process, process_blocks, request_ledger as ledger, role_registry, schedule,
)
from . import test_desktop_intake as intake
from . import test_process as plans
from . import test_role_process as roles
from .test_desktop_permissions import finish, host, route_turn, router
from .test_request_ledger import EXPORT as K
from .test_reservations import (
    DENIED, X, Y, Job, at_reserve, connect, digest, offline, request, seed,
)
from .test_role_registry import builds, case, report


Z = ledger.Resource("file", "independent")


def denied(job):
    before = [row["executionID"] for row in job.rows()]
    execute = Mock()
    with pytest.raises(DENIED):
        job.desktop(execute=execute)
    execute.assert_not_called()
    assert [row["executionID"] for row in job.rows()] == before


@pytest.mark.parametrize("writers", [False, True], ids=["retire-capability", "active-writer"])
def test_discovery_before_denial(tmp_path, writers):
    b = request("B", X) if writers else request("B", Y, reads=(K,))
    seed(tmp_path, b)
    running = Job(tmp_path, b, desktop=True)

    def execute():
        running.send(running.dispatch())
        running.current["changes"] = b.changes
        a = request("A", X)
        peers = [(b, ("B", 1))]
        if not writers:
            a = replace(a, changes=(*a.changes, ledger.Change(K, "remove")))
        seed(tmp_path, a)
        candidate = Job(tmp_path, a, desktop=True)
        assert candidate.root != running.root
        with connect(tmp_path) as db:
            if not writers:
                d = request("D", Z)
                ledger.save(db, "R", d, expected=0)
                d = replace(d, reads=(K,))
                peers.append((d, ledger.save(db, "R", d, expected=1).ref))
            for peer, ref in peers:
                for owner in (a.owner, peer.owner):
                    assert not any(e.pair == (("A", 1), ref)
                                   for e in ledger.inbox(db, "R", owner))

        for _ in range(2):
            denied(candidate)
            with connect(tmp_path) as db:
                for peer, ref in peers:
                    left = ("A", 1)
                    expected = ledger.analyze(db, "R", left, ref)
                    if writers:
                        assert expected.causes == (ledger.Cause(left, ref, X, "write", "write"),)
                        assert (expected.draft, expected.publish, expected.order) == ("hold", "hold", ())
                    else:
                        assert expected.causes == (ledger.Cause(left, ref, K, "remove", "read"),)
                        assert expected.order == (ref, left)
                        assert expected.publish == "dependent"
                    for owner in (a.owner, peer.owner):
                        inbox = ledger.inbox(db, "R", owner)
                        assert [e for e in inbox if e.pair == (left, ref)] == [expected]
                        assert not any(e.pair == (left, ("D", 1)) for e in inbox)
            assert (X if writers else Y) in running.row()["scopes"]
            assert running.rows() == [running.row()]

    running.desktop(execute=execute)
    assert running.sent() == [running.dispatch()]


def test_three_way_publication(tmp_path):
    launch, site, free = request("launch", X), request("site", Y, reads=(X,)), request("C", Z)
    seed(tmp_path, launch, site)
    seed(tmp_path, free)
    lead, final, independent = [Job(tmp_path, r, desktop=True) for r in (launch, site, free)]
    draft = Job(tmp_path, site, phase="draft", desktop=True)

    def execute():
        lead.current["changes"] = launch.changes
        assert independent.desktop() == draft.desktop() == "executed"
        assert X in lead.row()["scopes"] and Z in independent.row()["scopes"]
        assert Y in draft.row()["scopes"]
        draft.current["rechecked"] = True
        draft.reconcile()
        final.current["rechecked"] = True
        denied(final)

    lead.desktop(execute=execute)
    lead.current["rechecked"] = True
    lead.reconcile()
    final.current["rechecked"] = False
    denied(final)
    final.current["rechecked"] = True
    assert final.desktop() == "executed"
    assert Z in independent.row()["scopes"]
    for job in (final, draft, independent):
        assert job.sent() == [job.dispatch()]


def test_clone_loser_rechecks_and_retries(tmp_path, monkeypatch):
    req = request("same", X)
    seed(tmp_path, req)
    jobs = [Job(tmp_path, req) for _ in range(2)]
    barrier, entered, release = Barrier(2), Event(), Event()

    def pause():
        entered.set()
        assert release.wait(30)

    def compete(job):
        try:
            job.start(pause)
        except DENIED:
            return job

    with ThreadPoolExecutor(2) as pool:
        try:
            with monkeypatch.context() as patch:
                at_reserve(patch, lambda: barrier.wait(10))
                futures = [pool.submit(compete, j) for j in jobs]
                assert entered.wait(12)
                done, pending = wait(futures, timeout=10, return_when=FIRST_COMPLETED)
                assert len(pending) == 1
                loser = done.pop().result()
            winner, = [j for j in jobs if j.sent()]
            assert winner.root != loser.root and not roles.events(loser.root, "dispatch")
            assert winner.rows() == [winner.row()]
            assert set(winner.row()["scopes"]) == {X}
        finally:
            release.set()
        for future in futures:
            future.result()

    winner.current.update(changes=req.changes, rechecked=True)
    assert winner.row()["state"] == "recheck_required"
    assert winner.row()["notifications"]
    winner.reconcile(notifications=tuple(winner.row()["notifications"]))
    completed = winner.row()
    assert completed["state"] == "verified_completed" and not completed["scopes"]
    loser.binding["baseline"] = digest("after")
    loser.current.update(baseline=digest("after"), rechecked=True)
    loser.start()
    assert len(loser.rows()) == 2 and winner.row() == completed
    assert set(loser.row()["scopes"]) == {X}
    assert loser.row()["executionID"] != completed["executionID"]
    for job in jobs:
        assert job.sent() == [job.dispatch()]


@pytest.mark.parametrize("before_send", [True, False])
def test_interrupted_send_requires_amended_proof(tmp_path, monkeypatch, before_send):
    req, consumer = request("work", X), request("consumer", reads=(Y,))
    seed(tmp_path, req, consumer)
    job = Job(tmp_path, req)

    def interrupt(*args, **kwargs):
        raise roles.Interrupted()

    with monkeypatch.context() as patch, pytest.raises(roles.Interrupted):
        if before_send:
            patch.setattr(process_blocks, "_run", interrupt)
        job.start(pause=None if before_send else interrupt)
    saved = job.row()
    assert saved["state"] == ("before_send" if before_send else "unknown")
    job.client, job.issue = roles.reopen(job.host, job.issue)
    with suppress(*DENIED):
        job.start()
    assert job.row() == saved and X in saved["scopes"]
    if before_send:
        job.current.update(changes=req.changes, rechecked=True)
        with pytest.raises(DENIED):
            job.reconcile()
        assert job.row() == saved and not job.sent()
        return
    extra = ledger.Change(Y, "write")
    job.current.update(changes=(*req.changes, extra), rechecked=True)
    with job.service() as service:
        service.observe(saved["executionID"])
    held = job.row()
    assert held["state"] == "recheck_required" and set(held["scopes"]) == {X, Y}
    assert set(held["notifications"]) == {req.owner, consumer.owner}
    proof = dict(amendments=(extra,), notifications=tuple(held["notifications"]))
    receipt = {k: saved[k] for k in ("executionID", "reservationID", "dispatch_id")}
    with pytest.raises(DENIED):
        job.reconcile(**proof, receipt=dict(receipt, executionID="foreign"))
    with pytest.raises(DENIED):
        job.reconcile(amendments=(extra,), notifications=(req.owner,))
    assert job.row() == held
    job.reconcile(**proof)
    completed = job.row()
    job.reconcile(**proof)
    assert job.rows() == [completed] and job.sent() == [job.dispatch()]
    assert completed["state"] == "verified_completed" and not completed["scopes"]


@pytest.mark.parametrize("case", ["ABC"], indirect=True)
def test_first_reports_then_policy(case, builds):
    case.answers["testing"]["dissent"] = "delay release"
    case.answers["design"].update(impact="none", consequence="none")
    audit = case.answers["audit"]
    case.answers["audit"] = dict(audit, status="unanswered", question="Which clients?",
                                impact="", consequence="", evidence=[])
    summary = case.collect()
    findings = {f["role"]: f for f in summary.findings}
    assert findings["testing"]["dissent"] == "delay release"
    assert findings["design"]["impact"] == "none"
    assert findings["design"]["evidence"][0]["ref"] == "checks/design"
    assert set(summary.unanswered) == {"audit"}
    with pytest.raises(ValueError):
        case.propose()
    builds.assert_not_called()

    case.answers["audit"] = dict(audit, evidence=[])
    with pytest.raises(ValueError):
        case.collect()
    builds.assert_not_called()
    case.answers["audit"] = audit
    case.answers["testing"]["dissent"] = ""
    assert not case.collect().unanswered
    human = case.decision
    for decision in (None, dict(human, kind="ai"), dict(human, revision="r0"),
                     dict(human, extra_investigation=True)):
        case.decision = decision
        case.current["decision"] = deepcopy(decision)
        with pytest.raises(ValueError):
            case.propose()
        builds.assert_not_called()
    case.decision = human
    case.current["decision"] = deepcopy(human)
    plan = case.propose()
    builds.assert_called_once()
    assert not plan.approved and not plan.started
    with pytest.raises(ValueError):
        case.reg.dispatch(plan, "A", roles.forbidden)


@pytest.mark.parametrize("case", ["ABC"], indirect=True)
def test_observed_change_holds_dependents_until_redecision(tmp_path, case, host):
    repo, db, _, ticket, invoke, callbacks = host
    invoke(repo, db, operation="investigate")
    req, consumer = request("producer", X), request("A", reads=(Y,))
    seed(tmp_path, req, consumer)
    job = Job(tmp_path, req, desktop=True)
    # Give the independent audit its own current decision on the same registry.
    audit = case.answers["audit"]
    policy = dict(case.decision, scope=["C"], id="audit-policy")
    independent = dict(revision="r1", reports=[audit], decision=deepcopy(policy))
    case.registry = lambda: role_registry.Registry(
        case.roles, case.resolve, case.verify,
        read_current=lambda scope: deepcopy(independent if tuple(scope) == ("C",) else case.current))
    case.collect()
    batch = case.reg.collect(["C"], "r1", lambda *_: audit)
    audit_plan = case.reg.propose(batch, policy, [case.tasks[-1]])
    independent["eligible"] = [(audit_plan.digest, "C")]
    prior = case.propose()
    case.grant(prior)
    grants = deepcopy(case.current["eligible"])
    trace = []

    def execute():
        job.current["changes"] = (*req.changes, ledger.Change(Y, "write"))
        execution = job.row()["executionID"]
        with job.service() as service:
            service.observe(execution)
        row = job.row()
        assert consumer.owner in row["notifications"] and row["state"] == "recheck_required"
        impact = dict(id=execution, object=consumer.id, impact="shared setting changed",
                      evidence=[{"ref": "observations/" + execution}])
        held = case.reg.notify(prior, impact)
        trace.append("notify")
        for key in ("A", "B"):
            with pytest.raises(ValueError, match="suspended by impact"):
                case.reg.dispatch(held, key, roles.forbidden)
            trace.append(key)
        case.reg.dispatch(held, "C", lambda msg: trace.append(msg["work"]["id"]))
        return held, impact

    held, impact = job.desktop(execute=execute)
    links = dict(impact_id=impact["id"], prior_digest=prior.digest, revision="r2")
    delta = dict(report("design", ["A"]), **links, impact=impact["impact"],
                 evidence=impact["evidence"])
    case.current.update(revision="r2", delta=deepcopy(delta))
    trace.append(delta["role"])
    with pytest.raises(ValueError):
        case.reg.revise(held, delta, case.decision, case.tasks)
    fresh = dict(case.decision, **links, id="d2", policy="restore shared setting")
    case.current["decision"] = deepcopy(fresh)
    trace.append(fresh["id"])
    revised = case.reg.revise(held, delta, fresh, case.tasks)
    trace.append("revise")
    assert trace == ["notify", "A", "B", "C", "design", "d2", "revise"]
    evidence = json.loads(revised.evidence_bytes)
    assert evidence["delta"] == delta and evidence["decision"] == fresh
    assert evidence["reports"] == json.loads(prior.evidence_bytes)["reports"]
    assert case.current["eligible"] == grants and not revised.started
    with pytest.raises(ValueError):
        case.reg.dispatch(revised, "A", roles.forbidden)
    assert independent["decision"] == policy
    assert case.reg.dispatch(audit_plan, "C", lambda msg: msg["work"]["id"]) == "C"
    assert invoke(repo, db, ticket=ticket, operation="investigate") is callbacks.execute.return_value
    callbacks.confirm.assert_called_once_with()


def test_reopen_revision_requires_new_approval_and_start(tmp_path):
    authority = roles.Host(tmp_path)
    client, prior = roles.approved(authority)
    old = authority.grant(prior, "start", "s1")
    impact = dict(id="conflict", object="design", impact="remove required API",
                  evidence=[{"ref": "requirements/conflict"}])
    client.notify(prior, impact)
    client, held = roles.reopen(authority, prior)
    links = dict(impact_id=impact["id"], prior_digest=prior.digest)
    delta = dict(report("design", ["design"]), revision="r2", **links,
                 impact=impact["impact"], evidence=impact["evidence"])
    authority.delta = deepcopy(delta)
    with pytest.raises(ValueError):
        client.start(held, roles.ref(), old, roles.DAY, roles.forbidden)
    authority.policy("p2", "r2", **links)
    revised = client.revise(held, delta, "p2", authority.tasks())
    client, revised = roles.reopen(authority, revised)
    with pytest.raises(ValueError):
        client.approve(revised, "a1")
    early = authority.grant(revised, "start", "early")
    with pytest.raises(ValueError):
        client.start(revised, roles.ref(), early, roles.DAY, roles.forbidden)
    client.approve(revised, authority.grant(revised, "approve", "a2", previous=prior.plan_hash))
    roles.check_approval(tmp_path, revised, "a2", prior.plan_hash)
    plans.review(tmp_path, revised.plan_hash, "design", version="2")
    client, revised = roles.reopen(authority, revised)
    with pytest.raises(ValueError):
        client.start(revised, roles.ref(), old, roles.DAY, roles.forbidden)
    roles.no_dispatch(tmp_path)

    def stop(message):
        key = message["dispatch_id"]
        return dict(dispatch_id=key, status="blocked", reason="handoff", evidence_refs=[key])

    client.start(revised, roles.ref(), authority.grant(revised, "start", "s2"), roles.DAY, stop)
    assert len(roles.events(tmp_path, "dispatch")) == len(roles.events(tmp_path, "task_result")) == 1


class ContinuedCase(intake.Case):
    def __init__(self, repo, db, session, project):
        self.repo, self.db, self.clock = repo, db, intake.Time()
        self.host = intake.Host(repo, self.clock)
        self.host.context = replace(self.host.context, session=session)
        self.host.allowed_projects = frozenset({project})
        self.api = intake.client(self.host, intake.TrustedStore(db), self.clock)


def test_continuation_separates_grant_policy_and_start(host, monkeypatch):
    repo, db, _, first, invoke, callbacks = host
    project, other = first["project"], str(uuid4())
    for operation in ("investigate", "edit", "test", "apply_local"):
        invoke(repo, db, operation=operation, verified=operation == "apply_local")
    finish(repo, first, "results/map")
    db.commit()
    ticket = route_turn(repo, db, other, project, router(), scope=intake.SCOPE)
    db.commit()
    assert ticket["project"] == project
    with pytest.raises(DENIED):
        invoke(repo, db)
    invoke(repo, db, session=other, ticket=ticket, operation="investigate")
    callbacks.confirm.assert_called_once_with()
    assert callbacks.execute.call_count == 5

    c = ContinuedCase(repo, db, other, project)
    h = c.host
    h.assigned_ticket, h.permitted, h.verified = ticket, True, True
    with monkeypatch.context() as patch:
        traps = []
        for module, name in ((intake.legacy, "submit"), (intake.legacy, "_begin"),
                             (schedule, "save"), (process, "record"), (process, "advance"),
                             (intake.permissions, "run")):
            trap = Mock(side_effect=AssertionError(name))
            patch.setattr(module, name, trap)
            traps.append(trap)
        result, = c.api.receive("upgrade", (replace(intake.NEW, project=project),), selected=None)
        assert result.status == "created"
        c.ref = (result.revision.question, 1)
        for item in ("A", "B"):
            assert c.collect(item).evidence == "observed"
        assert not c.ready().planning
        for trap in (*traps, h.execute, h.confirm):
            trap.assert_not_called()

    def blocked():
        with pytest.raises(PermissionError):
            c.api.operate(c.ref, intake.SCOPE, ticket, intake.APPLY, start=True)
        h.execute.assert_not_called()

    h.decision_authorized = False
    policy = c.decide()
    assert not c.ready().planning
    h.decision_authorized = True
    assert c.ready().planning and not c.ready().dispatch
    blocked()
    h.approved_plan = ticket["plan"]
    assert not c.ready().blockers
    intake.permissions.revoke(repo, db, session=other, project=project)
    h.confirm.return_value = False
    blocked()
    h.confirm.assert_called_once_with()
    db.commit()
    with closing(sqlite3.connect(repo.parent / "host.db")) as reopened:
        c.api = intake.client(h, intake.TrustedStore(reopened), h.clock)
        assert h.current_policy == policy and c.ready().planning
        callbacks.confirm.reset_mock()
        invoke(repo, reopened, session=other, ticket=ticket, operation="investigate")
        callbacks.confirm.assert_called_once_with()
        assert not c.ready().blockers
        h.verified = False
        blocked()
        h.verified = True
        assert not c.ready().blockers and h.current_policy == policy
        h.execute.assert_not_called()
        h.confirm.assert_called_once_with()


def test_legacy_impact_and_missing_output_replay(tmp_path):
    legacy = plans.plan_fixture(tmp_path, chain=True)
    detail = process._read(tmp_path / legacy["detail_plans"][0]["source"])["plan"]
    notice = dict(schema="brownfield.change_impact/v1", notification_id="change-2",
                  source_revision=2, previous_revision=1, reason="contract changed",
                  requirement_xids=[], evidence_refs=["review/2"], decision_refs=[],
                  approval_refs=[], affected_task_ids=["build"], changes=[],
                  decision_activities=[], holds=[])
    before = deepcopy((detail, notice))
    assessment = schedule.assess_impact(detail, notice)
    assert assessment["direct_tasks"] == ["build"] and assessment["dependent_tasks"] == ["assemble"]
    assert assessment["schedule_changed"] is False and assessment["readiness"] == "not_evaluated"
    for change in (dict(previous_revision=2), dict(automatic_schedule_update=True),
                   dict(evidence_refs=[""])):
        with pytest.raises(schedule.ScheduleError):
            schedule.assess_impact(detail, dict(notice, **change))
    with pytest.raises(schedule.ScheduleError):
        schedule.assess_impact(detail, {k: v for k, v in notice.items() if k != "evidence_refs"})
    assert (detail, notice) == before

    root = tmp_path / "v2"
    root.mkdir()
    plan = plans.block_plan(root)
    for version, source in enumerate((legacy, plan), 1):
        frozen = json.dumps(source, sort_keys=True)
        replay = json.loads(frozen)
        process.validate(replay)
        assert replay["schema_version"] == version and replay == source
    key = process.record(root, "propose", plan)["plan_hash"]
    plans.approve(root, key)
    analyze = Mock(side_effect=[
        dict(status="analyzed", items=[dict(kind="decision", subject="review", quote="Design confirmed")]),
        dict(status="needs_clarification", questions=["Which source should be used?"]),
    ])

    def incomplete(message):
        assert message["task"] != "publish"
        return dict(dispatch_id=message["dispatch_id"], status="done",
                    finished_on=message["as_of"], evidence_refs=["run/1"], products={})

    outcome = process.intake(root, plans.confirmation(key), roles.DAY, analyze, incomplete)
    first, retry = [call.args[0] for call in analyze.call_args_list]
    assert first["stage"] == retry["stage"] == "requirements_analysis"
    assert any(t["status"] == "blocked" for t in retry["current"]["progress"]["tasks"])
    assert outcome["requirements_analysis"]["stop"] == "needs_clarification"
