"""Evaluate objections from one supplied review. No decision approves an artifact."""

_ACTIONS = {
    "valid": "keep_objection",
    "invalid": "discard_objection",
    "unknown": "escalate",
}
_ITEM_FIELDS = {"id", "verdict", "basis", "source", "quote", "document"}


def literal(left: str, right: str) -> str:
    """Compare nonempty strings code point for code point, including whitespace."""
    if type(left) is not str or type(right) is not str or not left or not right:
        raise ValueError("Literal operands must be nonempty strings")
    return "equal" if left == right else "different"


def _nonblank(value):
    return isinstance(value, str) and bool(value.strip())


def _span_text(span, sources):
    if not isinstance(span, list) or len(span) != 3:
        raise ValueError("Expected a source ID, start and end")
    source, start, end = span
    if not _nonblank(source) or source not in sources:
        raise ValueError("Unknown comparison source")
    text = sources[source]
    if type(start) is not int or type(end) is not int or not 0 <= start < end <= len(text):
        raise ValueError("Expected a nonempty half-open span within the source")
    return text[start:end]


def _contradiction(comparison, sources):
    if not isinstance(comparison, dict) or comparison.keys() != {"left", "right", "assertion"}:
        raise ValueError("Malformed comparison")
    assertion = comparison["assertion"]
    if assertion not in ("equal", "different"):
        raise ValueError("Invalid literal assertion")
    left = _span_text(comparison["left"], sources)
    right = _span_text(comparison["right"], sources)
    observed = literal(left, right)
    if observed != assertion:
        return f"The specified spans are {observed}, contradicting the assertion '{assertion}'."
    return None


def _check_claims(claims, sources):
    if not isinstance(sources, dict) or any(
        not _nonblank(key) or not isinstance(text, str) or not text
        for key, text in sources.items()
    ):
        raise ValueError("Sources must map nonblank IDs to nonempty strings")
    if not isinstance(claims, list):
        raise ValueError("Expected a list of claims")
    reasons = {}
    for claim in claims:
        if not isinstance(claim, dict) or claim.keys() - {"id", "text", "comparison"}:
            raise ValueError("Malformed claim")
        key = claim.get("id")
        if not _nonblank(key) or key in reasons or not _nonblank(claim.get("text")):
            raise ValueError("Each claim needs a unique nonblank ID and nonblank text")
        reasons[key] = (
            _contradiction(claim["comparison"], sources) if "comparison" in claim else None
        )
    return reasons


def _index_response(response, claim_ids):
    """Require a one-to-one match even for claims decided by comparison."""
    if not isinstance(response, dict) or response.keys() != {"items"}:
        return None
    items = response["items"]
    if not isinstance(items, list) or len(items) != len(claim_ids):
        return None
    indexed = {}
    for item in items:
        if not isinstance(item, dict):
            return None
        key = item.get("id")
        if not isinstance(key, str) or key not in claim_ids or key in indexed:
            return None
        indexed[key] = item
    return indexed


def _decision(action, reason):
    return {"action": action, "reason": reason, "recheck": action == "discard_objection"}


def _review_item(item, sources):
    if item.keys() != _ITEM_FIELDS or not all(_nonblank(v) for v in item.values()):
        return _decision("escalate", "Expected exactly the required nonblank review fields.")
    verdict = item["verdict"]
    if verdict not in _ACTIONS:
        return _decision("escalate", "Unrecognized review verdict.")
    source = item["source"]
    if source == "document" or item["quote"] not in sources.get(source, ""):
        return _decision("escalate", "The quote needs an exact match in an independent source.")
    if item["document"] not in sources.get("document", ""):
        return _decision("escalate", "The document quote has no exact match.")
    return _decision(_ACTIONS[verdict], item["basis"])


def evaluate(claims: list, sources: dict, response: object) -> dict:
    """Return decisions in claim order, raising ValueError for malformed trusted inputs.

    Only upstream may specify a comparison for an atomic same-field assertion.
    Matching spans or repeated evidence never establish semantic validity.
    """
    contradictions = _check_claims(claims, sources)
    indexed = _index_response(response, contradictions.keys())
    decisions = {}
    for key, reason in contradictions.items():
        if reason is not None:
            decisions[key] = _decision("discard_objection", reason)
        elif indexed is None:
            decisions[key] = _decision("escalate", "Invalid review envelope or claim IDs.")
        else:
            decisions[key] = _review_item(indexed[key], sources)
    return decisions
