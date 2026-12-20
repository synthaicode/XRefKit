"""Offline PM → Control → Desktop integration.

Expected host protocol: ManagedDesktop(bridge, origin=(thread, turn, owner),
assignment=..., result=...) exposes capabilities and Control's start/lookup/cancel.
assignment(call_id) supplies private Desktop request fields at start. A successful
send returns running with the admitted external_id. On settled lookup,
result(call_id, desktop_receipt) supplies PM evidence and verification only.
The adapter binds these to Desktop's outcome, external_id, receipt_id and usage
and returns the Control result for the coordinator to record.
"""
from contextlib import closing
from pathlib import Path
import runpy
import sqlite3
from types import SimpleNamespace

import pytest


@pytest.fixture(scope="module")
def helpers():
    pytest.importorskip("packaging.version")
    pytest.importorskip("pydantic", minversion="2")
    pytest.importorskip("xrefkit_skills_project_management")
    pytest.importorskip("xrefkit_openai_runtime")
    pytest.importorskip("xrefkit.runtime_control", reason="requires runtime Control")
    from xrefkit_openai_runtime import runtime_bridge

    if not hasattr(runtime_bridge, "ManagedDesktop"):
        pytest.skip("requires the opt-in ManagedDesktop executor")

    root = Path(__file__).resolve().parents[1]
    packages = root / "packages"
    pm = packages / "xrefkit-skills-project-management" / "tests"
    desktop = packages / "xrefkit-openai-runtime" / "tests"

    def load(path):
        if not path.is_file():
            pytest.skip(f"missing reviewed test dependency {path.name}")
        return SimpleNamespace(**runpy.run_path(str(path)))

    return (load(root / "tests/test_runtime_control.py"), load(pm / "test_process.py"),
            load(root / "tests/test_pm_runtime_bridge.py"), load(desktop / "test_desktop_runtime_bridge.py"),
            runtime_bridge.ManagedDesktop)


@pytest.fixture
def dispatch(tmp_path, monkeypatch, helpers):
    common, plans, pm, desktop, managed = helpers
    monkeypatch.setenv("XREFKIT_PM_OPEN_PROGRESS", "0")
    root = tmp_path / "project"
    root.mkdir()
    host = desktop.Host(tmp_path)
    private, _ = host.assignment()
    call = {k: v for k, v in private.items() if k not in ("text", "request_id")}
    requests = []

    def assignment(cid):
        assert cid == call["call_id"]
        return {k: private[k] for k in ("request_id", "text")}

    def result(cid, receipt):
        assert cid == receipt["call_id"] == call["call_id"]
        assert receipt["external_id"] == call["external_id"]
        done = pm.receipt(root, requests[0])
        return dict(pm_result=done, evidence_refs=done["evidence_refs"], verified={"edge": "H"})

    class Lab(common.Lab):
        def connect(self, principal=None):
            self.provider = managed(host.bridge(), origin=desktop.ORIGIN,
                                    assignment=assignment, result=result)
            return super().connect(principal)

        def bridge(self):
            settings = common.request()
            for field in ("case_id", "dispatch_id", "work_id", "plan_rev", "input_rev"):
                del settings[field]
            return pm.PMBridge(self.c, root, settings=settings, case_id="C1",
                               work_id_for=lambda detail, task: "W1")

        def history(self, operation):
            return pm.history(root, self.key[1], operation)

    lab = Lab(tmp_path, **common.BUDGET)

    def advance(version=1):
        plan = (plans.block_plan if version == 2 else plans.plan_fixture)(root)
        revision = pm.process.record(root, "propose", plan)["plan_hash"]
        plans.approve(root, revision)
        plans.review(root, revision, "design")

        def runner(request):
            if request["task"] != "build":
                raise OSError("separate v2 worker")
            requests.append(request)
            return lab.bridge().runner(request)

        assert pm.process.advance(root, pm.DAY, runner)["stop"] == "reconciliation_required"
        request, = requests
        lab.key = ["C1", request["dispatch_id"]]
        assert len(lab.history("dispatch_issue")) == 1
        assert not lab.history("task_result") and not host.sent
        state = lab.c.get_status(lab.key)
        assert state["status"] == "pending"
        lab.reopen()
        permit = lab.c.reserve(lab.key, call)
        assert permit["status"] == "allowed", permit
        assert [lab.totals(n)["reserved"] for n in (0, 1)] == [60, 60]
        return state["execution_id"], permit["generation"]

    try:
        yield lab, host, private, advance
    finally:
        lab.c.close()


@pytest.mark.parametrize("version", [1, 2])
def test_T01_recover_desktop_receipt_once(dispatch, version, monkeypatch):
    lab, host, private, advance = dispatch
    execution, generation = advance(version)
    cid, external = private["call_id"], private["external_id"]
    started = lab.c.start(cid, generation)
    assert started["status"] == "running" and started["external_id"] == external
    assert host.sent[0][1].text == private["text"]
    lab.reopen()
    bill = host.bridge().status(external)
    assert bill["generation"] == generation and bill["call_id"] == cid
    assert bill["attempt_id"] == private["attempt_id"]
    assert bill["receipt_id"] == "resp_1" and bill["usage"] == {"microUSD": 45}
    assert host.usage(private)["cost_microusd"] == 45
    result = lab.provider.lookup(external)
    lab.c.record_result(cid, generation, result)
    assert not lab.history("task_result")

    restored = lab.root / "restored.sqlite"
    with closing(sqlite3.connect(lab.db)) as source, closing(sqlite3.connect(restored)) as target:
        source.backup(target)
        assert private["text"] not in "\n".join(target.iterdump())
    monkeypatch.setenv("CODEX_THREAD_ID", "replacement")
    lab.db = restored
    for _ in range(2):
        lab.reopen()
        state = lab.c.get_status(lab.key)
        assert state["execution_id"] == execution and state["status"] == "succeeded"
        for field in ("external_id", "receipt_id", "usage", "outcome"):
            assert state["result"][field] == bill[field]
        lab.c.record_result(cid, generation, result)
        lab.bridge().recover(lab.key[1])
        assert lab.history("task_result") == [result["pm_result"]]
        for n, remaining in enumerate((55, 35)):
            totals = lab.totals(n)
            assert (totals["used"], totals["reserved"], totals["remaining"]) == (45, 0, remaining)
    events = lab.c.events(lab.key)
    assert sum(e["kind"] == "send_intent" for e in events) == 1
    assert private["text"] not in str((events, lab.overview()))
    assert host.claims == [(external, bill["physical_attempt_id"])]
    assert [sent_id for sent_id, _ in host.sent] == [external]


@pytest.mark.parametrize("reason", ["budget_exceeded", "generation_preflight_failed"])
def test_T03_desktop_unsent_releases_both_budgets(dispatch, helpers, reason):
    common = helpers[0]
    lab, host, private, advance = dispatch
    if reason == "budget_exceeded":
        host.cap = 59
    else:
        host.mode = "unsent"
    _, generation = advance()
    lab.submit(2)
    common.denied(lab.c.reserve(common.OTHER, common.call("competing")))
    assert lab.totals(2)["reserved"] == 0
    reply = lab.c.start(private["call_id"], generation)
    common.denied(reply, reason)
    assert reply["settlement"] == "unsent"
    lab.reopen()
    for n in (0, 1):
        assert lab.totals(n)["used"] == lab.totals(n)["reserved"] == 0
    assert lab.c.reserve(common.OTHER, common.call("retry"))["status"] == "allowed"
    assert not host.sent and not lab.history("task_result")
