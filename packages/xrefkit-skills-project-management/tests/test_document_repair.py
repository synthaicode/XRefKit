"""Failures in a text attempt must not open a new dispatch or a new plan."""
from .desktop_compat import PUBLISHED_LEGACY


if not PUBLISHED_LEGACY:
    import json
    import pytest
    from xrefkit_skills_project_management import task_runner, task_skill


    @pytest.mark.parametrize("outcome", ["pass", "blocked", "missing", "invalid"])
    def test_bounded_document_repair(tmp_path, monkeypatch, outcome):
        calls, opened, finished = [], [], []
        request = dict(dispatch_id="a"*64, project_id="p", stage="skill_run", as_of="2026-12-20",
                       plan_hash="b"*64, work={"outputs": ["answer"]})

        def ask(mode, folder, name, prompt, payload):
            calls.append(name)
            if len(calls) == 1 or outcome == "invalid":
                raise json.JSONDecodeError("bad format", "", 0)
            if name.startswith("execution"):
                if outcome == "missing":
                    return dict(status="blocked", reason="requires user decision")
                assert payload["plan_hash"] == request["plan_hash"]
                return dict(status="done", products={"answer": name})
            return dict(status="blocked" if calls.count("quality") == 1 else outcome, reason="review")

        monkeypatch.setattr(task_runner, "_ask", ask)
        monkeypatch.setattr(task_skill, "open_task", lambda *a: (opened.append(1), "procedure"))
        monkeypatch.setattr(task_skill, "inputs", lambda *a: {})
        monkeypatch.setattr(task_skill, "finish", lambda *a: finished.append(1) or {"path": "log"})
        if outcome == "invalid":
            assert task_runner.run(tmp_path, "responses", request)["status"] == "blocked"
            assert len(calls) == 3
            return
        result = task_runner.run(tmp_path, "responses", request)
        assert result["dispatch_id"] == request["dispatch_id"] and opened == [1]
        assert calls[:2] == ["execution", "execution"]
        assert calls[2:] == ([] if outcome == "missing" else ["quality", "execution", "quality"])
        assert finished == ([1] if outcome == "pass" else [])
        assert result["status"] == ("done" if outcome == "pass" else "blocked")

    def test_completed_result_during_analysis_keeps_receipt(tmp_path, monkeypatch):
        from .test_desktop_documents import Host, allowed, uid
        from xrefkit_skills_project_management import process, process_blocks, schedule
        from xrefkit_skills_project_management.desktop_documents import Assignment

        host = Host(tmp_path)
        first = host.turn("new", document=host.doc)
        host.decide(first)
        digest = first["plan_hash"]
        monkeypatch.setattr(process_blocks, "verify_run", lambda *args: None)
        pending = []

        def worker(job):
            pending.append(job)
            raise ValueError("result not yet known")

        process.advance(host.root, "2026-12-21", Assignment(host.project, digest, allowed, worker))
        job, = pending
        key = job["task"]
        path = host.root / key
        path.write_bytes(key.encode())
        product = dict(path=key, sha256=schedule._hash(path.read_bytes()))
        completed = []

        def analyze(request):
            if not completed:
                completed.append(process.record(host.root, "task_result", dict(
                    dispatch_id=job["dispatch_id"], status="done", evidence_refs=[key],
                    products={key: product}, skill_run=product, finished_on=job["as_of"])))
            return host.analyze(request)

        host.change = "第3工程の差分を追加"
        run = uid()
        result = host.turn("change", analyzer=analyze, run=run)
        assert result["stop"] == "awaiting_plan_approval", result
        assert result["reuse_dispatches"] == [job["dispatch_id"]]
        assert host.turn("change", analyzer=analyze, run=run) == result
        assert len(host.turn("status")["revisions"]) == 2


    @pytest.mark.parametrize("body", ['{"x":"a\nb"}', '{"x":1} trailing', '\x60\x60\x60json\n{}',
                                      '引用"\\\n|確認|根拠|\n|---|---|\n|可|資料|', 'PASS\nBLOCKED\n🗂'])
    def test_deterministic_document_json(tmp_path, monkeypatch, body):
        from xrefkit import responses
        monkeypatch.setattr(task_skill, "open_task", lambda *a: (None, "procedure"))
        monkeypatch.setattr(task_skill, "inputs", lambda *a: {})
        monkeypatch.setattr(task_skill, "finish", lambda *a: {"path": "log"})

        def respond(prompt, path, *, shared_context):
            assert "Return only JSON" not in shared_context
            if path.stem == "execution":
                return "DOCUMENT\n" + body
            assert json.loads(prompt)["candidate"] == {"answer": body}
            return "PASS\n" + body

        monkeypatch.setattr(responses, "respond", respond)
        request = dict(dispatch_id="d"*64, project_id="p", stage="skill_run", as_of="2026-12-20",
                       plan_hash="b"*64, work={"outputs": ["answer"]})
        result = task_runner.run(tmp_path, "responses", request)
        folder = tmp_path / "work" / "pm-tasks" / request["dispatch_id"]
        assert (folder / "product-0.txt").read_bytes() == body.encode()
        assert result["products"] == json.loads((folder / "outputs.json").read_bytes())
        assert (folder / "review.json").read_bytes() == task_runner._encode(dict(reason=body, status="pass")).encode()
        assert task_runner._encode(dict(b=body, a=0)) == task_runner._encode(dict(a=0, b=body))


    @pytest.mark.parametrize("raw", ["PASS", "PASS\n", "PASS?\nreason", '{"status":"pass"}',
                                     "DOCUMENT\nreview", "PASS\n\x00"])
    def test_unknown_review_never_passes(raw):
        with pytest.raises(task_runner.DocumentFormatError):
            task_runner._document_reply(raw)

    @pytest.mark.parametrize("failures", [("json",), ("json", "review"), ("review", "hash", "json")])
    def test_checker_returns_to_executor_with_shared_limit(tmp_path, monkeypatch, failures):
        saved, execution, review, finish = task_runner._save, [], [], []
        monkeypatch.setattr(task_skill, "open_task", lambda *a: (None, "procedure"))
        monkeypatch.setattr(task_skill, "inputs", lambda *a: {})
        monkeypatch.setattr(task_skill, "finish", lambda *a: finish.append(1) or {"path": "log"})

        def problem():
            return failures[len(execution)-1] if len(execution) <= len(failures) else None

        def save(root, path, text):
            result = saved(root, path, text)
            if path.name == "outputs.json" and problem() == "json":
                path.write_bytes(b'{"answer":')
            if path.name == "product-0.txt" and problem() == "hash":
                path.write_bytes(b"bad")
            return result

        def ask(mode, folder, name, instructions, payload):
            if name == "execution":
                assert not {"dispatch_id", "execution_mode", "progress_log", "skill_startup"} & payload.keys()
                execution.append(payload["plan_hash"])
                return dict(status="done", products={"answer": "draft " + str(len(execution))})
            review.append(len(execution))
            assert problem() not in ("json", "hash")
            assert payload["candidate"] == {"answer": "draft " + str(len(execution))}
            return dict(status="blocked" if problem() == "review" else "pass", reason="evidence")

        monkeypatch.setattr(task_runner, "_save", save)
        monkeypatch.setattr(task_runner, "_ask", ask)
        request = dict(dispatch_id="a"*64, project_id="p", stage="skill_run", as_of="2026-12-20",
                       plan_hash="b"*64, work={"outputs": ["answer"]})
        result = task_runner.run(tmp_path, "responses", request)
        assert len(set(execution)) == 1 and len(execution) == min(3, len(failures)+1)
        folder = tmp_path / "work" / "pm-tasks" / request["dispatch_id"]
        records = [json.loads(path.read_bytes()) for path in folder.rglob("attempt.json")]
        assert {(r["dispatch_id"], r["plan_hash"]) for r in records} == {
            (request["dispatch_id"], request["plan_hash"])
        }
        assert sum(r.get("action") == "return_to_executor" for r in records) == min(2, len(failures))
        assert len(records) == len(execution)
        if len(failures) == 3:
            assert result["status"] == "blocked" and "上限" in result["reason"]
            assert not finish and review == [1]
            assert any(r.get("action") == "limit" for r in records)
        else:
            assert result["status"] == "done" and finish == [1]
            assert review[-1] == len(execution)
            assert (folder / "outputs.json").read_bytes() == b'{"answer":'
