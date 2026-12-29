import io
import json
from copy import deepcopy

import pytest

from test_pm_review_proof import PLAN, REQUESTS
from tools import pm_review_proof as proof


@pytest.fixture
def params(monkeypatch):
    def open_assignment(path, **kwargs):
        assert path == "/sources/assignment.json"
        return io.StringIO(json.dumps({"proof_plan": PLAN}))

    monkeypatch.setattr(proof, "open", open_assignment, raising=False)
    return {"name": "check", "arguments": {"requests": deepcopy(REQUESTS)}}


def call_unchanged(params):
    before = deepcopy(params)
    try:
        return proof._call(params)
    finally:
        assert params == before


@pytest.mark.parametrize("meta", [{}, {"progressToken": "abc"}])
def test_metadata_ignored(params, meta):
    expected = call_unchanged(params)
    params["_meta"] = meta
    assert call_unchanged(params) == expected


@pytest.mark.parametrize("meta", [None, False, 0, "abc", []])
def test_non_dict_metadata_rejected(params, meta):
    params["_meta"] = meta
    with pytest.raises(ValueError):
        call_unchanged(params)


@pytest.mark.parametrize("with_meta", [False, True])
@pytest.mark.parametrize("nested", [False, True])
def test_extra_keys_rejected(params, with_meta, nested):
    if with_meta:
        params["_meta"] = {"progressToken": "abc"}
    if nested:
        params["arguments"]["_meta"] = {}
    else:
        params["extra"] = {}
    with pytest.raises(ValueError):
        call_unchanged(params)
