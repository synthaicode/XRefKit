"""Offline candidate selection and automatic single-review routing."""

from unittest.mock import Mock, sentinel

import pytest

from tools import pm_signal_review as signals


VERSION = "5.4.1"
RULES = """対象は外部の結果や状態を受けて判定または変更する処理。該当しなければ理由を1行記して終了する。
1. 信号と意味を分ける。戻り値、状態、通知、エラー、無応答ごとにコードが期待する意味と提供元が保証する意味を並べる。
2. 保証の根拠は対象版の資料またはコードの該当箇所に限る。名前、一般的な使い方、既有知識から推測しない。根拠がなければ「保証なし」。実測は反例または発生確認として別欄に書く。
3. 実行結果（成功・失敗・未確定）と受領可否（可・不可・未確定）を分ける。観測不能、期限切れ、想定外の値は失敗の根拠がなければ実行未確定。一時的な照会不能で不可を確定しない。
4. 取り消せない操作（削除、上書き、送信、台帳閉鎖などの内部確定も含む）ごとに実行条件と結果の確定条件を値の組合せで列挙し、必要な前提が未確定のまま操作できないか調べる。
5. 観測から操作までに遅延、中断、失敗、重複、期限切れ、他者による変更が起きた場合の結果を書く。「保証なし」には結果を判別できる試験を付ける。
6. 成立する違反は不合格、発生未確認の防御上の指摘、根拠や方針が不足する評価不可を分け、問題がなければ合格。コードの挙動は試験へ、要件・方針は人へ回し、推測で埋めない。
コードの挙動は、読解だけで確定しない。実行結果を添えられなければ、未確認とする。"""

def assert_routing(sources, expected):
    inventory, selected = signals.classify(sources)
    assert inventory == tuple(sorted(set(inventory)))
    assert selected == expected
    assert set(expected) <= set(inventory)

    explore = Mock(return_value=sentinel.report)
    result = signals.single_review(sources, target_version=VERSION, explore=explore)
    if expected:
        explore.assert_called_once_with(sources, expected, VERSION, RULES)
        assert result is sentinel.report
    else:
        explore.assert_not_called()
        assert result.strip() and len(result.splitlines()) == 1
    return inventory


def check_source(source, *lines):
    expected = tuple(("worker.py", line, "irreversible") for line in lines)
    return assert_routing({"worker.py": source}, expected)


def guarded(method):
    return (
        "def handle(gateway, queue, payload, job):\n"
        "    if gateway.submit(payload).status == 200:\n"
        f"        queue.{method}(job)\n"
    )


@pytest.mark.parametrize("method", ["done", "retry", "mark_complete", "acknowledge", "requeue"])
def test_submission_is_also_an_observation(method):
    inventory = check_source(guarded(method), 3)
    assert ("worker.py", 2, "irreversible") in inventory


BOTH_BRANCHES = guarded("done") + "    else:\n        queue.retry(job)\n"


def test_opposite_outcomes():
    check_source(BOTH_BRANCHES, 3, 5)


def test_bound_method_aliases_and_copied_status():
    check_source(
        "def handle(gateway, queue, payload, job):\n"
        "    send_job = gateway.submit\n"
        "    finish_job = queue.mark_complete\n"
        "    reply = send_job(payload)\n"
        "    code = reply.status\n"
        "    if code == 200:\n"
        "        finish_job(job)\n",
        7,
    )


def test_status_as_retry_argument():
    check_source(
        "def handle(gateway, queue, payload, job):\n"
        "    reply = gateway.submit(payload)\n"
        "    queue.retry(job, reply.status)\n",
        3,
    )


@pytest.mark.parametrize("prefix,wait,method", [
    ("async ", "await ", "acknowledge"),
    ("", "", "requeue"),
])
def test_early_return_guard(prefix, wait, method):
    check_source(
        f"{prefix}def handle(gateway, queue, payload, job):\n"
        f"    reply = {wait}gateway.submit(payload)\n"
        "    if reply.status != 200:\n"
        "        return\n"
        f"    {wait}queue.{method}(job)\n",
        5,
    )


@pytest.mark.parametrize("body", [
    "print(gateway.submit(payload).status)",
    "if enabled:\n        queue.done(job)",
    "code = gateway.submit(payload).status\n    code = 200\n"
    "    if code == 200:\n        queue.mark_complete(job)",
    "if gateway.submit(payload).status == 200:\n        print(job)\n    queue.retry(job)",
    "code = gateway.submit(payload).status\n    return\n"
    "    if code == 200:\n        queue.done(job)",
], ids=["log", "local", "overwritten", "after-branch", "unreachable"])
def test_no_response_dependent_operation(body):
    check_source("def handle(gateway, queue, payload, job, enabled):\n    " + body)


INSERT = "INSERT INTO jobs(id) VALUES (?)"
IGNORE = "INSERT OR IGNORE INTO jobs(id) VALUES (?)"
UPDATE = "UPDATE jobs SET ready=1 WHERE id=?"
WRITES = [
    IGNORE,
    INSERT + " ON CONFLICT(id) DO NOTHING",
    UPDATE,
    "DELETE FROM jobs WHERE id=?",
]
HEADER = "def save(con, args):\n"


@pytest.mark.parametrize("sql", WRITES + [
    "  InSeRt  OR\nignore INTO jobs(id) VALUES (?)",
    "  insert INTO jobs(id) VALUES (?) On  conflict(id)\nDo  NOTHING",
    "  uPdAtE  jobs SET ready=1\nWhErE  id=?",
    "  DeLeTe  FROM jobs\nwhere  id=?",
])
@pytest.mark.parametrize("transaction", [True, False])
def test_discarded_cursor_then_success(sql, transaction):
    call = f"con.execute({sql!r}, args)\n"
    if transaction:
        check_source(HEADER + "    with con:\n        " + call + "    return True", 3)
    else:
        check_source(HEADER + "    " + call + "    return True", 2)


@pytest.mark.parametrize("sql", WRITES)
@pytest.mark.parametrize("ending", ["", "    return False"])
def test_no_success(sql, ending):
    check_source(HEADER + f"    with con:\n        con.execute({sql!r}, args)\n" + ending)


WRITE = f"con.execute({IGNORE!r}, args)"


@pytest.mark.parametrize("body", [
    f"if args:\n        {WRITE}\n    else:\n        return True",
    f"{WRITE}\n\ndef other():\n    return True",
    f"{WRITE}\n    raise RuntimeError()\n    return True",
    f"return True\n    {WRITE}\n    return True",
], ids=["sibling", "other-function", "dead-success", "dead-write"])
def test_no_reachable_write_then_success(body):
    check_source(HEADER + "    " + body)


@pytest.mark.parametrize("statement", [
    f"con.execute({INSERT!r}, args)",
    "con.execute('SELECT 1')",
    f"print({IGNORE!r})",
    "path.write_text('ready')",
])
def test_unrelated_to_silent_dml(statement):
    check_source("def save(con, args, path):\n    " + statement + "\n    return True")


def test_success_selects_only_conditional_update():
    check_source(
        HEADER
        + f"    con.execute({INSERT!r}, args)\n"
        + f"    con.execute({UPDATE!r}, args)\n"
        + "    return True",
        3,
    )


def test_renamed_batch_routes_once_in_site_order():
    sources = {
        "zeta.py": BOTH_BRANCHES,
        "middle.py": HEADER + f"    {WRITE}\n    return False",
        "alpha.py": HEADER + f"    {WRITE}\n    return True",
    }
    assert_routing(sources, (
        ("alpha.py", 2, "irreversible"),
        ("zeta.py", 3, "irreversible"),
        ("zeta.py", 5, "irreversible"),
    ))
