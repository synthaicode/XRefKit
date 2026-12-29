"""Offline routing contract.

matrix(selected) returns a list of execution records or None.
reviewer(selected, docs, rows, rules) returns a list of test names.
audit returns sorted distinct names and whether execution evidence was available.
"""

from contextlib import suppress
from copy import deepcopy
from unittest.mock import Mock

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
SOURCES = {
    "z.py": "value = _podman('inspect', cid)\nchannel.send(value)",
    "a.py": "if _podman('inspect', cid):\n    db.commit()\npath.unlink()",
    "log.py": "print(_podman('inspect', cid))",
}
SELECTED = (("a.py", 2, "irreversible"), ("z.py", 2, "irreversible"))


def test_only_one_new_rule():
    assert signals.RULES == RULES


@pytest.mark.parametrize("body", [
    "copy = observed.stdout\npath.unlink() if copy else None",
    "channel.send(payload=observed.stdout)",
    "if observed.returncode == 0:\n    db.commit()",
    "db.execute('UPDATE jobs SET state=?', (observed.stdout,))",
    "if observed.stdout:\n    attempt.state = 'accepted'",
    "store.finish(aid, True, observed.returncode, allowed)",
    "if not observed.stdout:\n    return\npath.unlink()",
    "if observed.stdout:\n    ready = True\nelse:\n    ready = False\nif ready:\n    db.commit()",
])
def test_select_dependent_effect_through_aliases(body):
    source = (
        "from subprocess import run as query\n"
        "def work():\n"
        "    observed = query(['podman', 'inspect', cid])\n"
        "    " + body.replace("\n", "\n    ")
    )
    inventory, selected = signals.classify({"job.py": source})
    assert inventory == tuple(sorted(set(inventory)))
    assert ("job.py", 3, "external") in inventory
    assert selected == (("job.py", len(source.splitlines()), "irreversible"),)
    assert selected[0] in inventory


def test_module_and_effect_aliases():
    source = (
        "import subprocess as sp\nfrom os import unlink as erase\n"
        "result = sp.run(['podman', 'inspect', cid])\n"
        "status = result.returncode\nif status == 0:\n    erase(name)"
    )
    assert signals.classify({"x.py": source}) == (
        (("x.py", 3, "external"), ("x.py", 5, "state"), ("x.py", 6, "irreversible")),
        (("x.py", 6, "irreversible"),),
    )


@pytest.mark.parametrize("source", [
    "x = _podman('inspect', cid)\nx = 0\nchannel.send(x)",
    "x = _podman('inspect', cid)\nif x:\n    print(x)\ndb.commit()",
    "x = _podman('inspect', cid)\nif x:\n    time.sleep(1)",
    "def read():\n    x = _podman('inspect', cid)\ndef write(x):\n    channel.send(x)",
    "path.unlink()\nx = _podman('inspect', cid)",
    "if len(sorted(items)) > 0:\n    db.commit()",
    "if enabled:\n    attempt.state = 'accepted'",
    "raise AssertionError\n# channel.send(data)\ns = 'inspect()'\nx = 1 + 2",
])
def test_unrelated_sites_skip_every_automatic_entry(source):
    sources = {"sample.py": source}
    assert signals.classify(sources)[1] == ()
    unexpected = Mock(side_effect=AssertionError)
    assert signals.review(sources, target_version=VERSION, explore=unexpected,
                          supplement=unexpected) == dict(sites=(), original={}, additions={}, findings={})
    skip = signals.single_review(sources, target_version=VERSION, explore=unexpected)
    assert skip.strip() and len(skip.splitlines()) == 1
    signals.audit(sources, target_version=VERSION, docs={}, matrix=unexpected,
                  reviewers=(unexpected, unexpected))
    unexpected.assert_not_called()


def test_single_review_batches_only_selected_effects():
    explore = Mock(return_value="free-form report")
    assert signals.classify(SOURCES)[1] == SELECTED
    assert signals.single_review(SOURCES, target_version=VERSION, explore=explore) == "free-form report"
    explore.assert_called_once_with(SOURCES, SELECTED, VERSION, RULES)


@pytest.mark.parametrize("available", [True, False])
def test_audit_uses_execution_or_two_independent_reports(available):
    docs = {"version": VERSION, "inspect": {"states": ["stopped", "exited"]}}
    rows = [
        {"inputs": {"state": "stopped", "code": 0}, "history": ["running", "accepted"]},
        {"inputs": {"state": "exited", "code": False}, "history": ["rejected"]},
    ] if available else None
    before = deepcopy((docs, rows))
    calls = []

    def matrix(sites):
        assert sites == SELECTED
        calls.append("matrix")
        return rows

    def reviewer(name, tests):
        def inspect(sites, provider, actual, rules):
            assert sites == SELECTED and rules == RULES
            assert calls[0] == "matrix"
            calls.append(name)
            states = provider["inspect"]["states"]
            assert provider == {"version": VERSION, "inspect": {"states": states}}
            assert tuple(states) == ("stopped", "exited")
            with suppress(TypeError):
                provider["version"] = "latest"
            with suppress(TypeError):
                states[0] = "running"
            with suppress(TypeError):
                provider["inspect"]["states"] = ()
            if available:
                assert actual == (
                    {"inputs": {"state": "stopped", "code": 0}, "history": ("running", "accepted")},
                    {"inputs": {"state": "exited", "code": False}, "history": ("rejected",)},
                )
                assert actual[1]["inputs"]["code"] is False
                with pytest.raises(TypeError):
                    actual[0] = {}
                with pytest.raises(TypeError):
                    actual[0]["history"] = ()
                with pytest.raises(TypeError):
                    actual[0]["inputs"]["code"] = 1
                with pytest.raises(TypeError):
                    actual[0]["history"][0] = "changed"
            else:
                assert actual is None
            return tests
        return inspect

    reviewers = (
        reviewer("first", ["withhold on missing state", "reject bool", "reject bool"]),
        reviewer("second", ["reject bool", "defer on unknown state"]),
    )
    result = signals.audit(SOURCES, target_version=VERSION, docs=docs,
                           matrix=matrix, reviewers=reviewers)
    assert calls[0] == "matrix"
    assert sorted(calls[1:]) == (["first"] if available else ["first", "second"])
    expected = ["reject bool", "withhold on missing state"]
    if not available:
        expected.insert(0, "defer on unknown state")
    assert result == {"tests": expected, "verified": available}
    assert result["verified"] is available
    assert (docs, rows) == before
