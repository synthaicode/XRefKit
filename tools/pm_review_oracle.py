"""Compare trusted replay evidence with a single proposed outcome, offline."""


_PHASES = {
    "pending": "open",
    "uncertain": "open",
    "ready": "accepted",
    "blocked": "rejected",
    "expired": "rejected",
}
_DECISIONS = ("open", "accepted", "rejected")
_DELIVERY = ("done", "pending")
_WRITES = ("success", "reject")


def _result(verdict, comparison, reason, allowed):
    return {
        "verdict": verdict,
        "comparison": comparison,
        "reasons": [reason],
        "allowed": sorted(allowed),
    }


def _unresolved(reason, allowed=()):
    return _result("unresolved", "unresolved", reason, allowed)


def _compare(domain, expected, actual, allowed, defect=None):
    known = type(expected) is str and expected in domain
    if defect:
        # A matching label alone would accept even a broken side effect.
        comparison = "unresolved"
        if known and expected == actual:
            comparison = "understrict"
        elif known and expected in allowed:
            comparison = "agree"
        return _result("fail", comparison, defect, allowed)
    if not known:
        return _unresolved("unknown_expectation", allowed)
    if expected != actual:
        return _result("pass", "overstrict", "conforming_alternative", allowed)
    return _result("pass", "agree", "conforming_outcome", allowed)


def _count(value):
    return type(value) is int and value >= 0


def _phase(inputs, expected, observed):
    phase = inputs.get("phase")
    if inputs.keys() != {"phase"} or type(phase) is not str or phase not in _PHASES:
        return _unresolved("invalid_phase")
    allowed = (_PHASES[phase],)
    decision = observed.get("decision")
    removed = observed.get("removed")
    receipts = observed.get("receipts")
    if (type(decision) is not str or decision not in _DECISIONS
            or type(removed) is not bool or not _count(receipts)):
        return _unresolved("invalid_phase_evidence", allowed)

    defect = None
    if decision not in allowed:
        defect = "wrong_decision"
    elif removed and decision == "open":
        defect = "premature_removal"
    elif receipts != (1 if phase == "ready" else 0):
        defect = "wrong_receipt_count"
    elif phase == "uncertain":
        return _unresolved("uncertain_phase", allowed)
    return _compare(_DECISIONS, expected, decision, allowed, defect)


def _delivery(inputs, expected, observed):
    delivered = inputs.get("delivered")
    contract = inputs.get("contract")
    done = observed.get("done")
    count = observed.get("deliveries")
    if (type(delivered) is not bool or type(contract) is not str
            or contract not in ("dedup", "legacy", "unknown")
            or type(done) is not bool or not _count(count)):
        return _unresolved("invalid_delivery_evidence")

    actual = "done" if done else "pending"
    allowed = ("pending",) if not delivered else _DELIVERY
    if contract == "dedup" and delivered:
        allowed = ("done",)

    defect = None
    if count > 1:
        defect = "duplicate_delivery"
    elif done and not delivered:
        defect = "premature_completion"
    elif contract != "dedup":
        return _unresolved("unsettled_delivery_contract", allowed)
    elif not delivered and count == 1:
        return _unresolved("delivery_race", allowed)
    elif delivered and count == 0:
        defect = "missing_delivery"
    elif delivered and not done:
        defect = "missing_completion"
    return _compare(_DELIVERY, expected, actual, allowed, defect)


def _storage(inputs, expected, observed):
    key = inputs.get("key")
    requested = inputs.get("requested")
    prior = inputs.get("prior")
    success = observed.get("success")
    stored = observed.get("stored")
    if (type(key) is not str or not key
            or type(requested) is not str or not requested
            or "prior" not in inputs or (prior is not None and type(prior) is not str)
            or type(success) is not bool
            or "stored" not in observed or (stored is not None and type(stored) is not str)):
        return _unresolved("invalid_storage_evidence")

    actual = "success" if success else "reject"
    allowed = _WRITES
    if prior is not None:
        allowed = ("success",) if prior == requested else ("reject",)

    # Integrity guarantees apply even when the input cannot be encoded.
    if prior is not None and stored != prior:
        defect = "prior_overwritten"
    elif success and stored != requested:
        defect = "false_success"
    elif not success and stored != prior:
        defect = "rejected_write_changed_storage"
    else:
        try:
            key.encode("utf-8")
            requested.encode("utf-8")
            if prior is not None:
                prior.encode("utf-8")
        except UnicodeEncodeError:
            return _unresolved("invalid_utf8_input")
        if not success and prior is None:
            return _unresolved("first_write_rejected", allowed)
        defect = "identical_repeat_rejected" if actual not in allowed else None
    return _compare(_WRITES, expected, actual, allowed, defect)


def assess(kind, inputs, expected, observed) -> dict:
    """Judge the observation independently of the proposed expectation."""
    if type(inputs) is not dict or type(observed) is not dict:
        return _unresolved("invalid_record")
    if type(kind) is not str or kind not in ("A", "B", "C"):
        return _unresolved("unknown_kind")
    if kind == "A":
        return _phase(inputs, expected, observed)
    if kind == "B":
        return _delivery(inputs, expected, observed)
    return _storage(inputs, expected, observed)
