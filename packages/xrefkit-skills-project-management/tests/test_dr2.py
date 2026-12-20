"""Exercise the native PM history and SQLite ordering in isolated repositories."""

from .desktop_compat import PUBLISHED_LEGACY


if not PUBLISHED_LEGACY:
    from copy import deepcopy
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import closing, contextmanager
    from threading import Event
    import sqlite3
    import pytest
    from .test_desktop_documents import Host, uid, project_snapshot
    from xrefkit_skills_project_management.desktop_continuity import advance_document
    from xrefkit_skills_project_management import (
        chat_intake as chat,
        delivery as d,
        desktop_documents as docs,
        process,
        process_blocks,
        schedule,
    )


    def test_situations_and_no_implicit_case():
        assert len({d.approach(c, g)["name"] for c in (0, 1) for g in (0, 1)}) == 4
        assert d.assess("原因不明の不具合を調査してください")["name"] == "現状把握"
        for prompt in [
            "その件を進めて",
            "続きを確認",
            "前回の追加指示です",
            "どうなった？",
        ]:
            assert chat.select(prompt, [], [], []) == (None, "select")


    def test_mixed_ability_parallel_and_missing():
        registry = {
            "ソース解析": ("analysis", "a"),
            "設計": ("architecture", "b"),
            "ソース実装": ("manufacture", "c"),
            "試験実行": ("quality", "d"),
        }
        steps = [
            dict(title=label, acceptance=label, inputs=inputs)
            for label, inputs in [
                ("調査", []),
                ("設計", ["work1"]),
                ("実装", ["work2"]),
                ("試験", ["work3"]),
                ("既存調査", []),
            ]
        ]
        rows, batches = d.assign(steps, "", registry, {})
        assert batches == [["work1", "work5"], ["work2"], ["work3"], ["work4"]]
        assert len({t["skill"] for t in rows}) == 4
        assert d.affected([dict(t, outputs=[t["id"]]) for t in rows], ["work2"]) == {
            "work2",
            "work3",
            "work4",
        }
        with pytest.raises(ValueError, match="担当割当待ち"):
            d.assign(steps, "", d.installed(), {})
        with pytest.raises(ValueError, match="循環"):
            d.layers([dict(id="a", inputs=["b"]), dict(id="b", inputs=["a"])])


    def test_reference_ranges_shared_and_missing():
        text = "| 1 | K01 | T01〜T02 |\n| 2 | K02 | T02、T03 |\n| T01 one | x |\n| T02 two | y |\n| T03 three | z |"
        assert d.references([text], 2) == {1: ["T01", "T02"], 2: ["T02", "T03"]}
        with pytest.raises(ValueError):
            d.references([text.replace("T02 two", "missing")], 2)


    def test_sequence(tmp_path):
        def enter(i):
            with d.permission_order(tmp_path) as mark:
                mark("received", str(i))
                mark("permit", str(i))

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(enter, range(12)))
        entries = _sequence(tmp_path)
        assert sorted(entries[i:i + 2] for i in range(0, len(entries), 2)) == sorted(
            [("received", str(i)), ("permit", str(i))] for i in range(12)
        )


    def _sequence(root):
        with closing(sqlite3.connect(root / ".pm-permits.sqlite")) as db:
            return db.execute("select event,ref from sequence order by n").fetchall()


    @pytest.fixture
    def approved_host(tmp_path, monkeypatch):
        monkeypatch.delenv("XREFKIT_TEST_DOCUMENT", raising=False)
        host = Host(tmp_path)
        proposal = host.turn("new", document=host.doc)
        revision = proposal["plan_hash"]
        checks = []

        def approve(*args):
            checks.append(args)
            return True

        assert host.decide(proposal, authorize=approve)["stop"] == "approved"
        scopes = [
            (host.project, revision, "delivery", f"k{i}", "implementation_flow")
            for i in range(1, 6)
        ]
        assert sorted(checks) == [(*scope, None) for scope in scopes]
        return host, revision, scopes[0]


    def _dispatch_id(host, revision):
        request, = [
            e["value"] for e in process._events(host.root) if e["operation"] == "dispatch"
        ]
        assert (request["plan_hash"], request["detail_plan"], request["task"]) == (
            revision, "delivery", "k1"
        )
        dispatch, = process.current(host.root)["executions"]
        assert dispatch == schedule._hash(schedule._bytes(request))
        return dispatch


    def test_advance_access_denied(approved_host):
        host, revision, _ = approved_host
        access_checks, grants, workers = [], [], []

        def deny(*args):
            access_checks.append(args)
            return False

        def authorize(*args):
            grants.append(args)
            return True

        with d.permission_order(host.root):
            pass
        before = _sequence(host.root)
        with pytest.raises(ValueError, match="project access denied"):
            advance_document(
                host.repo, session=host.session, project=host.project, revision=revision,
                day="2026-12-21", access=deny, authorize=authorize, execute=workers.append,
            )
        assert access_checks == [(host.session, host.project, "advance")]
        assert grants == workers == []
        assert _sequence(host.root) == before
        assert not process.current(host.root)["executions"]
        assert not any(e["operation"] == "dispatch" for e in process._events(host.root))


    @pytest.mark.parametrize("intent", ["approve", "reject"])
    def test_authenticate_revision_with_reused_results(approved_host, monkeypatch, intent):
        host, revision, _ = approved_host
        monkeypatch.setattr(process_blocks, "verify_run", lambda *args: None)
        workers = []

        def worker(job):
            key = job["task"]
            workers.append((key, job["dispatch_id"]))
            if key == "k2":
                host.change = "第3工程の比較結果に差分も載せて"
                host.turn("change")
            path = host.root / key
            path.write_bytes(key.encode())
            product = dict(path=key, sha256=schedule._hash(path.read_bytes()))
            return dict(dispatch_id=job["dispatch_id"], status="done", evidence_refs=[key],
                        products={key: product}, skill_run=product, finished_on=job["as_of"])

        outcome = advance_document(
            host.repo, session=host.session, project=host.project, revision=revision,
            day="2026-12-21", access=lambda *args: True, authorize=lambda *args: True,
            execute=worker,
        )
        assert outcome["stop"] == "awaiting_plan_approval"
        assert [key for key, _ in workers] == ["k1", "k2"]
        proposal = host.turn("replan")
        reuse = proposal["reuse_dispatches"]
        assert sorted(reuse) == sorted(dispatch for _, dispatch in workers)
        decision = dict(
            plan_hash=proposal["plan_hash"], previous=revision, reuse_dispatches=deepcopy(reuse),
            reason="review revision", decisions=[dict(id="owner", record_ref="test/decision")],
        )
        expected = (host.project, intent, deepcopy(decision))
        checks = []

        def authenticate(*args):
            checks.append(deepcopy(args))
            return args == expected

        events = process._events(host.root)
        pending = docs.read(host.root)
        assert pending["proposal"] == decision["plan_hash"]
        forged = deepcopy(decision)
        forged["decisions"][0]["record_ref"] = "test/forged"
        denied = uid()
        with pytest.raises(ValueError, match="unauthorized decision"):
            host.turn(intent, run=denied, decision=deepcopy(forged), authenticate=authenticate)
        assert checks == [(host.project, intent, forged)]
        assert process._events(host.root) == events
        assert process.current(host.root)["plan_hash"] == revision
        assert docs.read(host.root) == pending

        fresh = uid()
        result = host.turn(intent, run=fresh, decision=decision, authenticate=authenticate)
        assert checks == [(host.project, intent, forged), expected]
        assert result["receipt"] == fresh
        assert result["stop"] == ("approved" if intent == "approve" else "rejected")
        assert docs.read(host.root)["proposal"] is None
        current = process.current(host.root)
        assert current["plan_hash"] == (proposal["plan_hash"] if intent == "approve" else revision)
        assert set(current["executions"]) == set(reuse)
        assert all(row["status"] == "done" for row in current["executions"].values())
        assert [e for e in process._events(host.root) if e["operation"] == "dispatch"] == [
            e for e in events if e["operation"] == "dispatch"
        ]


    def test_grant_revoked_at_worker_start(approved_host):
        host, revision, scope = approved_host
        checks, workers = [], []

        def authorize(*args):
            checks.append(args)
            return args == (*scope, None)

        outcome = advance_document(
            host.repo, session=host.session, project=host.project, revision=revision,
            day="2026-12-21", access=lambda *args: args == (host.session, host.project, "advance"),
            authorize=authorize, execute=workers.append,
        )
        dispatch = _dispatch_id(host, revision)
        assert checks == [(*scope, None), (*scope, dispatch)]
        assert workers == []
        assert outcome["stop"] == "reconciliation_required"
        assert outcome["dispatch_ids"] == [dispatch]


    @pytest.mark.parametrize("change_first", [True, False], ids=["change-first", "permit-first"])
    def test_change_reservation_and_dispatch(approved_host, monkeypatch, change_first):
        host, revision, scope = approved_host
        host.change = "第3工程の比較結果に差分も載せて"
        run = uid()
        checks, workers = [], []
        first_inside, second_entering = Event(), Event()
        change_done, advance_done = Event(), Event()
        permission_order = d.permission_order
        # Commit the empty schema before authorize reads from a second connection.
        with permission_order(host.root):
            pass

        # Rendezvous while the winner holds the real SQLite transaction.
        @contextmanager
        def ordered(root, *, intake=False):
            first = intake == change_first
            if not first:
                assert first_inside.wait(10)
                second_entering.set()
            with permission_order(root) as mark:
                if first:
                    first_inside.set()
                    assert second_entering.wait(10)
                yield mark

        monkeypatch.setattr(d, "permission_order", ordered)
        monkeypatch.setattr(process_blocks, "verify_run", lambda *args: None)

        def reserve(session, project, intent):
            assert (session, project, intent) == (host.session, host.project, "change")
            with d.permission_order(host.root, intake=True) as mark:
                mark("received", run)
            # Keep the host reservation visible before native intake saves it.
            if change_first:
                assert advance_done.wait(10)
            return True

        def authorize(*args):
            checks.append(args)
            if args[-1] is None and ("received", run) in _sequence(host.root):
                raise docs.PendingInput()
            return True

        def worker(job):
            workers.append((job["project_id"], job["task"], job["dispatch_id"]))
            assert change_done.wait(10)
            path = host.root / "k1"
            path.write_bytes(b"k1")
            product = dict(path="k1", sha256=schedule._hash(path.read_bytes()))
            return dict(dispatch_id=job["dispatch_id"], status="done", evidence_refs=["k1"],
                        products={"k1": product}, skill_run=product, finished_on=job["as_of"])

        def advance():
            runner = docs.Assignment(host.project, revision, authorize, worker)
            try:
                return process.advance(host.root, "2026-12-21", runner)
            finally:
                advance_done.set()

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(advance)
            try:
                change = host.turn("change", run=run, access=reserve)
            finally:
                change_done.set()
            outcome = future.result()

        assert change["stop"] == "awaiting_plan_approval"
        assert change["receipt"] == run
        assert process.current(host.root)["plan_hash"] == revision
        if change_first:
            assert outcome["stop"] == "receiving_change"
            assert checks == [(*scope, None)]
            assert workers == []
            assert _sequence(host.root) == [("received", run)]
            assert not process.current(host.root)["executions"]
            assert not any(e["operation"] == "dispatch" for e in process._events(host.root))
        else:
            dispatch = _dispatch_id(host, revision)
            assert outcome["stop"] == "awaiting_plan_approval"
            assert checks == [(*scope, None), (*scope, dispatch)]
            assert workers == [(host.project, "k1", dispatch)]
            assert _sequence(host.root) == [("permit", dispatch), ("received", run)]
            assert process.current(host.root)["executions"][dispatch]["status"] == "done"


    def test_structure_native_schedule_and_history(tmp_path):
        h = Host(tmp_path)
        item = dict(
            id=h.project,
            title=h.plan["project"],
            source="",
            detail="fixture/approval",
            schedule="①要件整理、②検証条件をこの順",
        )

        def respond(prompt, stage, index):
            return (
                "要件整理\n検証条件"
                if stage == "requirements_analysis"
                else "要件整理\n要件の根拠\n要件整理\n検証条件\n検証方法\n検証条件"
            )

        prompt = "要件整理と検証条件"

        def opts(run):
            return chat.analysis(h.root, item, run, prompt, "rules.md", respond)

        first = h.turn("new", text=prompt, **opts(h.project))
        assert first["stop"] == "awaiting_plan_approval", first

        def approve(result, previous=None):
            decision = dict(
                plan_hash=result["plan_hash"],
                previous=previous,
                reason="isolated test",
                decisions=[dict(id="requester", record_ref="fixture/decision")],
            )
            if previous:
                decision["reuse_dispatches"] = result["reuse_dispatches"]
            return h.turn("approve", decision=decision)

        approve(first)
        initial = process.current(h.root)["plan"]
        doc = process._read(h.root / initial["detail_plans"][0]["source"])
        spec = doc["plan"]
        original = deepcopy(spec)
        row = deepcopy(spec["tasks"][0])
        row.update(
            id="extra",
            label="品質条件の導出",
            depends_on=[dict(task="work1", type="FS", lag=0)],
        )
        spec["tasks"].insert(1, row)
        spec["tasks"][2]["depends_on"][0]["task"] = "extra"
        for idx, (change, revised, expected) in enumerate(
            [("品質条件の挿入", spec, 3), ("追加工程を撤回", original, 2)]
        ):
            meta = {
                k: doc["record"][k]
                for k in (
                    "created_at",
                    "reason",
                    "requirement_xids",
                    "evidence_refs",
                    "decision_refs",
                    "judgment",
                    "approval",
                )
            }
            meta.update(
                reason=change,
                approval=dict(
                    status="approved", actor="requester", record_ref="fixture/" + str(idx)
                ),
                decision_refs=["fixture/" + str(idx)],
            )
            schedule.save(h.root, revised, meta)
            before = process.current(h.root)["plan_hash"]
            run = uid()
            result = h.turn("change", run=run, text=change, **opts(run))
            assert result["stop"] == "awaiting_plan_approval", result
            assert process.current(h.root)["plan_hash"] == before
            approve(result, before)
            assert len(project_snapshot(h.root)["stages"]) == expected
        assert len(h.turn("status")["revisions"]) == 3
