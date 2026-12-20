"""Coordinate synthetic Site previews across Desktop clients sharing one ledger."""

from functools import partial
import json
from pathlib import Path
import tempfile
from unittest.mock import Mock

import pytest

from xrefkit_skills_project_management import site_update
from .test_explanation import NEW, OLD, SKILL, SOURCE, change, inventory, originals, review, site
from .test_reservations import DENIED, X, Y, Job, offline, request, seed


@pytest.mark.parametrize("released", [False, True])
def test_site_coordination(tmp_path, monkeypatch, offline, change, inventory, site, released):
    monkeypatch.setattr(site_update, "mkdtemp", partial(tempfile.mkdtemp, dir=tmp_path))
    writer = request("launch", X)
    reader = request("site", Y, reads=(X,))
    evidence = seed(tmp_path, writer, reader)
    assert (evidence.draft, evidence.publish) == ("allowed", "dependent")
    assert evidence.order == ((writer.id, 1), (reader.id, 1))

    lead = Job(tmp_path, writer, desktop=True)
    final = Job(tmp_path, reader, desktop=True)
    draft, stale, rival = [Job(tmp_path, reader, phase="draft", desktop=True) for _ in range(3)]
    clients = (lead, final, draft, stale, rival)
    assert len({job.root for job in clients}) == len(clients)
    for job in clients:
        job.current["changes"] = writer.changes if job is lead else ()

    project, edits = site
    before = originals(project)
    local = project / SKILL
    local.parent.mkdir(parents=True)
    local.write_bytes((SOURCE / SKILL).read_bytes())
    case, report = review(change, inventory)
    procedure = dict(skill_id="site_update", version="1", path=SKILL.as_posix())
    case.resolve = site_update.register(project, procedure)
    assert not case.collect().unanswered
    assert (report["status"], report["outcome"]) == ("answered", "update_needed")
    envelope = case.propose()
    plan = json.loads(envelope.evidence_bytes)["plan"]
    tasks = {task["id"]: task for group in plan["work_groups"] for task in group["tasks"]}
    assert not tasks["draft"]["depends_on"]
    assert set(tasks["final"]["depends_on"]) == {"draft", "launch"}

    entries = []

    def host(key, payload):
        entries.append(key)
        assert payload["work"] == tasks[key]

        def verify(kind, subject):
            if key != "final":
                return None
            assert lead.row()["state"] == "verified_completed"
            if subject["version"] == change["to_version"]:
                if kind == "launch" and subject["command"] == NEW:
                    return "checks/launch"
                if kind == "release" and released:
                    return "checks/release"
            return None

        return site_update.stage(project, report, edits, verify)

    def dispatch(key):
        return case.reg.dispatch(envelope, key, partial(host, key))

    def check_preview(result, *, command_final):
        assert result["command_final"] is command_final
        assert result["available"] is (command_final and released)
        assert result["published"] is False
        assert result["validation"]["ok"]
        root, preview = Path(result["staged_root"]), Path(result["preview"])
        for directory in (root, preview):
            assert directory.resolve().is_relative_to(tmp_path.resolve())
            assert not directory.resolve().is_relative_to(project.resolve())
        for row in inventory:
            path = Path(row["path"])
            staged = (root / path).read_bytes()
            assert staged != before[path]
            assert (preview / row["language"] / "index.html").read_bytes() == staged
            if command_final:
                assert NEW.encode() in staged and OLD.encode() not in staged
        assert originals(project) == before

    def denied(job, execute, **options):
        prior = {row["executionID"] for row in job.rows()}
        calls = execute.call_count
        with pytest.raises(DENIED):
            job.desktop(execute=execute, **options)
        assert execute.call_count == calls
        assert {row["executionID"] for row in job.rows()} == prior

    def revoke():
        stale.current["permitted"] = False
        return True

    draft_callback = Mock(side_effect=partial(dispatch, "draft"))
    final_callback = Mock(side_effect=partial(dispatch, "final"))

    def launch():
        active, = draft.rows()
        assert active["dispatch_id"] == lead.dispatch() and X in active["scopes"]
        case.current["eligible"] = [(envelope.digest, "draft")]
        confirm = Mock(side_effect=revoke)
        denied(stale, draft_callback, confirm=confirm)
        confirm.assert_called_once_with()

        check_preview(draft.desktop(execute=draft_callback), command_final=False)
        draft_callback.assert_called_once_with()
        assert Y in draft.row()["scopes"]
        denied(rival, draft_callback)
        assert Y in draft.row()["scopes"]

        draft.current["rechecked"] = True
        draft.reconcile()
        # A fresh reader check alone cannot substitute for launch completion.
        final.current["rechecked"] = True
        denied(final, final_callback)
        with pytest.raises(ValueError):
            dispatch("final")
        assert entries == ["draft"]
        final.current["rechecked"] = False

    launch_callback = Mock(side_effect=launch)
    lead.desktop(execute=launch_callback)
    launch_callback.assert_called_once_with()
    lead.current["rechecked"] = True
    lead.reconcile()
    for job in (lead, draft):
        row = job.row()
        assert row["state"] == "verified_completed" and not row["scopes"]

    denied(final, final_callback)
    final.current["rechecked"] = True
    case.current["eligible"] = [(envelope.digest, "final")]
    check_preview(final.desktop(execute=final_callback), command_final=True)
    final_callback.assert_called_once_with()
    with pytest.raises(ValueError):
        dispatch("final")
    assert entries == ["draft", "final"]
