"""IF05: role distribution, evaluation criteria, findings and return orders."""
import json

import pytest
from pydantic import ValidationError

from xrefkit.four_role_unit import Classification, Order, Plan, Receipt, fingerprint

from .support import intervene, issue


def test_u26_criteria_keep_exact_whitespace(lab):
    spec = lab.registry.plan.axes["A"]
    value = "  invariant\n  depends on indentation  "
    lab.registry.plan.axes["A"] = spec.model_copy(update={"criterion": value})
    assert lab.run().state == "candidate"
    assert lab.calls[3].payload["criterion"] == value


@pytest.mark.parametrize("source", ["Checker", "Reviewer", "both"])
def test_u06_u10_u27j_return_all_permitted_findings_directly(lab, source):
    if source in ("Checker", "both"):
        issue(lab, ids=("c1",), role="Checker")
    if source in ("Reviewer", "both"):
        issue(lab, ids=("r1", "r2"))
    lab.values["list", "2"] = "corrected"
    assert lab.run().state == "candidate"
    judge, executor = lab.calls[5:7]
    assert judge.role == "Independent" and set(judge.payload) == {"policy", "findings"}
    order = executor.payload["order"]
    assert order["targets"] == ["list"] and order["scope"] == {"list": "transcription only"}
    assert {f["id"] for f in order["findings"]} == set(judge.payload["findings"])
    assert all(f["location"] and f["basis"] and f["acceptance"] and f["detail"]
               and f["version"] == "1" for f in order["findings"])
    assert lab.history()["used"] == {"supplement": 0, "repair": 1}
    assert [t.role for t in lab.calls[7:]] == ["Checker", "Checker", "Reviewer", "Reviewer"]


@pytest.mark.parametrize("method", ["deterministic", "ai", "mixed"])
def test_u07_u26_axes(lab, method):
    for name, spec in lab.registry.plan.axes.items():
        mode = "ai" if method == "mixed" and name == "B" else "deterministic" if method == "mixed" else method
        lab.registry.plan.axes[name] = spec.model_copy(update={
            "reviewer": spec.reviewer.model_copy(update={"method": mode})})
    assert lab.run().state == "candidate"
    for task in lab.calls[1:]:
        spec = lab.registry.plan.axes[task.axis]
        assert task.payload["criterion"] == spec.criterion
        assert task.payload["revision"] == spec.revision
        assert task.assignment == (spec.reviewer if task.role == "Reviewer" else spec.checker)


def test_u08_u09_missing_set(lab):
    lab.absent["1"] = {"log", "list"}
    assert lab.run().state == "candidate"
    assert lab.calls[1].payload["order"]["targets"] == ["list", "log"]
    assert lab.count("Reviewer") == 2
    assert lab.count("Independent") == 0
    assert lab.history()["used"] == {"supplement": 1, "repair": 0}


def test_u21_independent_context(lab):
    issue(lab)
    lab.context = "same"
    r = lab.run()
    assert r.state == "held" and "context" in r.reason
    assert lab.history()["used"]["repair"] == 0
    assert set(lab.calls[-1].payload) == {"findings", "policy"}


@pytest.mark.parametrize("fault", ["role", "criterion", "version", "receipt", "digest"])
def test_u26_u28f_no_override_or_axis_swap(lab, fault):
    def corrupted(t, r):
        if fault == "role":
            return r.model_copy(update={"actual": lab.calls[3].assignment})
        if fault == "receipt":
            return lab.observed[lab.calls[3].id]
        if fault == "digest":
            return r.model_copy(update={"delivered_digest": "0" * 64})
        data = t.model_dump(mode="json")
        if fault == "criterion":
            data["payload"]["criterion"] = "common done"
        else:
            data["submission"] = "earlier"
        return r.model_copy(update={"delivered_digest": fingerprint(data)})
    intervene(lab, "Reviewer", "B", corrupted)
    assert lab.run().state == "held" and lab.count("Independent") == 0


@pytest.mark.parametrize("fault", ["duplicate", "missing", "invented", "rescore"])
def test_u27n_o_illegal_classification(lab, fault):
    issue(lab, ids=("one", "two"))
    def damaged(t, r):
        a, b = r.result.decisions
        if fault == "duplicate":
            items = (a, a)
        elif fault == "missing":
            items = (b,)
        elif fault == "invented":
            items = (a, b.model_copy(update={"references": ("not-shared",)}))
        else:
            return r.model_copy(update={"result": {"decisions": [a.model_dump()], "pass": True}})
        return r.model_copy(update={"result": Classification(decisions=items)})
    intervene(lab, "Independent", None, damaged)
    assert lab.run().state == "held"
    assert lab.history()["used"]["repair"] == 0


def test_u28_receipt_wrong_type(lab):
    intervene(lab, "Reviewer", "B",
              lambda t, r: r.model_copy(update={"result": lab.observed[lab.calls[0].id].result}))
    assert lab.run().state == "held"
    assert lab.count("Independent") == 0


def test_if05e_closed_loop_and_response_linkage(lab):
    issue(lab, ids=("a", "b"))
    lab.values["list", "2"] = "corrected"
    reply = lab.run()
    assert reply.state == "candidate"
    snap = lab.unit.evidence(reply.evidence_ref)
    order = snap["rounds"][1]["order"]
    assert order["target_versions"] == {"list": "1"}
    frozen = Order.model_validate_json(json.dumps(order))
    assert frozen.kind == "repair" and set(frozen.targets) == set(order["targets"])
    for override in ({"scope": {}}, {"target_versions": {}},
                     {"prohibited": list(order["scope"].values())}, {"targets": ["unknown"]}):
        with pytest.raises(ValidationError):
            Order.model_validate_json(json.dumps({**order, **override}))
    worker = lab.calls[6]
    assert worker.payload["previous"]["list"]["version"] == "1"
    assert worker.payload["order"] == order
    res = Receipt.model_validate_json(snap["rounds"][1]["records"][worker.id])
    assert set(res.result.changes) == {"a", "b"}
    assert len(snap["rounds"][1]["aggregate"]["evidence"]) == 4
    assert snap["rounds"][1]["inventory"]["owner"] == "Checker"
    assert snap["rounds"][1]["inventory"]["missing"] == []


def test_u26_receiver_observes_criteria_in_another_python_process(lab):
    """Measure delivery to a real separate reader, using a scripted role response."""
    import subprocess
    import sys
    def receive(t, r):
        program = (
            "import sys,json,hashlib; b=sys.stdin.buffer.read(); "
            "x=json.loads(b); print(json.dumps([x['axis'], x['payload']['criterion'],"
            "hashlib.sha256(b).hexdigest()]))"
        )
        wire = json.dumps(t.model_dump(mode="json"), sort_keys=True, ensure_ascii=False,
                          separators=(",", ":")).encode()
        result = subprocess.run([sys.executable, "-I", "-B", "-c", program],
                                cwd=lab.path.parent, input=wire, capture_output=True,
                                timeout=15, check=True)
        axis, body, digest = json.loads(result.stdout)
        assert (axis, body) == ("B", "List matches the approved format")
        return r.model_copy(update={"delivered_digest": digest})
    intervene(lab, "Reviewer", "B", receive)
    assert lab.run().state == "candidate"


def test_independent_assignment_cannot_import_executor_permissions(lab):
    data = lab.registry.plan.model_dump(mode="json")
    data["independent"]["read"] = ["log"]
    with pytest.raises(ValidationError):
        Plan.model_validate_json(json.dumps(data))


def test_if05d_executor_gets_all_missing_ids_once(lab):
    lab.absent["1"] = ["list", "log"]
    assert lab.run().state == "candidate"
    order = Order.model_validate_json(json.dumps(lab.calls[1].payload["order"]))
    assert order.kind == "supplement" and order.targets == ("list", "log")
    assert not order.findings and not order.scope
    assert lab.count("Executor") == 2
