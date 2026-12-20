from .desktop_compat import PUBLISHED_LEGACY


if not PUBLISHED_LEGACY:
    from .test_desktop_documents import Host, uid, project_snapshot
    from xrefkit_skills_project_management import chat_intake as chat


    def test_select():
        item = dict(id=uid(), source="")
        for text, intent in [
            ("いまどこまで進んだ？", "status"),
            ("対象はmain", "change"),
            ("この資料も参照", "change"),
            ("別件として変更して", "new"),
            ("続きの進捗は？", "status"),
        ]:
            assert chat.select(text, [item], [item], [])[1] == intent
        assert chat.select("案件ID：" + item["id"] + " の続きを確認", [], [item], []) == (
            item,
            "status",
        )
        assert chat.select("案件ID：" + item["id"] + " の続きを確認", [], [], []) == (
            None,
            "select",
        )
        assert chat.select("追加して", [item, item], [item], []) == (None, "select")


    def test_request_only(tmp_path):
        host = Host(tmp_path)
        prompt = "商品紹介と案内メールを作成"
        item = dict(
            id=host.project,
            title=host.plan["project"],
            source="",
            detail="desktop/approval",
            schedule="本日①商品紹介、②案内メールをこの順",
        )

        def respond(prompt, stage, index):
            return (
                "商品の紹介\nメールを用意"
                if stage == "requirements_analysis"
                else "紹介する\n正確な紹介\n商品紹介\n案内を書く\n案内の明確さ\n案内メール"
            )

        args = chat.analysis(
            host.root,
            item,
            host.project,
            prompt,
            "rules.md",
            respond,
            registry={"文書作成": ("draft_authoring", "fixture")},
        )
        result = host.turn("new", text=prompt, **args)
        assert result["stop"] == "awaiting_plan_approval", result
        assert len(project_snapshot(host.root)["stages"]) == 2
        host.session = uid()
        assert host.turn("status")["proposal"] == result["plan_hash"]


    def test_unscheduled(tmp_path):
        host = Host(tmp_path)
        host.turn("new", text="印刷処理を修正", awaiting_detail=True)
        snap = project_snapshot(host.root)
        assert (
            snap["project_goal"] == "印刷処理を修正"
            and snap["questions"]
            and not snap["approved"]
        )


    def test_request_id_reference():
        assert chat.select("案件IDを報告してください", [], [], []) == (None, "new")
        assert chat.select("案件ID：不明", [], [], []) == (None, "select")


    def test_cross_chat_answer_and_ambiguous_reference():
        item = dict(id=uid(), source="")
        reference = "案件ID：" + item["id"]
        assert chat.select(reference + " の続きです。回答は文書のみ", [], [item], []) == (
            item,
            "change",
        )
        assert chat.select(reference + " の進捗は？", [item, item], [item], []) == (
            item,
            "status",
        )
        assert chat.select(reference + " " + reference, [], [item], []) == (None, "select")
        assert chat.select("作業状況の報告書を作成してください", [], [], []) == (
            None,
            "new",
        )


    def test_schedule_not_model_owned():
        assert chat.stages("①設計、③納品") == []
        assert chat.stages("①設計、②、③納品") == []
        record = chat.parse_analysis(
            "requirements_analysis",
            "目的\n調査",
            {"approved_schedule": "本日①設計、②検証、③納品をこの順"},
        )
        assert record["stages"] == ["設計", "検証", "納品"]
