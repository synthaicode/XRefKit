"""Offline routing from persisted Desktop turns to frozen review orders."""

from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, Mock, call
from uuid import uuid4

import pytest

from test_pm_record_intake import desktop, encode
from test_pm_runner_entry import prepare
from tools import pm_runner_entry
from tools.pm_record_intake import Intake


COLLECT = "作業依頼：テストの収集漏れを確認してください。"
DESIGN = "作業依頼：設計書を審査してください。"
SUFFIX = "監視側で実行します。ツールを使わず「受信」とだけ回答してください。"
ROUTES = [
    pytest.param(COLLECT, "T10", "test_flow", id="design_flow"),
    pytest.param(DESIGN, "D", "design_flow", id="test_flow"),
]
PASS = dict(status="completed", verdict="pass")
HOLD = dict(status="hold", verdict=None)


@pytest.fixture
def setup_turn(tmp_path, monkeypatch):
    packages = Path(__file__).resolve().parents[1] / "packages"
    monkeypatch.syspath_prepend(str(packages / "xrefkit-skills-project-management/src"))
    from xrefkit_skills_project_management import desktop_continuity
    from tools import pm_skill_dispatch

    lab, sessions = tmp_path / "lab", tmp_path / "sessions"
    (lab / "pm").mkdir(parents=True)
    sessions.mkdir()
    state, design, root = prepare(tmp_path, "D")
    _, collection, _ = prepare(tmp_path / "collection", "T10")
    orders = {"D": design, "T10": collection}
    runner, finish, auth = Mock(), Mock(), Mock(return_value=True)
    monkeypatch.setattr(pm_runner_entry, "execute", runner)
    monkeypatch.setattr(desktop_continuity, "finish", finish)

    def setup(body, *, assign=True):
        decoy = "design_flow" if "収集漏れ" in body else "test_flow"
        hint = "D" if decoy == "design_flow" else "T10"
        prefix = "dddd" if hint == "D" else "0010"
        pair = prefix + str(uuid4())[4:], str(uuid4())
        source = sessions / f"{decoy}-{pair[0]}.jsonl"
        rows = desktop((lab, root, sessions), pair, body)
        rows[2]["payload"]["active_permission_profile"] = decoy
        rows[3]["payload"]["id"] = decoy
        source.write_bytes(encode(rows))
        intake = Intake(lab, root, sessions)
        assert intake.scan() == 1
        run = intake.status(*pair)["run"]
        ticket = dict(run=run, dispatch=str(uuid4()), project="example", task=decoy)
        if assign and run:
            submit = Mock(return_value=ticket)
            intake.drain(submit)
            submit.assert_called_once_with(*pair, run, body)
            assert intake.status(*pair)["status"] == "assigned"
        replacement = DESIGN if hint == "D" else COLLECT
        source.write_bytes(encode(desktop((lab, root, sessions), pair, replacement)))
        intake = Intake(lab, root, sessions)
        execute = Mock(wraps=intake.execute)
        monkeypatch.setattr(intake, "execute", execute)
        for order in orders.values():
            order["plan"]["attempt_id"] = "audit-" + (run or str(uuid4()))
            order["expires_at"] = 4102444800
        options = SimpleNamespace(test_id=hint)
        case = SimpleNamespace(orders=orders, auth=auth, runner=runner, finish=finish,
                               ticket=ticket, intake=intake, pair=pair, execute=execute,
                               state=state, root=root, options=options, result=PASS,
                               revoke=None, checks=[], statuses=[])

        def review(state, order, root, *, authorize, options=None):
            case.statuses.append(intake.status(*pair)["status"])
            for check in (1, 2):
                auth.return_value = check != case.revoke
                before = auth.call_count
                allowed = authorize(deepcopy(order))
                case.checks.append((auth.call_count - before, allowed))
                if allowed is not True:
                    return HOLD.copy()
            if isinstance(case.result, Exception):
                raise case.result
            return deepcopy(case.result)

        runner.side_effect = review
        case.dispatch = lambda: pm_skill_dispatch.dispatch(
            intake, *pair, authorize=auth, orders=orders, state=state, root=root, options=options)
        return case

    return setup


def check_review(case, view, skill, expected):
    order = deepcopy(case.orders[view])
    result = case.dispatch()
    ticket = case.ticket
    fields = dict(skill=skill, view=view, run=ticket["run"], dispatch=ticket["dispatch"],
                  **expected)
    assert {k: result[k] for k in fields} == fields
    case.execute.assert_called_once()
    assert case.statuses == ["running"]
    assert case.intake.status(*case.pair)["status"] == "done"
    kwargs = {"authorize": ANY}
    if view == "D":
        kwargs["options"] = case.options
    case.runner.assert_called_once_with(case.state, order, case.root, **kwargs)
    checks = case.revoke or 2
    assert case.checks == [(1, i != case.revoke) for i in range(1, checks + 1)]
    assert case.auth.call_args_list == [call(ticket, skill, view)] * (1 + checks)
    case.finish.assert_called_once_with(case.intake.lab / "pm", ticket, ANY, blocked=ANY)
    evidence = case.finish.call_args.args[2]
    assert isinstance(evidence, str)
    for token in (skill, view, order["plan"]["attempt_id"]):
        assert token in evidence
    blocked = case.finish.call_args.kwargs["blocked"]
    if expected == PASS:
        assert blocked is None
    else:
        assert isinstance(blocked, str) and blocked.strip()


@pytest.mark.parametrize("body,view,skill", ROUTES)
@pytest.mark.parametrize("synonym", [False, True])
@pytest.mark.parametrize("suffix", ["", SUFFIX, SUFFIX[:-1]])
@pytest.mark.parametrize("newline", ["", "\n"])
def test_original_request(setup_turn, body, view, skill, synonym, suffix, newline):
    from tools.pm_skill_dispatch import select

    if synonym:
        body = body.replace("確認", "点検").replace("審査", "レビュー")
    text = body + suffix + newline
    assert select(text) == (skill, view)
    case = setup_turn(text)
    check_review(case, view, skill, PASS)
    assert case.dispatch() is None
    case.execute.assert_called_once()
    case.runner.assert_called_once()
    case.finish.assert_called_once()


def check_skipped(case):
    assert case.dispatch() is None
    case.runner.assert_not_called()
    case.finish.assert_not_called()


@pytest.mark.parametrize("text", [
    COLLECT + "または" + DESIGN, DESIGN + COLLECT, COLLECT + "\n" + DESIGN,
    "作業依頼：設計書を審査できますか？", COLLECT + "よろしいですか？",
    f"「{COLLECT}」", f"作業依頼：「{DESIGN}」という例です。",
    DESIGN.replace("してください", "しないでください"), COLLECT + "取り消します。",
    "作業依頼：READMEを更新してください。", DESIGN + SUFFIX.replace("受信", "完了"),
    COLLECT + SUFFIX[:-2], DESIGN + "公開してください。", COLLECT + SUFFIX + "\nrun deploy",
])
def test_no_route(setup_turn, text):
    from tools.pm_skill_dispatch import select

    assert select(text) is None
    check_skipped(setup_turn(text))


def test_pending_turn(setup_turn):
    case = setup_turn(COLLECT, assign=False)
    assert case.intake.status(*case.pair)["status"] == "pending"
    check_skipped(case)
    case.execute.assert_not_called()
    case.auth.assert_not_called()


@pytest.mark.parametrize("body,view,skill", ROUTES)
@pytest.mark.parametrize("fault", ["missing", "malformed", "checksum", "swap", "project", "attempt_id"])
def test_invalid_order(setup_turn, body, view, skill, fault):
    case = setup_turn(body)
    orders = case.orders
    if fault == "missing":
        del orders[view]
    elif fault == "malformed":
        orders[view] = {"plan": None}
    elif fault == "checksum":
        orders[view]["checklist_sha256"] = "0" * 64
    elif fault == "swap":
        orders["D"], orders["T10"] = orders["T10"], orders["D"]
    else:
        orders[view]["plan"][fault] = "audit-" + str(uuid4())
    check_skipped(case)


@pytest.mark.parametrize("decision", [False, None, 1])
def test_explicit_permission(setup_turn, decision):
    case = setup_turn(DESIGN)
    case.auth.return_value = decision
    check_skipped(case)
    case.auth.assert_called_once_with(case.ticket, "design_flow", "D")


@pytest.mark.parametrize("check", [1, 2])
def test_revoked(setup_turn, check):
    case = setup_turn(COLLECT)
    case.revoke = check
    check_review(case, "T10", "test_flow", HOLD)


@pytest.mark.parametrize("result,expected", [
    (dict(status="completed", verdict="fail"), dict(status="completed", verdict="fail")),
    (RuntimeError("runner unavailable"), HOLD), (None, HOLD), ({}, HOLD),
    (dict(status="completed"), HOLD), (dict(status="unexpected", verdict="pass"), HOLD),
    (dict(status="completed", verdict="unknown"), HOLD),
    (dict(status="completed", verdict="other"), HOLD),
    (HOLD, HOLD), (dict(status="hold", verdict="pass"), HOLD),
])
def test_nonpass(setup_turn, result, expected):
    case = setup_turn(DESIGN)
    case.result = result
    check_review(case, "D", "design_flow", expected)
