"""Exercise installed PM and Brownfield together without launching analysis hosts."""
import json
import subprocess
from importlib.metadata import version
from unittest.mock import Mock

import pytest
from packaging.version import Version


@pytest.fixture(autouse=True)
def installed_candidates(monkeypatch):
    for name in ("xrefkit-skills-project-management", "xrefkit-skills-brownfield"):
        assert Version(version(name)).public == "0.8.0"
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("unexpected external host"))


def analyze(task):
    assert task["stage"] == "extract_domain_agreements"
    source, = task["sources"]
    return {"agreements": [{
        "key": "baseline", "decision": "Retain baseline", "condition": "Progress update",
        "rule": source["text"], "stakeholder": None, "basis": "agreed",
        "evidence": [{"source": source["id"], "quote": source["text"]}],
    }]}


def test_command_delegation(tmp_path, monkeypatch, capsys):
    from xrefkit_skills_brownfield import agreement_cli
    from xrefkit_skills_project_management import process

    direct = agreement_cli.main
    delegated = Mock(wraps=direct)
    monkeypatch.setattr(agreement_cli, "main", delegated)
    bf_host = Mock(side_effect=lambda cmd, task: analyze(task))
    pm_host = Mock(side_effect=lambda cmd, task: analyze(task))
    monkeypatch.setattr(agreement_cli, "_command_runner", bf_host)
    monkeypatch.setattr(process, "_command_runner", pm_host)

    def invoke(main, argv):
        try:
            status = main(argv)
        except SystemExit as exc:
            status = exc.code
        streams = capsys.readouterr()
        return status, json.loads(streams.out) if streams.out else None, streams.err

    def compare(command, args, *, project=True, expected=0):
        def argv(root):
            return [command, *([str(tmp_path / root)] if project else []), *args]
        result = invoke(direct, argv("direct"))
        delegated.reset_mock()
        assert invoke(process.main, argv("delegated")) == result
        delegated.assert_called_once()
        status, data, error = result
        assert status == expected
        if expected:
            assert error and data is None
        else:
            assert data is not None and not error
        return data

    rule = tmp_path / "policy.md"
    rule.write_text("Keep the approved baseline.")
    request = compare("inspect-artifacts", ["--rule", str(rule)], project=False)
    record = tmp_path / "sources.json"
    record.write_text(json.dumps(request), encoding="utf-8")
    domain = ["--domain", "schedule"]
    ref, = compare("extract-agreements", [str(record), *domain, "--host", "offline"])
    bf_host.assert_called_once()
    pm_host.assert_called_once()
    assert bf_host.call_args == pm_host.call_args
    assert pm_host.call_args.args[0] == ["offline"]
    summary, = compare("list-agreements", domain)
    assert summary["content_hash"] == ref["content_hash"]
    point = compare("show-agreement", [ref["xid"], ref["content_hash"], *domain])
    assert point["rule"] == rule.read_text()
    compare("show-agreement", [ref["xid"], "0" * 64, *domain], expected=2)


def test_codex_transport_stays_in_pm(tmp_path, monkeypatch, capsys):
    from xrefkit_skills_brownfield import domain_agreements
    from xrefkit_skills_project_management import confirmation_interpreter, process

    source = {"id": "policy", "location": "section 1", "revision": "r1",
              "text": "Keep the approved baseline.", "kind": "rule"}
    request = {"sources": [source]}
    record = tmp_path / "sources.json"
    record.write_text(json.dumps(request), encoding="utf-8")
    transport = Mock(return_value=analyze({**request, "stage": "extract_domain_agreements"}))
    monkeypatch.setattr(confirmation_interpreter, "run_json_prompt", transport)
    assert process.main(["extract-agreements", str(tmp_path), str(record),
                         "--domain", "schedule", "--codex"]) == 0
    transport.assert_called_once()
    assert source["text"] in transport.call_args.args[0]
    assert transport.call_args.kwargs["schema"] == domain_agreements.response_schema()
    ref, = json.loads(capsys.readouterr().out)
    assert domain_agreements.read_agreement(tmp_path, "schedule", ref)["rule"] == source["text"]


def test_receiver_uses_exact_agreed_revisions_and_rejects_unsuitable_selections(
        tmp_path, monkeypatch):
    from xrefkit_skills_brownfield import domain_agreements
    from xrefkit_skills_project_management.agreement_handoff import prepare

    read = Mock(wraps=domain_agreements.read_agreement)
    monkeypatch.setattr(domain_agreements, "read_agreement", read)

    def extract(kind, basis, quote):
        source = {"id": "policy", "location": "section 1", "revision": "r1",
                  "text": quote, "kind": kind}
        point = {"key": "baseline", "decision": "Retain baseline", "condition": "Progress update",
                 "rule": quote, "stakeholder": None, "basis": basis,
                 "evidence": [{"source": "policy", "quote": quote}]}
        return domain_agreements.extract_agreements(tmp_path, "schedule", {"sources": [source]},
                                  lambda request: {"agreements": [point]})[0]

    agreed = extract("rule", "agreed", "Keep the approved baseline.")
    inferred = extract("artifact", "inferred", "The example has a baseline field.")
    read.reset_mock()
    packet = prepare(tmp_path, "schedule", [agreed])
    read.assert_called_once_with(tmp_path, "schedule", agreed)
    assert packet["entries"][0]["content_hash"] == agreed["content_hash"]
    assert packet["agreements"][0]["evidence"][0]["quote"] == "Keep the approved baseline."
    for domain, refs in (("other", [agreed]), ("schedule", [inferred]),
                         ("schedule", [agreed, agreed]), ("schedule", []),
                         ("schedule", [{**agreed, "content_hash": "0" * 64}])):
        with pytest.raises(ValueError):
            prepare(tmp_path, domain, refs)

    path = tmp_path / ".xrefkit/knowledge-edits" / f"{agreed['xid']}-{agreed['content_hash']}.md"
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(ValueError, match="mismatch"):
        prepare(tmp_path, "schedule", [agreed])
