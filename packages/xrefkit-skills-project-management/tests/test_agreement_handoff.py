import pytest

from xrefkit_skills_project_management.agreement_handoff import prepare
from xrefkit_skills_project_management.domain_agreements import extract_agreements


def test_receiver_uses_exact_agreed_revisions_and_rejects_unsuitable_selections(tmp_path):
    def extract(kind, basis, quote):
        source = {"id": "policy", "location": "section 1", "revision": "r1",
                  "text": quote, "kind": kind}
        point = {"key": "baseline", "decision": "Retain baseline", "condition": "Progress update",
                 "rule": quote, "stakeholder": None, "basis": basis,
                 "evidence": [{"source": "policy", "quote": quote}]}
        return extract_agreements(tmp_path, "schedule", {"sources": [source]},
                                  lambda request: {"agreements": [point]})[0]

    agreed = extract("rule", "agreed", "Keep the approved baseline.")
    inferred = extract("artifact", "inferred", "The example has a baseline field.")
    packet = prepare(tmp_path, "schedule", [agreed])
    assert packet["entries"][0]["content_hash"] == agreed["content_hash"]
    assert packet["agreements"][0]["evidence"][0]["quote"] == "Keep the approved baseline."
    for domain, refs in (("other", [agreed]), ("schedule", [inferred]),
                         ("schedule", [agreed, agreed]), ("schedule", []),
                         ("schedule", [{**agreed, "content_hash": "0" * 64}])):
        with pytest.raises(ValueError):
            prepare(tmp_path, domain, refs)
