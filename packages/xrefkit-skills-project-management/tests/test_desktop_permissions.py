import hashlib
import json
import shutil
import sqlite3
from contextlib import closing
from functools import partial
from importlib.metadata import version
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import Mock, call
from uuid import uuid4

import pytest

from xrefkit_skills_project_management import process, progress_screen

if find_spec("xrefkit_skills_project_management.desktop_continuity") is None:
    if version("xrefkit-skills-project-management") != "0.1.15":
        raise ImportError("Missing desktop_continuity outside PM 0.1.15")
    source = Path(progress_screen.__file__).read_bytes().replace(b"\r\n", b"\n")
    published = "080a8b87f1e04f38f97dab4c50384b9ba4b28d95d6e927b3cb990000fe7185bb"
    if hashlib.sha256(source).hexdigest() != published:
        raise ImportError("Missing desktop_continuity with an unrecognized PM progress_screen.py")

    def test_published_pm_fingerprint():
        assert version("xrefkit-skills-project-management") == "0.1.15"
        assert hashlib.sha256(source).hexdigest() == published

    def test_published_pm_requires_approval_for_schedule_baseline(tmp_path):
        from xrefkit_skills_project_management import schedule

        plan = {
            "schema_version": 1, "plan_id": "delivery", "kind": "execution",
            "start": "2026-12-03", "rules_ref": "rules/1",
            "calendar": {"working_weekdays": [0, 1, 2, 3, 4], "holidays": []},
            "tasks": [{"id": "build", "label": "Build", "duration": 2, "depends_on": [],
                       "requirement_xids": [], "evidence_refs": [], "decision_refs": [],
                       "hold_refs": [], "work_ref": "work/build"}],
        }
        metadata = {
            "created_at": "2026-12-03T10:00:00+09:00", "reason": "initial",
            "requirement_xids": [], "evidence_refs": [], "decision_refs": [], "judgment": "reviewed",
            "approval": {"status": "proposed", "actor": None, "record_ref": None},
        }
        with pytest.raises(ValueError, match="baseline requires approved"):
            schedule.save(tmp_path, plan, metadata, baseline=True)
        assert schedule.read_history(tmp_path)["entries"] == []

        metadata["approval"] = {"status": "approved", "actor": "owner", "record_ref": "decisions/detail"}
        revision = schedule.save(tmp_path, plan, metadata, baseline=True)
        assert revision["baseline"] is True
        assert schedule.read_history(tmp_path)["entries"] == [revision]

else:
    from xrefkit_skills_project_management.desktop_continuity import active, finish, submit
    from xrefkit_skills_project_management.desktop_permissions import revoke, run

    INVALID = (ValueError, PermissionError)

    def intake(repo, db, session, scope="Draw a map", extend=False):
        rules = repo / "rules.txt"
        route = dict(action="extend", index=0) if extend else dict(action="new", index=None)
        return submit(
            repo, db, session=session, run=str(uuid4()), pm_ref=str(uuid4()),
            prompt=scope, scope=scope, rules_ref=rules.name,
            rules_sha256=hashlib.sha256(rules.read_bytes()).hexdigest(),
            ask=lambda message: json.dumps(route),
        )

    @pytest.fixture
    def host(tmp_path):
        repo = tmp_path / "repo"
        (repo / "work").mkdir(parents=True)
        (repo / "rules.txt").write_text("Record evidence.", encoding="utf-8")
        session = str(uuid4())
        callbacks = Mock()
        callbacks.confirm.return_value = True
        callbacks.execute.return_value = object()
        with closing(sqlite3.connect(tmp_path / "host.db")) as db:
            ticket = intake(repo, db, session)
            invoke = partial(run, session=session, ticket=ticket, operation="edit",
                             confirm=callbacks.confirm, execute=callbacks.execute)
            yield repo, db, session, ticket, invoke, callbacks

    def test_one_approval_survives_reconnect_and_extension(host):
        repo, db, session, ticket, invoke, callbacks = host
        for operation in ("investigate", "edit", "test", "apply_local"):
            result = invoke(repo, db, operation=operation, verified=operation == "apply_local")
            assert result is callbacks.execute.return_value
        assert callbacks.mock_calls == [call.confirm()] + [call.execute()] * 4
        finish(repo, ticket, "results/map")
        db.commit()
        db.close()
        with closing(sqlite3.connect(repo.parent / "host.db")) as reopened:
            followup = intake(repo, reopened, session, "Add a legend", extend=True)
            assert followup["project"] == ticket["project"]
            assert followup["plan"] != ticket["plan"]
            with pytest.raises(INVALID):
                invoke(repo, reopened)
            assert callbacks.mock_calls == [call.confirm()] + [call.execute()] * 4
            assert invoke(repo, reopened, ticket=followup) is callbacks.execute.return_value
        assert callbacks.mock_calls == [call.confirm()] + [call.execute()] * 5

    @pytest.mark.parametrize("answer", [False, None, 1, "yes"])
    def test_denial_never_grants(host, answer):
        repo, db, _, _, invoke, callbacks = host
        callbacks.confirm.side_effect = [answer, True]
        with pytest.raises(PermissionError):
            invoke(repo, db)
        assert callbacks.mock_calls == [call.confirm()]
        invoke(repo, db)
        assert callbacks.mock_calls == [call.confirm(), call.confirm(), call.execute()]

    def test_exclusions_and_verification_apply_even_with_grant(host):
        repo, db, _, _, invoke, callbacks = host
        for granted in (False, True):
            if granted:
                invoke(repo, db)
                callbacks.reset_mock()
            for op in ("delete", "force", "publish", "change_permissions", "final_acceptance", "unknown"):
                with pytest.raises(PermissionError):
                    invoke(repo, db, operation=op, verified=True)
            for options in ({}, {"verified": False}, {"verified": 1}, {"verified": "yes"}):
                with pytest.raises(PermissionError):
                    invoke(repo, db, operation="apply_local", **options)
            assert callbacks.mock_calls == []

    def test_session_and_project_isolation_and_scoped_revocation(host):
        repo, db, session, ticket, invoke, callbacks = host
        invoke(repo, db)
        with pytest.raises(INVALID):
            invoke(repo, db, session=str(uuid4()))
        assert callbacks.mock_calls == [call.confirm(), call.execute()]
        second = intake(repo, db, session, "Write a poem")
        invoke(repo, db, ticket=second)
        assert callbacks.mock_calls == [call.confirm(), call.execute()] * 2
        revoke(repo, db, session=session, project=ticket["project"])
        callbacks.reset_mock()
        invoke(repo, db, ticket=second)
        assert callbacks.mock_calls == [call.execute()]
        invoke(repo, db)
        assert callbacks.mock_calls == [call.execute(), call.confirm(), call.execute()]

    def test_same_project_requires_separate_session_grants(host):
        repo, db, session, ticket, invoke, callbacks = host
        invoke(repo, db)
        assert callbacks.mock_calls == [call.confirm(), call.execute()]
        callbacks.reset_mock()

        # Simulate a host reassignment so the same live turn matches the second session.
        other = str(uuid4())
        updated = db.execute(
            "UPDATE project_turns SET session=? WHERE run=? AND session=?",
            (other, ticket["run"], session),
        )
        assert updated.rowcount == 1
        assert invoke(repo, db, session=other) is callbacks.execute.return_value
        assert callbacks.mock_calls == [call.confirm(), call.execute()]

        revoke(repo, db, session=session, project=ticket["project"])
        invoke(repo, db, session=other)
        assert callbacks.mock_calls == [call.confirm(), call.execute(), call.execute()]

    @pytest.mark.parametrize("replace", [False, True])
    def test_repository_move_or_replacement_needs_approval(host, replace):
        repo, db, _, ticket, invoke, callbacks = host
        invoke(repo, db)
        other = repo.parent / "other"
        repo.rename(other)
        target = other
        if replace:
            target = shutil.copytree(other, repo)
        active(target, ticket)
        invoke(target, db)
        assert callbacks.mock_calls == [call.confirm(), call.execute()] * 2

    @pytest.mark.parametrize("change", ["rules", "process-history.json", "gantt-history.json",
                                        "run", "revision", "session"])
    @pytest.mark.parametrize("timing", ["before_confirmation", "during_confirmation", "after_grant"])
    def test_live_claim_and_turn_checked_twice(host, change, timing):
        repo, db, _, ticket, invoke, callbacks = host
        root = active(repo, ticket)

        def invalidate():
            if change in ("run", "revision", "session"):
                value = "0" * 64 if change == "revision" else str(uuid4())
                db.execute(f"UPDATE project_turns SET {change} = ?", (value,))
            else:
                path = repo / ticket["rules_ref"] if change == "rules" else root / change
                path.write_bytes(path.read_bytes() + b"\n")
            return True

        if timing == "after_grant":
            assert invoke(repo, db) is callbacks.execute.return_value
            assert callbacks.mock_calls == [call.confirm(), call.execute()]
            callbacks.reset_mock()

        if timing == "during_confirmation":
            callbacks.confirm.side_effect = invalidate
        else:
            invalidate()
        with pytest.raises(INVALID):
            invoke(repo, db)
        assert callbacks.mock_calls == ([call.confirm()] if timing == "during_confirmation" else [])

    def test_failed_turn_revalidation_requires_fresh_confirmation(host):
        repo, db, _, ticket, invoke, callbacks = host
        run_id = ticket["run"]
        original, = db.execute("SELECT revision FROM project_turns WHERE run=?", (run_id,)).fetchone()

        def set_revision(revision):
            updated = db.execute("UPDATE project_turns SET revision=? WHERE run=?", (revision, run_id))
            assert updated.rowcount == 1

        def invalidate_and_confirm():
            set_revision("0" * 64)
            return True

        callbacks.confirm.side_effect = invalidate_and_confirm
        with pytest.raises(INVALID):
            invoke(repo, db)
        assert callbacks.mock_calls == [call.confirm()]

        # Restore only the turn so a premature grant would survive the repair.
        set_revision(original)
        callbacks.confirm.side_effect = None
        assert invoke(repo, db) is callbacks.execute.return_value
        assert callbacks.mock_calls == [call.confirm(), call.confirm(), call.execute()]

    @pytest.mark.parametrize("change", ["review", "rules"])
    def test_extension_after_acceptance_or_rules_change_requires_approval(host, change):
        repo, db, session, ticket, invoke, callbacks = host
        root = active(repo, ticket)
        invoke(repo, db)
        finish(repo, ticket, "results/map")
        if change == "review":
            result = process.current(root)["executions"][ticket["dispatch"]]
            process.record(root, "review", {
                "plan_hash": ticket["plan"], "milestone": "acceptance", "actor": "requester",
                "result": "approved", "date": result["finished_on"], "record_ref": "reviews/map",
                "findings": [], "artifacts": [{"id": "response", "version_ref": "results/map",
                                               "verification_ref": "checks/map"}],
            })
        else:
            (repo / ticket["rules_ref"]).write_text("Record all checks.", encoding="utf-8")
        followup = intake(repo, db, session, "Add a scale", extend=True)
        invoke(repo, db, ticket=followup)
        assert callbacks.mock_calls == [call.confirm(), call.execute()] * 2

    def test_grant_and_revoke_leave_caller_transaction_open(host):
        repo, db, session, ticket, invoke, callbacks = host
        db.execute("CREATE TABLE caller(value INTEGER)")
        db.execute("INSERT INTO caller VALUES (1)")
        invoke(repo, db)
        assert db.in_transaction
        revoke(repo, db, session=session, project=ticket["project"])
        assert db.in_transaction
        db.rollback()
        assert db.execute("SELECT * FROM caller").fetchall() == []
        assert callbacks.mock_calls == [call.confirm(), call.execute()]
