"""Declarative audience-impact review for role_registry.Registry."""

from copy import deepcopy
import re


def role(owner, scope, skill, *, recipient="pm"):
    objects = list(scope)
    return dict(id=owner, version="1", authority="report", recipient=recipient,
                responsibility="Identify whose actions change and which explanations need revision",
                managed_objects=objects, applicability=objects.copy(), allowed_skills=[skill])


def _filled(row, fields):
    return all(isinstance(row.get(k), str) and row[k].strip() for k in fields)


def assess(role, change, inventory, revision):
    """Return a revision-bound report, leaving unresolved coverage open for inquiry."""
    links = ("feature_xid", "requirement_xid")
    details = (*links, "audience", "from_version", "to_version", "after", "rationale")
    coverage = [row for row in inventory if all(row.get(k) == change.get(k) for k in links)]
    report = deepcopy({k: change.get(k) for k in (*details, "before", "evidence")})
    report.update(role=role["id"], recipient=role["recipient"], revision=revision,
                  investigated_scope=list(role["applicability"]), coverage=deepcopy(coverage))

    def missing(question):
        return dict(report, status="unanswered", outcome="missing_explanation", question=question)

    if not all(isinstance(change.get(k), str) and re.fullmatch("[A-F0-9]{12}", change[k])
               for k in links):
        return missing("Which feature and requirement XIDs identify this change?")
    if not coverage:
        return missing("Where should this feature and requirement be explained to the audience?")
    if not _filled(change, details) or not isinstance(change.get("before"), str):
        return missing("Which audience actions and versions were compared and why?")
    refs = report["evidence"]
    if not isinstance(refs, list) or not refs or not all(
            isinstance(ref, dict) and _filled(ref, ("ref",)) for ref in refs):
        return missing("What validation evidence supports this comparison?")
    fields = ("language", "path", "command", "diagram", "channel", "reason")
    if not all(_filled(row, fields) for row in coverage) or not (
            {"ja", "en"} <= {row["language"] for row in coverage}):
        return missing("Which JA and EN sources, commands and diagrams cover this action, and why there?")

    changed = report["before"] != report["after"]
    action = report["before"] or "no prior action"
    impact = f"{report['audience']} move from {action} to {report['after']}" if changed else (
        f"{report['audience']} continue to use {action}")
    return dict(report, status="answered", outcome="update_needed" if changed else "no_impact",
                impact=impact, consequence="Revise the linked explanations." if changed else report["rationale"],
                uncertainty="Launch, release and publication require separate evidence." if changed
                else "Limited to the investigated scope and versions.", dissent="")
