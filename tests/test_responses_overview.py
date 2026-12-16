import pytest

from xrefkit.responses import validate_result


OVERVIEW = {"background": "Context", "purpose": "Clarify requirements"}


@pytest.mark.parametrize(
    ("contract", "extra", "valid"),
    [
        (True, {}, False),
        (True, {"overview_version": 1}, False),
        (True, {"overview": OVERVIEW}, False),
        (True, {"overview_version": 1, "overview": OVERVIEW}, True),
        (True, {"overview_version": True, "overview": OVERVIEW}, False),
        (True, {"overview_version": 1, "overview": {"background": "Context", "purpose": ""}}, False),
        (False, {}, True),
    ],
    ids=["missing-both", "missing-overview", "missing-version", "valid-overview", "bool-version", "empty-purpose", "no-contract"],
)
def test_requirements_analysis_overview(contract, extra, valid):
    request = {"stage": "requirements_analysis", "trigger": "request"}
    if contract:
        request["overview_contract"] = {"version": 1}
    result = {"status": "analyzed", "findings": "Clarify requirements"}
    result.update(extra)

    if valid:
        assert validate_result(request, result) == result
    else:
        with pytest.raises(ValueError):
            validate_result(request, result)
