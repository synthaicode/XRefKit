import json
import copy

import pytest

from test_subagent_startup import startup
from xrefkit.governance_entry import (
    CORE_CHECKS, RULE_SOURCES, apply_update, digest, dispatch, prepare, revalidate,
    retrospective_suggestion, snapshot, validate_result,
)
from xrefkit.mcp.contribution_adoption import HmacHumanApprovalVerifier, issue_hmac_approval_assertion

HOST_KEY = "test-host-" * 8
HUMAN_KEY = "test-human-" * 8


@pytest.fixture
def case(startup):
    root, log, _, manual = startup
    request = {k: v for k, v in manual.items() if k not in {"schema_version", "run_id"}}
    request["instruction_basis"] = "User-authorized bounded update trial"
    for path, content in (("work/candidate.md", "<!-- xid: A123456789B0 -->\n# New\n"),
                          ("work/rule.md", "source storage and role rules"),
                          ("work/specialist.md", "specialist checks complete")):
        (root / path).write_text(content)
    for path in RULE_SOURCES:
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text("Governing common rule")
    payload = {"candidate": "work/candidate.md", "target": "knowledge/item.md",
               "rules": sorted(RULE_SOURCES) + ["work/rule.md"], "specialist_evidence": ["work/specialist.md"],
               "checks": sorted(CORE_CHECKS)}
    packet = prepare(root, kind="asset_update", log="work/run.md", binding_request=request,
                     materials=[*sorted(RULE_SOURCES), "work/candidate.md", "work/rule.md", "work/specialist.md"], payload=payload)
    return root, packet, request


def host_receipt(root, packet, *, failed=False):
    """Test-only trusted-host fixture, not a claim of live agent execution."""
    output = root / "work/analysis.md"
    body = {"packet_hash": packet["packet_hash"],
              "findings": [{"id": check, "result": "fail" if failed else "pass",
                            "reason": "Reviewed scoped evidence", "evidence": ["work/specialist.md"]}
                           for check in packet["payload"]["checks"]],
              "unknowns": [], "reference_roles": [], "external_reference_disposition": "no_external_refs"}
    output.write_text(json.dumps(body))
    result = {**body, "output": snapshot(root, "work/analysis.md")}
    child = root / "work/child.md"
    child.write_text("""# Skill Run Log
- run_id: `child-test-run`
- skill_id: `shared_asset_update_gate`
## Closure Gate
- status: `done`
## Runtime Artifacts
- [x] OUT kind=`output` status=`done` role=`shared_asset_update_gate:executor` target=`work/analysis.md` item=`WI-1`: packet output
""")
    child.write_text(child.read_text().replace("## Closure Gate", "- parent_run_id: `" + packet["binding"]["run_id"] + "`\n"
                    + "- root_run_id: `" + packet["binding"]["run_snapshot"]["fields"]["root_run_id"] + "`\n"
                    + "- work_item_id: `" + packet["binding"]["work_item_id"] + "`\n## Closure Gate"))
    event = {"schema": "xrefkit.governance_execution/v1", "packet_hash": packet["packet_hash"],
             "execution_id": "trusted-host-test", "child_log": "work/child.md",
             "child_log_hash": snapshot(root, "work/child.md")["sha256"],
             "skill_id": "shared_asset_update_gate", "result": result, "result_hash": digest(result)}
    verifier = HmacHumanApprovalVerifier(HOST_KEY)
    return {"event": event, "signature": verifier.seal_event(event)}


def approval(packet, receipt):
    return issue_hmac_approval_assertion(HUMAN_KEY, {
        "action": "apply_governed_asset", "packet_hash": packet["packet_hash"],
        "target": packet["payload"]["target"], "result_hash": digest(receipt["event"]["result"]),
    })


@pytest.mark.parametrize("kind", ["skill", "knowledge", "native_skill"])
def test_real_overlay_intake_dispatch_activation_and_drift(case, kind):
    from test_skill_edits import _repo
    from xrefkit.mcp.catalog import XRefCatalog
    root, _, request = case
    _repo(root)
    if kind == "native_skill":
        from test_skill_definition_mcp import _definition
        definition = root / "skills/sample/SKILL.v1.md"
        definition.write_bytes(_definition("sample").encode("utf-8"))
        catalog = XRefCatalog.build(root, skill_definition_paths=[definition.relative_to(root)])
        kind = "skill"
    else:
        catalog = XRefCatalog.build(root)
    if kind == "skill":
        staged = catalog.prepare_skill_edit("sample")
        identity = "sample"
        target = staged["overlay_skill_path"]
    else:
        identity = "LOCAL-KNOWLEDGE"
        staged = catalog.create_local_knowledge(identity, "<!-- xid: LOCAL-KNOWLEDGE -->\n# Local\n")
        target = staged["path"]
    assert staged["active"] is False
    intake = catalog.prepare_update_gate(kind, identity, log="work/run.md",
        binding_request=request, specialist_evidence=["work/specialist.md"])
    assert intake["dispatch_required"] and intake["dispatch_owner"] == "client_host"
    packet = intake["packet"]
    assert set(packet["payload"]["checks"]) == CORE_CHECKS
    activate = catalog.activate_skill_edit if kind == "skill" else catalog.activate_local_knowledge
    with pytest.raises(RuntimeError, match="host verifier"):
        activate(identity, packet=packet, receipt={}, host_verifier=None,
            approval_verifier=HmacHumanApprovalVerifier(HUMAN_KEY), approval_assertion="not approved")
    failed = host_receipt(root, packet, failed=True)
    with pytest.raises(ValueError, match="failed gate"):
        activate(identity, packet=packet, receipt=failed, host_verifier=HmacHumanApprovalVerifier(HOST_KEY),
            approval_verifier=HmacHumanApprovalVerifier(HUMAN_KEY), approval_assertion="not approved")
    seen = []
    receipt = dispatch(root, packet, lambda frozen: (seen.append(frozen["packet_hash"]) or host_receipt(root, frozen)),
                       HmacHumanApprovalVerifier(HOST_KEY))
    assert seen == [packet["packet_hash"]]
    with pytest.raises(ValueError, match="signature|claim"):
        activate(identity, packet=packet, receipt=receipt, host_verifier=HmacHumanApprovalVerifier(HOST_KEY),
            approval_verifier=HmacHumanApprovalVerifier(HUMAN_KEY), approval_assertion=approval(packet, receipt))
    assertion = issue_hmac_approval_assertion(HUMAN_KEY, {
        "action": "activate_governed_overlay", "endpoint": packet["payload"]["endpoint"],
        "identity": identity, "packet_hash": packet["packet_hash"],
        "result_hash": digest(receipt["event"]["result"]),
    })
    with pytest.raises(ValueError, match="integrated endpoint"):
        apply_update(root, packet, receipt, host_verifier=HmacHumanApprovalVerifier(HOST_KEY),
            approval_verifier=HmacHumanApprovalVerifier(HUMAN_KEY), approval_assertion=assertion)
    result = activate(identity, packet=packet, receipt=receipt, host_verifier=HmacHumanApprovalVerifier(HOST_KEY),
        approval_verifier=HmacHumanApprovalVerifier(HUMAN_KEY), approval_assertion=assertion)
    assert result["active"] is True
    if kind == "skill":
        assert catalog.get_skill(identity)["zone_metadata"]["local_edit"] is True
    else:
        assert identity in [row["xid"] for row in catalog.list_knowledge_catalog()]
    (root / target).write_bytes((root / target).read_bytes() + b"\nUnreviewed mutation\n")
    if kind == "skill":
        assert not catalog.get_skill(identity)["zone_metadata"].get("local_edit")
    else:
        assert identity not in [row["xid"] for row in catalog.list_knowledge_catalog()]


def test_trusted_host_dispatch_then_separate_human_application(case):
    root, packet, _ = case
    called = []
    def host(frozen):
        called.append(frozen["packet_hash"])
        return host_receipt(root, frozen)
    receipt = dispatch(root, packet, host, HmacHumanApprovalVerifier(HOST_KEY))
    assert called == [packet["packet_hash"]]
    assert not (root / "knowledge/item.md").exists()
    result = apply_update(root, packet, receipt, host_verifier=HmacHumanApprovalVerifier(HOST_KEY),
                          approval_verifier=HmacHumanApprovalVerifier(HUMAN_KEY),
                          approval_assertion=approval(packet, receipt))
    assert result["runtime_activation"] == "not_performed"
    assert (root / "knowledge/item.md").read_bytes() == (root / "work/candidate.md").read_bytes()
    with pytest.raises(ValueError, match="target baseline"):
        apply_update(root, packet, receipt, host_verifier=HmacHumanApprovalVerifier(HOST_KEY),
                     approval_verifier=HmacHumanApprovalVerifier(HUMAN_KEY),
                     approval_assertion=approval(packet, receipt))


@pytest.mark.parametrize("path", ["work/candidate.md", "work/rule.md", "work/specialist.md"])
def test_changed_dependencies_block_final_application(case, path):
    root, packet, _ = case
    receipt = host_receipt(root, packet)
    (root / path).write_text("changed")
    with pytest.raises(ValueError, match="material changed"):
        validate_result(root, packet, receipt, HmacHumanApprovalVerifier(HOST_KEY))


def test_plan_or_forged_signature_is_not_execution(case):
    root, packet, _ = case
    with pytest.raises(ValueError, match="execution receipt"):
        validate_result(root, packet, {"dispatch_owner": "client_host"}, HmacHumanApprovalVerifier(HOST_KEY))
    receipt = host_receipt(root, packet)
    receipt["event"]["execution_id"] = "forged"
    with pytest.raises(ValueError, match="signature"):
        validate_result(root, packet, receipt, HmacHumanApprovalVerifier(HOST_KEY))


def test_failed_gate_or_wrong_human_authority_cannot_write(case):
    root, packet, _ = case
    receipt = host_receipt(root, packet, failed=True)
    with pytest.raises(ValueError, match="failed gate"):
        apply_update(root, packet, receipt, host_verifier=HmacHumanApprovalVerifier(HOST_KEY),
                     approval_verifier=HmacHumanApprovalVerifier(HUMAN_KEY),
                     approval_assertion=approval(packet, receipt))
    receipt = host_receipt(root, packet)
    with pytest.raises(ValueError, match="signature"):
        apply_update(root, packet, receipt, host_verifier=HmacHumanApprovalVerifier(HOST_KEY),
                     approval_verifier=HmacHumanApprovalVerifier(HOST_KEY),
                     approval_assertion=approval(packet, receipt))
    assert not (root / "knowledge/item.md").exists()


def test_existing_target_changed_under_review_is_not_overwritten(case):
    root, packet, request = case
    (root / "knowledge/item.md").write_text("old")
    payload = {k: v for k, v in packet["payload"].items() if k != "expected_target_hash"}
    packet = prepare(root, kind="asset_update", log="work/run.md", binding_request=request,
                     materials=[m["path"] for m in packet["materials"]], payload=payload)
    receipt = host_receipt(root, packet)
    (root / "knowledge/item.md").write_text("another writer")
    with pytest.raises(ValueError, match="target baseline"):
        apply_update(root, packet, receipt, host_verifier=HmacHumanApprovalVerifier(HOST_KEY),
                     approval_verifier=HmacHumanApprovalVerifier(HUMAN_KEY),
                     approval_assertion=approval(packet, receipt))
    assert (root / "knowledge/item.md").read_text() == "another writer"


def test_suppression_is_semantic_persistent_and_direct_request_can_override(case):
    root, _, _ = case
    kwargs = {"scope": "comparison interval one", "reason": "corrected responsibility",
              "evidence": ["work/specialist.md"]}
    assert retrospective_suggestion(root, "work/retro-state.json", **kwargs)["suggest"]
    retrospective_suggestion(root, "work/retro-state.json", **kwargs, response="declined")
    assert not retrospective_suggestion(root, "work/retro-state.json", **kwargs)["suggest"]
    direct = retrospective_suggestion(root, "work/retro-state.json", **kwargs, response="human_request")
    assert direct["analysis_authorized"] and not direct["adoption_authorized"]
    (root / "work/specialist.md").write_text("new substantive correction")
    assert retrospective_suggestion(root, "work/retro-state.json", **kwargs)["suggest"]


def test_retrospective_requires_scoped_consent_and_cannot_apply(case):
    root, _, request = case
    payload = {"scope": "interval one", "reason": "explicit correction",
               "consent": {"intent": "OK", "scope": "interval one", "evidence": "work/specialist.md"},
               "task_basis": "comparison", "correction_evidence": ["work/specialist.md"]}
    with pytest.raises(ValueError, match="human execution"):
        prepare(root, kind="correction_retrospective", log="work/run.md", binding_request=request,
                materials=["work/specialist.md"], payload=payload)
    payload["consent"]["intent"] = "execute_retrospective"
    packet = prepare(root, kind="correction_retrospective", log="work/run.md", binding_request=request,
                     materials=["work/specialist.md"], payload=payload)
    with pytest.raises(ValueError, match="analysis consent"):
        apply_update(root, packet, {}, host_verifier=HmacHumanApprovalVerifier(HOST_KEY),
                     approval_verifier=HmacHumanApprovalVerifier(HUMAN_KEY), approval_assertion="unused")


def test_mandatory_checks_and_target_scope_cannot_be_removed(case):
    root, packet, request = case
    payload = {k: v for k, v in packet["payload"].items() if k != "expected_target_hash"}
    payload["checks"] = ["external_references"]
    with pytest.raises(ValueError, match="applicable rules"):
        prepare(root, kind="asset_update", log="work/run.md", binding_request=request,
                materials=[m["path"] for m in packet["materials"]], payload=payload)


@pytest.mark.parametrize("mutation", [
    lambda p: p["payload"].update(target="docs/not-allowed.md"),
    lambda p: p["payload"].update(candidate=p["payload"]["target"]),
    lambda p: p["payload"].update(checks=["external_references"]),
    lambda p: p.update(binding={}),
    lambda p: p.update(materials=["bad"]),
])
def test_recomputed_packet_digest_cannot_bypass_structural_scope(case, mutation):
    root, original, _ = case
    packet = copy.deepcopy(original)
    mutation(packet)
    packet["packet_hash"] = digest({k: v for k, v in packet.items() if k != "packet_hash"})
    with pytest.raises(ValueError):
        revalidate(root, packet)


def test_child_linkage_and_saved_result_must_match(case):
    root, packet, _ = case
    receipt = host_receipt(root, packet)
    child = root / "work/child.md"
    child.write_text(child.read_text().replace(packet["binding"]["run_id"], "unrelated-parent"))
    receipt["event"]["child_log_hash"] = snapshot(root, "work/child.md")["sha256"]
    receipt["signature"] = HmacHumanApprovalVerifier(HOST_KEY).seal_event(receipt["event"])
    with pytest.raises(ValueError, match="separate completed child"):
        validate_result(root, packet, receipt, HmacHumanApprovalVerifier(HOST_KEY))
    receipt = host_receipt(root, packet)
    receipt["event"]["result"]["unknowns"] = ["not in saved output"]
    receipt["event"]["result_hash"] = digest(receipt["event"]["result"])
    receipt["signature"] = HmacHumanApprovalVerifier(HOST_KEY).seal_event(receipt["event"])
    with pytest.raises(ValueError, match="saved analysis"):
        validate_result(root, packet, receipt, HmacHumanApprovalVerifier(HOST_KEY))


def test_existing_target_approved_replacement(case):
    root, packet, request = case
    (root / "knowledge/item.md").write_text("old target")
    payload = {k: v for k, v in packet["payload"].items() if k != "expected_target_hash"}
    packet = prepare(root, kind="asset_update", log="work/run.md", binding_request=request,
                     materials=[m["path"] for m in packet["materials"]], payload=payload)
    receipt = host_receipt(root, packet)
    apply_update(root, packet, receipt, host_verifier=HmacHumanApprovalVerifier(HOST_KEY),
                 approval_verifier=HmacHumanApprovalVerifier(HUMAN_KEY),
                 approval_assertion=approval(packet, receipt))
    assert (root / "knowledge/item.md").read_bytes() == (root / "work/candidate.md").read_bytes()


def test_cli_does_not_overwrite_parent_log_or_suppression_state(case, tmp_path):
    from xrefkit.governance_entry_cli import main
    root, packet, _ = case
    request = root / "work/request.json"
    request.write_text(json.dumps({"state_path": "work/state.json", "scope": "one", "reason": "correction",
                                   "evidence": ["work/specialist.md"]}))
    assert main(["--root", str(root), "suggest", "--request", str(request), "--out", str(root / "work/state.json")]) == 2
    assert not (root / "work/state.json").exists()
    request.write_text("[]")
    assert main(["--root", str(root), "prepare", "--request", str(request), "--out", str(root / "work/out.json")]) == 2


def test_retrospective_result_validation_uses_same_scoped_host_boundary(case):
    root, _, request = case
    payload = {"scope": "interval one", "reason": "explicit correction",
               "consent": {"intent": "execute_retrospective", "scope": "interval one", "evidence": "work/specialist.md"},
               "task_basis": "fixed inline requirement", "correction_evidence": ["work/specialist.md"]}
    packet = prepare(root, kind="correction_retrospective", log="work/run.md", binding_request=request,
                     materials=["work/specialist.md"], payload=payload)
    # Reuse trusted-host fixture provenance, replacing only the declared method/result.
    gate_packet = copy.deepcopy(packet)
    gate_packet["payload"]["checks"] = []
    receipt = host_receipt(root, gate_packet)
    result = {"packet_hash": packet["packet_hash"], "findings": [{"classification": "local_condition",
              "reason": "bounded case only", "evidence": ["work/specialist.md"], "disposition": "stay_in_work"}], "unknowns": []}
    (root / "work/analysis.md").write_text(json.dumps(result))
    result["output"] = snapshot(root, "work/analysis.md")
    child = root / "work/child.md"
    child.write_text(child.read_text().replace("shared_asset_update_gate", "correction_retrospective_analyst"))
    receipt["event"].update(skill_id="correction_retrospective_analyst", result=result, result_hash=digest(result),
                             child_log_hash=snapshot(root, "work/child.md")["sha256"])
    receipt["signature"] = HmacHumanApprovalVerifier(HOST_KEY).seal_event(receipt["event"])
    assert validate_result(root, packet, receipt, HmacHumanApprovalVerifier(HOST_KEY))["findings"][0]["disposition"] == "stay_in_work"


def test_cli_reserves_evidence_before_application_and_reports_partial_save_failure(case, monkeypatch, capsys):
    from pathlib import Path
    from xrefkit.governance_entry_cli import main
    root, packet, _ = case
    receipt = host_receipt(root, packet)
    request_path, receipt_path, human_path = [root / ("work/" + name) for name in ("packet.json", "receipt.json", "human.txt")]
    request_path.write_text(json.dumps(packet))
    receipt_path.write_text(json.dumps(receipt))
    human_path.write_text(approval(packet, receipt))
    monkeypatch.setenv("XREFKIT_GOVERNANCE_HOST_SECRET", HOST_KEY)
    monkeypatch.setenv("XREFKIT_GOVERNANCE_HUMAN_SECRET", HUMAN_KEY)
    out = root / "work/reflection.json"
    out.mkdir()
    argv = ["--root", str(root), "apply", "--request", str(request_path), "--receipt", str(receipt_path),
            "--approval-file", str(human_path), "--out", str(out)]
    assert main(argv) == 2
    assert not (root / "knowledge/item.md").exists()
    out.rmdir()
    original = Path.write_text
    def fail_evidence(self, *args, **kwargs):
        if self == out:
            raise OSError("test evidence save unavailable")
        return original(self, *args, **kwargs)
    monkeypatch.setattr(Path, "write_text", fail_evidence)
    assert main(argv) == 3
    assert (root / "knowledge/item.md").exists()
    assert "application completed but reflection evidence save failed" in capsys.readouterr().out


def _overlay_credentials(root, xid, packet):
    host = HmacHumanApprovalVerifier(HOST_KEY)
    receipt = dispatch(root, packet, lambda frozen: host_receipt(root, frozen), host)
    assertion = issue_hmac_approval_assertion(HUMAN_KEY, {
        "action": "activate_governed_overlay", "endpoint": packet["payload"]["endpoint"],
        "identity": xid, "packet_hash": packet["packet_hash"],
        "result_hash": digest(receipt["event"]["result"]),
    })
    return dict(receipt=receipt, host_verifier=host,
                approval_verifier=HmacHumanApprovalVerifier(HUMAN_KEY), approval_assertion=assertion)


def test_H03_revision_keeps_active_until_separate_approval(case):
    from test_skill_edits import _repo
    from xrefkit.mcp.catalog import XRefCatalog
    from xrefkit.mcp.knowledge_edits import load_registry, stage_local_knowledge

    root, _, request = case
    _repo(root)
    catalog = XRefCatalog.build(root)
    xid = "AA1234567890"
    metadata = dict(manifest={"a": "1"}, conditions={"rules_rev": "r"}, links=[], evidence={"a": "ref1"})
    original = f"<!-- xid: {xid} -->\n# Original\n"
    revised = original.replace("Original", "Revised")

    def stage(content, expected, **changes):
        return stage_local_knowledge(root, xid=xid, content=content, expected_revision=expected,
                                     metadata=metadata | changes)

    def authorize():
        packet = catalog.prepare_update_gate("knowledge", xid, log="work/run.md",
            binding_request=request, specialist_evidence=["work/specialist.md"])["packet"]
        return dict(packet=packet, **_overlay_credentials(root, xid, packet))

    first = stage(original, None)
    assert xid not in {row["xid"] for row in catalog.list_knowledge_catalog()}
    old = authorize()
    catalog.activate_local_knowledge(xid, **old)
    assert catalog.expand_knowledge(xid)["content"] == original
    with pytest.raises(ValueError):
        stage(revised, "stale")
    second = stage(revised, first["revision"])
    assert second["revision"] != first["revision"]
    assert stage(revised, first["revision"])["revision"] == second["revision"]
    with pytest.raises(ValueError):
        stage(revised, first["revision"], evidence={"a": "other"})
    assert catalog.expand_knowledge(xid)["content"] == original
    new = authorize()
    with pytest.raises(ValueError):
        catalog.activate_local_knowledge(xid, **(new | {"approval_assertion": old["approval_assertion"]}))
    assert catalog.expand_knowledge(xid)["content"] == original
    catalog.activate_local_knowledge(xid, **new)
    assert (root / first["path"]).read_bytes() == original.encode()
    assert XRefCatalog.build(root).expand_knowledge(xid)["content"] == revised
    active = load_registry(root)[xid]
    assert active["revision"] == second["revision"] and "pending_revision" not in active
    assert active["metadata"] == metadata
    with pytest.raises(ValueError):
        stage(original, first["revision"])


def test_H03_standard_ports_activation_and_reuse(case):
    from test_skill_edits import _repo
    from xrefkit.mcp.catalog import XRefCatalog
    from xrefkit.mcp.knowledge_runtime import KnowledgeReader, KnowledgeUpdater
    from xrefkit.runtime_control.ledger import digest as request_digest

    root, _, request = case
    _repo(root)
    catalog = XRefCatalog.build(root)
    trusted = dict(input_rev="i", rules_rev="r", manifest={"a": "1"})
    reader = KnowledgeReader(catalog, inputs=lambda query: trusted)
    admin = KnowledgeUpdater(catalog, authorize=lambda proposal: True,
        gate_request=lambda proposal: dict(log="work/run.md", binding_request=request,
                                           specialist_evidence=["work/specialist.md"]),
        approval=lambda packet: _overlay_credentials(root, xid, packet))
    candidate = dict(key="K", content="# Text", scope=["a"], manifest={"a": "1"},
                     conditions={"rules_rev": "r"}, links=[], evidence={"a": "ref1"})
    proposal = dict(operation_id="s", request_hash=request_digest(candidate),
                    candidate=candidate, expected_revision=None)
    assert reader.resolve_knowledge_identity({"key": "K"})["status"] == "absent"
    staged = admin.stage_knowledge(proposal)
    xid, revision = staged["xid"], staged["revision"]
    assert xid not in {row["xid"] for row in catalog.list_knowledge_catalog()}
    gate_request = dict(proposal, xid=xid, revision=revision, operation_id="g")
    gate = admin.prepare_update_gate(gate_request)
    activate = dict(gate_request, gate_id=gate["gate_id"], operation_id="a")
    result = admin.activate_local_knowledge(activate)
    assert result["status"] == "applied"
    assert admin.get_knowledge_operation("a")["revision"] == revision
    assert reader.resolve_knowledge_identity({"key": "K"})["xid"] == xid
    current = reader.readback(xid)
    assert current["revision"] == revision and current["xid"] == xid
    for field in ("manifest", "links", "conditions"):
        assert current[field] == candidate[field]
    query = dict(xid=xid, scope=["a"], rules_rev="r", input_rev="i", evaluated_at=1)
    fresh = KnowledgeReader(XRefCatalog.build(root), inputs=lambda q: trusted)
    verdict = fresh.check_knowledge_validity(query)
    assert verdict["verdict"] == "reusable" and verdict["reuse"] == ["a"]
    assert verdict["pins"][0]["revision"] == revision


def test_H04_real_reader_omission(case):
    from test_runtime_control import F, KEY, Lab, call, denied, knowledge, result
    from test_skill_edits import _repo
    from xrefkit.mcp.catalog import XRefCatalog
    from xrefkit.mcp.knowledge_runtime import KnowledgeReader, KnowledgeUpdater
    from xrefkit.runtime_control.ledger import digest as request_digest

    root, _, request = case
    _repo(root)
    admin = KnowledgeUpdater(XRefCatalog.build(root), authorize=lambda proposal: True,
        gate_request=lambda proposal: dict(log="work/run.md", binding_request=request,
                                           specialist_evidence=["work/specialist.md"]),
        approval=lambda packet: _overlay_credentials(root, xid, packet))
    def analyze(inputs, units):
        # E models the service-to-queue edge. Its result depends on both endpoints.
        dependencies = {"A": ("A",), "B": ("B",), "E": ("A", "B", "E")}
        return {unit: request_digest([inputs[key] for key in dependencies[unit]]) for unit in units}

    manifest = dict(A="orders", B="queue1", E="subscribes")
    changed = dict(manifest, B="queue2")
    candidate = dict(key="graph", content="# Graph", scope=F, manifest=manifest,
                     conditions={"rules_rev": "r1"}, links=[], evidence=analyze(manifest, F))
    proposal = dict(operation_id="s", request_hash=request_digest(candidate),
                    candidate=candidate, expected_revision=None)
    staged = admin.stage_knowledge(proposal)
    xid, revision = staged["xid"], staged["revision"]
    packet = dict(proposal, xid=xid, revision=revision, operation_id="g")
    gate = admin.prepare_update_gate(packet)
    assert admin.activate_local_knowledge(dict(packet, gate_id=gate["gate_id"], operation_id="a"))["status"] == "applied"
    outputs = {}
    for mode, inputs, scope, cost in (("all", changed, F, 9), ("same", manifest, [], 0),
                                      ("delta", changed, ["B", "E"], 5)):
        folder = root / mode
        folder.mkdir()
        h = Lab(folder, omission=[] if mode == "all" else ["Graph"])
        try:
            trusted = dict(input_rev="i1", rules_rev="r1", verified_evidence=[], boundary={"B": ["E"]},
                           manifest=inputs)
            h.c.ports["reader"] = KnowledgeReader(XRefCatalog.build(root), inputs=lambda query: trusted)
            h.submit(knowledge=knowledge(keys=["graph"], manifest=manifest))
            permit = h.c.reserve(KEY, call(stage="analysis", quote={"tokens": 9}))
            assert permit["status"] == "allowed"
            if scope:
                h.c.start("c1", permit["generation"])
            else:
                denied(h.c.start("c1", permit["generation"]))
                assert not h.events("reserved")
            assert [entry["scope"] for entry in h.provider.starts] == ([scope] if scope else [])
            assert h.totals(1, "tokens")["reserved"] == cost
            if scope:
                h.c.record_result("c1", permit["generation"], result(
                    usage={"tokens": cost}, artifacts=analyze(inputs, h.provider.starts[0]["scope"])))
            outputs[mode] = h.work()["artifacts"]
            assert h.work()["omitted"] == sorted(set(F) - set(scope))
        finally:
            h.c.close()
    assert outputs["same"] == analyze(manifest, F)
    assert outputs["all"] == outputs["delta"] == analyze(changed, F)
    assert {k for k in F if outputs["delta"][k] != outputs["same"][k]} == {"B", "E"}


def test_H02_H03_control_to_local_publication(case, tmp_path_factory):
    from shutil import copytree
    from contextlib import closing
    from test_runtime_control import Lab, prepare as collect
    from test_skill_edits import _repo
    from xrefkit.knowledge_ports import DiscoveryStore
    from xrefkit.mcp.catalog import XRefCatalog
    from xrefkit.mcp.knowledge_runtime import KnowledgeReader, KnowledgeUpdater
    from xrefkit.runtime_control.ledger import digest as request_digest

    root, _, request = case
    _repo(root)
    catalog = XRefCatalog.build(root)
    reader = KnowledgeReader(catalog, inputs=lambda q: None)
    store = DiscoveryStore(root / "work/discovery.db", evidence=lambda ref: ref.encode())
    admin = KnowledgeUpdater(catalog, authorize=lambda proposal: True,
        gate_request=lambda proposal: dict(log="work/run.md", binding_request=request,
                                           specialist_evidence=["work/specialist.md"]),
        approval=lambda packet: _overlay_credentials(root, xid, packet))
    h = Lab(root / "work", updates=True)
    with closing(h.c), closing(h.connect("updater")) as updater:
        h.c.ports.update(core=store, reader=reader)
        updater.ports.update(reader=reader, updater=admin)
        collect(h, type="Note")
        receipt = store.get_discovery("S", "O1")
        assert receipt["status"] == "stored"
        candidate = dict(key="graph", content="# New note", scope=["A"], manifest={"A": "1"},
                         conditions={"rules_rev": "r1"}, links=[], evidence={"A": receipt["receipt_id"]})
        proposal = dict(operation_id="stage", request_hash=request_digest(candidate),
                        candidate=candidate, expected_revision=None, receipt_id=receipt["receipt_id"])
        assert h.event("candidate", proposal)["status"] == "queued"
        updater.tick("updater")
        with h.c.transaction() as state:
            review = state.bucket("review")["stage"]
            assert review["status"] == "prepared", review
            xid = review["xid"]
            binding = dict(gate_id=review["gate_id"], revision=review["revision"],
                           request_hash=proposal["request_hash"])
        assert xid not in {row["xid"] for row in catalog.list_knowledge_catalog()}
        h.actor = "host"
        assert h.event("host_verification", dict(binding, verified=True))["status"] == "recorded"
        h.actor = "owner"
        decision = dict(proposal | binding, operation_id="apply", approved=True,
                        host_verified=True, review_id="test-review")
        assert h.event("review", decision)["status"] == "approved"
        h.actor = "controller"
        updater.tick("updater")
        assert admin.get_knowledge_operation("apply")["status"] == "applied"
        assert reader.readback(xid)["revision"] == binding["revision"]
        assert h.work()["review"]["status"] == "published"

    # Cold snapshot after closing both Control connections. Reopen only a restored copy.
    area = tmp_path_factory.mktemp("cold")
    snapshot = copytree(root, area / "backup")
    restored = copytree(snapshot, area / "restored")
    resumed = Lab(restored / "work", updates=False, omission=[])
    with closing(resumed.c):
        catalog2 = XRefCatalog.build(restored)
        reader2 = KnowledgeReader(catalog2)
        admin2 = KnowledgeUpdater(catalog2, authorize=lambda p: False,
                                  gate_request=pytest.fail, approval=pytest.fail)
        store2 = DiscoveryStore(restored / "work/discovery.db", evidence=pytest.fail)
        resumed.c.ports.update(core=store2, reader=reader2)
        assert store2.get_discovery("S", "O1") == receipt
        assert admin2.get_knowledge_operation("apply") == admin.get_knowledge_operation("apply")
        assert reader2.readback(xid) == reader.readback(xid)
        assert reader2.readback(xid)["evidence"]["A"] == receipt["receipt_id"]
        with resumed.c.transaction() as state:
            recovered = state.bucket("review")["stage"]
            assert recovered["status"] == "published" and recovered["xid"] == xid
            assert recovered["origins"] == [receipt["receipt_id"]]
            assert all(recovered[k] == binding[k] for k in ("revision", "gate_id"))


def test_H03_concurrent_identity_and_pending_conflict(case):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from test_skill_edits import _repo
    from xrefkit.mcp.catalog import XRefCatalog
    from xrefkit.mcp.knowledge_edits import load_registry
    from xrefkit.mcp.knowledge_runtime import KnowledgeUpdater
    from xrefkit.runtime_control.ledger import digest as request_digest

    root, _, _ = case
    _repo(root)
    admins = [KnowledgeUpdater(XRefCatalog.build(root), authorize=lambda p: True,
                               gate_request=pytest.fail, approval=pytest.fail) for _ in range(2)]
    candidate = dict(key="orders", content="# Orders", scope=["a"], manifest={"a": "1"},
                     conditions={"rules_rev": "r"}, links=[], evidence={"a": "ref1"})

    def proposal(operation, **changes):
        value = candidate | changes
        return dict(operation_id=operation, request_hash=request_digest(value),
                    candidate=value, expected_revision=None)

    ready = Barrier(2)

    def stage(index):
        ready.wait(timeout=10)
        return admins[index].stage_knowledge(proposal(str(index)))

    with ThreadPoolExecutor(2) as pool:
        first, second = pool.map(stage, (0, 1))
    assert first["status"] == second["status"] == "staged"
    assert first["xid"] == second["xid"] and first["revision"] == second["revision"]
    pending = load_registry(root)
    assert set(pending) == {first["xid"]} and not pending[first["xid"]]["active"]
    with pytest.raises(ValueError):
        admins[0].stage_knowledge(proposal("conflict", content="# Other"))
    with pytest.raises(ValueError):
        admins[1].stage_knowledge(dict(proposal("foreign", key="other"), xid=first["xid"]))
    with pytest.raises(ValueError):
        admins[0].stage_knowledge(dict(proposal("forced"), xid="ABC012345678"))
    with pytest.raises(ValueError):
        admins[1].stage_knowledge(dict(proposal("invalid"), request_hash="wrong"))
    assert load_registry(root) == pending
