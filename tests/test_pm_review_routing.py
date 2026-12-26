"""Offline PM review routing contracts. All authority records are simulated."""

import json
import os
import re
import sqlite3
from contextlib import closing
from copy import deepcopy
from unittest.mock import Mock

import pytest

from tools import pm_review_routing as routing
from tools.pm_review_oracle import assess
from xrefkit import knowledge_ports


CONTEXT = dict(project="P", domain="intake", target_version="v1", rules_rev="r1",
               condition="uncertain_open_24h", signal="policy_limit", evidence="replay/17",
               facts="24時間経過しても受付は未確定で受領記録は0件", impact="受付が遅れる",
               evaluated_at=100)
ROUTES = {
    "policy_limit": ("requirements", "requirements_owner", "escalated"),
    "provider_gap": ("guarantee", "design_owner", "escalated"),
    "trace_gap": ("behavior", "tester", "routed"),
    "execution_error": ("environment", "runtime", "routed"),
    "rule_gap": ("criteria", "test_designer", "routed"),
}
HUMAN = ("policy_limit", "provider_gap")
BAD_TIMES = (True, 0, -1, 100.5, "100")
DECISION = "受付を継続し担当者に通知する"


def oracle(kind, inputs, expected, observed):
    return dict(assess(kind, inputs, expected, observed), kind=kind, inputs=inputs,
                expected=expected, observed=observed)


def phase(state="uncertain", expected="open", removed=False):
    return oracle("A", {"phase": state}, expected,
                  dict(decision="open", removed=removed, receipts=0))


def checked(row, ctx, store=None):
    before = deepcopy((row, ctx))
    result = routing.route(row, ctx, store=store)
    assert (row, ctx) == before
    assert json.loads(json.dumps(result, allow_nan=False)) == result
    assert result["verdict"] == row["verdict"]
    return result


def fresh(ticket, signal="policy_limit"):
    assert ticket["verdict"] == "unresolved"
    assert (ticket["cause"], ticket["owner"], ticket["status"]) == ROUTES[signal]
    assert not ticket.get("knowledge")
    assert DECISION not in json.dumps(ticket, ensure_ascii=False)
    if signal in HUMAN:
        assert ticket["question"].strip()


def receipt(ticket, rid="R"):
    return dict(receipt_id=rid, actor="佐藤", role=ticket["owner"], human=True,
                approved=True, revoked=False, scope=deepcopy(ticket["scope"]),
                decision=DECISION, rationale="処理の重複を防ぐ", evidence="minutes/42",
                review_if=ticket["review_if"], expires_at=110)


def records(path):
    if not path.exists():
        return []
    with closing(sqlite3.connect(path)) as db:
        return sorted(line for line in db.iterdump() if line.startswith("INSERT"))


@pytest.fixture
def path(tmp_path):
    return tmp_path / "review.sqlite"


def seed(path, ctx=CONTEXT, row=None):
    ticket = checked(row or phase(), ctx)
    authority = Mock(return_value=receipt(ticket))
    store = routing.KnowledgeStore(path, authority)
    saved = store.save(ticket, "R")
    return store, authority, ticket, saved


@pytest.mark.parametrize("expected,removed,comparison", [
    ("open", False, "agree"), ("accepted", False, "overstrict"),
    ("open", True, "understrict"), ("?", True, "unresolved"),
])
def test_settled_verdict_wins(path, expected, removed, comparison):
    store, authority, _, _ = seed(path)
    row = phase("pending", expected, removed)
    assert row["comparison"] == comparison
    before = records(path)
    for dependency in (None, store, store):
        result = checked(row, CONTEXT, dependency)
        assert result["status"] == "unchanged"
        assert result == checked(row, CONTEXT, dependency)
        if dependency is store:
            authority.side_effect = OSError("offline")
    assert records(path) == before


@pytest.mark.parametrize("signal", ROUTES)
@pytest.mark.parametrize("code", ["uncertain_phase", "outside_contract"])
def test_signal_matrix(signal, code):
    row = dict(phase(), reasons=[code])
    ctx = dict(CONTEXT, signal=signal)
    ticket = checked(row, ctx)
    fresh(ticket, signal)
    assert isinstance(ticket["scope"], dict)
    for key in ("reason", "action", "recommendation", "review_if"):
        assert ticket[key].strip()
    assert "question" in ticket
    assert ctx["impact"] in ticket["impact"]
    assert ctx["evidence"] in ticket["evidence"]
    text = " ".join(ticket[k] for k in ("reason", "action", "recommendation"))
    assert re.search("[ぁ-んァ-ン一-龯]", text)
    minimal = {k: v for k, v in row.items() if k not in ("inputs", "observed", "expected")}
    forged = dict(row, name="delivery_race", ai_route="runtime", expected="approve",
                  inputs={"signal": "execution_error"}, observed={"owner": "runtime"})
    for other in (minimal, forged):
        result = checked(other, ctx)
        fresh(result, signal)
        assert result["scope"] == ticket["scope"]


def test_reader_can_distinguish_missing_policy_and_provider_commitment():
    policy, provider = [checked(phase(), dict(CONTEXT, signal=s)) for s in HUMAN]
    assert policy["question"] != provider["question"]
    for ticket in (policy, provider):
        assert re.search("[ぁ-んァ-ン一-龯]", ticket["question"])
        assert CONTEXT["facts"] in reader_text(ticket)
    changed = dict(CONTEXT, facts="受付番号18は24時間未確定で受領記録は0件")
    assert changed["facts"] in reader_text(checked(phase(), changed))


def reader_text(ticket):
    return " ".join(ticket[k] for k in ("reason", "question", "recommendation", "action", "impact"))


def test_specific_oracle_reasons_override_competing_signal():
    storage = oracle("C", dict(key="k", requested="\ud800", prior=None),
                     "reject", dict(success=False, stored=None))
    delivery = oracle("B", dict(delivered=False, contract="dedup"),
                      "pending", dict(done=False, deliveries=1))
    fresh(checked(storage, dict(CONTEXT, signal="trace_gap")), "policy_limit")
    fresh(checked(delivery, CONTEXT), "trace_gap")


@pytest.mark.parametrize("reasons", [
    None, [], ["uncertain_phase", "delivery_race"], ["invalid_utf8_input"],
    ["delivery_race"], ["unknown_expectation"], ["invalid_phase_evidence"],
    ["uncertain_phase_extra"], ["outside_contract "], ["unknown"],
])
def test_untrusted_reason(path, reasons):
    store, *_ = seed(path)
    row = dict(phase(), name="uncertain_phase", ai_route="requirements")
    if reasons is None:
        del row["reasons"]
    else:
        row["reasons"] = reasons
    fresh(checked(row, CONTEXT, store), "rule_gap")


@pytest.mark.parametrize("signal", ["policy_limit_extra", "unknown", "policy_limit "])
def test_unknown_signal_cannot_be_supplied_by_row(path, signal):
    store, *_ = seed(path)
    row = dict(phase(), signal="policy_limit", ai_route="requirements")
    fresh(checked(row, dict(CONTEXT, signal=signal), store), "rule_gap")


@pytest.mark.parametrize("signal", HUMAN)
def test_durable_exact_reuse(path, signal):
    ctx = dict(CONTEXT, signal=signal)
    store, authority, ticket, saved = seed(path, ctx)
    identity = {k: saved[k] for k in ("xid", "revision")}
    assert all(identity.values())
    before = records(path)
    assert before
    reopened = routing.KnowledgeStore(path, authority)
    for db in (store, reopened):
        assert db.save(ticket, "R").items() >= identity.items()
    again = dict(ctx, evaluated_at=109, evidence="replay/18", facts="案件18は24時間未確定、受領0件")
    env = dict(os.environ)
    config = {k: deepcopy(v) for k, v in vars(routing).items()
              if k.isupper() and isinstance(v, (list, dict, set))}
    previous = None
    for _ in range(2):
        authority.reset_mock()
        result = checked(phase(), again, reopened)
        if previous is not None:
            assert result == previous
        previous = deepcopy(result)
        assert authority.called
        assert result["status"] == "reused"
        assert result["scope"] == ticket["scope"]
        assert again["evidence"] in result["evidence"]
        assert not result.get("question")
        assert DECISION in result["action"]
        for key in ("actor", "decision", "rationale", "evidence", "review_if"):
            assert result["knowledge"][key] == receipt(ticket)[key]
        assert result["knowledge"].items() >= identity.items()
    assert records(path) == before
    assert dict(os.environ) == env
    assert all(getattr(routing, k) == v for k, v in config.items())
    fresh(checked(phase(), ctx, routing.KnowledgeStore(path.with_name("other.db"), authority)), signal)


@pytest.mark.parametrize("field", ["project", "domain", "target_version", "rules_rev",
                                   "condition", "signal", "kind", "reason"])
def test_scope_boundary(path, field):
    row = dict(phase(), reasons=["outside_contract"])
    store, _, ticket, _ = seed(path, row=row)
    ctx = CONTEXT.copy()
    if field == "kind":
        row["kind"] = "B"
    elif field == "reason":
        row = phase()
    else:
        ctx[field] = "provider_gap" if field == "signal" else ctx[field] + "2"
    result = checked(row, ctx, store)
    fresh(result, ctx["signal"])
    assert result["scope"] != ticket["scope"]


def rejected(path, store, ticket, rid="R"):
    before = records(path)
    with pytest.raises(ValueError):
        store.save(ticket, rid)
    assert records(path) == before


@pytest.mark.parametrize("field", CONTEXT)
def test_incomplete_context(path, field):
    store, authority, good, _ = seed(path)
    for value in (None, " ", 42 if field != "evaluated_at" else False):
        ctx = dict(CONTEXT, **{field: value})
        if value is None:
            del ctx[field]
        authority.return_value = receipt(good)
        ticket = checked(phase(), ctx, store)
        assert ticket["status"] != "reused"
        if field in ("signal", "evidence"):
            fresh(ticket, "rule_gap")
        authority.return_value = receipt(ticket, "S")
        rejected(path, store, ticket, "S")


@pytest.mark.parametrize("value", BAD_TIMES)
def test_invalid_clock(path, value):
    store, authority, _, _ = seed(path)
    ctx = dict(CONTEXT, evaluated_at=value)
    ticket = checked(phase(), ctx, store)
    assert ticket["status"] != "reused"
    authority.return_value = receipt(ticket, "S")
    rejected(path, store, ticket, "S")


def test_only_genuine_escalations_can_be_saved(path):
    store, authority, ticket, _ = seed(path)
    routed = checked(phase(), dict(CONTEXT, signal="trace_gap"))
    for bad in (checked(phase("pending"), CONTEXT), routed, checked(phase(), CONTEXT, store),
                dict(routed, status="escalated", owner="requirements_owner"),
                dict(ticket, owner="design_owner"), dict(ticket, cause="guarantee"),
                dict(ticket, scope={}), dict(ticket, verdict="pass")):
        authority.return_value = receipt({**ticket, **bad}, "S")
        rejected(path, store, bad, "S")


@pytest.mark.parametrize("field", list(receipt(dict(owner="", scope={}, review_if=""))))
def test_required_receipt_fields(path, field):
    ticket = checked(phase(), CONTEXT)
    authority = Mock()
    store = routing.KnowledgeStore(path, authority)
    for value in (None, " "):
        bad = receipt(ticket)
        if value is None:
            del bad[field]
        else:
            bad[field] = value
        authority.return_value = bad
        rejected(path, store, ticket)


@pytest.mark.parametrize("patch", [
    None, dict(receipt_id="S"), dict(role="design_owner"), dict(role="AI", human=False),
    dict(scope={}), dict(approved=False), dict(human=False), dict(revoked=True),
    dict(human=1), dict(approved=1), dict(revoked=0),
    *(dict(expires_at=t) for t in (*BAD_TIMES, 99, 100)),
])
def test_reject_invalid_authority(path, patch):
    ticket = checked(phase(), CONTEXT)
    record = None if patch is None else {**receipt(ticket), **patch}
    store = routing.KnowledgeStore(path, Mock(return_value=record))
    rejected(path, store, ticket)


def test_review_text_is_exact(path):
    ticket = checked(phase(), CONTEXT)
    record = receipt(ticket)
    record["review_if"] += " "
    rejected(path, routing.KnowledgeStore(path, Mock(return_value=record)), ticket)


@pytest.mark.parametrize("change", [
    "withdraw", "error", "receipt_id", "actor", "role", "human", "approved", "revoked",
    "scope", "decision", "rationale", "evidence", "review_if", "expires_at", 110, 111,
])
def test_revalidate_each_lookup(path, change):
    store, authority, ticket, _ = seed(path)
    assert checked(phase(), CONTEXT, store)["status"] == "reused"
    ctx = CONTEXT.copy()
    record = receipt(ticket)
    authority.return_value = record
    if isinstance(change, int):
        ctx["evaluated_at"] = change
    elif change == "withdraw":
        authority.return_value = None
    elif change == "error":
        authority.side_effect = OSError("offline")
    else:
        value = record[change]
        if isinstance(value, str):
            record[change] += "変更"
        elif isinstance(value, bool):
            record[change] = not value
        else:
            record[change] = 120 if change == "expires_at" else {}
    fresh(checked(phase(), ctx, store))


@pytest.mark.parametrize("order", ["RS", "SR"])
def test_conflict_has_no_winner(path, order):
    ticket = checked(phase(), CONTEXT)
    decisions = {rid: receipt(ticket, rid) for rid in order}
    decisions["S"]["decision"] = "受付を停止して照会する"
    store = routing.KnowledgeStore(path, decisions.get)
    for rid in order:
        store.save(ticket, rid)
    result = checked(phase(), CONTEXT, store)
    fresh(result)
    assert decisions["S"]["decision"] not in json.dumps(result, ensure_ascii=False)


def test_identity_and_validity_ports(path, monkeypatch):
    generated = []

    def observe_xid(*args, **kwargs):
        xid = original_xid(*args, **kwargs)
        generated.append(xid)
        return xid

    def partial(*args, **kwargs):
        result = original_validity(*args, **kwargs)
        assert result["pins"]
        return dict(result, verdict="partial", reasons=["partial"])

    def replace_port(original, replacement):
        for name, value in list(vars(routing).items()):
            if value is original:
                monkeypatch.setattr(routing, name, replacement)
        monkeypatch.setattr(knowledge_ports, original.__name__, replacement)

    original_xid = knowledge_ports.knowledge_xid
    original_validity = knowledge_ports.decide_validity
    replace_port(original_xid, observe_xid)
    store, _, _, saved = seed(path)
    assert saved["xid"] in generated
    assert checked(phase(), CONTEXT, store)["status"] == "reused"
    gate = Mock(side_effect=partial)
    replace_port(original_validity, gate)
    fresh(checked(phase(), CONTEXT, store))
    gate.assert_called()


@pytest.mark.parametrize("field", ["decision", "revision"])
def test_tampered_sqlite_value(path, field):
    _, authority, _, saved = seed(path)
    target = DECISION if field == "decision" else saved[field]
    replacement = "改ざん" if isinstance(target, str) else target + 1
    # Discover scalar or JSON storage without prescribing table or column names.
    with closing(sqlite3.connect(path)) as db, db:
        tables = db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        for (name,) in tables.fetchall():
            if name.startswith("sqlite_"):
                continue
            table = '"' + name.replace('"', '""') + '"'
            rows = db.execute(f"SELECT * FROM {table}")
            for row in rows:
                for (column, *_), value in zip(rows.description, row):
                    if value == target:
                        if isinstance(target, int) and "rev" not in column.lower():
                            continue
                        changed = replacement
                    elif isinstance(value, (bytes, str)):
                        try:
                            payload = json.loads(value)
                        except (ValueError, UnicodeError):
                            continue
                        if not isinstance(payload, dict) or payload.get(field) != target:
                            continue
                        payload[field] = replacement
                        changed = json.dumps(payload, ensure_ascii=False)
                        if isinstance(value, bytes):
                            changed = changed.encode()
                    else:
                        continue
                    key = '"' + column.replace('"', '""') + '"'
                    db.execute(f"UPDATE {table} SET {key}=? WHERE {key}=?", (changed, value))
                    db.commit()
                    fresh(checked(phase(), CONTEXT, routing.KnowledgeStore(path, authority)))
                    return
    pytest.skip(f"No directly editable scalar or JSON {field} in this SQLite layout")


def test_reject_receipt_for_another_project(path):
    ticket = checked(phase(), CONTEXT)
    record = receipt(ticket)
    record["scope"]["project"] = "P2"
    rejected(path, routing.KnowledgeStore(path, Mock(return_value=record)), ticket)


def test_invalid_utf8_scope_binds_original_signal(path):
    row = oracle("C", dict(key="k", requested="\ud800", prior=None),
                 "reject", dict(success=False, stored=None))
    ctx = dict(CONTEXT, signal="trace_gap")
    store, _, ticket, _ = seed(path, ctx, row)
    fresh(ticket)
    assert checked(row, ctx, store)["status"] == "reused"
    changed = checked(row, dict(ctx, signal="provider_gap"), store)
    fresh(changed)
    assert changed["scope"] != ticket["scope"]


@pytest.mark.parametrize("signal,label,subject", [
    ("policy_limit", "要件", "待機|待つ|期限|上限|継続|打ち切|終了|保留|タイムアウト|いつまで"),
    ("provider_gap", "保証", "受領|受理|到達|配信|通知|応答|結果照会|状態照会|確定時期|確定期限"),
])
def test_question_names_missing_commitment(signal, label, subject):
    question = checked(phase(), dict(CONTEXT, signal=signal))["question"]
    assert CONTEXT["facts"] in question
    ask = question.replace(CONTEXT["facts"], "")
    assert label in ask
    assert re.search(subject, ask)
