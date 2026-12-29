"""Public review contracts for overlapping subjects and comparison wording."""

import pytest
from test_pm_claim_service import case, data, inputs, publication, repo, resident, review, spec, startup


PATH = "原票と台帳の選択パス"
PAIRS = [
    ("模擬操作名と規則の操作名", "操作名"),
    (PATH, "選択パス"),
    ("旧版の部署コード", "部署コード"),
]


@pytest.fixture(params=PAIRS)
def subjects(request, resident):
    long, short = request.param
    aliases = resident[2]
    equal, other = aliases
    aliases[equal] = [long, short]
    return long, short, equal, other


def assert_holds(review, *spans):
    rows = review("".join(spans), "hold", list(spans))
    assert [row["verdict"] for row in rows] == ["hold"] * len(spans)


@pytest.mark.parametrize("short_first", [False, True])
def test_unique_long_subject(review, resident, subjects, short_first):
    long, short, equal, _ = subjects
    if short_first:
        resident[2][equal] = [short, long]
    for predicate, status, verdict, asserted in [
        ("一致する", "clear", "supported", True),
        ("異なる", "contradicted", "contradicted", False),
    ]:
        span = f"今回の比較では{long}は{predicate}。"
        row, = review(span, status, [span])
        assert row["claim_id"] == equal
        assert row["asserted_equal"] is asserted
        assert row["verdict"] == verdict


def test_competing_claim_owns_either_alias(review, resident, subjects):
    long, short, _, other = subjects
    for alias in (long, short):
        resident[2][other] = [alias]
        assert_holds(review, f"{long}は一致する。")


def test_alias_outside_subject_or_repeated_subject(review, subjects):
    long, short, _, _ = subjects
    assert_holds(review, f"{short}と{long}は一致する。", f"{long}と{long}は一致する。")


def test_source_qualifiers_and_unresolved_predicates(review, resident):
    aliases = resident[2]
    equal = next(iter(aliases))
    aliases[equal] = ["選択パス"]
    assert_holds(review, f"{PATH}は同じ。")
    aliases[equal].append(PATH)
    assert_holds(review, f"未登録の{PATH}は同じ。")
    assert_holds(review, f"{PATH}は一致するかもしれない。")
    assert_holds(review, f"{PATH}には互換性がある。")


def test_difference_nouns_without_topic(review):
    first, middle, last = "差分表を参照する。", "現行差分を整理する。", "差分解決を進める。"
    review(first + middle + last, "clear", [])
    spans = ["未登録に差分がある。", "一致。"]
    rows = review(first + spans[0] + middle + spans[1] + last, "hold", spans)
    assert [row["verdict"] for row in rows] == ["hold", "hold"]
