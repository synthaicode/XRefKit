import json

import pytest

from xrefkit_skills_project_management import domain_agreements as learning, process
from xrefkit_skills_project_management.artifact_sources import inspect_files


def analyze(task):
    assert task["stage"] == "extract_domain_agreements"
    sources = task["sources"]
    return {"agreements": [{
        "key": "late-corrections", "decision": "When to post a late correction",
        "rule": sources[0]["text"], "condition": "After closing", "stakeholder": None,
        "basis": "agreed", "evidence": [{"source": s["id"], "quote": s["text"]} for s in sources],
    }]}


def test_domain_versions_and_retries(tmp_path):
    policy = tmp_path / "decision.md"
    policy.write_text("Post corrections in the next period.")
    request = inspect_files(rules=[policy])
    first, = learning.extract_agreements(tmp_path, "ledger", request, analyze)
    other, = learning.extract_agreements(tmp_path, "budget", request, analyze)
    assert first["xid"] != other["xid"]
    with pytest.raises(ValueError, match="unknown project Knowledge"):
        learning.read_agreement(tmp_path, "budget", first)
    policy.write_text("After closing, request a decision from the controller.")
    revised = {**inspect_files(rules=[policy]), "previous_agreements": [first]}
    def update(task):
        assert task["previous_agreements"] == [{"key": "late-corrections", **first}]
        return analyze(task)
    second, = learning.extract_agreements(tmp_path, "ledger", revised, update)
    assert second["xid"] == first["xid"] and second != first
    assert learning.extract_agreements(tmp_path, "ledger", request, lambda _: pytest.fail("cache miss")) == [first]
    assert learning.agreement_catalog(tmp_path, "ledger")[0]["content_hash"] == second["content_hash"]
    saved = learning.read_agreement(tmp_path, "ledger", first)
    assert saved["domain"] == "ledger" and saved["basis"] == "agreed"
    citation, = saved["evidence"]
    assert citation["quote"] == "Post corrections in the next period."
    assert citation["revision"] == request["sources"][0]["revision"]
    assert citation["location"] == "document" and citation["kind"] == "rule"


def test_examples_and_unrelated_rules_cannot_supply_agreement(tmp_path):
    example, policy = tmp_path / "example.md", tmp_path / "policy.md"
    example.write_text("Reason: entered in the next period.")
    policy.write_text("The board meets monthly.")
    for rules in ([], [policy]):
        request = inspect_files(artifacts=[example], rules=rules)
        ref, = learning.extract_agreements(tmp_path, "finance", request, analyze)
        assert learning.read_agreement(tmp_path, "finance", ref)["basis"] == "inferred"


@pytest.mark.parametrize("fault", ["unknown quote", "single conflicting quote"])
def test_invalid_evidence_cannot_publish_partial_batch(tmp_path, fault):
    policy = tmp_path / "policy.md"
    policy.write_text("A decision.")
    def invalid(task):
        response = analyze(task)
        first, = response["agreements"]
        second = {**first, "key": "another"}
        if fault == "unknown quote":
            second["evidence"] = [{"source": task["sources"][0]["id"], "quote": "missing"}]
        else:
            second["basis"] = "conflicting"
        response["agreements"].append(second)
        return response
    with pytest.raises(ValueError):
        learning.extract_agreements(tmp_path, "finance", inspect_files(rules=[policy]), invalid)
    assert learning.agreement_catalog(tmp_path, "finance") == []


def test_cli_extract_list_and_show(tmp_path, monkeypatch, capsys):
    policy = tmp_path / "policy.md"
    policy.write_text("Use the following month.")
    request = tmp_path / "sources.json"
    assert process.main(["inspect-artifacts", "--rule", str(policy), "--out", str(request)]) == 0
    monkeypatch.setattr(process, "_command_runner", lambda cmd, task: analyze(task))
    assert process.main(["extract-agreements", str(tmp_path), str(request),
                         "--domain", "finance", "--host", "analyzer"]) == 0
    ref, = json.loads(capsys.readouterr().out)
    assert process.main(["list-agreements", str(tmp_path), "--domain", "finance"]) == 0
    summary, = json.loads(capsys.readouterr().out)
    assert summary["xid"] == ref["xid"]
    assert process.main(["show-agreement", str(tmp_path), ref["xid"], ref["content_hash"],
                         "--domain", "finance"]) == 0
    assert json.loads(capsys.readouterr().out)["rule"] == policy.read_text()
