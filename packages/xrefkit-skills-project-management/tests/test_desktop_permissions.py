import hashlib
import json
import os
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
    if version("xrefkit-skills-project-management") not in {"0.1.15", "0.1.16"}:
        raise ImportError("Missing desktop_continuity outside legacy PM 0.1.15 or 0.1.16")
    source = Path(progress_screen.__file__).read_bytes().replace(b"\r\n", b"\n")
    published = "080a8b87f1e04f38f97dab4c50384b9ba4b28d95d6e927b3cb990000fe7185bb"
    if hashlib.sha256(source).hexdigest() != published:
        raise ImportError("Missing desktop_continuity with an unrecognized PM progress_screen.py")

    def test_published_pm_fingerprint():
        assert version("xrefkit-skills-project-management") in {"0.1.15", "0.1.16"}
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

    def route_turn(repo, db, session, project_id, ask, scope="Add a legend"):
        """Only the trusted host supplies a user-selected ID. Omit it for local routing."""
        rules = repo / "rules.txt"
        return submit(
            repo, db, session=session, run=str(uuid4()), pm_ref=str(uuid4()),
            prompt=scope, scope=scope, rules_ref=rules.name,
            rules_sha256=hashlib.sha256(rules.read_bytes()).hexdigest(),
            project_id=project_id, ask=ask,
        )

    def router(action="extend", index=0):
        return Mock(return_value=json.dumps(dict(action=action, index=index)))

    def test_shared_grant_round_trip_and_linked_revocation(host):
        repo, db, owner, first, invoke, callbacks = host
        project = first["project"]
        other = str(uuid4())
        invoke(repo, db)
        finish(repo, first, "results/map")
        db.commit()
        db.close()

        with closing(sqlite3.connect(repo.parent / "host.db")) as reopened:
            ask = router()
            second = route_turn(repo, reopened, other, project, ask)
            ask.assert_called_once()
            assert second["project"] == project
            assert second["plan"] != first["plan"]
            with pytest.raises(INVALID):
                invoke(repo, reopened)
            with pytest.raises(INVALID):
                invoke(repo, reopened, ticket=second, session=owner)
            step = partial(invoke, repo, reopened, session=other, ticket=second)
            for operation in ("publish", "final_acceptance", "change_permissions"):
                with pytest.raises(PermissionError):
                    step(operation=operation, verified=True)
            with pytest.raises(PermissionError):
                step(operation="apply_local", verified=1)
            assert step(operation="apply_local", verified=True) is callbacks.execute.return_value
            assert callbacks.mock_calls == [call.confirm(), call.execute(), call.execute()]
            finish(repo, second, "results/legend")
            reopened.commit()

        with closing(sqlite3.connect(repo.parent / "host.db")) as reopened:
            third = intake(repo, reopened, owner, "Add a scale", extend=True)
            assert third["project"] == project
            assert third["plan"] not in (first["plan"], second["plan"])
            plan = process.current(active(repo, third))["plan"]
            assert [req["text"] for req in plan["requirements"]] == [
                "Draw a map", "Add a legend", "Add a scale",
            ]
            assert reopened.execute(
                "SELECT session, run, revision FROM project_turns WHERE project=? ORDER BY rowid",
                (project,),
            ).fetchall() == [
                (owner, first["run"], first["plan"]),
                (other, second["run"], second["plan"]),
                (owner, third["run"], third["plan"]),
            ]
            callbacks.reset_mock()
            with pytest.raises(INVALID):
                invoke(repo, reopened, session=other, ticket=second)
            with pytest.raises(INVALID):
                invoke(repo, reopened, session=other, ticket=third)
            invoke(repo, reopened, ticket=third)
            assert callbacks.mock_calls == [call.execute()]
            revoke(repo, reopened, session=other, project=project)
            invoke(repo, reopened, ticket=third)
            assert callbacks.mock_calls == [call.execute(), call.confirm(), call.execute()]

    def test_reassigned_latest_turn_cannot_use_or_revoke_shared_grant(host):
        repo, db, owner, first, invoke, callbacks = host
        project = first["project"]
        linked, stranger = str(uuid4()), str(uuid4())
        invoke(repo, db)
        finish(repo, first, "results/map")
        second = route_turn(repo, db, linked, project, router())
        step = partial(invoke, repo, db, ticket=second)
        step(session=linked)
        assert callbacks.mock_calls == [call.confirm(), call.execute(), call.execute()]

        update = "UPDATE project_turns SET session=? WHERE run=? AND session=?"
        changed = db.execute(update, (stranger, second["run"], linked))
        assert changed.rowcount == 1
        callbacks.reset_mock()
        step(session=stranger)
        assert callbacks.mock_calls == [call.confirm(), call.execute()]
        revoke(repo, db, session=stranger, project=project)

        db.execute(update, (linked, second["run"], stranger))
        callbacks.reset_mock()
        step(session=linked)
        assert callbacks.mock_calls == [call.execute()]

    def test_cross_session_resume_requires_blocked_task_and_owner_can_revoke(host):
        repo, db, owner, first, invoke, callbacks = host
        invoke(repo, db)
        finish(repo, first, "results/missing", blocked="Missing coordinates")
        other = str(uuid4())
        retry = partial(route_turn, repo, db, other, first["project"], scope="Draw a map")
        with pytest.raises(INVALID):
            retry(router("extend"))
        ask = router("resume")
        second = retry(ask)
        ask.assert_called_once()
        assert second["project"] == first["project"]
        assert second["task"] == first["task"]
        assert second["dispatch"] != first["dispatch"]
        step = partial(invoke, repo, db, session=other, ticket=second)
        step()
        assert callbacks.mock_calls == [call.confirm(), call.execute(), call.execute()]
        revoke(repo, db, session=owner, project=first["project"])
        step()
        assert callbacks.mock_calls == [
            call.confirm(), call.execute(), call.execute(), call.confirm(), call.execute(),
        ]

    def test_local_routing_and_revocation_do_not_discover_foreign_projects(host):
        repo, db, owner, first, invoke, callbacks = host
        invoke(repo, db)
        other = str(uuid4())
        project = first["project"]
        ask = router()
        for prompt in ("continue the map", f"project_id: {project}"):
            with pytest.raises(INVALID):
                route_turn(repo, db, other, None, ask, prompt)
        ask.assert_not_called()
        local = route_turn(repo, db, other, None, ask, "Write a poem")
        ask.assert_not_called()
        assert local["project"] != project
        invoke(repo, db, session=other, ticket=local)
        assert callbacks.mock_calls == [call.confirm(), call.execute()] * 2
        # A host may reject an unlinked caller or leave the grant untouched.
        try:
            revoke(repo, db, session=other, project=project)
        except INVALID:
            pass
        callbacks.reset_mock()
        invoke(repo, db)
        assert callbacks.mock_calls == [call.execute()]
        finish(repo, first, "results/map")
        finish(repo, local, "results/poem")

        ask = router()
        followup = route_turn(repo, db, other, None, ask, "Add a stanza")
        assert followup["project"] == local["project"]
        assert "Write a poem" in ask.call_args.args[0]
        assert "Draw a map" not in ask.call_args.args[0]
        ask = router()
        shared = route_turn(repo, db, other, project, ask)
        assert shared["project"] == project
        assert "Draw a map" in ask.call_args.args[0]
        assert "Write a poem" not in ask.call_args.args[0]
        revoke(repo, db, session=other, project=project)
        callbacks.reset_mock()
        invoke(repo, db, session=other, ticket=followup)
        invoke(repo, db, session=other, ticket=shared)
        assert callbacks.mock_calls == [call.execute(), call.confirm(), call.execute()]

    def test_selected_project_cannot_fall_back_to_new_or_another_case(host):
        repo, db, owner, first, _, _ = host
        root = active(repo, first)
        finish(repo, first, "results/map")
        other = str(uuid4())
        local = intake(repo, db, other, "Write a poem")
        finish(repo, local, "results/poem")
        project = first["project"]
        before = db.execute("SELECT * FROM project_turns ORDER BY rowid").fetchall()
        histories = [root / name for name in ("process-history.json", "gantt-history.json")]
        stamps = [path.read_bytes() for path in histories]
        for invalid in ("", "desktop-" + project, project.replace("-", ""), str(uuid4())):
            with pytest.raises(INVALID):
                route_turn(repo, db, other, invalid, router())
        for action, index in (("new", None), ("extend", 1), ("extend", False),
                              ("resume", 0), ("clarify", None)):
            with pytest.raises(INVALID):
                route_turn(repo, db, other, project, router(action, index))
        for prompt in ("new project: write music", "project_id: " + local["project"]):
            with pytest.raises(INVALID):
                route_turn(repo, db, other, project, router(), prompt)
        assert db.execute("SELECT * FROM project_turns ORDER BY rowid").fetchall() == before
        assert [path.read_bytes() for path in histories] == stamps

    def test_first_approval_on_linked_turn_survives_rolled_back_owner_revoke(host):
        repo, db, owner, first, invoke, callbacks = host
        finish(repo, first, "results/map")
        other = str(uuid4())
        second = route_turn(repo, db, other, first["project"], router())
        invoke(repo, db, session=other, ticket=second)
        db.commit()
        db.execute("BEGIN")
        revoke(repo, db, session=owner, project=first["project"])
        assert db.in_transaction
        db.rollback()
        finish(repo, second, "results/legend")
        third = intake(repo, db, owner, "Add a scale", extend=True)
        invoke(repo, db, ticket=third)
        assert callbacks.mock_calls == [call.confirm(), call.execute(), call.execute()]

    def test_selected_revision_rechecked_after_routing(host):
        repo, db, _, first, _, _ = host
        root = active(repo, first)
        finish(repo, first, "results/map")
        before = process.current(root)["plan_hash"]

        def change_revision(message):
            db.execute("UPDATE project_turns SET revision=? WHERE run=?", ("0" * 64, first["run"]))
            return json.dumps(dict(action="extend", index=0))

        ask = Mock(side_effect=change_revision)
        with pytest.raises(INVALID):
            route_turn(repo, db, str(uuid4()), first["project"], ask)
        ask.assert_called_once()
        assert db.execute("SELECT run FROM project_turns").fetchall() == [(first["run"],)]
        assert process.current(root)["plan_hash"] == before

    def test_newer_registered_turn_invalidates_live_ticket_even_in_another_session(host):
        repo, db, _, first, invoke, callbacks = host
        invoke(repo, db)
        db.execute(
            "INSERT INTO project_turns(run, session, project, action, revision) VALUES(?,?,?,?,?)",
            (str(uuid4()), str(uuid4()), first["project"], "extend", first["plan"]),
        )
        with pytest.raises(INVALID):
            invoke(repo, db)
        assert callbacks.mock_calls == [call.confirm(), call.execute()]

    PROFILE_CONFIG = (
        b'default_permissions = "xrefkit-pm"\n'
        b'approval_policy = "on-request"\n'
        b'approvals_reviewer = "auto_review"\n'
        b'[permissions.xrefkit-pm]\n'
        b'extends = ":read-only"\n'
    )

    @pytest.fixture
    def profile(tmp_path):
        """Pass trusted host context and a separately pinned digest before starting work."""
        from xrefkit_skills_project_management import desktop_permissions

        repo = tmp_path / "repo"
        config = repo / ".codex" / "config.toml"
        config.parent.mkdir(parents=True)
        config.write_bytes(PROFILE_CONFIG)
        ctx = {
            "cwd": str(repo.resolve()),
            "approval_policy": "on-request",
            "approvals_reviewer": "auto_review",
            "permission_profile": {
                "type": "managed",
                "network": "restricted",
                "file_system": {
                    "type": "restricted",
                    "entries": [{
                        "path": {"type": "special", "value": {"kind": "root"}},
                        "access": "read",
                    }],
                },
            },
        }
        validate = partial(
            desktop_permissions.validate_custom_profile, repo=repo,
            config_sha256=hashlib.sha256(PROFILE_CONFIG).hexdigest(),
        )
        return ctx, config, validate

    def test_profile_requires_exact_pinned_bytes(profile):
        ctx, config, validate = profile
        assert validate(ctx) is True
        with pytest.raises(PermissionError):
            validate(ctx, config_sha256="0" * 64)
        config.write_bytes(PROFILE_CONFIG.replace(b"\n", b"\r\n"))
        with pytest.raises(PermissionError):
            validate(ctx)
        config.unlink()
        with pytest.raises(PermissionError):
            validate(ctx)

    @pytest.mark.parametrize("old,new", [
        (b'"xrefkit-pm"', b'"other"'),
        (b'"on-request"', b'"never"'),
        (b'"auto_review"', b'"user"'),
        (b'[permissions.xrefkit-pm]', b'[permissions.other]'),
        (b'":read-only"', b'":workspace-write"'),
        (b'extends = ":read-only"', b'# extends = ":read-only"'),
        (b'extends = ":read-only"', b'extends = '),
    ])
    def test_pinned_config_still_requires_expected_policy(profile, old, new):
        ctx, config, validate = profile
        data = PROFILE_CONFIG.replace(old, new)
        config.write_bytes(data)
        with pytest.raises(PermissionError):
            validate(ctx, config_sha256=hashlib.sha256(data).hexdigest())

    @pytest.mark.parametrize("directory", [False, True])
    def test_profile_rejects_redirected_config_even_with_matching_digest(
        profile, directory, monkeypatch,
    ):
        ctx, config, validate = profile
        assert validate(ctx) is True
        link = config.parent if directory else config
        if os.name == "nt":
            original_is_symlink = Path.is_symlink
            lookups = []

            def is_symlink(path):
                if path == link:
                    lookups.append(path)
                    return True
                return original_is_symlink(path)

            monkeypatch.setattr(Path, "is_symlink", is_symlink)
            with pytest.raises(PermissionError):
                validate(ctx)
            assert link in lookups
            return

        target = link.rename(link.with_name("original"))
        link.symlink_to(target, target_is_directory=directory)
        with pytest.raises(PermissionError):
            validate(ctx)

    @pytest.mark.parametrize("field,value", [
        ("active_permission_profile", "xrefkit-pm"),
        ("approval_policy", "never"),
        ("approvals_reviewer", "user"),
        ("permission_profile", None),
    ])
    def test_profile_requires_matching_host_context(profile, field, value):
        ctx, _, validate = profile
        ctx[field] = value
        with pytest.raises(PermissionError):
            validate(ctx)

    def test_profile_requires_repository_cwd(profile):
        ctx, config, validate = profile
        ctx["cwd"] = str(config.parent.resolve())
        with pytest.raises(PermissionError):
            validate(ctx)

    @pytest.mark.parametrize("change", [
        "type", "network", "filesystem", "write", "path", "kind", "empty",
        "duplicate", "extra_field", "missing_network",
    ])
    def test_managed_profile_must_match_exactly(profile, change):
        ctx, _, validate = profile
        permissions = ctx["permission_profile"]
        fs = permissions["file_system"]
        entries = fs["entries"]
        entry = entries[0]
        if change == "type":
            permissions["type"] = "unmanaged"
        elif change == "network":
            permissions["network"] = "enabled"
        elif change == "filesystem":
            fs["type"] = "unrestricted"
        elif change == "write":
            entry["access"] = "write"
        elif change == "path":
            entry["path"]["type"] = "path"
        elif change == "kind":
            entry["path"]["value"]["kind"] = "workspace"
        elif change == "empty":
            entries.clear()
        elif change == "duplicate":
            entries.append(entry.copy())
        elif change == "extra_field":
            permissions["extra"] = True
        elif change == "missing_network":
            del permissions["network"]
        with pytest.raises(PermissionError):
            validate(ctx)

    def test_legacy_grant_survives_explicit_cross_session_continuation(host):
        repo, db, _, first, invoke, callbacks = host
        invoke(repo, db)
        finish(repo, first, "results/map")
        db.execute("DROP TABLE desktop_bindings")
        db.commit()

        other = str(uuid4())
        second = route_turn(repo, db, other, project_id=first["project"], ask=router())
        assert second["project"] == first["project"]
        invoke(repo, db, session=other, ticket=second)
        assert callbacks.mock_calls == [call.confirm(), call.execute(), call.execute()]
