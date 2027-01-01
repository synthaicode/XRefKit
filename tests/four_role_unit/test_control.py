"""Internal control: transitions, limits, continuity and candidate gates."""
import sqlite3

import pytest

from xrefkit.four_role_unit import Stop

from .support import assignment, finding, intervene, issue


def test_u01_u04_u23_zero_requires_same_version_and_one_candidate(lab):
    reply = lab.run()
    assert reply.state == "candidate"
    assert [t.role for t in lab.calls] == ["Executor", "Checker", "Checker", "Reviewer", "Reviewer"]
    assert lab.calls[0].payload["inputs"] == {"spec": lab.start.inputs["spec"].model_dump()}
    proof = lab.unit.evidence(reply.evidence_ref)
    assert proof["candidate"] == reply.reference
    assert proof["rounds"][0]["independent_skip"]
    assert lab.restart() == reply
    assert len(lab.calls) == 5
    assert "used" not in reply.model_dump()
    assert reply.business_result == "all mismatched"


def test_u03_u05_u28g_failed_check_is_not_incomplete(lab):
    lab.failures.add(("1", "Checker", "A"))
    reply = lab.run()
    assert reply.state == "held" and lab.count("Reviewer") == 2
    assert lab.count("Independent") == 0
    assert not lab.history()["rounds"][0]["checks"]["A"]["passed"]


def test_u28b_preexisting_dispatch_omission_is_blocked(lab, monkeypatch):
    from xrefkit.four_role_unit import control
    original = control.workload
    def shortened(plan):
        return (entry for entry in original(plan) if entry[:2] != ("Reviewer", "B"))
    monkeypatch.setattr(control, "workload", shortened)
    r = lab.run()
    assert r.state == "held" and not r.outputs
    assert lab.count("Independent") == 0
    assert "missing" in r.reason


def test_u28e_unknown_host_claim_cannot_release_j(lab):
    issue(lab)
    intervene(lab, "Reviewer", "B", lambda t, r: r.model_copy(
        update={"result": r.result.model_copy(update={"uncovered": ("list",)})}))
    assert lab.run().state == "held" and lab.count("Independent") == 0
    assert lab.history()["used"]["repair"] == 0


def test_duplicate_after_response_loss_uses_same_order_and_one_observation(lab):
    issue(lab)
    lab.values["list", "2"] = "corrected"
    previous = lab.on_reply
    def interrupt(task, receipt):
        if task.role == "Executor" and task.submission == "2":
            lab.observed[task.id] = receipt
            raise KeyboardInterrupt
        return previous(task, receipt)
    lab.on_reply = interrupt
    with pytest.raises(KeyboardInterrupt):
        lab.run()
    assert lab.restart().state == "candidate"
    assert lab.count("Executor") == 2
    assert lab.history()["used"]["repair"] == 1


def test_unapproved_operation_in_a_permitted_file_is_blocked(lab):
    issue(lab)
    item = finding().model_copy(update={"action": "change expected values"})
    lab.problems["1", "Reviewer", "B"] = (item,)
    assert lab.run().state == "held"
    assert lab.history()["used"]["repair"] == 0
    assert lab.count("Executor") == 1


def test_u28b_mandatory_axis_lost_by_internal_dispatch(lab, monkeypatch):
    from xrefkit.four_role_unit import control
    original = control.workload
    def omit_b(p):
        for role, axis, assignment in original(p):
            if (role, axis) != ("Reviewer", "B"):
                yield role, axis, assignment
    def cut(t, r):
        monkeypatch.setattr(control, "workload", omit_b)
        return r
    intervene(lab, "Reviewer", "A", cut)
    r = lab.run()
    assert r.state == "held" and "distribution" in r.reason
    assert lab.count("Independent") == 0
    assert ["Reviewer", "B"] in lab.history()["rounds"][0]["required"]


def test_recovery_permitted_only_with_matching_environment(lab):
    original = lab.prepare
    lab.preflight = lambda t: lab.registry.plan.executor if t.role == "Reviewer" else t.assignment
    held = lab.run()
    assert held.state == "held" and lab.count("Reviewer") == 0
    lab.preflight = lambda t: t.assignment
    result = lab.unit.control(lab.command("resume", held))
    assert result.state == "candidate" and lab.count("Executor") == 1


@pytest.mark.parametrize("case,classification", [
    ("a", "unnecessary"), ("b", "unnecessary"), ("c", "necessary"),
    ("d", "necessary"), ("e", "unclear"), ("f", "unclear"),
    ("g", "unnecessary"), ("h", "unnecessary"), ("i", "unclear"),
])
def test_u27_a_to_i_simulated_response_branch_only(lab, case, classification):
    # This verifies policy-dependent routing. No model quality is inferred.
    issue(lab, ids=(case,))
    lab.need[case] = classification
    lab.values["list", "2"] = "repaired"
    reply = lab.run()
    assert lab.count("Independent") == 1
    assert reply.state == ("candidate" if classification == "unnecessary" else "held")
    assert lab.count("Executor") == (2 if classification == "unnecessary" else 1)


@pytest.mark.parametrize("prohibited", [True, False])
def test_u09_repeated_or_prohibited(lab, prohibited):
    lab.absent["1"] = lab.absent["2"] = {"list"}
    if prohibited:
        lab.registry.plan = lab.registry.plan.model_copy(update={"supplement_limit": 0})
    assert lab.run().state == "held"
    assert lab.count("Reviewer") == lab.count("Independent") == 0
    assert lab.history()["used"]["supplement"] == int(not prohibited)


@pytest.mark.parametrize("sequence", ["missing-first", "repair-first", "repair-exhausted"])
def test_u11_u25_both_orders_and_limits(lab, sequence):
    if sequence == "missing-first":
        lab.absent["1"] = ["log"]
        issue(lab, "2")
        lab.values["list", "3"] = "fixed"
    else:
        issue(lab)
        lab.values["list", "2"] = lab.values["list", "3"] = "fixed"
        lab.absent["2"] = ["log"]
        if sequence == "repair-exhausted":
            issue(lab, "3")
    r = lab.run()
    expected = "held" if sequence == "repair-exhausted" else "candidate"
    assert r.state == expected
    assert lab.history()["used"] == {"supplement": 1, "repair": 1}
    assert lab.count("Executor") == 3
    assert lab.count("Reviewer") == 4
    assert [c.submission for c in lab.calls if c.role == "Reviewer"][-2:] == ["3", "3"]
    if expected == "held":
        assert "exhausted" in r.reason and not r.outputs


@pytest.mark.parametrize("need", ["necessary", "unclear", "unauthorized"])
def test_u12_u27_held_classification(lab, need):
    if need == "unauthorized":
        issue(lab, axis="A")
    else:
        issue(lab)
        lab.need["f1"] = need
    r = lab.run()
    assert r.state == "held" and r.unresolved and r.resume_condition
    assert lab.count("Executor") == 1
    assert lab.history()["used"]["repair"] == 0


@pytest.mark.parametrize("partial", [False, True])
def test_u13_u27m_mixed_retains_hold(lab, partial):
    lab.registry.plan = lab.registry.plan.model_copy(update={"allow_partial": partial})
    issue(lab, axis="A", ids=("human",))
    issue(lab, ids=("automatic",))
    lab.need["human"] = "necessary"
    lab.values["list", "2"] = "fixed"
    r = lab.run()
    assert r.state == "held" and r.unresolved and not r.outputs
    assert lab.history()["used"]["repair"] == int(partial)
    detail = lab.unit.hold_detail(r.target, r.human_detail_ref)
    assert [row["finding"]["id"] for row in detail["outstanding"]] == ["human"]
    if partial:
        order = lab.calls[6].payload["order"]
        assert [f["id"] for f in order["findings"]] == ["automatic"]
        assert lab.count("Reviewer") == 4


@pytest.mark.parametrize("case", ["zero", "same", "limit", "solved", "scope"])
def test_u14_u15_u27k_repair_limit(lab, case):
    issue(lab)
    if case == "zero":
        lab.registry.plan = lab.registry.plan.model_copy(update={"repair_limit": 0})
    if case != "same":
        lab.values["list", "2"] = "updated"
    if case == "limit":
        issue(lab, "2")
    if case == "scope":
        lab.values["log", "2"] = "modified original"
    r = lab.run()
    assert r.state == ("candidate" if case == "solved" else "held")
    assert lab.history()["used"]["repair"] == (0 if case == "zero" else 1)
    assert lab.count("Executor") <= 2


@pytest.mark.parametrize("kind", ["supplement", "repair"])
def test_u16_u19_reserved_order_is_durable_before_notification(lab, kind):
    if kind == "supplement":
        lab.absent["1"] = ["list"]
    else:
        issue(lab)
        lab.values["list", "2"] = "corrected"
    saved = lab.prepare
    def crash(task):
        if task.role == "Executor" and task.submission == "2":
            raise KeyboardInterrupt
        return saved(task)
    lab.prepare = crash
    with pytest.raises(KeyboardInterrupt):
        lab.run()
    state = lab.history()
    assert state["used"][kind] == 1
    original = state["rounds"][-1]["order"]
    assert lab.restart().state == "waiting"
    assert lab.history()["rounds"][-1]["order"] == original
    assert lab.count("Executor") == 1


def test_u19_missing_history_does_not_create_new_work(lab):
    lab.run()
    with sqlite3.connect(lab.path) as db:
        db.execute("UPDATE units SET body='{}'")
    with pytest.raises(Stop, match="history"):
        lab.restart()
    assert lab.count("Executor") == 1


def test_u22_no_reuse_of_generated_only_output(lab):
    def reused(task, r):
        outputs = r.result.outputs
        outputs["log"] = outputs["log"].model_copy(update={"origin": "reused"})
        return r
    intervene(lab, "Executor", None, reused)
    assert lab.run().state == "held" and lab.count("Checker") == 0


def test_u24_u26_incomplete_execution_in_valid_format(lab):
    issue(lab, axis="A")
    assert lab.run().state == "held"
    assert lab.history()["used"]["repair"] == 0
    current = lab.history()["rounds"][0]
    assert current["findings"]["f1"]["axis"] == "A"
    assert "B" in current["checks"]


@pytest.mark.parametrize("fault", ["missing", "scope", "unknown", "unsuccessful"])
def test_u28b_e_l_failure_prevents_aggregation(lab, fault):
    def bad(t, r):
        if fault == "missing":
            return r.model_copy(update={"evidence": {}})
        if fault == "scope":
            return r.model_copy(update={"result": r.result.model_copy(update={"uncovered": ("list",)})})
        if fault == "unknown":
            raise OSError("unrecoverable execution state")
        raise RuntimeError("abnormal termination")
    intervene(lab, "Reviewer", "B", bad)
    r = lab.run()
    assert r.state == "held" and not r.outputs
    assert lab.count("Independent") == 0
    assert "aggregate" not in lab.history()["rounds"][-1]


def test_u17_competing_starts_do_not_duplicate_execution(lab):
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: lab.run(), range(4)))
    assert {r.state for r in results} <= {"waiting", "candidate"}
    assert lab.run().state == "candidate"
    assert len({t.id for t in lab.calls}) == len(lab.calls) == 5


def test_u05_u28h_no_classification_of_partial_findings(lab):
    issue(lab, axis="A")
    intervene(lab, "Reviewer", "B", lambda t, r: None)
    r = lab.run()
    assert r.state == "waiting" and lab.count("Independent") == 0
    assert not lab.history()["rounds"][0].get("independent_skip")
    assert lab.unit.control(lab.command("hold", r)).state == "held"
    assert lab.history()["used"]["repair"] == 0


def test_u28i_no_classification_means_no_return(lab):
    issue(lab)
    intervene(lab, "Independent", None, lambda t, r: None)
    reply = lab.run()
    assert reply.state == "waiting" and lab.count("Executor") == 1
    assert lab.history()["rounds"][0]["aggregate"]["count"] == 1
    assert lab.history()["used"]["repair"] == 0


def test_u28h_host_cannot_clear_mandatory_failure_by_returning_no_issues(lab):
    lab.failures.add(("1", "Reviewer", "B"))
    r = lab.run()
    assert r.state == "held" and not r.outputs
    assert lab.count("Independent") == 0
    assert lab.history()["rounds"][0]["aggregate"]["count"] == 0


def test_u24_u26_order_is_never_a_license_to_regenerate_the_log(lab):
    issue(lab)
    lab.values["list", "2"] = "corrected"
    lab.values["log", "2"] = "rerun"
    reply = lab.run()
    assert reply.state == "held" and not reply.outputs
    assert lab.count("Reviewer") == 2
    assert lab.calls[6].payload["order"]["targets"] == ["list"]


def test_no_model_call_when_one_of_two_final_checks_has_no_end_event(lab):
    def missing_end(task, receipt):
        return receipt.model_copy(update={"ended": None})
    intervene(lab, "Reviewer", "B", missing_end)
    r = lab.run()
    assert r.state == "held"
    assert lab.count("Independent") == 0 and not r.outputs


def test_reusing_the_old_version_with_new_content_is_rejected(lab):
    issue(lab)
    lab.values["list", "2"] = "modified"
    def same_version(t, r):
        if t.role == "Executor" and t.submission == "2":
            item = r.result.outputs["list"]
            r.result.outputs["list"] = item.model_copy(update={"version": "1"})
        return r
    lab.on_reply = same_version
    result = lab.run()
    assert result.state == "held" and "version" in result.reason
    assert lab.count("Reviewer") == 2 and lab.history()["used"]["repair"] == 1
