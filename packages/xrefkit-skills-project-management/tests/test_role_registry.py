"""W3 contract. Registry inputs are mappings, snapshots expose immutable fields.

read_current(scope) owns policy, reports and independent dispatch grants.
dispatch(envelope, task_id, host) is exercised only with an in-memory host.
"""

from copy import deepcopy
import hashlib
import json
from unittest.mock import Mock

import pytest

from xrefkit import public_skill
from xrefkit_skills_project_management import (
    process, process_blocks, public_binding as binding, role_registry as rr,
    task_runner, task_skill,
)
from .test_process import block_plan, plan_fixture


def forbidden(*args, **kwargs):
    pytest.fail("unexpected live lookup, startup or dispatch")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    for module, name in (
        (public_skill, "resolve_public_skill"), (binding, "resolve_public_skill"),
        (binding, "open_run"), (task_skill, "verify_public_skill"),
        (task_skill.skillrun, "run_skill"), (task_runner, "run"),
        (process_blocks, "_run"), (process, "advance"), (process, "record"),
    ):
        monkeypatch.setattr(module, name, forbidden)


def role(name, skill, objects):
    return dict(id=name, version="1", responsibility=f"review {name}",
                managed_objects=objects, applicability=objects, authority="report",
                recipient="pm", allowed_skills=[skill])


def report(name, scope):
    return dict(role=name, recipient="pm", status="answered", impact="API change",
                consequence="update callers", evidence=[{"ref": f"checks/{name}"}],
                uncertainty="legacy clients", dissent="", investigated_scope=scope)


def task(key, owner, skill, dependencies=()):
    return dict(id=key, object=key, role=owner, skill=skill, goal="Review API",
                skill_version="public-stable", depends_on=list(dependencies))


def lock(skill, version=binding.DEFAULT_VERSION):
    return dict(skill_id=skill, distribution=binding.DISTRIBUTION, version=version,
                package_id=binding.PACKAGE_ID, maturity="stable", wheel_filename="sample.whl",
                wheel_sha256="a"*64, definition_sha256="b"*64, governance_sha256="c"*64)


class Case:
    def __init__(self, scope=("A",), revision="r1"):
        self.scope = list(scope)
        self.revision = revision
        self.roles = [role("design", "design_flow", ["A"]),
                      role("testing", "test_flow", ["A", "B"]),
                      role("audit", "audit_flow", ["C"])]
        self.tasks = [task("A", "design", "design_flow")]
        if "B" in scope:
            self.tasks.append(task("B", "testing", "test_flow", ["A"]))
        if "C" in scope:
            self.tasks.append(task("C", "audit", "audit_flow"))
        self.answers = {r["id"]: report(r["id"], sorted(set(scope) & set(r["applicability"])))
                        for r in self.roles if set(scope) & set(r["applicability"])}
        self.decision = dict(id="d1", actor="owner", kind="human", authority="policy",
                             scope=list(scope), revision=revision, policy="retain compatibility",
                             extra_investigation=False)
        self.current = dict(revision=revision, eligible=[], approvals=[], starts=[])
        self.pins = {s: lock(s) for s in binding.BROWNFIELD_SKILLS}
        self.pins["audit_flow"] = dict(skill_id="audit_flow", version="1")
        self.resolve = Mock(side_effect=lambda skill: deepcopy(self.pins.get(skill)))
        self.verify = Mock(return_value=True)

    def registry(self):
        return rr.Registry(self.roles, self.resolve, self.verify,
                           read_current=lambda scope: deepcopy(self.current))

    def collect(self):
        self.reg = self.registry()
        self.calls = []

        def runner(role_id, scope, revision):
            assert list(scope) == self.scope and revision == self.revision
            self.calls.append(role_id)
            return self.answers[role_id]

        self.batch = self.reg.collect(self.scope, self.revision, runner)
        self.current.update(reports=deepcopy(list(self.answers.values())),
                            decision=deepcopy(self.decision))
        return self.reg.synthesize(self.batch)

    def propose(self):
        return self.reg.propose(self.batch, self.decision, self.tasks)

    def grant(self, plan):
        self.current["eligible"] = [(plan.digest, t["id"]) for t in self.tasks]


@pytest.fixture
def case(monkeypatch, request):
    c = Case(getattr(request, "param", ("A",)))

    def lookup(distribution, version, skill):
        assert distribution == binding.DISTRIBUTION
        return dict(c.pins[skill], version=version)

    monkeypatch.setattr(binding, "resolve_public_skill", lookup)
    return c


@pytest.fixture
def builds(monkeypatch):
    spy = Mock(wraps=rr.build_plan)
    monkeypatch.setattr(rr, "build_plan", spy)
    return spy


@pytest.mark.parametrize("field", ["duplicate", *role("x", "y", ["A"])])
def test_registration(case, field):
    if field == "duplicate":
        case.roles.append(deepcopy(case.roles[0]))
    else:
        del case.roles[0][field]
    with pytest.raises(ValueError):
        case.registry()


@pytest.mark.parametrize("reverse", [False, True])
def test_independent_first_reports_and_minority(case, reverse):
    if reverse:
        case.roles.reverse()
    case.answers["testing"].update(dissent="delay release", consequence="breaks v1")
    summary = case.collect()
    assert sorted(case.calls) == ["design", "testing"]
    assert not summary.unanswered
    assert len(summary.findings) == 2
    for finding in summary.findings:
        expected = case.answers[finding["role"]]
        for key in ("impact", "consequence", "uncertainty", "dissent"):
            assert finding[key] == expected[key]
        assert list(finding["evidence"]) == expected["evidence"]
    assert {f["role"] for f in summary.findings} == set(case.answers)


@pytest.mark.parametrize("change", [
    dict(role="design"), dict(role="foreign"), dict(recipient="other"),
    dict(impact="none", evidence=[]), dict(impact="none", investigated_scope=[" "]),
    dict(impact="none", investigated_scope=["B"]),
])
def test_invalid_first_report(case, change):
    case.answers["testing"].update(change)
    with pytest.raises(ValueError):
        case.collect()


def test_missing_first_report(case):
    case.answers["testing"] = None
    with pytest.raises(ValueError):
        case.collect()


def test_documented_no_impact(case):
    case.answers["testing"].update(impact="none", consequence="none")
    finding = next(f for f in case.collect().findings if f["role"] == "testing")
    assert finding["impact"] == "none"
    assert list(finding["investigated_scope"]) == ["A"]
    assert finding["evidence"][0]["ref"] == "checks/testing"


@pytest.mark.parametrize("problem", [
    "missing", "ai", "unverified", "wrong_authority", "scope", "revision",
    "superseded", "policy", "reports", "unanswered", "extra", "integer", "string",
])
def test_no_build_before_current_human_policy(case, builds, problem):
    if problem == "unanswered":
        case.answers["testing"].update(status="unanswered", question="Which clients?",
                                       impact="", consequence="", evidence=[])
    if problem == "ai":
        case.decision["kind"] = "ai"
    if problem == "wrong_authority":
        case.decision["authority"] = "report"
    if problem == "scope":
        case.decision["scope"] = ["B"]
    if problem == "extra":
        case.decision["extra_investigation"] = True
    summary = case.collect()
    if problem == "unanswered":
        assert "testing" in summary.unanswered
    elif problem == "missing":
        case.decision = case.current["decision"] = None
    elif problem in ("unverified", "integer", "string"):
        case.verify.return_value = {"unverified": False, "integer": 1, "string": "true"}[problem]
    elif problem == "revision":
        case.current["revision"] = "r2"
    elif problem == "superseded":
        case.current["decision"]["id"] = "d2"
    elif problem == "policy":
        case.decision["policy"] = "drop compatibility"
    elif problem == "reports":
        case.current["reports"][0]["evidence"][0]["ref"] = "replacement"
    with pytest.raises(ValueError):
        case.propose()
    builds.assert_not_called()


@pytest.mark.parametrize("problem", [
    "role", "unknown", "disallowed", "unresolved", "version", "matching_lock",
    "wheel_sha256", "definition_sha256",
])
def test_reject_untrusted_task(case, problem):
    work = case.tasks[0]
    if problem == "role":
        work["role"] = "foreign"
    elif problem in ("unknown", "disallowed"):
        work["skill"] = "missing" if problem == "unknown" else "test_flow"
    elif problem == "unresolved":
        case.resolve.side_effect = lambda skill: None
    elif problem in ("version", "matching_lock"):
        work["skill_version"] = "9.0.0"
        if problem == "matching_lock":
            work["public_skill_lock"] = lock("design_flow", "9.0.0")
    else:
        work["public_skill_lock"] = lock("design_flow")
        work["public_skill_lock"][problem] = "f"*64
    case.collect()
    with pytest.raises(ValueError):
        case.propose()


def test_registered_dispatch_requires_separate_eligibility(case, builds, monkeypatch, tmp_path):
    prepare = Mock(wraps=binding.prepare)
    validate = Mock(wraps=binding.validate_task)
    monkeypatch.setattr(binding, "prepare", prepare)
    monkeypatch.setattr(binding, "validate_task", validate)
    case.tasks.append(dict(task("check", "testing", "test_flow"), object="A"))
    case.collect()
    plan = case.propose()
    builds.assert_called_once()
    assert case.verify.called
    for source in case.tasks:
        case.resolve.assert_any_call(source["skill"])
    assert prepare.call_args.args[0]["schema_version"] == 2
    assert validate.call_count >= 2
    assert not plan.approved and not plan.started
    assert not case.current["approvals"] and not case.current["starts"]
    host = Mock(return_value={"status": "synthetic"})
    with pytest.raises(ValueError):
        case.reg.dispatch(plan, "A", host)
    host.assert_not_called()
    case.grant(plan)
    for source in case.tasks:
        case.reg.dispatch(plan, source["id"], host)
        request = host.call_args.args[0]
        work = request["work"]
        expected = lock(source["skill"])
        assert work["id"] == source["id"]
        assert work["public_skill_lock"] == expected
        assert work["skill_version"] == expected["definition_sha256"]
        binding.validate_task(work)
        with pytest.raises(ValueError, match="public Skill not opened"):
            task_skill.open_task(tmp_path.resolve(), dict(work=work, dispatch_id="mock",
                                                          progress_log="mock.md"))
    assert host.call_count == 2


def test_snapshot_and_canonical_digest(case):
    case.collect()
    case.answers["design"]["evidence"][0]["ref"] = "after collection"
    plan = case.propose()
    before = plan.plan_bytes, plan.evidence_bytes, plan.digest
    assert isinstance(plan.plan_bytes, bytes)
    assert json.loads(plan.plan_bytes)["schema_version"] == 2
    evidence = json.loads(plan.evidence_bytes)
    assert plan.evidence_bytes == json.dumps(
        evidence, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode()
    assert b"checks/design" in plan.evidence_bytes
    assert plan.digest == hashlib.sha256(plan.evidence_bytes).hexdigest()
    assert evidence["plan"] == json.loads(plan.plan_bytes)
    case.answers["design"]["evidence"][0]["ref"] = "edited"
    case.tasks[0]["goal"] = "edited"
    case.decision["policy"] = "edited"
    case.pins["design_flow"]["wheel_sha256"] = "0"*64
    design = next(r for r in case.batch.reports if r["role"] == "design")
    assert design["evidence"][0]["ref"] == "checks/design"
    with pytest.raises(TypeError):
        design["evidence"][0]["ref"] = "edited"
    with pytest.raises((AttributeError, TypeError)):
        plan.digest = "edited"
    assert (plan.plan_bytes, plan.evidence_bytes, plan.digest) == before


@pytest.mark.parametrize("field", [
    "order", "scope", "revision", "report", "policy", "role", "wheel_sha256",
    "definition_sha256", "governance_sha256", "goal",
])
def test_digest_binding(case, field):
    case.collect()
    original = case.propose().digest
    if field == "order":
        case.decision = dict(reversed(list(case.decision.items())))
        case.tasks[0] = dict(reversed(list(case.tasks[0].items())))
    elif field == "scope":
        case.scope.append("B")
        case.decision["scope"].append("B")
        case.answers["testing"]["investigated_scope"].append("B")
    elif field == "revision":
        case.revision = case.current["revision"] = case.decision["revision"] = "r2"
    elif field == "report":
        case.answers["testing"]["uncertainty"] = "unverified mobile client"
    elif field == "policy":
        case.decision["policy"] = "support v1 for one year"
    elif field == "role":
        case.roles[0]["version"] = "2"
    elif field == "goal":
        case.tasks[0]["goal"] = "Review compatibility"
    else:
        case.pins["design_flow"][field] = "e"*64
    case.collect()
    assert (case.propose().digest == original) is (field == "order")


@pytest.mark.parametrize("case", ["ABC"], indirect=True)
def test_scoped_impact_and_redecision(case, builds):
    c = case
    c.collect()
    prior = c.propose()
    history = prior.plan_bytes, prior.evidence_bytes, prior.digest
    c.grant(prior)
    impact = dict(id="i1", object="A", impact="v1 removed", evidence=[{"ref": "api/diff"}])
    held = c.reg.notify(prior, impact)
    host = Mock(return_value={"status": "synthetic"})
    for envelope in (held, prior):
        for key in ("A", "B"):
            with pytest.raises(ValueError):
                c.reg.dispatch(envelope, key, host)
    host.assert_not_called()
    c.reg.dispatch(held, "C", host)
    host.assert_called_once()
    assert host.call_args.args[0]["work"]["skill"] == "audit_flow"

    delta = dict(report("design", ["A"]), impact_id="i1", prior_digest=prior.digest,
                 impact="v1 removed", evidence=[{"ref": "api/diff"}], revision="r2")
    fresh = dict(c.decision, id="d2", revision="r2", impact_id="i1",
                 prior_digest=prior.digest, policy="add adapter")
    c.current.update(revision="r2", delta=deepcopy(delta), decision=deepcopy(fresh))
    builds.reset_mock()
    for invalid in (None, dict(delta, evidence=[{"ref": "unrelated"}]),
                    dict(delta, impact_id="other"), dict(delta, prior_digest="0"*64),
                    dict(delta, role="foreign")):
        with pytest.raises(ValueError):
            c.reg.revise(held, invalid, fresh, c.tasks)
    for invalid in (None, c.decision, dict(fresh, kind="ai"), dict(fresh, scope=["C"])):
        with pytest.raises(ValueError):
            c.reg.revise(held, delta, invalid, c.tasks)
    c.verify.return_value = 1
    with pytest.raises(ValueError):
        c.reg.revise(held, delta, fresh, c.tasks)
    c.verify.return_value = True
    builds.assert_not_called()
    revised = c.reg.revise(held, delta, fresh, c.tasks)
    assert revised.digest != prior.digest
    assert not revised.approved and not revised.started
    assert (prior.plan_bytes, prior.evidence_bytes, prior.digest) == history
    with pytest.raises(ValueError):
        c.reg.dispatch(revised, "A", host)
    host.assert_called_once()


@pytest.mark.parametrize("factory,version", [(plan_fixture, 1), (block_plan, 2)])
def test_historical_validation_without_resolution(tmp_path, factory, version):
    plan = factory(tmp_path)
    assert plan["schema_version"] == version
    if version == 2:
        plan["work_groups"][0]["tasks"][0].update(
            skill="design_flow", skill_version="b"*64, public_skill_lock=lock("design_flow"))
    before = deepcopy(plan)
    process.validate(plan)
    assert plan == before
