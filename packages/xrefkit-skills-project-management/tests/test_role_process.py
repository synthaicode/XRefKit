"""W3 proposed interface, exercised from the PM source tree.

RoleProcess(root, registry, host) uses host.lookup(purpose, ref),
host.permissions() (currently permitted record IDs) and host.template(envelope).
Records below are detached data. Policy binds reports and role definitions,
approval and start bind the issued Registry digest and full PM hash. Version
is the PM proposal number. Task references use PM's detail_plan/task pair.

Issues expose issue_id, digest, evidence_bytes, plan_hash and held task IDs
(held). load(id) restores a current issue. journal_path names the private
journal file. Invalid requests raise ValueError. start returns the PM advance
outcome for scheduler stops, including reconciliation_required.
"""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from hashlib import sha256
from importlib import metadata
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from threading import Barrier

import pytest

from xrefkit import public_skill
from xrefkit_skills_project_management import (
    process, process_blocks, public_binding as binding, role_process,
    role_registry, schedule, task_skill,
)
from .test_plan_criteria import criterion, evaluate_plan
from .test_process import block_plan, review
from .test_role_registry import report, role


DAY = "2026-12-03"
INDEX = "https://pypi.org/pypi/xrefkit-skills-brownfield/0.4.1/json"
ORDER = ("assemble", "build", "publish")
SCOPE = ["design", "code", "release"]


def ref(key="assemble"):
    return {"detail_plan": "delivery", "task": key}


def events(root, op):
    return [e["value"] for e in process._events(root) if e["operation"] == op]


def logs(root):
    return list((root / "work/sessions").glob("pm-*.md"))


def no_dispatch(root):
    assert not events(root, "dispatch")
    assert not events(root, "task_result")
    assert not logs(root)


def forbidden(*args, **kwargs):
    pytest.fail("unexpected runner invocation")


class CachedPyPI:
    def __init__(self):
        self.calls = []
        self.responses = {}

    def enable(self):
        directory = Path(os.environ["XREFKIT_W3_WHEEL_DIR"])
        index = (directory / "index.json").read_bytes()
        wheel, = [row for row in json.loads(index)["urls"]
                  if row["packagetype"] == "bdist_wheel" and not row.get("yanked")]
        assert wheel["url"].startswith("https://files.pythonhosted.org/")
        assert wheel["url"].split("/")[-1] == wheel["filename"]
        body = (directory / wheel["filename"]).read_bytes()
        assert sha256(body).hexdigest() == wheel["digests"]["sha256"]
        self.responses = {INDEX: index, wheel["url"]: body}
        assert metadata.version(binding.DISTRIBUTION) == "0.4.1"

    def __call__(self, url, *, timeout):
        self.calls.append(url)
        assert url in self.responses, f"unexpected URL {url}"
        response = BytesIO(self.responses[url])
        response.geturl = lambda: url
        return response


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    cache = CachedPyPI()
    monkeypatch.setattr(public_skill, "urlopen", cache)
    return cache


@pytest.fixture
def wheel(offline):
    if "XREFKIT_W3_WHEEL_DIR" not in os.environ:
        pytest.skip("needs verified Brownfield installation and cached PyPI bytes")
    offline.enable()
    return offline


class Host:
    """Independent synthetic authority. Only the test issues human records."""

    def __init__(self, root, *, public=False, gate=None):
        self.root = root.resolve()
        self.gate = gate
        self.skills = ["design_flow" if public else "implementation_flow",
                       "implementation_flow", "implementation_flow"]
        self.roles = [role(obj, skill, [obj]) for obj, skill in zip(SCOPE, self.skills)]
        self.reports = [report(obj, [obj]) for obj in SCOPE]
        self.records = {}
        self.allowed = []
        self.eligible = []
        self.delta = None
        self.templates = []
        self.base = None
        self.resolutions = []
        self.policy("p1", "r1")

    def put(self, row):
        self.allowed.append(row["id"])
        self.records[row["id"]] = deepcopy(row)
        return row["id"]

    def policy(self, key, revision, **links):
        self.decision = dict(id=key, actor="owner", kind="human", authority="policy",
                             policy="Preserve compatibility", extra_investigation=False,
                             scope=list(SCOPE), revision=revision, reports=deepcopy(self.reports),
                             roles=deepcopy(self.roles), **links)
        return self.put(self.decision)

    def grant(self, issue, purpose, key, *, task="assemble", previous=None):
        row = dict(id=key, kind="human", actor="owner", authority=purpose,
                   scope=list(SCOPE), roles=deepcopy(self.roles), revision=self.decision["revision"],
                   digest=issue.digest, plan_hash=issue.plan_hash,
                   version=len(events(self.root, "propose")))
        if purpose == "start":
            row.update(task=ref(task))
            self.eligible.append([issue.digest, task])
        else:
            row.update(previous=previous, reason="Reviewed full delivery plan")
        return self.put(row)

    def lookup(self, purpose, key):
        # Return the actual record even on cross-use. The bridge must check authority.
        assert purpose in ("policy", "approve", "start")
        return deepcopy(self.records.get(key)) if isinstance(key, str) else None

    def permissions(self):
        return list(self.allowed)

    def current(self, scope):
        assert list(scope) == SCOPE
        return deepcopy(dict(revision=self.decision["revision"], reports=self.reports,
                             decision=self.decision, eligible=self.eligible, delta=self.delta))

    def resolve(self, skill):
        self.resolutions.append(skill)
        if skill == "design_flow":
            return public_skill.resolve_public_skill(binding.DISTRIBUTION, "0.4.1", skill)
        assert skill == "implementation_flow"
        return dict(skill_id=skill, version="1")

    def connect(self):
        registry = role_registry.Registry(
            self.roles, self.resolve, lambda d: d == self.records.get(d["id"]), self.current)
        return role_process.RoleProcess(self.root, registry, self), registry

    def collect(self, registry):
        answers = {r["role"]: r for r in self.reports}

        def answer(name, scope, revision):
            assert list(scope) == SCOPE and revision == self.decision["revision"]
            return answers.pop(name)

        batch = registry.collect(SCOPE, self.decision["revision"], answer)
        assert not answers
        return batch

    def tasks(self):
        rows = []
        for key, obj, skill in zip(ORDER, SCOPE, self.skills):
            deps = ["build", "assemble"] if key == "publish" else []
            row = dict(id=key, detail_plan="delivery", role=obj, object=obj,
                       skill=skill, skill_version="public-stable" if skill == "design_flow" else "1",
                       purpose=key, goal="Produce verified output", capability="implement",
                       completion="code complete", verification="suite passes",
                       inputs=deps.copy(), outputs=[key], requirement_ids=["r1", "r2"],
                       depends_on=deps)
            if key == "assemble" and self.gate == "dependency":
                row["source_change"] = True
            rows.append(row)
        return rows

    def template(self, envelope):
        self.templates.append(envelope)
        if self.base is None:
            self.base = block_plan(self.root)
        plan = deepcopy(self.base)
        if self.gate != "parallel":
            plan["execution_order"] = [[ref(key)] for key in ORDER]
        plan["policies"][0]["decision_ref"] = self.decision["id"]
        tasks = {t["id"]: t for t in plan["work_groups"][0]["tasks"]}
        if self.skills[0] == "design_flow":
            tasks["assemble"].update(skill="design_flow", skill_version="public-stable")
        if self.gate == "dependency":
            tasks["assemble"]["source_change"] = True
            plan["dependency_checks"] = [
                dict(producer=ref(), roots=["absent"], baseline_ref="dispatch_start",
                     reviews=[ref("publish")], milestone="acceptance")]
        if self.gate == "criteria":
            del plan["requirements"][0]["acceptance"]
            plan.update(evaluation_criteria=[criterion()], evaluation_target="master")
            evaluate_plan(self.root, plan, process._hash(process._bytes(plan)))
        return plan


def proposal(host):
    client, registry = host.connect()
    return client, client.propose(host.collect(registry), "p1", host.tasks())


def approved(host, *, confirmed=True):
    client, issue = proposal(host)
    client.approve(issue, host.grant(issue, "approve", "a1"))
    if confirmed:
        review(host.root, issue.plan_hash, "design")
    return client, issue


def reopen(host, issue):
    client, _ = host.connect()
    restored = client.load(issue.issue_id)
    assert (restored.digest, restored.plan_hash, restored.evidence_bytes) == (
        issue.digest, issue.plan_hash, issue.evidence_bytes)
    return client, restored


def test_source_module():
    source = Path(__file__).resolve().parents[1] / "src/xrefkit_skills_project_management"
    assert Path(role_process.__file__).resolve() == source / "role_process.py"


@pytest.mark.parametrize("fault", [
    "unanswered", "extra_investigation", "authority", "kind", "scope", "revision",
    "reports", "roles", "stale", "unknown", "flag", "revoked",
])
def test_no_fragment_or_template_before_policy(tmp_path, offline, fault):
    h = Host(tmp_path, public=True)
    if fault == "unanswered":
        h.reports[1].update(status="unanswered", question="Which callers?")
        h.policy("p1", "r1")
    client, registry = h.connect()
    batch = h.collect(registry)
    changes = dict(extra_investigation=True, authority="report", kind="ai", scope=["code"],
                   revision="r0", reports=h.reports[:-1], roles=h.roles[:-1])
    if fault in changes:
        h.decision[fault] = h.records["p1"][fault] = changes[fault]
    elif fault == "stale":
        h.reports[0]["impact"] = "replacement"
    elif fault == "revoked":
        h.allowed.clear()
    key = {"unknown": "missing", "flag": True}.get(fault, "p1")
    with pytest.raises(ValueError):
        client.propose(batch, key, h.tasks())
    assert not h.templates and not h.resolutions and not offline.calls
    assert not events(tmp_path, "propose")


@pytest.mark.parametrize("fault", [
    "missing", "extra", "duplicate", "swapped", "role", "object", "detail_plan",
    "goal", "capability", "verification", "skill_version", "depends_on",
])
def test_registration_must_match_template(tmp_path, fault):
    h = Host(tmp_path)
    client, registry = h.connect()
    tasks = h.tasks()
    if fault == "missing":
        tasks.pop()
    elif fault in ("extra", "duplicate"):
        tasks.append(dict(tasks[0], id="extra" if fault == "extra" else "assemble"))
    elif fault == "swapped":
        tasks[0]["id"], tasks[1]["id"] = tasks[1]["id"], tasks[0]["id"]
    elif fault == "depends_on":
        tasks[-1]["depends_on"] = ["build"]
    else:
        tasks[0][fault] = "code" if fault in ("role", "object") else "changed"
    with pytest.raises(ValueError):
        client.propose(h.collect(registry), "p1", tasks)
    assert not events(tmp_path, "propose")


def test_public_pin_substitution(tmp_path, wheel):
    h = Host(tmp_path, public=True)
    client, registry = h.connect()
    tasks = h.tasks()
    tasks[0]["public_skill_lock"] = dict(h.resolve("design_flow"), wheel_sha256="0"*64)
    with pytest.raises(ValueError):
        client.propose(h.collect(registry), "p1", tasks)
    assert not events(tmp_path, "propose")


def check_approval(root, issue, key, previous=None):
    row = events(root, "approve")[-1]
    assert row["plan_hash"] == issue.plan_hash and row["previous"] == previous
    assert row["decisions"] == [{"id": "owner", "record_ref": key}]
    assert process.current(root)["plan_hash"] == issue.plan_hash


def test_full_proposal_then_separate_approval(tmp_path, wheel):
    h = Host(tmp_path, public=True)
    client, issue = proposal(h)
    envelope, = h.templates
    assert issue.digest == envelope.digest == sha256(issue.evidence_bytes).hexdigest()
    assert issue.evidence_bytes == envelope.evidence_bytes
    snapshot = json.loads(issue.evidence_bytes)
    assert snapshot["reports"] == h.reports
    assert snapshot["roles"] == {r["id"]: r for r in h.roles}
    plan, = events(tmp_path, "propose")
    process.validate(plan)
    assert plan["schema_version"] == 2
    assert process._hash(process._bytes(plan)) == issue.plan_hash
    assert plan["execution_order"] == [[ref(k)] for k in ORDER]
    assert plan["detail_plans"] == h.base["detail_plans"]
    detail, = plan["detail_plans"]
    assert process._read(tmp_path / detail["source"])["record"]["plan_hash"] == detail["plan_hash"]
    tasks = process_blocks._tasks(plan)
    for row in snapshot["plan"]["work_groups"][0]["tasks"]:
        task = tasks[row["detail_plan"], row["id"]]
        for field in ("skill", "skill_version", "capability", "verification", "goal",
                      "purpose", "inputs", "outputs", "completion", "requirement_ids"):
            assert task[field] == row[field]
        if row["id"] == "publish":
            assert row["depends_on"] == task["inputs"] == ["build", "assemble"]
    design = tasks["delivery", "assemble"]
    binding.validate_task(design)
    assert design["public_skill_lock"] == snapshot["pins"]["design_flow"]
    assert set(wheel.calls) == set(wheel.responses)
    assert not events(tmp_path, "approve")
    with pytest.raises(ValueError):
        client.start(issue, ref(), h.grant(issue, "start", "early"), DAY, forbidden)
    client.approve(issue, h.grant(issue, "approve", "a1"))
    check_approval(tmp_path, issue, "a1")
    with pytest.raises(ValueError):
        client.approve(issue, "a1")
    assert len(events(tmp_path, "approve")) == 1
    no_dispatch(tmp_path)


@pytest.mark.parametrize("purpose", ["approve", "start"])
@pytest.mark.parametrize("fault", [
    "missing", "cross", "flag", "revoked", "kind", "actor", "id", "digest", "plan_hash",
    "roles", "scope", "revision", "version", "stale_reports",
])
def test_independent_current_grants(tmp_path, purpose, fault):
    h = Host(tmp_path)
    client, issue = approved(h) if purpose == "start" else proposal(h)
    key = h.grant(issue, purpose, "grant")
    if fault == "missing":
        key = None
    elif fault == "cross":
        key = "a1" if purpose == "start" else "p1"
    elif fault == "flag":
        key = True
    elif fault == "revoked":
        h.allowed.remove(key)
    elif fault == "stale_reports":
        h.reports[1]["uncertainty"] = "new evidence"
    else:
        h.records[key][fault] = dict(kind="ai", actor="outsider", id="other", digest="0"*64,
                                     plan_hash="1"*64, roles=h.roles[:-1], scope=SCOPE[:-1],
                                     revision="r0", version=2)[fault]
    before = events(tmp_path, "approve")
    with pytest.raises(ValueError):
        if purpose == "approve":
            client.approve(issue, key)
        else:
            client.start(issue, ref(), key, DAY, forbidden)
    assert events(tmp_path, "approve") == before
    no_dispatch(tmp_path)


@pytest.mark.parametrize("fault", ["grant_task", "request_task", "detail", "eligibility", "parallel"])
def test_only_the_authorized_task_can_start(tmp_path, fault):
    h = Host(tmp_path, gate=fault)
    client, issue = approved(h)
    key = h.grant(issue, "start", "s1")
    requested = ref()
    if fault == "grant_task":
        h.records[key]["task"] = ref("build")
    elif fault == "request_task":
        requested = ref("build")
    elif fault == "detail":
        requested["detail_plan"] = "other"
    elif fault == "eligibility":
        h.eligible.clear()
    with pytest.raises(ValueError):
        client.start(issue, requested, key, DAY, forbidden)
    no_dispatch(tmp_path)


def change_detail_criteria(root, issue):
    detail, = process.current(root)["plan"]["detail_plans"]
    doc = process._read(root / detail["source"])
    plan, record = doc["plan"], doc["record"]
    parent = dict(plan_id="example", revision=issue.plan_hash, criterion_id="G1")
    plan.update(evaluation_target="detail", evaluation_criteria=[dict(criterion("L1"), parent=parent)])
    evaluate_plan(root, plan, str(record["revision"] + 1))
    schedule.save(root, plan, {k: record[k] for k in (
        "created_at", "reason", "requirement_xids", "evidence_refs",
        "decision_refs", "judgment", "approval")})
    assert "delivery" in process.current(root)["criteria_holds"]


@pytest.mark.parametrize("gate", ["confirmation", "criteria", "dependency"])
def test_pm_admission_still_applies(tmp_path, gate):
    h = Host(tmp_path, gate=gate)
    client, issue = approved(h, confirmed=gate != "confirmation")
    if gate == "criteria":
        change_detail_criteria(tmp_path, issue)
    result = client.start(issue, ref(), h.grant(issue, "start", "s1"), DAY, forbidden)
    if gate == "dependency":
        assert result["stop"] == "dependency_check_required"
        check, = process.current(tmp_path)["dependency_checks"]
        assert check["state"] == "failed"
    else:
        assert result["stop"] == "no_eligible_task"
    no_dispatch(tmp_path)


@pytest.mark.parametrize("fault", ["copy", "corrupt", "missing_approval", "changed_plan", "owner", "unknown"])
def test_load_requires_matching_private_journal_and_history(tmp_path, fault):
    root = tmp_path / "project"
    root.mkdir()
    h = Host(root)
    client, issue = approved(h)
    journal = Path(client.journal_path).resolve()
    assert journal.is_relative_to(root) and journal.is_file()
    assert journal != root / "process-history.json"
    key = issue.issue_id
    if fault == "copy":
        h.root = shutil.copytree(root, tmp_path / "copy")
    elif fault == "corrupt":
        journal.write_bytes(b"invalid journal")
    elif fault == "unknown":
        key = "invented"
    else:
        history = process._events(root)
        if fault == "missing_approval":
            history = [e for e in history if e["operation"] not in ("approve", "review")]
        elif fault == "changed_plan":
            history[0]["value"]["goal"] = "Different project goal"
        else:
            approval, = [e["value"] for e in history if e["operation"] == "approve"]
            approval["decisions"][0]["record_ref"] = "not-authorized"
        process._save_events(root, history)
    with pytest.raises(ValueError):
        h.connect()[0].load(key)
    no_dispatch(h.root)


def test_reject_fabricated_issue(tmp_path):
    h = Host(tmp_path)
    client, issue = approved(h)
    forged = deepcopy(issue)
    if hasattr(forged, "_replace"):
        forged = forged._replace(digest="f"*64)
    else:
        object.__setattr__(forged, "digest", "f"*64)
    with pytest.raises(ValueError):
        client.start(forged, ref(), h.grant(issue, "start", "s1"), DAY, forbidden)
    no_dispatch(tmp_path)


def test_valid_pm_change_invalidates_existing_start(tmp_path):
    h = Host(tmp_path)
    client, issue = approved(h)
    key = h.grant(issue, "start", "s1")
    changed = process.current(tmp_path)["plan"]
    changed["goal"] = "Replacement approved outside this coordinator"
    new_hash = process.record(tmp_path, "propose", changed)["plan_hash"]
    process.record(tmp_path, "approve", dict(
        plan_hash=new_hash, previous=issue.plan_hash, reason="Replacement",
        decisions=[dict(id="owner", record_ref="owner/replacement")]))
    review(tmp_path, new_hash, "design")
    with pytest.raises(ValueError):
        client.start(issue, ref(), key, DAY, forbidden)
    with pytest.raises(ValueError):
        h.connect()[0].load(issue.issue_id)
    no_dispatch(tmp_path)


def test_hold_survives_new_registry_without_wheel(tmp_path):
    h = Host(tmp_path)
    client, issue = approved(h)
    key = h.grant(issue, "start", "s1")
    client.notify(issue, dict(id="i1", object="design", impact="Changed contract",
                              evidence=[{"ref": "api/change"}]))
    client, held = reopen(h, issue)
    assert set(held.held) == {"assemble", "publish"}
    with pytest.raises(ValueError):
        client.start(held, ref(), key, DAY, forbidden)
    no_dispatch(tmp_path)


def test_restart_holds_dependents_until_linked_redecision(tmp_path, wheel):
    h = Host(tmp_path, public=True)
    client, prior = approved(h)
    old_start = h.grant(prior, "start", "s1")
    impact = dict(id="i1", object="design", impact="API removed", evidence=[{"ref": "api/diff"}])
    client.notify(prior, impact)
    client, held = reopen(h, prior)
    assert set(held.held) == {"assemble", "publish"}
    with pytest.raises(ValueError):
        client.start(held, ref(), old_start, DAY, forbidden)
    links = dict(impact_id="i1", prior_digest=prior.digest)
    delta = dict(report("design", ["design"]), revision="r2", **links,
                 impact=impact["impact"], evidence=impact["evidence"])
    h.delta = deepcopy(delta)
    h.policy("p2", "r2", **links)
    for bad in (None, dict(delta, impact_id="other"), dict(delta, prior_digest="0"*64),
                dict(delta, evidence=[{"ref": "wrong"}])):
        with pytest.raises(ValueError):
            client.revise(held, bad, "p2", h.tasks())
    with pytest.raises(ValueError):
        client.revise(held, delta, "p1", h.tasks())
    assert len(events(tmp_path, "propose")) == 1
    new = client.revise(held, delta, "p2", h.tasks())
    assert new.digest != prior.digest and new.plan_hash != prior.plan_hash
    assert len(events(tmp_path, "approve")) == 1
    with pytest.raises(ValueError):
        client.start(held, ref(), old_start, DAY, forbidden)
    with pytest.raises(ValueError):
        client.approve(new, "a1")
    with pytest.raises(ValueError):
        client.start(new, ref(), h.grant(new, "start", "early"), DAY, forbidden)
    client.approve(new, h.grant(new, "approve", "a2", previous=prior.plan_hash))
    check_approval(tmp_path, new, "a2", prior.plan_hash)
    review(tmp_path, new.plan_hash, "design", version="2")
    client, new = reopen(h, new)
    assert not new.held
    with pytest.raises(ValueError):
        client.start(new, ref(), old_start, DAY, forbidden)
    no_dispatch(tmp_path)
    calls = []
    client.start(new, ref(), h.grant(new, "start", "s2"), DAY, handoff(tmp_path, calls))
    assert len(calls) == 1
    assert events(tmp_path, "task_result") == calls


def handoff(root, calls):
    """Inspect the already opened public Skill and stop before doing any work."""
    def runner(request):
        dispatch = request["dispatch_id"]
        assert request["work_item_id"] == dispatch
        assert request["stage"] == "skill_run"
        assert request["execution_mode"] == "subagent_required"
        assert request["detail_plan"] == "delivery" and request["task"] == "assemble"
        assert request["as_of"] == DAY
        assert request["plan_hash"] == process.current(root)["plan_hash"]
        assert request["confirmation_inputs"][0]["result"] == "approved"
        task = request["work"]
        assert task["skill"] == "design_flow"
        assert task == process_blocks._tasks(process.current(root)["plan"])["delivery", "assemble"]
        lock = task["public_skill_lock"]
        assert lock["version"] == "0.4.1"
        log, procedure = task_skill.open_task(root, request)
        assert log == root / process_blocks.progress_log(dispatch)
        startup = request["skill_startup"]
        assert startup["ok"] and Path(startup["run_log"]).resolve() == log.resolve()
        text = log.read_text(encoding="utf-8")
        binding.verify_log(text, lock)
        assert task_skill.skillrun._has_opened_run_gate(text)
        assert task_skill.skillrun._log_field(text, "work_item_id") == dispatch
        definition, _ = public_skill.verify_public_skill(lock)
        dist = metadata.distribution(binding.DISTRIBUTION)
        assert definition.is_relative_to(Path(dist.locate_file("")).resolve())
        assert procedure.encode() == definition.read_bytes()
        assert sha256(procedure.encode()).hexdigest() == task["skill_version"]
        receipt = dict(dispatch_id=dispatch, status="blocked", reason="Host handoff",
                       evidence_refs=[request["progress_log"]])
        calls.append(receipt)
        return receipt

    return runner


def check_handoff(root, issue):
    request, = events(root, "dispatch")
    assert request["plan_hash"] == issue.plan_hash
    assert request["task"] == "assemble" and request["detail_plan"] == "delivery"
    dispatch = process._hash(process._bytes(request))
    relative = process_blocks.progress_log(dispatch)
    assert logs(root) == [root / relative]
    assert not events(root, "dispatch_issue")
    assert events(root, "task_result") == [
        dict(dispatch_id=dispatch, status="blocked", reason="Host handoff", evidence_refs=[relative])]
    assert process.current(root)["executions"][dispatch]["status"] == "blocked"


def fresh_start(root, key):
    cache = CachedPyPI()
    cache.enable()
    public_skill.urlopen = cache
    host = Host(root, public=True)
    # Independent saved human record, outside the project's journal.
    approval = json.loads((root.parent / "owner.json").read_bytes())
    host.put(approval)
    client, _ = host.connect()
    issue = client.load(key)
    assert issue.digest == approval["digest"] == sha256(issue.evidence_bytes).hexdigest()
    assert issue.plan_hash == approval["plan_hash"]
    assert not host.templates
    check_approval(root, issue, "a1")
    with pytest.raises(ValueError):
        client.start(issue, ref(), "a1", DAY, forbidden)
    no_dispatch(root)
    calls = []
    client.start(issue, ref(), host.grant(issue, "start", "s1"), DAY, handoff(root, calls))
    assert set(cache.calls) == set(cache.responses)
    assert calls == events(root, "task_result")
    check_handoff(root, issue)


def test_real_start_in_fresh_interpreter(tmp_path, wheel):
    root = tmp_path / "project"
    root.mkdir()
    host = Host(root, public=True)
    _, issue = approved(host)
    no_dispatch(root)
    (tmp_path / "owner.json").write_text(json.dumps(host.records["a1"]), encoding="utf-8")
    code = f"""
import sys
sys.path[:] = {list(map(str, sys.path))!r}
from pathlib import Path
from {__name__} import fresh_start
fresh_start(Path(sys.argv[1]), sys.argv[2])
"""
    result = subprocess.run([sys.executable, "-I", "-B", "-c", code, str(root), issue.issue_id],
                            capture_output=True, timeout=120)
    assert result.returncode == 0, (result.stdout, result.stderr)
    check_handoff(root, issue)
    client, restored = reopen(host, issue)
    with pytest.raises(ValueError):
        client.start(restored, ref(), host.grant(restored, "start", "retry"), DAY, forbidden)
    check_handoff(root, restored)


def test_competing_starts_then_replay(tmp_path, wheel):
    host = Host(tmp_path, public=True)
    _, issue = approved(host)
    keys = [host.grant(issue, "start", name) for name in ("s1", "s2")]
    clients = [(*reopen(host, issue), key) for key in keys]
    barrier = Barrier(2)
    calls = []

    def attempt(pair):
        client, current, key = pair
        barrier.wait(timeout=10)
        try:
            client.start(current, ref(), key, DAY, handoff(tmp_path, calls))
        except ValueError:
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(attempt, clients)) == [False, True]
    check_handoff(tmp_path, issue)
    client, current = reopen(host, issue)
    for grant in (*keys, host.grant(issue, "start", "retry")):
        with pytest.raises(ValueError):
            client.start(current, ref(), grant, DAY, forbidden)
    assert calls == events(tmp_path, "task_result")
    check_handoff(tmp_path, issue)


class Interrupted(BaseException):
    """Interrupt after the PM dispatch reservation, outside normal receipt handling."""


@pytest.mark.parametrize("fault", ["invalid_receipt", "interrupted"])
def test_unresolved_dispatch_requires_reconciliation(tmp_path, fault):
    host = Host(tmp_path)
    client, issue = approved(host)
    key = host.grant(issue, "start", "s1")
    calls = []

    def uncertain(request):
        dispatch, = events(tmp_path, "dispatch")
        assert request["dispatch_id"] == process._hash(process._bytes(dispatch))
        calls.append(request["dispatch_id"])
        if fault == "interrupted":
            raise Interrupted()
        return dict(dispatch_id="wrong", status="blocked", evidence_refs=["untrusted"])

    if fault == "interrupted":
        with pytest.raises(Interrupted):
            client.start(issue, ref(), key, DAY, uncertain)
    else:
        result = client.start(issue, ref(), key, DAY, uncertain)
        assert result["stop"] == "reconciliation_required"
        problem, = events(tmp_path, "dispatch_issue")
        assert problem["dispatch_id"] == calls[0]
    client, restored = reopen(host, issue)
    result = client.start(restored, ref(), host.grant(issue, "start", "retry"), DAY, forbidden)
    assert result["stop"] == "reconciliation_required"
    assert result["dispatch_ids"] == calls
    assert len(calls) == len(events(tmp_path, "dispatch")) == 1
    assert not events(tmp_path, "task_result")
