"""Exercise the native PM history and SQLite ordering in isolated repositories."""

from .desktop_compat import PUBLISHED_LEGACY


if not PUBLISHED_LEGACY:
    from copy import deepcopy
    from concurrent.futures import ThreadPoolExecutor
    import sqlite3
    import pytest
    from .test_desktop_documents import Host, uid, project_snapshot
    from xrefkit_skills_project_management import (
        chat_intake as chat,
        delivery as d,
        process,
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
        with sqlite3.connect(tmp_path / ".pm-permits.sqlite") as db:
            entries = db.execute("select event,ref from sequence order by n").fetchall()
        assert len(entries) == 24
        assert all(entries[i][1] == entries[i + 1][1] for i in range(0, len(entries), 2))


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
