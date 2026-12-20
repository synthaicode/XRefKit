"""Host-level tests with a deterministic analyst and simulated Skill Run receipts."""
from .desktop_compat import PUBLISHED_LEGACY


if not PUBLISHED_LEGACY:
    from copy import deepcopy
    import json
    import os
    from pathlib import Path
    import re
    import sqlite3
    from uuid import uuid4

    import pytest

    from .test_process import block_plan
    from xrefkit_skills_project_management import process, process_blocks, schedule
    from xrefkit_skills_project_management.desktop_continuity import submit_document, advance_document, _directory
    from xrefkit_skills_project_management.desktop_documents import Assignment
    from xrefkit_skills_project_management.progress_screen import project_snapshot


    def uid():
        return str(uuid4())


    def allowed(*args):
        return True


    def document():
        path = os.getenv("XREFKIT_TEST_DOCUMENT")
        if path:
            raw = Path(path).read_bytes()
            text = raw.decode("utf-8-sig")
            chunks = re.split(r"(?m)^## ", text)
            sections = [next(c for c in chunks if c.startswith(str(i) + "　")) for i in (1, 10, 11)]
            assert len(re.findall(r"(?m)^\| T\d\d ", sections[2])) == 20
        else:
            sections = ["1　背景\n**Keep progress available.**",
                        "10　Steps\n" + "\n".join(f"| {i} | Step {i} | Test {i} |" for i in range(1, 6)),
                        "11　Checks"]
            raw = "\n".join(sections).encode()
        return dict(content=raw, name=path or "example.md", sections=sections, repository="XRefKit", branch="main")


    class Host:
        def __init__(self, repo):
            self.repo = repo
            (repo / "rules.md").write_bytes(b"host rules")
            self.session = uid()
            self.project = uid()
            self.root = _directory(repo, self.project)
            self.doc = document()
            self.plan = block_plan(repo / ("template-" + self.project))
            self.goal = self.doc["sections"][0].split("**")[1]
            self.background = (self.doc["sections"][0].split("**")[2].split("。")[0].strip() or self.goal)
            self.plan.update(project="共通実行制御基盤", goal=self.goal)
            for row in self.plan["analysis_sources"]:
                row.update(source_ref=self.doc["name"] + "#1", finding=self.goal)
            self.change = ""

        def turn(self, intent, **kw):
            args = dict(session=self.session, project_id=self.project, access=allowed,
                        run=self.project if intent == "new" else uid(), title=self.plan["project"],
                        analyzer=self.analyze, authenticate=allowed, authorize=allowed,
                        analysis_sources=self.plan["analysis_sources"], quality_model=self.plan["quality_model"],
                        text=self.change or "設計資料に沿って計画してください")
            if "document" in kw:
                doc = kw.pop("document")
                args.update(attachment="selected", read_authorized=lambda *a: doc)
            args.update(rules_ref="rules.md", rules_sha256=schedule._hash(b"host rules"))
            with sqlite3.connect(self.repo / "host.db") as db:
                return submit_document(self.repo, db, intent=intent, **{**args, **kw})

        def analyze(self, request):
            if request["stage"] == "requirements_analysis":
                assert self.goal in request["submission"]["text"]
                answer = dict(status="analyzed", findings=self.goal)
                if "overview_contract" in request:
                    answer.update(overview=dict(background=self.background, purpose=self.goal))
                return answer
            if request["current"]:
                plan = deepcopy(request["current"]["plan"])
                plan["change_reason"] = self.change
                plan["requirements"][2]["acceptance"] += "。"+self.change
                plan["work_groups"][0]["tasks"][2]["goal"] += "。"+self.change
                return dict(status="ready", operation="propose", record=plan)
            plan = deepcopy(self.plan)
            detail = plan["detail_plans"][0]
            saved = process._read(self.repo / ("template-" + self.project) / detail["source"])
            spec = saved["plan"]
            spec["calendar"]["working_weekdays"] = list(range(7))
            meta = {key: saved["record"][key] for key in
                    ("created_at", "reason", "requirement_xids", "evidence_refs", "decision_refs", "judgment", "approval")}
            group = plan["work_groups"][0]
            task, step, req = group["tasks"][0], spec["tasks"][0], plan["requirements"][0]
            group.update(tasks=[], **{"from": None}, purpose=self.goal)
            spec["tasks"] = []
            plan.update(requirements=[], execution_order=[])
            ids = []
            checks = dict(re.findall(r"(?m)^\| (T\d\d) ([^\n]+)", self.doc["sections"][2]))
            covered = set()
            for i, title, condition in re.findall(r"(?m)^\| (\d) \| ([^|]+) \| ([^|]+) \|", self.doc["sections"][1]):
                key = "k" + i
                ids.append(key)
                prev = ids[-2:-1]
                plan["requirements"].append(dict(req, id=key, text=title, acceptance=condition,
                                                 source_ref=self.doc["name"] + "#10-" + i))
                spec["tasks"].append(dict(step, id=key, label=title, duration=0,
                                          depends_on=[dict(task=k, type="FS", lag=0) for k in prev]))
                mapped = []
                for start, end in re.findall(r"T(\d\d)(?:[〜～]T(\d\d))?", condition):
                    mapped.extend(f"T{number:02}" for number in range(int(start), int(end or start)+1))
                covered.update(mapped)
                verification = "\n".join([condition] + [code+" "+checks[code] for code in mapped])
                group["tasks"].append(dict(task, id=key, purpose=title, goal=condition, requirement_ids=[key],
                                           inputs=prev, outputs=[key], completion=condition, verification=verification))
                plan["execution_order"].append([dict(detail_plan="delivery", task=key)])
            assert len(ids) == 5 and covered == set(checks)
            plan["policies"][0].update(requirements=ids, text="検証後に次工程へ進む")
            for milestone in plan["milestones"]:
                milestone.update(purpose="設計確認" if milestone["id"] == "design" else "最終受入", requirements=ids, criteria=["コード・試験・運用手順・検証結果の提出"])
            revision = schedule.save(self.root, spec, meta)
            detail.update(source=revision["source"], plan_hash=revision["plan_hash"])
            return dict(status="ready", operation="propose", record=plan)

        def decide(self, proposal, previous=None, intent="approve", **kw):
            decision = dict(plan_hash=proposal["plan_hash"], previous=previous, reason="simulated decision",
                            decisions=[dict(id="owner", record_ref="test/decision")])
            if previous:
                decision["reuse_dispatches"] = proposal["reuse_dispatches"]
            return self.turn(intent, decision=decision, **kw)


    def test_missing_and_selection(tmp_path):
        host = Host(tmp_path)
        assert host.turn("new")["stop"] == "needs_clarification"
        assert host.turn("status")["current"] is None
        assert host.turn("status", project_id=None)["candidates"][0]["project"] == host.project
        with pytest.raises(ValueError):
            host.turn("status", access=lambda *a: False)
        assert host.turn("answer", document=host.doc)["stop"] == "awaiting_plan_approval"


    @pytest.mark.parametrize("approve", [True, False])
    def test_interrupt(tmp_path, monkeypatch, approve):
        host = Host(tmp_path)
        first = host.turn("new", document=host.doc)
        assert first == host.turn("new", document=host.doc)
        with pytest.raises(ValueError, match="conflicting"):
            host.turn("new", document=host.doc, text="different")
        assert len(process._events(host.root)) == 1
        initial = project_snapshot(host.root)
        assert len(initial["stages"]) == 5 and not initial["approved"]
        with pytest.raises(PermissionError):
            host.decide(first, authorize=lambda *a: False)
        host.decide(first)
        digest = first["plan_hash"]
        monkeypatch.setattr(process_blocks, "verify_run", lambda *args: None)
        calls = []
        proposals = []

        def worker(job):
            key = job["task"]
            calls.append(key)
            if key == "k2":
                assert host.turn("status")["current"] == digest
                host.turn("note", text="対象はmain")
                assert len(host.turn("status")["revisions"]) == 1
                host.change = "第3工程の比較結果に差分も載せて"
                proposals.append(host.turn("change"))
                assert host.turn("status")["current"] == digest
            path = host.root / key
            path.write_bytes(key.encode())
            product = dict(path=key, sha256=schedule._hash(path.read_bytes()))
            return dict(dispatch_id=job["dispatch_id"], status="done", evidence_refs=[key],
                        products={key: product}, skill_run=product, finished_on=job["as_of"])

        day = "2026-12-21"
        outcome = process.advance(host.root, day, Assignment(host.project, digest, allowed, worker))
        assert calls == ["k1", "k2"], outcome
        assert outcome["stop"] == "awaiting_plan_approval"
        host.session = uid()
        with pytest.raises(ValueError, match="history changed"):
            host.decide(proposals[0], digest)
        updated = host.turn("replan")
        assert len(updated["reuse_dispatches"]) == 2
        # Use the runner's as-of date when checking calendar readiness.
        from datetime import date
        from xrefkit_skills_project_management import progress_screen

        class RunDate(date):
            @classmethod
            def today(cls):
                return cls.fromisoformat(day)

        monkeypatch.setattr(progress_screen, "date", RunDate)
        next_task = project_snapshot(host.root)["stages"][2][0]
        assert next_task["label"] == "着手保留" and "改訂案の承認待ち" in next_task["reasons"]
        host.decide(updated, digest, "approve" if approve else "reject")
        current = updated["plan_hash"] if approve else digest
        assert host.turn("status")["current"] == current
        assert len(process.current(host.root)["executions"]) == 2
        with pytest.raises(ValueError):
            process.record(host.root, "task_result", dict(dispatch_id=updated["reuse_dispatches"][0],
                           status="done", finished_on=day, evidence_refs=["late"]))
        process.advance(host.root, day, Assignment(host.project, current, allowed, worker))
        assert calls == ["k1", "k2", "k3", "k4", "k5"]


    def test_browser(tmp_path, monkeypatch):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event, Thread
        from contextlib import ExitStack
        from urllib.parse import urlencode
        from urllib.request import ProxyHandler, build_opener
        from xrefkit.plan_monitor import _server

        capture_dir = os.getenv("XREFKIT_PM_CAPTURE")
        output = Path(capture_dir) if capture_dir else None
        host = Host(tmp_path)
        other = Host(tmp_path)
        other.turn("new", title="別案件")
        first = host.turn("new", document=host.doc)
        digest = first["plan_hash"]
        monkeypatch.setattr(process_blocks, "verify_run", lambda *args: None)
        waiting, release = Event(), Event()
        day = "2026-12-21"

        def worker(job):
            key = job["task"]
            if key == "k2":
                waiting.set()
                assert release.wait(60)
            (host.root / key).write_bytes(key.encode())
            product = dict(path=key, sha256=schedule._hash(key.encode()))
            return dict(dispatch_id=job["dispatch_id"], status="done", evidence_refs=[key],
                        products={key: product}, skill_run=product, finished_on=day)

        with _server(tmp_path) as server, ExitStack() as stack:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            stack.callback(thread.join, timeout=5)
            stack.callback(server.shutdown)
            base = f"http://127.0.0.1:{server.server_port}"
            url = f"{base}/?area=runtime&panel=plans&pm_project=work/{host.root.name}"
            client = build_opener(ProxyHandler({}))

            def get(endpoint, content_type="application/json"):
                with client.open(endpoint, timeout=5) as response:
                    assert response.status == 200
                    assert response.headers.get_content_type() == content_type
                    return json.load(response) if content_type == "application/json" else response.read()

            assert b"<pm-progress-board" in get(url, "text/html")
            projects = get(base + "/api/pm-projects")["projects"]
            assert set(projects) == {"work/" + host.root.name, "work/" + other.root.name}

            def progress(target):
                query = urlencode({"project": "work/" + target.root.name})
                actual = get(base + "/api/pm-progress?" + query)
                expected = project_snapshot(target.root)
                assert actual["project_id"] == target.project
                for field in ("project_id", "plan_hash", "approved", "attempts", "changes",
                              "proposal", "desktop_status", "revisions", "notes"):
                    assert actual[field] == expected[field], field
                # The loopback dashboard may add editor observations to task nodes.
                def stages(snapshot):
                    return [[(node["goal"], node["label"]) for node in stage]
                            for stage in snapshot["stages"]]

                assert stages(actual) == stages(expected)
                return actual

            records = []
            if output:
                from playwright.sync_api import sync_playwright

                output.mkdir(parents=True, exist_ok=True)
                pw = stack.enter_context(sync_playwright())
                browser = pw.chromium.launch(executable_path=os.getenv("XREFKIT_CHROMIUM"))
                stack.callback(browser.close)
                page = browser.new_page(viewport=dict(width=1320, height=1800))
                page.set_default_timeout(6000)
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                board = page.locator("pm-progress-board")
                page.goto(url)

            def capture(name):
                snapshot = project_snapshot(host.root)
                records.append(dict(action=name, url=url, snapshot=snapshot,
                                    receipts=process._read(host.root / "desktop-intake.json")["results"]))
                if not output:
                    return
                board.evaluate("b => b.refresh()")
                if board.get_attribute("compact") is None:
                    board.locator("#mode").click()
                assert board.get_attribute("compact") is not None
                assert not errors, errors
                assert page.locator("#plan-list").is_hidden()
                assert "5工程" in board.locator("#count").inner_text()
                assert board.locator(".node:not(.gate) b:visible").count() == 5
                assert host.goal in board.locator("#summary").inner_text()
                assert len(page.context.pages) == 1
                board.screenshot(path=output / f"{name}.png")
                if name == "03-change":
                    board.locator("#mode").click()
                    board.screenshot(path=output / "03-flow.png")
                    board.locator("#mode").click()
                assert board.locator("#mode").inner_text() == "工程図を見る"

            pool = stack.enter_context(ThreadPoolExecutor())
            stack.callback(release.set)
            proposal = progress(host)
            assert proposal["plan_hash"] == digest and not proposal["approved"]
            assert proposal["attempts"] == [] and len(proposal["stages"]) == 5
            capture("01-proposal")
            host.decide(first)
            future = pool.submit(advance_document, host.repo, session=host.session, project=host.project,
                                 revision=digest, day=day, access=allowed, authorize=allowed, execute=worker)
            assert waiting.wait(5)
            host.turn("status")
            host.turn("note", text="対象はmain")
            running = progress(host)
            assert running["plan_hash"] == digest and running["approved"]
            assert [(a["task"], a["status"]) for a in running["attempts"]] == [
                ("k1", "done"), ("k2", "running")]
            capture("02-running")
            host.change = "第3工程の比較結果に差分も載せて"
            host.turn("change")
            changed = progress(host)
            assert changed["plan_hash"] == digest
            assert changed["attempts"] == running["attempts"]
            assert changed["changes"][2]["kind"] == "変更"
            if output:
                page.wait_for_function("document.querySelector('pm-progress-board').shadowRoot.getElementById('decision').textContent.includes('改訂案の承認待ち')", timeout=22000)
            capture("03-change")
            if output:
                assert host.change in board.locator("#decision").inner_text()
                assert digest[:10] in board.locator("#version").inner_text()
            release.set()
            assert future.result(timeout=30)["stop"] == "awaiting_plan_approval"
            host.session = uid()
            candidate = host.turn("replan")
            host.decide(candidate, digest)
            approved = progress(host)
            assert approved["approved"] and approved["plan_hash"] == candidate["plan_hash"] != digest
            assert approved["stages"][2][0]["goal"].endswith(host.change)
            assert [a["dispatch_id"] for a in approved["attempts"]] == [
                a["dispatch_id"] for a in running["attempts"]]
            if output:
                page.reload()
            capture("04-approved")
            if output:
                assert candidate["plan_hash"][:10] in board.locator("#version").inner_text()
            assert len({r["snapshot"]["project_id"] for r in records}) == 1
            assert records[0]["snapshot"]["attempts"] == []
            assert records[2]["snapshot"]["changes"][2]["kind"] == "変更"
            assert records[3]["snapshot"]["stages"][2][0]["goal"].endswith(host.change)
            assert records[1]["snapshot"]["attempts"] == records[2]["snapshot"]["attempts"]
            assert [a["dispatch_id"] for a in records[2]["snapshot"]["attempts"]] == [
                a["dispatch_id"] for a in records[3]["snapshot"]["attempts"]]

            second = progress(other)
            assert second["project_id"] != approved["project_id"]
            assert second["stages"] == []
            if output:
                assert board.locator("#task-count").inner_text() == "2 / 5"
                board.locator("#project").select_option("work/" + other.root.name)
                page.reload()
                page.locator("#view-picker").select_option("plan-list")
                assert page.locator("#plans").is_hidden()
                assert page.locator("#pm-catalog details").count() == 2
                page.locator("#view-picker").select_option("plans")
                page.wait_for_function("document.querySelector('pm-progress-board').shadowRoot.getElementById('decision').textContent.includes('資料確認待ち')")
                assert not board.locator(".node").count()
                assert not board.locator("#summary").inner_text()
                assert not errors, errors
                for name in ("01-proposal", "02-running", "03-change", "03-flow", "04-approved"):
                    assert (output / f"{name}.png").read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
                trace = output / "trace.json"
                payload = json.dumps(records, ensure_ascii=False, indent=2)
                trace.write_text(payload, encoding="utf8")
                assert json.loads(trace.read_text(encoding="utf8")) == json.loads(payload)


    def test_denied_attachment_and_contradiction(tmp_path):
        host = Host(tmp_path)

        def denied(*args):
            raise PermissionError()

        assert "読取権限" in host.turn("new", attachment="private", read_authorized=denied)["questions"][0]
        result = host.turn("answer", document=host.doc,
                           analyzer=lambda _: dict(status="needs_clarification", questions=["対象が資料と矛盾"]))
        assert result["questions"] == ["対象が資料と矛盾"]
        assert not process._events(host.root)
        assert host.turn("answer")["project"] == host.project


    def test_resume_after_proposal_commit(tmp_path, monkeypatch):
        host = Host(tmp_path)
        original = process.intake

        def crash(*args):
            original(*args)
            raise OSError("interrupted")

        with monkeypatch.context() as patch:
            patch.setattr(process, "intake", crash)
            with pytest.raises(OSError):
                host.turn("new", document=host.doc)
        restored = host.turn("new", document=host.doc)
        assert restored["stop"] == "awaiting_plan_approval"
        assert len(process._events(host.root)) == 1
        host.decide(restored)
        assert host.turn("status")["current"] == restored["plan_hash"]


    def test_simultaneous_changes(tmp_path):
        from concurrent.futures import ThreadPoolExecutor
        host = Host(tmp_path)
        first = host.turn("new", document=host.doc)
        host.decide(first)
        ids = [uid(), uid()]

        def submit(i):
            def analyze(request):
                if request["stage"] == "replanning":
                    host.change = ",".join(request["pending_receipts"])
                return host.analyze(request)
            return host.turn("change", run=i, text=i, analyzer=analyze)

        with ThreadPoolExecutor() as pool:
            results = list(pool.map(submit, ids))
        status = host.turn("status")
        assert len(status["revisions"]) == 3
        latest = next(r for r in results if r["plan_hash"] == status["proposal"])
        outdated = next(r for r in results if r != latest)
        with pytest.raises(ValueError, match="stale proposal"):
            host.decide(outdated, first["plan_hash"])
        host.decide(latest, first["plan_hash"])
        assert set(process.current(host.root)["plan"]["change_reason"].split(",")) == set(ids)


    def test_missing_runner_and_result_reconciliation(tmp_path):
        host = Host(tmp_path)
        initial = host.turn("new", document=host.doc)
        host.decide(initial)
        revision = initial["plan_hash"]
        day = "2026-12-21"
        calls = []

        def failed(job):
            calls.append(job["task"])
            raise OSError("missing receipt")

        denied = Assignment(host.project, revision, lambda *a: False, failed)
        assert "権限" in process.advance(host.root, day, denied)["stop"]
        assert "権限" in project_snapshot(host.root)["questions"][0]
        assert not host.turn("status")["dispatches"]
        runner = Assignment(host.project, revision, allowed, failed)
        outcome = process.advance(host.root, day, runner)
        assert outcome["stop"] == "reconciliation_required"
        assert "要照合" in project_snapshot(host.root)["desktop_status"]
        process.advance(host.root, day, runner)
        assert calls == ["k1"]
        process.reconcile(host.root, dict(dispatch_id=outcome["dispatch_ids"][0], status="blocked",
                                          reason="missing runner", evidence_refs=["host/audit"]))
        assert "停止" in project_snapshot(host.root)["desktop_status"]
        host.change = "担当の復旧を確認して再検証"
        revised = host.turn("change")
        assert revised["stop"] == "awaiting_plan_approval", revised
        host.decide(revised, revision)
        process.advance(host.root, day, Assignment(host.project, revised["plan_hash"], allowed, failed))
        assert calls == ["k1", "k1"]
        assert len(project_snapshot(host.root)["attempts"]) == 2


    def test_legacy_selection_is_read_only(tmp_path):
        from xrefkit_skills_project_management.desktop_continuity import submit, finish
        host = Host(tmp_path)
        with sqlite3.connect(tmp_path / "host.db") as db:
            old = uid()
            ticket = submit(tmp_path, db, session=host.session, run=old, pm_ref=uid(), prompt="older",
                            scope="older", rules_ref="rules.md", rules_sha256=schedule._hash(b"host rules"),
                            ask=lambda _: '{"action":"new","index":null}')
            finish(tmp_path, ticket, "evidence", blocked="handoff")
        history = _directory(tmp_path, old) / "process-history.json"
        before = history.read_bytes()
        host.turn("new", document=host.doc)
        assert len(host.turn("status", project_id=None)["candidates"]) == 2
        assert host.turn("status", project_id=old)["legacy"]
        with pytest.raises(ValueError, match="legacy"):
            host.turn("change", project_id=old)
        assert history.read_bytes() == before


    def test_monitor_already_open(tmp_path, monkeypatch):
        from xrefkit import plan_monitor
        from contextlib import nullcontext
        root = _directory(tmp_path, uid())
        root.mkdir(parents=True)
        opened = []
        monkeypatch.setattr(plan_monitor.Path, "home", lambda: tmp_path)
        monkeypatch.setattr(plan_monitor, "_desktop_lock", lambda *args: nullcontext())
        monkeypatch.setattr(plan_monitor, "_existing_port", lambda *args: 8765)
        monkeypatch.setattr(plan_monitor, "_open", lambda *args: opened.append(args))
        monkeypatch.delenv("XREFKIT_PM_REOPEN_PROGRESS", raising=False)
        plan_monitor.serve(root)
        plan_monitor.serve(root)
        assert opened == []
        monkeypatch.setenv("XREFKIT_PM_REOPEN_PROGRESS", "1")
        plan_monitor.serve(root)
        assert len(opened) == 1

    def test_running_task_change_refreshes_basis_without_duplicate_plan(tmp_path, monkeypatch):
        host = Host(tmp_path)
        first = host.turn("new", document=host.doc)
        host.decide(first)
        monkeypatch.setattr(process_blocks, "verify_run", lambda *a: None)
        calls, changes = [], []

        def worker(job):
            key = job["task"]
            calls.append(key)
            if key == "k3" and not changes:
                host.change = "第3工程に確認列を追加"
                changes.append(host.turn("change"))
            path = host.root / job["dispatch_id"]
            path.write_bytes(key.encode())
            product = dict(path=path.name, sha256=schedule._hash(path.read_bytes()))
            return dict(dispatch_id=job["dispatch_id"], status="done", evidence_refs=[path.name],
                        products={key: product}, skill_run=product, finished_on=job["as_of"])

        old = first["plan_hash"]
        process.advance(host.root, "2026-12-21", Assignment(host.project, old, allowed, worker))
        assert calls == ["k1", "k2", "k3"]
        refreshed = host.turn("replan")
        assert refreshed["plan_hash"] == changes[0]["plan_hash"]
        assert len(refreshed["reuse_dispatches"]) == 2
        assert len(host.turn("status")["revisions"]) == 2
        host.decide(refreshed, old)
        process.advance(host.root, "2026-12-21", Assignment(host.project, refreshed["plan_hash"], allowed, worker))
        assert calls == ["k1", "k2", "k3", "k3", "k4", "k5"]
