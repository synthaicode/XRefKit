"""Synthetic cross-package example: reuse sources and read a conditional next cycle.

This adapter is an example, not a required project format, location or authority
implementation. It reads existing Markdown sections and versioned JSON records.
All choices, owners, dates, prices and observations below are synthetic test data.
"""
from copy import deepcopy
import json
from pathlib import Path

from xrefkit_skills_brownfield import package_root
from xrefkit_skills_brownfield.understanding import analyze_understanding, render_report
from xrefkit_skills_project_management.cycle import option_digest, prepare_next_cycle
from xrefkit_skills_project_management.schedule import assess_impact, calculate, compare_plans


HERE = Path(__file__).resolve().parent


def _section(path, heading):
    text = path.read_text(encoding="utf-8")
    marker = "## " + heading + "\n"
    if marker not in text:
        raise KeyError(f"missing section {heading}")
    return text.split(marker, 1)[1].split("\n## ", 1)[0].strip()


def fixture():
    """Return a cycle, a caller-owned source store and actual BF/CPM observations."""
    before = json.loads((package_root()/"examples/understanding-r001.json").read_text(encoding="utf-8"))
    before.update(project_id="external-ocr", recorded_at="2026-11-20T09:00:00+09:00")
    before["requirements"][0].update(text="Retain local search and image viewing", reason="Existing scope", affected_task_ids=["adapter"])
    before["confirmations"][0].update(text="Confirm connection and usage evidence", affected_task_ids=["adapter"])
    before["approach"][0].update(text="Compare internal and external OCR options", affected_task_ids=["adapter"])
    before["knowledge_requirements"] = []
    after = deepcopy(before)
    after.update(revision=2, reason="External OCR is a proposed option")
    after["requirements"][0].update(text="Retain local search/view and consider external OCR", reason="Option discussion r3", evidence_refs=["option-notes.md@r3#Connection checks"])
    after["knowledge_requirements"] = [{
        "id":"connection-evidence", "requirement_xids":["ABCDEF123456"],
        "question":"Can the external connection preserve required behavior?",
        "query":"connection authentication timeout retry data consistency",
        "needed_for":"OCR option decision", "status":"open", "knowledge_refs":[],
        "evidence_refs":["option-notes.md@r3#Connection checks"], "decision_refs":[],
        "owner":"technical-owner", "reason":"Connection evidence is incomplete",
        "method":"Verify authentication, timeout, retry and data consistency",
        "expected_evidence":"Recorded connection checks and retained-function regression",
        "decision_ref":"synthetic-choice@r1", "resolution_point":"before scope commitment",
    }]
    analysis = analyze_understanding(after, before)

    def task(identity, duration, dependencies=(), xid="ABCDEF123456"):
        return {"id":identity,"label":identity,"duration":duration,
                "depends_on":[{"task":p,"type":"FS","lag":0} for p in dependencies],
                "requirement_xids":[xid],"evidence_refs":[],"decision_refs":[],
                "hold_refs":[],"work_ref":"existing-wbs/"+identity}

    baseline = {"schema_version":1,"plan_id":"external-ocr","kind":"execution",
                "start":"2026-11-23","calendar":{"working_weekdays":[0,1,2,3,4],"holidays":[]},
                "rules_ref":"existing-rules@r2", "tasks":[task("adapter",2),task("verify",1,["adapter"],"111111111111")]}
    proposed = deepcopy(baseline)
    proposed["tasks"][1]["duration"] = 4  # Explicit illustrative estimate, not inferred from prose.
    proposed["tasks"][1]["evidence_refs"] = ["option-notes.md@r3#Connection checks"]
    snapshot = {"as_of":"2026-11-24","tasks":{
        "adapter":{"actual_start":"2026-11-23","actual_finish":None,"remaining":1,"evidence_refs":["actual-ledger@r1#adapter"]},
        "verify":{"actual_start":None,"actual_finish":None,"remaining":4,"evidence_refs":["estimate@r3#connection-checks"]},
    }}
    impact = assess_impact(baseline, analysis["notification"])
    comparison = compare_plans(baseline, proposed)

    refs, store = {}, {}
    def source(identity, artifact, revision, section, authority, content, mode="exact", conditions=()):
        refs[identity] = {"artifact":artifact,"revision":revision,"section":section,
                          "authority":authority,"selection":{"mode":mode,"conditions":list(conditions)},
                          "resolver":"existing-record-owner"}
        store[identity] = {"artifact":artifact,"revision":revision,"section":section,"authority":authority,
                           "current_revision":revision,"condition_results":{c:"met" for c in conditions},
                           "content":deepcopy(content)}

    for identity, heading in (("scope","Scope"),("roles","Roles"),("quality","Quality"),("risks","Risks, issues and changes")):
        source(identity,"project-records.md","r7",heading,"project-record-owner",_section(HERE/"project-records.md",heading))
    for identity, heading in (("connection","Connection checks"),("cost","Cost evidence"),("promise","External promise discussion")):
        source(identity,"option-notes.md","r3",heading,"option-record-owner",_section(HERE/"option-notes.md",heading))
    source("baseline","existing-schedule-record","r1","baseline","plan-owner",{"plan":baseline,"snapshot":None})
    source("proposed","existing-schedule-record","r2","option-external","plan-owner",{"plan":proposed,"snapshot":None},"current",["estimate-scope-current"])
    source("actual","existing-progress-record","r1","actual-and-remaining","contributor-owner",snapshot)
    source("forecast","existing-progress-record","r1","forecast","plan-owner",calculate(proposed,snapshot))
    source("brownfield","existing-investigation-record","r2","three-section-result","technical-owner",analysis)
    source("choice","existing-decision-record","r1","choice","PM",{
        "cycle_id":"ocr-options","cycle_revision":1,"status":"adopted","option_id":"external",
        "actor":"synthetic-PM","authority_ref":"roles","conditions":[
            {"id":"connection-evidence","status":"unknown","evidence_refs":["connection","quality"],
             "resolver":"technical-owner","next_action":"Return connection results to scope and schedule review"},
            {"id":"usage-cost","status":"unknown","evidence_refs":["cost"],
             "resolver":"PM","next_action":"Obtain usage estimate before scope commitment"},
        ]})
    mappings = {"scope_difference":["scope","brownfield"],"schedule":["baseline","proposed","actual","forecast"],
                "cost":["cost"],"roles":["roles"],"quality":["quality","connection"],
                "external_commitments":["promise"],"risks_issues_changes":["risks","brownfield"]}
    areas = {area:{"applicability":{"status":"applicable","reason":"Relevant to this synthetic external-service option"},
                  "source_refs":ids,"unknowns":[]} for area,ids in mappings.items()}
    areas["cost"]["unknowns"] = [{"question":"Usage-dependent cost has no volume evidence","resolver":"PM",
                                     "next_action":"Obtain usage estimate; retain unknown meanwhile"}]
    cycle = {"schema":"project_management.decision_cycle/v1","cycle_id":"ocr-options","revision":1,
             "sources":refs,"areas":areas,"options":[
                 {"id":"internal","label":"Keep implementation local","retained_functionality":["scope"],
                  "added_connection_checks":[],"cost_basis":["cost"],"schedule_effects":["baseline"],
                  "evidence_refs":["quality"],"decision_refs":[]},
                 {"id":"external","label":"External OCR with retained local functions","retained_functionality":["scope"],
                  "added_connection_checks":["connection"],"cost_basis":["cost"],"schedule_effects":["baseline","proposed","forecast"],
                  "evidence_refs":["brownfield","quality"],"decision_refs":[],
                  "schedule_comparison":{"before_ref":"baseline","after_ref":"proposed"}},
             ],"choice_ref":"choice"}
    # Capture the selected option at synthetic choice-recording time, not during
    # resolution; changing the proposal in place must invalidate this choice.
    store["choice"]["content"]["option_digest"] = option_digest(cycle,"external")
    return cycle, store, {"before":before,"after":after,"analysis":analysis,"impact":impact,
                          "baseline":baseline,"proposed":proposed,"snapshot":snapshot,"comparison":comparison,
                          "brownfield_report":render_report(analysis)}


def resolver_for(store):
    """Example provider adapter: exact record lookup; not an authority verifier."""
    def resolve(ref):
        matches = [record for record in store.values() if
                   all(record[k] == ref[k] for k in ("artifact","revision","section"))]
        if len(matches) != 1:
            raise LookupError("source record absent or ambiguous")
        return deepcopy(matches[0])
    return resolve


def run_example():
    cycle, store, observations = fixture()
    result = prepare_next_cycle(cycle, resolver_for(store))
    return {"synthetic":True,"brownfield_report":observations["brownfield_report"],
            "impact":observations["impact"],"comparison":observations["comparison"],"next_cycle":result}


if __name__ == "__main__":
    print(json.dumps(run_example(), ensure_ascii=False, indent=2))
