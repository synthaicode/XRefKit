from copy import deepcopy

import pytest
from xrefkit.responses import validate_result


@pytest.fixture
def review():
    progress = {"confirmed": ["accept7"], "tasks": [{"task": "P7", "status": "done"}]}
    item = {
        "task": "P7", "milestone": "accept7", "approved_head": "abc",
        "merged_head": "abc", "merged": True, "tests_passed": True,
    }
    request = {"stage": "progress_review", "current": {"progress": progress}, "item": item}
    result = {"task": "P7", "milestone": "accept7", "status": "verified", "reason": "ok"}
    return request, result, {"item": item, "progress": progress, "task": progress["tasks"][0], "result": result}


def test_progress_review_accepts_verified(review):
    request, result, _ = review
    before = deepcopy((request, result))
    assert validate_result(request, result) == result
    assert (request, result) == before


@pytest.mark.parametrize(("target", "key", "value"), [
    ("item", "merged_head", "def"),
    ("progress", "confirmed", []),
    ("task", "status", "pending"),
    ("item", "tests_passed", False),
    ("result", "task", "P8"),
    ("result", "milestone", "accept1"),
    ("result", "operation", "update"),
    ("item", "merged", False),
])
def test_progress_review_rejects_invalid_verified(review, target, key, value):
    request, result, targets = review
    targets[target][key] = value
    before = deepcopy((request, result))
    with pytest.raises(ValueError):
        validate_result(request, result)
    assert (request, result) == before


def test_progress_review_accepts_needs_attention_on_failure(review):
    request, result, _ = review
    request["item"]["tests_passed"] = False
    result.update(status="needs_attention", reason="tests failed")
    before = deepcopy((request, result))
    assert validate_result(request, result) == result
    assert (request, result) == before
