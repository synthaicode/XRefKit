"""DR3: isolate PM decisions from transport and AI output."""
from .desktop_compat import PUBLISHED_LEGACY


if not PUBLISHED_LEGACY:
    import json
    import pytest
    from xrefkit_skills_project_management import chat_intake, delivery, task_runner, task_skill


    def test_inquiry_about_change_is_not_a_change():
        case = {"id": "1234abcd"}
        prefix = "案件ID：1234abcd の続きを確認。現在の全体計画、進捗と計画版を照会してください。"
        for text in ("追加指示の受付状況、後続の保留と受領済み工程も報告してください。", "変更の履歴を確認", "改訂案の状況を報告"):
            assert chat_intake.select(prefix+text, [], [case], []) == (case, "status")
        assert chat_intake.select(prefix+"第3工程に条件を追加してください。", [], [case], [])[1]=="change"


    def test_source_and_ability_are_independent():
        goal = "既存経路とK契約の差分確認"
        source = "参照 page_7c1e54cbd0d0819190f75991c98c5c18 経路 未対応の能力を示す K01 未承認版"
        assert set(delivery.prerequisites(goal,source))=={"基準版","現行動作の根拠","K契約の版"}
        assert not delivery.prerequisites(goal,source+" 既存実装 main 1617629b K契約 v0.2")
        steps = [dict(title=goal,acceptance="比較",capability="既存実装の解析・契約比較")]
        with pytest.raises(ValueError,match="担当割当待ち"):
            delivery.assign(steps,"",{}, {})
        assert delivery.assign(steps,"",{steps[0]["capability"]:("analyst","1")},{})[0][0]["skill"]=="analyst"


    @pytest.mark.parametrize("cause, expected", [
        ("input",1), ("authority",1), ("role",1), ("unknown",1),
        ("content",2), ("storage",1), ("format",2), ("permanent",3)])
    def test_recovery_ownership(tmp_path,monkeypatch,cause,expected):
        calls=[]
        request = dict(dispatch_id="c"*64,project_id="p",stage="skill_run",as_of="2026-12-20",
                       plan_hash="a"*64,work={"outputs":["answer"],"detail_plan":"delivery"})
        monkeypatch.setattr(task_skill,"open_task",lambda *a:(None,"procedure"))
        monkeypatch.setattr(task_skill,"inputs",lambda *a:{})
        monkeypatch.setattr(task_skill,"finish",lambda *a:{"path":"log"})
        save=task_runner._save
        def simulate_storage(root,path,text):
            ref=save(root,path,text)
            if cause=="storage" and path.name=="outputs.json":
                path.write_bytes(b"{")
            return ref
        def ask(mode,path,name,instructions,payload):
            if name=="execution":
                calls.append(path)
                if cause=="permanent" or (cause=="format" and len(calls)==1):
                    raise json.JSONDecodeError("invalid","",0)
                return dict(status="done",products={"answer":"body"})
            assert payload["candidate"]=={"answer":"body"}
            if cause=="storage" or len(calls)>1:
                return dict(status="pass",reason="verified")
            return dict(status="blocked",reason=cause+" evidence")
        monkeypatch.setattr(task_runner,"_save",simulate_storage)
        monkeypatch.setattr(task_runner,"_ask",ask)
        res=task_runner.run(tmp_path,"responses",request)
        assert len(calls)==expected
        assert (res["status"]=="done")==(cause in ("content","storage","format"))
        records=[json.loads((p/"attempt.json").read_bytes()) for p in calls]
        assert records[-1]["attempt"]==expected
        if cause=="permanent":
            assert records[-1]["action"]=="limit"
        elif res["status"]=="blocked":
            assert records[-1]["action"]=="hold" and records[-1]["cause"]==cause
        if cause=="storage":
            assert res["products"]["answer"]["path"].endswith("restored.txt")

    def test_recheck_review_preserves_body(tmp_path,monkeypatch):
        request = dict(dispatch_id="c"*64,project_id="p",stage="skill_run",as_of="2026-12-20",
                       plan_hash="a"*64,work={"outputs":["answer"],"detail_plan":"delivery"})
        monkeypatch.setattr(task_skill,"open_task",lambda *a:(None,"procedure"))
        monkeypatch.setattr(task_skill,"inputs",lambda *a:{})
        monkeypatch.setattr(task_skill,"finish",lambda *a:{"path":"log"})
        names=[]
        def ask(mode,path,name,instructions,payload):
            names.append(name)
            if name=="execution":
                return dict(status="done",products={"answer":"body"})
            assert payload["candidate"]=={"answer":"body"}
            if name=="quality":
                raise task_runner.DocumentFormatError("invalid review")
            return dict(status="pass",reason="verified")
        monkeypatch.setattr(task_runner,"_ask",ask)
        assert task_runner.run(tmp_path,"responses",request)["status"]=="done"
        assert names==["execution","quality","quality-recheck"]
