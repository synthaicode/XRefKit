from .desktop_compat import PUBLISHED_LEGACY


if not PUBLISHED_LEGACY:
    from types import SimpleNamespace
    from uuid import uuid4

    import pytest

    from xrefkit_skills_project_management import desktop_detail as detail
    from xrefkit_skills_project_management.chat_intake import stages, select


    @pytest.fixture
    def history(tmp_path):
        project = str(uuid4())
        shown = (f"受付ID {project}\n本日の詳細日程\n| ① | 調査 | 担当A |\n"
                 f"| ② | 検証 | 担当B |\n**受付ID：{project} この詳細日程を承認**")
        rows = [("start", "assistant", shown), ("reply", "user", f"受付ID：{project} この詳細日程を承認")]
        (tmp_path / (project + ".pending.json")).touch()
        data = dict(sid="owner", turn="start", route=dict(actor="owner", source=""),
                    ref=dict(run=project), prompt="task")
        host = SimpleNamespace(STORE=tmp_path, STOP=tmp_path / "STOP", key=str,
                               pm=SimpleNamespace(_read=lambda _: data),
                               _chat_messages=lambda _: iter(rows), origin=lambda actor, _: actor)
        return host, project, rows


    @pytest.mark.parametrize("label", ["受付ID", "案件ID"])
    def test_native_reply(history, label):
        host, project, rows = history
        text = f"{label}：{project}\nこの詳細日程を承認"
        rows[1] = ("reply", "user", text)
        rows.append(("later", "user", "承認処理が保留になる原因を調査して修正してください"))
        candidates = [dict(id=str(uuid4())), dict(id=project)]
        assert select(text, candidates, candidates, []) == (candidates[1], "detail")
        ref, question = detail.evidence(host, "owner", project, "task")
        assert ref.startswith("desktop/owner/chat/reply/")
        assert stages(question) == ["調査", "検証"]
        assert not detail.evidence(host, "other", project, "task")
        assert not detail.evidence(host, "owner", project, "changed")
        assert select(text, [], candidates[:1], []) == (None, "select")


    @pytest.mark.parametrize("extra", ["撤回します", "保留", "日程変更", "中止"])
    def test_withdrawal(history, extra):
        host, project, rows = history
        rows.append(("later", "user", extra))
        assert not detail.evidence(host, "owner", project, "task")


    def test_ambiguous_or_untrusted(history):
        host, project, rows = history
        assert not detail.target(rows[1][2] + " 全体計画も承認")
        assert not detail.schedule_text(rows[0][2] + str(uuid4()), project)
        assert not detail.schedule_text(rows[0][2].replace("②", "③"), project)
        assert detail.receive(host, "other", "reply", rows[1][2])["status"] == "hold"
        rows.insert(1, ("other", "user", "確認"))
        assert not detail.evidence(host, "owner", project, "task")


    def test_duplicate(history):
        host, project, rows = history
        host.case = lambda _: dict(owner="owner", authority="owner", source="", detail="record")
        assert detail.receive(host, "owner", "reply", rows[1][2])["status"] == "detail_already_recorded"

    def test_markdown_schedule_does_not_create_test_references(history):
        from xrefkit_skills_project_management.delivery import references
        _, _, rows = history
        assert references([rows[0][2], "| 1 | F01 |\n| F01 | check |"], 2) == {1: ["F01"]}


    def test_verified_receipt_precedes_submission(history):
        import sqlite3

        host, project, rows = history
        calls = []
        item = dict(owner="owner", authority="owner", source="", detail="")
        host.case = lambda _: item
        host.review_detail = lambda actor, source, key, prompt: detail.evidence(host, actor, key, prompt)
        host.saved_hold = lambda _: None
        host.digest = lambda _: "token"
        host.check_receipt = lambda *args: calls.append(args)
        host.db = lambda: sqlite3.connect(":memory:")

        def submit(route, sid, turn, prompt, key, ref, confirmed):
            assert calls == [("owner", "start", "token", dict(run=project))]
            assert confirmed and key == project and turn == "start" and prompt == "task"
            return dict(status="awaiting_plan_approval")

        host.handle = submit
        assert detail.receive(host, "owner", "reply", rows[1][2])["status"] == "awaiting_plan_approval"


    @pytest.mark.parametrize("goal, reason", [("工程を確認", "担当割当待ち"), ("既存の経路を比較", "資料補完待ち")])
    def test_missing_plan_input_is_not_a_storage_failure(tmp_path, goal, reason):
        from .test_desktop_documents import Host
        from xrefkit_skills_project_management import chat_intake as chat
        host = Host(tmp_path)
        item = dict(id=host.project, title=host.plan["project"], source="",
                    detail="desktop/approval", schedule="本日①依存パッケージ不足の解消の順")
        prompt = "依存パッケージ不足の解消"

        def respond(prompt_text, stage, index):
            if stage == "requirements_analysis":
                return "環境の整備\n依存関係を確認"
            return f"{goal}\n動作を確認\n{prompt}"

        args = chat.analysis(host.root, item, host.project, prompt, "rules.md", respond, registry={})
        result = host.turn("new", text=prompt, **args)
        assert result["stop"] == "needs_clarification"
        assert reason in result["questions"][0]



    def test_readback_is_not_publication():
        from xrefkit_skills_project_management.delivery import capability
        assert capability("既存のPR作成案件への承認反映を確認") == "変更影響と作業状況の整理"
        assert capability("main向けPR作成") == "公開"
        assert capability("変更差分・品質確認") == "品質審査"
