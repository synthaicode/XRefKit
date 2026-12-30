import hashlib
import json
import sys

import pytest

from xrefkit.knowledge_ports import knowledge_xid
from xrefkit.mcp import knowledge_edits


@pytest.fixture
def provider(monkeypatch):
    monkeypatch.setitem(sys.modules, "xrefkit_skills_project_management", None)
    from xrefkit_skills_brownfield import agreement_cli, artifact_sources, domain_agreements
    return agreement_cli, artifact_sources.inspect_files, domain_agreements


def analyze(task):
    assert task["stage"] == "extract_domain_agreements"
    sources = task["sources"]
    return {"agreements": [{
        "key": "late-corrections", "decision": "When to post a late correction",
        "rule": sources[0]["text"], "condition": "After closing", "stakeholder": None,
        "basis": "agreed", "evidence": [{"source": s["id"], "quote": s["text"]} for s in sources],
    }]}


def test_domain_versions_and_retries(tmp_path, provider, monkeypatch):
    _, inspect_files, learning = provider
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
    before = persisted_files(tmp_path)
    with monkeypatch.context() as retry:
        retry.setattr(knowledge_edits, "_write_registry", lambda *a, **kw: pytest.fail("registry rewrite"))
        assert learning.extract_agreements(tmp_path, "ledger", request, lambda _: pytest.fail("cache miss")) == [first]
    assert persisted_files(tmp_path) == before
    record = knowledge_edits.load_registry(tmp_path)[first["xid"]]
    assert record["domain"] == "agreement:ledger"
    assert record["criteria_versions"] == [first["content_hash"], second["content_hash"]]
    assert learning.agreement_catalog(tmp_path, "ledger")[0]["content_hash"] == second["content_hash"]
    saved = learning.read_agreement(tmp_path, "ledger", first)
    assert saved["domain"] == "ledger" and saved["basis"] == "agreed"
    citation, = saved["evidence"]
    assert citation["quote"] == "Post corrections in the next period."
    assert citation["revision"] == request["sources"][0]["revision"]
    assert citation["location"] == "document" and citation["kind"] == "rule"


def test_examples_and_unrelated_rules_cannot_supply_agreement(tmp_path, provider):
    _, inspect_files, learning = provider
    example, policy = tmp_path / "example.md", tmp_path / "policy.md"
    example.write_text("Reason: entered in the next period.")
    policy.write_text("The board meets monthly.")
    for rules in ([], [policy]):
        request = inspect_files(artifacts=[example], rules=rules)
        ref, = learning.extract_agreements(tmp_path, "finance", request, analyze)
        assert learning.read_agreement(tmp_path, "finance", ref)["basis"] == "inferred"


@pytest.mark.parametrize("fault", ["unknown quote", "single conflicting quote", "duplicate key"])
def test_invalid_evidence_cannot_publish_partial_batch(tmp_path, fault, provider):
    _, inspect_files, learning = provider
    policy = tmp_path / "policy.md"
    policy.write_text("A decision.")
    def invalid(task):
        response = analyze(task)
        first, = response["agreements"]
        second = {**first, "key": "another"}
        if fault == "unknown quote":
            second["evidence"] = [{"source": task["sources"][0]["id"], "quote": "missing"}]
        elif fault == "duplicate key":
            second["key"] = first["key"]
        else:
            second["basis"] = "conflicting"
        response["agreements"].append(second)
        return response
    before = persisted_files(tmp_path)
    with pytest.raises(ValueError):
        learning.extract_agreements(tmp_path, "finance", inspect_files(rules=[policy]), invalid)
    assert learning.agreement_catalog(tmp_path, "finance") == []
    assert persisted_files(tmp_path) == before


def test_cli_extract_list_and_show(tmp_path, monkeypatch, capsys, provider):
    agreement_cli, _, _ = provider
    policy = tmp_path / "policy.md"
    policy.write_text("Use the following month.")
    request = tmp_path / "sources.json"
    assert agreement_cli.main(["inspect-artifacts", "--rule", str(policy), "--out", str(request)]) == 0
    monkeypatch.setattr(agreement_cli, "_command_runner", lambda cmd, task: analyze(task))
    assert agreement_cli.main(["extract-agreements", str(tmp_path), str(request),
                         "--domain", "finance", "--host", "analyzer"]) == 0
    ref, = json.loads(capsys.readouterr().out)
    assert agreement_cli.main(["list-agreements", str(tmp_path), "--domain", "finance"]) == 0
    summary, = json.loads(capsys.readouterr().out)
    assert summary["xid"] == ref["xid"]
    assert agreement_cli.main(["show-agreement", str(tmp_path), ref["xid"], ref["content_hash"],
                         "--domain", "finance"]) == 0
    assert json.loads(capsys.readouterr().out)["rule"] == policy.read_text()


def persisted_files(root):
    return {p.relative_to(root): (p.read_bytes(), p.stat().st_mtime_ns)
            for p in root.rglob("*") if p.is_file() and p.suffix != ".lock"}


# Fixed PM wire format, independent of the provider and Core serializers.
PM_BODY = b"""<!-- xid: 32EAC594D72B -->
{
  "basis": "agreed",
  "condition": "After closing",
  "decision": "When to post a late correction",
  "domain": "ledger",
  "evidence": [
    {
      "kind": "rule",
      "location": "section 2",
      "quote": "Post corrections in the next period.",
      "revision": "r7",
      "source": "policy",
      "source_hash": "62425e84f7b19839d67e089bd12473df65770e60e81f516adfe27860e281b8c3"
    }
  ],
  "key": "late-corrections",
  "rule": "Post corrections in the next period.",
  "stakeholder": null
}
"""
PM_XID = "32EAC594D72B"
PM_HASH = "fcc0ed03373bdf55bf29d1733e8592be864a8f1309d7d758f35d7dacb024d9d6"


def test_read_frozen_pm_knowledge_and_reproduce_bytes(tmp_path, provider, capsys):
    cli, _, learning = provider
    assert knowledge_xid("agreement:ledger", "late-corrections") == PM_XID
    assert hashlib.sha256(PM_BODY).hexdigest() == PM_HASH
    ref = {"xid": PM_XID, "content_hash": PM_HASH}
    relative = f".xrefkit/knowledge-edits/{PM_XID}-{PM_HASH}.md"
    path = tmp_path / relative
    path.parent.mkdir(parents=True)
    path.write_bytes(PM_BODY)
    record = {**ref, "domain": "agreement:ledger", "criteria_versions": [PM_HASH],
              "active": False, "source_kind": "local_new", "path": relative,
              "created_at": "2026-12-05T08:30:30+00:00", "updated_at": "2026-12-05T08:30:30+00:00"}
    registry = {"schema_version": 1, "edits": {PM_XID: record}}
    (tmp_path / ".xrefkit/knowledge-edits.json").write_bytes((json.dumps(registry, indent=2) + "\n").encode())
    before = persisted_files(tmp_path)
    point = json.loads(PM_BODY.split(b"\n", 1)[1])
    assert learning.read_agreement(tmp_path, "ledger", ref) == point
    assert cli.main(["show-agreement", str(tmp_path), PM_XID, PM_HASH, "--domain", "ledger"]) == 0
    assert json.loads(capsys.readouterr().out) == point
    assert persisted_files(tmp_path) == before

    fresh = tmp_path / "fresh"
    source = {"id": "policy", "location": "section 2", "revision": "r7",
              "kind": "rule", "text": point["rule"]}
    assert learning.extract_agreements(fresh, "ledger", {"sources": [source]}, analyze) == [ref]
    assert (fresh / relative).read_bytes() == PM_BODY
    path.write_bytes(PM_BODY + b" ")
    with pytest.raises(ValueError, match="mismatch"):
        learning.read_agreement(tmp_path, "ledger", ref)
