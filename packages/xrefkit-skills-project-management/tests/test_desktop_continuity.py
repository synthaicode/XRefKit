import hashlib
import json
import sqlite3
from contextlib import closing
from importlib.metadata import version
from importlib.util import find_spec
from pathlib import Path
from uuid import uuid4

import pytest

from xrefkit_skills_project_management import process, progress_screen, schedule

if find_spec("xrefkit_skills_project_management.desktop_continuity") is None:
    # Legacy PM 0.1.16 uses the same progress_screen.py as published 0.1.15.
    if version("xrefkit-skills-project-management") not in {"0.1.15", "0.1.16"}:
        raise ImportError("Missing desktop_continuity outside legacy PM 0.1.15 or 0.1.16")
    source = Path(progress_screen.__file__).read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(source).hexdigest() != "080a8b87f1e04f38f97dab4c50384b9ba4b28d95d6e927b3cb990000fe7185bb":
        raise ImportError("Missing desktop_continuity with an unrecognized PM progress_screen.py")

    def test_published_pm_preserves_blocked_work_and_evidence(tmp_path):
        detail = {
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
            "approval": {"status": "approved", "actor": "owner", "record_ref": "decisions/detail"},
        }
        revision = schedule.save(tmp_path, detail, metadata)
        plan = {
            "schema_version": 1, "project": "example", "goal": "Deliver an upgrade", "rules_ref": "rules/1",
            "stakeholders": [{"id": "owner", "authority_ref": "rules/1#owner", "approve_plan": True}],
            "requirements": [
                {"id": "r1", "kind": "deliverable", "text": "Upgrade", "source_ref": "brief/1"},
                {"id": "r2", "kind": "process", "text": "Maintain availability", "source_ref": "brief/1"},
            ],
            "policies": [{"id": "p1", "text": "Review rollback", "requirements": ["r2"],
                          "decision_ref": "decisions/policy"}],
            "milestones": [
                {"id": key, "purpose": key, "reviewers": ["owner"], "requirements": ["r1", "r2"],
                 "policies": ["p1"], "criteria": ["Meets brief"], "artifacts": ["report"],
                 "planned_date": None}
                for key in ("design", "acceptance")
            ],
            "work_groups": [{"id": "implementation", "from": "design", "to": "acceptance",
                             "purpose": "Implement change", "tasks": [
                {"id": "build", "detail_plan": "delivery", "skill": "implementation_flow",
                 "skill_version": "1", "capability": "implement", "completion": "code complete",
                 "verification": "suite passes"},
            ]}],
            "detail_plans": [{"id": "delivery", "source": revision["source"],
                              "plan_hash": revision["plan_hash"]}],
            "reuse": [],
        }
        plan["execution_order"] = [{"detail_plan": "delivery", "task": "build"}]
        digest = process.record(tmp_path, "propose", plan)["plan_hash"]
        process.record(tmp_path, "approve", {
            "plan_hash": digest, "previous": None, "reason": "reviewed",
            "decisions": [{"id": "owner", "record_ref": "decisions/process"}],
        })
        process.record(tmp_path, "review", {
            "plan_hash": digest, "milestone": "design", "actor": "owner", "result": "approved",
            "date": "2026-12-03", "record_ref": "decisions/design/1", "findings": [],
            "artifacts": [{"id": "report", "version_ref": "report/1", "verification_ref": "verification/1"}],
        })

        def runner(request):
            assert request["task"] == "build"
            return {"dispatch_id": request["dispatch_id"], "status": "blocked",
                    "reason": "Input unavailable", "evidence_refs": ["input/check"]}

        process.advance(tmp_path, "2026-12-03", runner)
        snapshot = progress_screen.project_snapshot(tmp_path)
        node, = [node for stage in snapshot["stages"] for node in stage]
        assert node["task"] == "build"
        assert node["pm_status"] == "blocked"
        assert node["evidence_refs"] == ["input/check"]

else:
    from xrefkit_skills_project_management.desktop_continuity import (
        NeedsDecision,
        active,
        finish,
        submit,
    )


    def uid():
        return str(uuid4())


    @pytest.fixture
    def host(tmp_path):
        repo = tmp_path / "repo"
        (repo / "work").mkdir(parents=True)
        session = uid()
        with closing(sqlite3.connect(":memory:")) as db:

            def send(scope, action="new", index=None, **overrides):
                sid = overrides.get("session", session)
                rules = repo / f"{sid}.txt"
                if not rules.exists():
                    rules.write_text("Record the result.", encoding="utf-8")

                def ask(message):
                    assert isinstance(message, str)
                    return json.dumps({"action": action, "index": index})

                params = dict(session=sid, run=uid(), pm_ref=uid(), prompt=scope, scope=scope,
                              rules_ref=rules.name, rules_sha256=hashlib.sha256(rules.read_bytes()).hexdigest(),
                              ask=ask)
                params.update(overrides)
                return submit(repo, db, **params)

            yield repo, db, send


    def nodes(root):
        stages = progress_screen.project_snapshot(root)["stages"]
        return [node for stage in stages for node in stage]


    def events(root):
        return json.loads((root / "process-history.json").read_text(encoding="utf-8"))["events"]


    def test_extensions_preserve_actuals_and_leave_acceptance_pending(host):
        repo, db, send = host
        run = uid()
        scopes = ["Build a chart", "Add labels", "Add a legend"]
        ticket = send(scopes[0], run=run)
        assert ticket["run"] == ticket["project"] == run
        root = active(repo, ticket)
        tasks = []
        completed = {}
        for i, scope in enumerate(scopes):
            if i:
                previous = ticket
                history = schedule.read_history(root)["entries"]
                prior = events(root)
                ticket = send(scope, "extend", 0)
                assert ticket["project"] == run
                assert ticket["plan"] != previous["plan"]
                assert active(repo, ticket) == root
                assert events(root)[:len(prior)] == prior
                entries = schedule.read_history(root)["entries"]
                assert entries[:len(history)] == history
                snapshot = next(e for e in reversed(entries[len(history):]) if e["type"] == "snapshot")
                document = json.loads((root / snapshot["source"]).read_text(encoding="utf-8"))
                rows = document["plan"]["tasks"]
                assert [row["id"] for row in rows] == tasks + [ticket["task"]]
                assert rows[-1]["depends_on"] == [{"task": tasks[-1], "type": "FS", "lag": 0}]
                for task, result in completed.items():
                    actual = document["snapshot"]["tasks"][task]
                    assert actual["actual_start"] == result["as_of"]
                    assert actual["actual_finish"] == result["finished_on"]
                    assert actual["remaining"] == 0
                    assert actual["evidence_refs"] == result["evidence_refs"]

            state = process.current(root)
            assert state["plan_hash"] == ticket["plan"]
            plan = state["plan"]
            assert plan["schema_version"] == 1
            group, = plan["work_groups"]
            milestone, = plan["milestones"]
            assert group["id"] == "delivery"
            assert group["to"] == milestone["id"] == "acceptance"
            assert [r["text"] for r in plan["requirements"]] == scopes[:i + 1]
            assert ticket["task"] not in tasks
            tasks.append(ticket["task"])
            assert [t["id"] for t in group["tasks"]] == tasks
            assert state["executions"][ticket["dispatch"]]["status"] == "running"
            evidence = f"results/chart-{i}.txt"
            finish(repo, ticket, evidence)
            result = process.current(root)["executions"][ticket["dispatch"]]
            assert result["status"] == "done"
            assert evidence in result["evidence_refs"]
            completed[ticket["task"]] = result
            assert process.status(root, result["finished_on"])["pending_confirmations"] == ["acceptance"]
            screen = nodes(root)
            assert [n["task"] for n in screen] == tasks
            for node in screen:
                assert node["pm_status"] == "done"
                assert node["evidence_refs"] == completed[node["task"]]["evidence_refs"]

        assert db.execute("SELECT DISTINCT project FROM project_turns").fetchall() == [(run,)]
        assert db.execute("SELECT count(*) FROM project_turns").fetchone() == (3,)


    def test_resume_revises_blocked_task_and_rejects_old_dispatch(host):
        repo, _, send = host
        first = send("Draw a map")
        root = active(repo, first)
        finish(repo, first, "results/missing.txt", blocked="Missing coordinates")
        blocked, = nodes(root)
        assert blocked["pm_status"] == "blocked"
        history = events(root)
        with pytest.raises(NeedsDecision):
            send("Add a scale", "extend", 0)
        retry = send("Draw a map", "resume", 0)
        assert active(repo, retry) == root
        assert retry["project"] == first["project"]
        assert retry["task"] == first["task"]
        assert retry["plan"] != first["plan"]
        assert retry["dispatch"] != first["dispatch"]
        assert events(root)[:len(history)] == history
        with pytest.raises(ValueError):
            finish(repo, first, "results/stale.txt")
        finish(repo, retry, "results/map.txt")
        node, = nodes(root)
        assert node["pm_status"] == "done"
        assert "results/map.txt" in node["evidence_refs"]
        assert process.current(root)["confirmed"] == []


    @pytest.mark.parametrize("action,index", [
        ("clarify", None), ("extend", -1), ("extend", 2), ("extend", False),
        ("resume", 0), ("new", 0),
    ])
    def test_uncertain_or_invalid_route_leaves_independent_projects_intact(host, action, index):
        repo, db, send = host
        roots = []
        for scope in ("Draw a map", "Write a poem"):
            ticket = send(scope)
            assert ticket["project"] == ticket["run"]
            roots.append(active(repo, ticket))
            finish(repo, ticket, "results/output.txt")
        assert roots[0] != roots[1]
        before = [events(root) for root in roots]
        with pytest.raises(NeedsDecision):
            send("Revise it", action, index)
        assert [events(root) for root in roots] == before
        assert db.execute("SELECT count(*) FROM project_turns").fetchone() == (2,)


    def test_routing_only_sees_projects_from_current_session(host):
        repo, db, send = host
        first = send("Draw a lighthouse")
        finish(repo, first, "results/tower.txt")
        other = uid()
        second = send("Draw a bridge", session=other)
        finish(repo, second, "results/bridge.txt")
        messages = []

        def choose(message):
            messages.append(message)
            return json.dumps({"action": "extend", "index": 0})

        followup = send("Add shadows", session=other, ask=choose)
        assert messages and all("lighthouse" not in m for m in messages)
        assert followup["project"] == second["project"] != first["project"]
        rows = db.execute("SELECT project, run FROM project_turns WHERE session=?", (other,))
        assert set(rows) == {(second["project"], t["run"]) for t in (second, followup)}


    @pytest.mark.parametrize("bad", [
        {"run": uuid4().hex}, {"pm_ref": "invalid"}, {"session": "invalid"},
        {"rules_sha256": "0" * 64}, {"rules_sha256": "bad"}, {"rules_ref": "../outside.txt"},
    ])
    def test_invalid_intake_cannot_create_project(host, bad):
        repo, _, send = host
        (repo.parent / "outside.txt").write_text("Record the result.", encoding="utf-8")
        with pytest.raises(ValueError):
            send("Draw a chart", **bad)
        assert not list((repo / "work").iterdir())


    @pytest.mark.parametrize("filename", ["process-history.json", "gantt-history.json"])
    def test_changed_history_invalidates_outstanding_ticket(host, filename):
        repo, _, send = host
        ticket = send("Draw a chart")
        root = active(repo, ticket)
        path = root / filename
        path.write_bytes(path.read_bytes() + b"\n")
        with pytest.raises(ValueError):
            active(repo, ticket)
        with pytest.raises(ValueError):
            finish(repo, ticket, "results/stale.txt")
        assert process.current(root)["executions"][ticket["dispatch"]]["status"] == "running"


    def test_active_duplicate_and_stale_requests_cannot_change_history(host):
        repo, _, send = host
        ticket = send("Draw a chart")
        root = active(repo, ticket)
        before = events(root), schedule.read_history(root)
        with pytest.raises(ValueError):
            send("Add units", "extend", 0)
        with pytest.raises(ValueError):
            active(repo, dict(ticket, project="../outside"))
        with pytest.raises(ValueError):
            finish(repo, dict(ticket, plan="0" * 64), "results/stale.txt")
        assert (events(root), schedule.read_history(root)) == before
        finish(repo, ticket, "results/chart.txt")
        before = events(root), schedule.read_history(root)
        with pytest.raises(ValueError):
            finish(repo, ticket, "results/duplicate.txt")
        with pytest.raises((ValueError, sqlite3.IntegrityError)):
            send("Add units", "extend", 0, run=ticket["run"])
        assert (events(root), schedule.read_history(root)) == before
