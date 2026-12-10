import copy
import hashlib

import pytest

from xrefkit.evaluation_cli import execute
from xrefkit.evaluation_inputs import incorporate, knowledge_inputs, prepare
from xrefkit.evaluation_impact import assess


def test_agent_cites_frozen_source_and_only_contributes_hypotheses(tmp_path):
    (tmp_path / "inventory").write_text("Night job uses report rows.", encoding="utf-8")
    packet = prepare(tmp_path, {"request": {"stage": "design"}, "sources": [
        {"id": "S", "revision": "2", "path": "inventory", "route": "existing_system"}]})
    response = {"packet_sha256": packet["packet_sha256"], "findings": [
        {"id": "night", "statement": "Review indirect effect", "source_id": "S",
         "quote": "Night job", "classification": "side_effect", "criterion_ids": [],
         "condition": "when the report row changes"}], "knowledge_decisions": [], "unresolved": []}
    result = incorporate(packet, response)
    assert result["inferences"][0]["source"]["sha256"] == hashlib.sha256(
        (tmp_path / "inventory").read_bytes()).hexdigest()
    assert "requirement_design: no source supplied" in result["existing_system"]["unresolved"]
    response["findings"][0]["quote"] = "unobserved"
    with pytest.raises(ValueError, match="passage"):
        incorporate(packet, response)
    packet["input"]["sources"]["S"]["content"] = "unobserved"
    with pytest.raises(ValueError, match="snapshot"):
        incorporate(packet, response)


def test_need_tracks_both_retrieval_routes_and_unavailable_xids():
    class Catalog:
        def search_knowledge_catalog(self, query):
            return [{"xid": "A", "title": "records"}]

        def expand_knowledge(self, xid):
            if xid != "A":
                raise KeyError(xid)
            return {"entry": {"version": 4, "content_hash": "a" * 64}, "content": "rule"}

    sources, missing = knowledge_inputs(Catalog(), [
        {"id": "N", "query": "records", "required_when": "all", "seed_xids": ["A", "B"]}])
    assert [r["route"] for r in sources[0]["retrieved_for"]] == ["explicit", "search"]
    assert missing == ["N: unavailable B"]


def test_impact_includes_historical_dependents_and_unknown_scope():
    original = [{"id": "C", "revision": "1", "kind": "checklist", "references": []},
                {"id": "E", "revision": "1", "kind": "result", "references": ["C"]}]
    new = copy.deepcopy(original)
    new[0]["revision"] = "2"
    report = assess(original, new, "method extended", [])
    assert report["scope"] == "checklist_only"
    assert report["reevaluate"] == ["C", "E"]
    assert assess(original, new, "method extended", ["scope undecided"])["scope"] == "investigate"
    for kind in ("individual_plan", "overall_plan"):
        new[0]["kind"] = kind
        assert assess(original, new, "conditions revised", [])["scope"] == kind


def test_sources_must_be_in_working_tree(tmp_path):
    with pytest.raises(ValueError, match="outside project"):
        execute("prepare-agent", {"request": {}, "sources": [
            {"route": "existing_system", "id": "S", "path": "../external"}]}, tmp_path)


def test_separate_extracted_facts_from_hypotheses_and_missing_scope(tmp_path):
    for filename in ("r", "s"):
        (tmp_path / filename).write_text(filename + " text")
    packet = prepare(tmp_path, {"request": {}, "sources": [
        {"id": "r", "route": "requirement_design", "path": "r", "revision": "1"},
        {"id": "s", "route": "existing_system", "path": "s", "revision": "1"}]})
    response = {"packet_sha256": packet["packet_sha256"], "source_facts": [
        {"source_id": s, "id": s, "quote": s + " text", "criterion_ids": [],
         "kind": "requirement" if s == "r" else "observation"} for s in ("r", "s")],
        "findings": [], "knowledge_decisions": [], "unresolved": []}
    output = incorporate(packet, response)
    assert output["requirements"][0]["statement"] == "r text"
    assert output["existing_system"]["findings"][0]["statement"] == "s text"
    assert output["inferences"] == [] and output["existing_system"]["unresolved"] == []
    response["source_facts"].clear()
    assert len(incorporate(packet, response)["existing_system"]["unresolved"]) == 2


def test_report_resolves_target_from_workspace(tmp_path):
    request = {"criteria": [{"plan_id": "P", "revision": "1", "criterion_id": "G",
                             "required_stages": ["design"],
                             "required_targets": [{"stage": "design", "target_id": "D"}]}]}
    report = execute("report", request, tmp_path)
    assert report["rows"][0]["status"] == "UNKNOWN" and "D" in report["unavailable_targets"]
    with pytest.raises(ValueError, match="histories"):
        execute("report", {**request, "evaluations": []}, tmp_path)


def test_explicit_native_xid_and_packaged_alias_share_retrieval_history():
    xid = "7A2F4C8D1701"
    class Catalog:
        def search_knowledge_catalog(self, query):
            return [{"xid": "xid-" + xid, "title": "traceability"}]

        def expand_knowledge(self, key):
            if key != "xid-" + xid:
                raise KeyError(key)
            return {"entry": {"version": 1, "content_hash": "e" * 64}, "content": "traceability"}
    rows, missing = knowledge_inputs(Catalog(), [
        {"id": "trace", "query": "traceability", "seed_xids": [xid], "required_when": "all"}])
    assert not missing and len(rows) == 1 and rows[0]["id"] == xid
    assert {r["route"] for r in rows[0]["retrieved_for"]} == {"explicit", "search"}


def test_conflicting_explicit_alias_and_search_result_refused():
    xid = "7A2F4C8D1701"
    class Catalog:
        def search_knowledge_catalog(self, query):
            return [{"xid": "xid-" + xid, "title": "traceability"}]

        def expand_knowledge(self, key):
            version = 1 if key == xid else 2
            return {"entry": {"version": version, "content_hash": str(version) * 64}, "content": str(version)}
    with pytest.raises(ValueError, match="conflicting Knowledge"):
        knowledge_inputs(Catalog(), [{"id": "N", "query": "traceability", "seed_xids": [xid], "required_when": "all"}])
