from copy import deepcopy
from pathlib import Path

import pytest

from xrefkit import evaluation_criteria as ec
from xrefkit.skill_definition import load_skill_definition


SOURCE = {"id": "source", "revision": "1", "sha256": "a" * 64}
PLAN = {"plan_id": "project", "revision": "1"}


def request():
    return {"work_item": "WI-1", "stage": "design", "artifact_type": "specification", "plan": PLAN,
            "requirements": [{"id": "visible", "statement": "Only visible rows may be exported.",
                              "source": SOURCE, "criterion_ids": ["G1"], "owner": "business owner"}],
            "existing_system": {"findings": [], "unresolved": []}}


def spec(views):
    return {"id": "CL", "revision": "1", "author": "designer", "target_id": "D", "generated_at": "2026-12-01T00:00:00Z",
            "methods": [{"id": v["key"], "viewpoint_ids": [v["id"]], "method": "compare rows",
                         "condition": v["condition"], "evidence_required": "row trace", "evaluator": "reviewer",
                         "method_source": SOURCE} for v in views["viewpoints"]]}


def submission(checklist, results=None):
    return {"target": {"id": "D", "revision": "1", "sha256": "d" * 64}, "target_author": "designer",
            "evaluator": "reviewer", "checklist_sha256": checklist["content_sha256"], "results": [] if results is None else results}


def criterion(*stages):
    return [{**PLAN, "criterion_id": "G1", "required_stages": list(stages)}]


def test_two_paths_and_versions_keep_all_support():
    r = request()
    row = r["requirements"][0]
    r["existing_system"]["findings"].append({**row, "classification": "establish", "source": {**SOURCE, "id": "caller"}})
    derived = ec.derive(r)
    view, = derived["viewpoints"]
    assert view["required"] and {s["route"] for s in view["sources"]} == ec.ROUTES
    assert derived["criteria_candidates"][0]["basis"][0]["owner"] == "business owner"
    r["existing_system"]["findings"] *= 2
    assert ec.derive(r) == derived
    r["requirements"][0]["source"] = {**SOURCE, "revision": "2", "sha256": "f" * 64}
    changed = ec.derive(r)
    assert changed["content_sha256"] != derived["content_sha256"]
    assert changed["viewpoints"][0]["id"] == view["id"]


def test_rule_selector_and_approved_criteria_do_not_become_an_approval():
    r = request()
    r["rules"] = [{**r["requirements"][0], "id": "dependency-check",
                   "when": {"stage": ["design"], "artifact_type": ["specification"], "dependencies": ["nightly-job"]}}]
    r["approved_criteria"] = [{**r["requirements"][0], "id": "G2", "required": False}]
    r["dependencies"] = ["nightly-job"]
    result = ec.derive(r)
    assert len(result["viewpoints"]) == 3
    assert all(v["required"] for v in result["viewpoints"])
    assert all(c["decision"] == "candidate" for c in result["criteria_candidates"])
    r["stage"] = "implementation"
    assert len(ec.derive(r)["viewpoints"]) == 2
    r["stage"] = "design"
    del r["dependencies"]
    assert any("dependencies" in g for g in ec.derive(r)["unresolved"])


def test_skill_and_engineering_sources_reuse_original_checks_and_keep_knowledge_gaps():
    r = request()
    r["skill_definition"] = load_skill_definition(Path(__file__).parents[1] / "skills/design_flow/SKILL.v1.md")
    r["engineering"] = {"prepared": {"decision_context": {"category": "api_integration", "external_side_effects": "yes",
                                                          "state_management": "no", "concurrency": "no"},
                                    "context": {"references": {}}}, "resolution": {"required": []}}
    derived = ec.derive(r)
    keys = {v["key"] for v in derived["viewpoints"]}
    assert "GDC-04" in keys
    assert any("/" in k for k in keys)
    assert len(derived["criteria_candidates"]) == 1
    assert derived["unresolved"]


def test_knowledge_provenance_and_semantic_links_cannot_replace_required_check():
    r = request()
    r["knowledge"] = [{"xid": "ABC", "revision": "1", "sha256": "e" * 64, "reason": "export scope",
                       "retrieval": "search", "route": "existing_system", "classification": "preserve",
                       "applicability": "unresolved", "statement": "preserve permissions"}]
    r["inferences"] = [{"id": "job", "statement": "Check job identity", "source": SOURCE, "route": "existing_system",
                        "classification": "side_effect", "required": True}]
    initial = ec.derive(r)
    vid = {v["key"]: v["id"] for v in initial["viewpoints"]}
    r["relations"] = [{"from_id": vid["job"], "to_id": vid["visible"], "kind": "possible_inclusion", "reason": "shared query"}]
    updated = ec.derive(r)
    assert initial["viewpoints"] == updated["viewpoints"]
    assert [v["key"] for v in updated["viewpoints"] if v["required"]] == ["visible"]
    assert "ABC: export scope" in updated["unresolved"]
    s = spec(updated)
    s["methods"] = [m for m in s["methods"] if m["id"] != "visible"]
    cl = ec.build_checklist(updated, s)
    assert any("verification method missing" in gap for gap in cl["unresolved"])


def test_checklist_revisions_require_reason_and_preserve_required_conditions():
    r = request()
    d = ec.derive(r)
    s = spec(d)
    s["draft_started_at"] = s["generated_at"]
    with pytest.raises(ValueError, match="late"):
        ec.build_checklist(d, s)
    s["late_reason"] = "historical import"
    old = ec.build_checklist(d, s)
    assert old["items"][0]["method_source"] == SOURCE
    newer = {**s, "revision": "2", "generated_at": "2026-12-02T00:00:00Z", "addition_reason": "new job"}
    saved = ec.build_checklist(d, newer, old)
    assert saved["previous_sha256"] == old["content_sha256"]
    weakened = deepcopy(newer)
    weakened["methods"][0]["condition"] = "weekdays only"
    with pytest.raises(ValueError, match="removed or changed"):
        ec.build_checklist(d, weakened, old)
    r["requirements"].clear()
    with pytest.raises(ValueError, match="removed or relaxed"):
        ec.build_checklist(ec.derive(r), {**newer, "methods": []}, old)


def test_evidence_identity_independence_and_stage_coverage():
    d = ec.derive(request())
    cl = ec.build_checklist(d, spec(d))
    proof = {"path": "review/rows.log", "sha256": "c" * 64}
    result = {"check_id": "visible", "status": "PASS", "reason": "row sets agree", "evidence": [proof]}
    called = []
    s = submission(cl, [result])
    evaluated = ec.evaluate(cl, s, lambda path, sha: called.append((path, sha)))
    assert called == [(proof["path"], proof["sha256"])]
    assert ec.summarize(criterion("design"), [evaluated])["rows"][0]["status"] == "PASS"
    assert ec.summarize(criterion("design", "implementation"), [evaluated])["rows"][0]["status"] == "UNKNOWN"
    assert ec.summarize(criterion("design"), [ec.evaluate(cl, submission(cl))])["rows"][0]["status"] == "UNKNOWN"
    for invalid in [{**s, "target_author": "reviewer"}, {**s, "checklist_sha256": "0" * 64},
                    {**s, "target": {**s["target"], "id": "other"}},
                    {**s, "results": [{**result, "evidence": []}]}]:
        with pytest.raises(ValueError):
            ec.evaluate(cl, invalid)
    changed = deepcopy(evaluated)
    changed["target"]["revision"] = "2"
    with pytest.raises(ValueError, match="changed contents"):
        ec.summarize(criterion("design"), [changed])


def test_indirect_technical_failure_affects_stakeholder_criterion():
    r = request()
    r["existing_system"]["findings"] = [{"id": "job", "statement": "preserve service identity", "source": SOURCE}]
    d = ec.derive(r)
    cl = ec.build_checklist(d, spec(d))
    result = {"check_id": "job", "status": "FAIL", "reason": "job reads all rows", "evidence": [{"path": "job.log", "sha256": "e" * 64}],
              "affected_criterion_ids": ["G1"], "impact_reason": "job exports rows outside the user's scope"}
    e = ec.evaluate(cl, submission(cl, [result]))
    assert ec.summarize(criterion("design"), [e])["rows"][0]["status"] == "FAIL"


def test_rejected_evidence_and_missing_per_viewpoint_observations_cannot_pass():
    r = request()
    r["requirements"].append({**r["requirements"][0], "id": "other", "quote": "observed text", "reason": "lookup"})
    d = ec.derive(r)
    source, = next(v["sources"] for v in d["viewpoints"] if v["key"] == "other")
    assert source["quote"] == "observed text" and source["reason"] == "lookup"
    s = spec(d)
    s["methods"] = [{**s["methods"][0], "id": "shared", "viewpoint_ids": [v["id"] for v in d["viewpoints"]]}]
    cl = ec.build_checklist(d, s)
    result = {"check_id": "shared", "status": "PASS", "reason": "compared rows",
              "evidence": [{"path": "review", "sha256": "b" * 64}]}
    with pytest.raises(ValueError, match="content mismatch"):
        ec.evaluate(cl, submission(cl, [result]), lambda path, sha: False)
    with pytest.raises(ValueError, match="per-viewpoint coverage"):
        ec.evaluate(cl, submission(cl, [result]))
    result["coverage"] = [{"viewpoint_id": v["id"], "evidence": result["evidence"], "reason": v["statement"]}
                          for v in d["viewpoints"]]
    assert ec.evaluate(cl, submission(cl, [result]))["results"][0]["coverage"]


def test_reviewer_coverage_multiple_targets_and_independent_reviewers():
    req = request()
    row = dict(req["requirements"][0], id="role")
    req["rules"] = [dict(row, when={"targets": [scope]}) for scope in ("nightly", "screen")]
    req["targets"] = ["screen", "nightly"]
    derivation = ec.derive(req)
    assert len({v["id"] for v in derivation["viewpoints"] if v["key"] == "role"}) == 2
    req.pop("rules")
    req["requirements"].append(dict(row, id="second"))
    derivation = ec.derive(req)
    specification = spec(derivation)
    specification["methods"][1]["evaluator"] = "reviewer2"
    checklist = ec.build_checklist(derivation, specification)
    checks = specification["methods"]
    def record(check):
        return {"check_id": check["id"], "status": "PASS", "reason": "compared",
                "evidence": [{"path": "proof", "sha256": "a" * 64}]}
    first = ec.evaluate(checklist, submission(checklist, [record(checks[0])]))
    second = ec.evaluate(checklist, {**submission(checklist, [record(checks[1])]), "evaluator": "reviewer2"},
                         prior=first)
    assert {r["evaluator"] for r in second["results"]} == {"reviewer", "reviewer2"}
    criteria = criterion("design")
    criteria[0]["required_targets"] = [{"stage": "design", "target_id": "D"}]
    assert ec.summarize(criteria, [second])["rows"][0]["status"] == "PASS"
    criteria[0]["required_targets"].append({"stage": "design", "target_id": "another"})
    assert ec.summarize(criteria, [second])["rows"][0]["status"] == "UNKNOWN"


def test_raw_requirement_creates_a_linkable_candidate_without_inventing_authority():
    r = request()
    row = r["requirements"][0]
    del row["criterion_ids"], row["owner"]
    first = ec.derive(r)
    candidate, = first["criteria_candidates"]
    assert candidate["criterion_ids"][0].startswith("CR-")
    assert candidate["requirement_id"] == row["id"] and "owner" in candidate["needs_confirmation"]
    assert candidate["criterion_ids"] == first["viewpoints"][0]["criterion_ids"]
    r["stage"] = "implementation"
    assert ec.derive(r)["criteria_candidates"][0]["criterion_ids"] == candidate["criterion_ids"]
