"""IF04: actual resource bindings, environment, inventory and recovery."""
import json
import sqlite3

import pytest

from xrefkit.four_role_unit import fingerprint

from .support import intervene, issue


def test_u28l_host_changed_artifact_before_candidate(lab):
    def swap(task, receipt):
        lab.inspect = lambda key, artifacts: {}
        return receipt
    intervene(lab, "Reviewer", "B", swap)
    r = lab.run()
    assert r.state == "held" and not r.evidence_ref and not r.outputs
    assert not lab.history().get("candidate")


def test_real_delta_exceeding_order_blocks_before_reinspection(lab):
    issue(lab)
    lab.values["list", "2"] = "fixed"
    lab.allowed_delta = lambda *args: False
    r = lab.run()
    assert r.state == "held" and "edits" in r.reason
    assert lab.count("Reviewer") == 2
    assert lab.history()["used"]["repair"] == 1


def test_u28l_no_success_with_record_digest_mismatch(lab):
    intervene(lab, "Reviewer", "B", lambda t, r: None)
    r = lab.run()
    row = lab.history()
    task = lab.calls[3]
    row["rounds"][0]["records"].pop(task.id)
    # Recompute storage checksum to distinguish a missing fact from a bad checksum.
    with sqlite3.connect(lab.path) as db:
        db.execute("UPDATE units SET body=?,digest=?", (json.dumps(row), fingerprint(row)))
    assert lab.restart().state == "held" and not lab.history().get("candidate")
    assert r.reference == lab.calls[4].id


@pytest.mark.parametrize("when", ["prepare", "after"])
def test_u20_environment_divergence(lab, when):
    spec = lab.registry.plan.axes["B"]
    mandated = spec.reviewer.environment.model_copy(update={"mode": "podman"})
    task = spec.reviewer.model_copy(update={"environment": mandated})
    lab.registry.plan.axes["B"] = spec.model_copy(update={"reviewer": task})
    wrong = task.model_copy(update={"environment": spec.reviewer.environment})
    if when == "prepare":
        lab.preflight = lambda t: wrong if t.assignment == task else t.assignment
    else:
        intervene(lab, "Reviewer", "B", lambda t, r: r.model_copy(update={"actual": wrong}))
    assert lab.run().state == "held"
    assert lab.count("Reviewer") == (1 if when == "prepare" else 2)
    assert lab.count("Independent") == 0


@pytest.mark.parametrize("role,axis", [
    ("Executor", None), ("Checker", "A"), ("Reviewer", "B"), ("Independent", None),
])
def test_u28a_c_g_h_i_host_refuses(lab, role, axis):
    if role in ("Reviewer", "Independent"):
        issue(lab, axis="A")
    def refuse(t):
        if (t.role, t.axis) == (role, axis):
            raise OSError("launch refused")
        return t.assignment
    lab.preflight = refuse
    r = lab.run()
    assert r.state == "held" and "launch refused" in r.reason
    assert (role, axis) not in [(c.role, c.axis) for c in lab.calls]
    assert lab.count("Independent") == 0 and lab.count("Executor") <= 1
    assert lab.history()["used"]["repair"] == 0


def test_u28d_k_pending_lookup_never_reexecutes(lab):
    def delay(t, r):
        lab.late = r
        return None
    intervene(lab, "Reviewer", "B", delay)
    r = lab.run()
    assert r.state == "waiting"
    assert lab.restart() == r
    lab.observed[r.reference] = lab.late
    assert lab.restart().state == "candidate"
    assert lab.count("Reviewer") == 2


@pytest.mark.parametrize("artifact", ["spec", "log", "list"])
def test_u09_u22_inspection_rejects_mismatched_actual_artifact(lab, artifact):
    def substitute(task_id, artifacts):
        if artifact in artifacts:
            artifacts[artifact] = artifacts[artifact].model_copy(update={"version": "stale"})
        return artifacts
    lab.inspect = substitute
    result = lab.run()
    assert result.state == "held" and "artifact" in result.reason
    assert lab.count("Reviewer") == 0
    assert lab.history()["used"] == {"supplement": 0, "repair": 0}


def test_u26_upstream_replacement_cannot_rebind_after_first_task(lab):
    def revoke(task, r):
        previous = lab.registry.plan.axes["A"]
        lab.registry.plan.axes["A"] = previous.model_copy(update={"criterion": "Done"})
        return r
    intervene(lab, "Executor", None, revoke)
    assert lab.run().state == "held"
    assert lab.count("Checker") == 0


def test_u28_actual_host_input_collection_survives_json_roundtrip(lab, tmp_path):
    from hashlib import sha256
    from xrefkit.four_role_unit import Task
    observed = []
    def measure(task, receipt):
        wire = task.model_dump_json().encode("utf-8")
        received = Task.model_validate_json(wire)
        observed.append((received.id, fingerprint(received)))
        return receipt.model_copy(update={"delivered_digest": observed[-1][1]})
    def files(task_id, artifacts):
        result = {}
        for key, expected in artifacts.items():
            body = "inputs" if key == "spec" else [key, "initial"]
            path = tmp_path / (key + ".json")
            if not path.exists():
                path.write_bytes(json.dumps(body, separators=(",", ":")).encode())
            result[key] = expected.model_copy(update={"digest": sha256(path.read_bytes()).hexdigest()})
        return result
    lab.inspect = files
    lab.on_reply = measure
    r = lab.run()
    assert r.state == "candidate"
    snap = lab.unit.evidence(r.evidence_ref)
    assert observed == [(e["requested"], e["expected_delivery"]) for e in snap["events"]
                        if "requested" in e]
    assert len(observed) == 5
    assert snap["rounds"][0]["inventory"]["observed"] == {
        key: sha256((tmp_path / (key + ".json")).read_bytes()).hexdigest()
        for key in ("list", "log")}
