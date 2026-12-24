"""Sandbox adapter. The host supplies the PM package on PYTHONPATH."""

from xrefkit_skills_project_management.publication import Gate, accepted

__all__ = ["Gate", "accepted", "submit_once"]


def submit_once(gate: Gate, grant_id, operation, send):
    """Submit a coordinator-authorized update for synthetic PR 1.

    The trusted PM coordinator supplies the persistent gate, an unspent grant
    for this exact operation, and a trusted single-attempt sender that checks
    the pinned base and head against the destination. The coordinator owns
    evidence verification separately. Never retry an ambiguous submission.
    """
    return gate.dispatch(grant_id, operation, send)
