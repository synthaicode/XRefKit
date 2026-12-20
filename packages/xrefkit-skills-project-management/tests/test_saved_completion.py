"""A durable receipt cannot complete a task whose files are no longer intact."""
from .desktop_compat import PUBLISHED_LEGACY


if not PUBLISHED_LEGACY:
    import json

    import pytest

    from .test_desktop_documents import Host, allowed
    from xrefkit_skills_project_management import process, process_blocks, schedule
    from xrefkit_skills_project_management.desktop_documents import Assignment
    from xrefkit_skills_project_management.progress_screen import project_snapshot


    @pytest.mark.parametrize("target", ["product.txt", "run.md", "review.json", "outputs.json", "deleted", "edited"])
    def test_saved_output_rechecked_without_rewriting_history(tmp_path, monkeypatch, target):
        host = Host(tmp_path)
        first = host.turn("new", document=host.doc)
        host.decide(first)
        digest = first["plan_hash"]
        calls = []
        monkeypatch.setattr(process_blocks, "verify_run", lambda *a: None)

        def worker(job):
            calls.append(job["task"])
            folder = host.root / "work/pm-tasks" / job["dispatch_id"]
            folder.mkdir(parents=True)
            def save(name, text):
                path = folder / name
                path.write_bytes(text.encode())
                return dict(path=path.relative_to(host.root).as_posix(), sha256=schedule._hash(path.read_bytes()))
            product = {job["task"]: save("product.txt", "valid")}
            review = save("review.json", '{"status":"pass","reason":"checked"}')
            log = save("run.md", "review-sha256=" + review["sha256"])
            outputs = save("outputs.json", json.dumps(product))
            host.change = "第3工程の条件を追加"
            host.turn("change")
            return dict(dispatch_id=job["dispatch_id"], status="done", finished_on=job["as_of"],
                        products=product, skill_run=log, evidence_refs=[r["path"] for r in (log, review, outputs)])

        def advance():
            return process.advance(host.root, "2026-12-21", Assignment(host.project, digest, allowed, worker))

        advance()
        assert calls == ["k1"]
        proposal = host.turn("replan")
        assert len(proposal["reuse_dispatches"]) == 1
        folder = host.root / "work/pm-tasks" / proposal["reuse_dispatches"][0]
        path = folder / ("review.json" if target in ("deleted", "edited") else target)
        content = path.read_bytes()
        events = process._events(host.root)
        if target == "deleted":
            path.unlink()
        else:
            path.write_bytes(b'{"status":"pass","reason":"tamper"}' if target == "edited" else b'{')
        assert advance()["stop"] == "incomplete_save"
        status = host.turn("status")
        assert status["stop"] == "incomplete_save" and not status["proposal"]
        screen = project_snapshot(host.root)
        node = screen["stages"][0][0]
        assert node["pm_status"] == "blocked" and "未完了" in node["label"]
        assert "未完了" in screen["desktop_status"] and not screen["proposal"]
        with pytest.raises(ValueError, match="未完了"):
            host.decide(proposal, digest)
        assert process._events(host.root) == events and calls == ["k1"]
        path.write_bytes(content)
        assert host.turn("status")["proposal"] == proposal["plan_hash"]
        assert project_snapshot(host.root)["stages"][0][0]["pm_status"] == "done"
        assert process._events(host.root) == events


    @pytest.mark.parametrize("filename", ["desktop-intake.json", "process-history.json", "gantt-history.json"])
    @pytest.mark.parametrize("broken", [b'{"', b'{}', b'\xff'])
    def test_incomplete_save_never_starts_or_overwrites(tmp_path, filename, broken):
        from xrefkit_skills_project_management.desktop_continuity import advance_document

        host = Host(tmp_path)
        first = host.turn("new", document=host.doc)
        host.decide(first)
        path = host.root / filename
        previous = path.read_bytes()
        path.write_bytes(broken)
        assert host.turn("status")["stop"] == "incomplete_save"
        assert host.turn("change")["stop"] == "incomplete_save"
        screen = project_snapshot(host.root)
        assert "未完了" in screen["desktop_status"] and not screen["stages"]
        result = advance_document(tmp_path, session=host.session, project=host.project,
                                  revision=first["plan_hash"], day="2026-12-21", access=allowed,
                                  authorize=allowed, execute=lambda _: pytest.fail("unexpected dispatch"))
        assert result["stop"] == "incomplete_save"
        assert path.read_bytes() == broken
        path.write_bytes(previous)
        assert host.turn("status")["current"] == first["plan_hash"]
