"""DR4.1: no external operations. Replace only the model boundary and test grants."""
from .desktop_compat import PUBLISHED_LEGACY


if not PUBLISHED_LEGACY:
    import json
    from datetime import date
    from xrefkit_skills_project_management import chat_intake as chat
    import pytest
    from .test_desktop_documents import Host, Assignment, project_snapshot
    from xrefkit_skills_project_management import response_checks as rc, task_runner as tr, process, task_skill

    CLAIM = "authority: 提示資料では承認済みの範囲を確認できません。"


    def test_claim_and_scope():
        scope = dict(plan_hash="a"*64, task="work1")
        def test(message, sent, *blocks):
            return rc.inspect_claim(message, scope, "dispatch", True, sent, blocks, "record")
        a = test(CLAIM, "unverified")
        assert [f["state"] for f in a["facts"]] == ["verified","unverified","not_applicable","unverified"]
        assert a["holds"][0]["code"] == "delivery"
        assert test(CLAIM, "contradicted")["holds"][0]["code"] == "repair"
        b = test("authority: 対象版は未承認", "verified", "permission")
        assert [h["code"] for h in b["holds"]] == ["permission","conflict"]
        assert b["facts"][3]["state"] == "contradicted"
        assert not any(f["state"]=="contradicted" for f in test("別版は未承認", "verified")["facts"])


    @pytest.mark.parametrize("case", ["expired", "decision", "repair", "lost", "empty", "changed_retry", "authority"])
    def test_worker_boundary(tmp_path, monkeypatch, case):
        from xrefkit_skills_project_management import pm_codex
        calls = []
        monkeypatch.setattr(task_skill, "open_task", lambda *a: (None, "procedure"))
        monkeypatch.setattr(task_skill, "inputs", lambda *a: {})
        monkeypatch.setattr(task_skill, "finish", lambda *a: {"path":"log"})
        work=dict(outputs=["answer"],detail_plan="delivery",goal="要件を書く",purpose="要件",
                  completion="優先順位の決定が必須" if case=="decision" else "優先順位は判断待ちと記載")
        grant=dict(approved_plan="a"*64,authorized_task="work1",scope="要件")
        def respond(prompt, path, **kwargs):
            assert "dispatch_id" not in prompt and "project_id" not in prompt
            calls.append(path.stem)
            if case=="lost":
                raise TimeoutError()
            if case in ("empty","changed_retry"):
                return ""
            if case=="authority":
                return "BLOCKED\n"+CLAIM
            if path.stem=="execution":
                assert json.loads(prompt)["work"]["purpose"]=="要件"
                return "DOCUMENT\n優先順位は判断待ち"
            return "PASS\nC1 PASS 判断待ちを確認"
        monkeypatch.setattr(pm_codex, "respond", respond)
        if case=="repair":
            original=rc.wire
            def omit(data):
                wire=original(data)
                if "work" in wire:
                    del wire["work"]
                return wire
            monkeypatch.setattr(rc,"wire",omit)
        def preflight():
            return ["change","permission"] if case=="expired" or (case=="changed_retry" and calls) else []
        job=dict(project_id="test", task="work1", dispatch_id="c"*64, stage="skill_run", work=work,
                 plan_hash="a"*64, as_of="2026-12-20", approved_scope=grant, preflight=preflight)
        if case=="lost":
            with pytest.raises(OSError):
                tr.run(tmp_path,"codex",job)
        else:
            result=tr.run(tmp_path,"codex",job)
            assert (result["status"]=="done") == (case=="repair")
        folder=tmp_path/"work"/"pm-tasks"/job["dispatch_id"]
        first=process._read(folder/"attempt.json")
        if case=="repair":
            assert process._read(folder/"execution-repair.json")["work"]["before"] is None
            assert calls == ["execution","quality"]
        elif case=="empty":
            assert len(calls)==2 and process._read(folder/"attempt-2/attempt.json")["action"]=="limit"
        else:
            expected=dict(expired=["permission","change"],decision=["decision"],lost=["history"],
                          authority=["delivery"],changed_retry=["permission","change"])
            assert len(calls)==int(case in ("lost","authority","changed_retry"))
            row=process._read(folder/"attempt-2/attempt.json") if case=="changed_retry" else first
            assert [h["code"] for h in row["holds"]]==expected[case]


    def test_restore_review_and_restart(tmp_path,monkeypatch):
        from xrefkit_skills_project_management import pm_codex
        host=Host(tmp_path)
        item=dict(id=host.project,title="会議室予約・隔離試験",source="",detail="fixture/start",
                  schedule="本日①予約の要件整理、②予約の検証条件の順で")
        text="架空の会議室1室の二重予約を防ぐ。同一枠に申込みが2件あっても確定は最大1件。優先順位は運用責任者の判断待ち。検証条件は未実施と明記。資料の本文作成のみ。"
        def analysis(prompt,stage,index):
            if stage=="requirements_analysis":
                return "架空の会議室予約の要件と検証条件を文書化する\n同一枠の確定は最大1件。優先順位は運用責任者の判断待ち"
            return "架空の会議室の予約要件と二重予約防止の根拠を記述する\n同一枠の申込み2件に対し確定は最大1件。優先順位は運用責任者の判断待ちと明記する。\n同一枠に申込みが2件あっても確定は最大1件\n架空の会議室での二重予約防止の検証条件を文書化する\n同一枠に2件申込み、確定最大1件が期待値。検証は未実施と記載する。\n検証条件は未実施と明記"
        proposal=host.turn("new",title=item["title"],text=text,**chat.analysis(host.root,item,host.project,text,"rules.md",analysis))
        rev=proposal["plan_hash"]
        assert host.turn("approve",decision=dict(plan_hash=rev,previous=None,reason="isolated simulation only",decisions=[dict(id="requester",record_ref="fixture/approval")]))["stop"]=="approved"
        calls=[]
        save=tr._save
        def corrupt(root,path,text):
            ref=save(root,path,text)
            if path.name=="outputs.json":
                path.write_bytes(b"{")
            return ref
        def api(prompt,path,**kw):
            calls.append(path.stem)
            if path.stem=="execution":
                return "DOCUMENT\nbody"
            assert json.loads(prompt)["candidate"]=={"work1":"body"}
            if path.stem=="quality":
                return "PASS\nnot covered"
            return "PASS\n"+"\n".join(k+" PASS verified body" for k in json.loads(prompt)["assignment"]["conditions"])
        monkeypatch.setattr(tr,"_save",corrupt)
        monkeypatch.setattr(pm_codex,"respond",api)
        def execute(job):
            return tr.run(host.root,"codex",job)
        def authorize(*a):
            return not calls
        driver=Assignment(host.project,rev,authorize,execute)
        day=date.today().isoformat()
        result=process.advance(host.root,day,driver)
        assert calls==["execution","quality","quality-recheck"],result
        receipt,=result["results"]
        assert receipt["status"]=="done",receipt
        from xrefkit_skills_project_management import process_blocks, schedule
        with pytest.raises(schedule.ScheduleError, match="wrong receipt revision"):
            process_blocks.verify_saved(host.root, receipt["dispatch_id"], dict(receipt, plan_hash="b"*64))
        assert receipt["products"]["work1"]["path"].endswith("restored.txt")
        events=process._events(host.root)
        import subprocess,sys
        # A new interpreter must reconcile to the original receipt without calling a worker.
        subprocess.run([sys.executable,"-B","-c",
            "import sys,json; from pathlib import Path; from xrefkit_skills_project_management import process;"
            "r=Path(sys.argv[1]); receipt=process._events(r)[-1]['value'];"
            "assert process.record(r,'task_result',receipt)['receipt']==receipt",str(host.root)],check=True)
        assert process.record(host.root,"task_result",receipt)["receipt"]==receipt
        process.advance(host.root,day,Assignment(host.project,rev,authorize,execute))
        assert events==process._events(host.root)
        assert len(calls)==3 and project_snapshot(host.root)["handoff"]["received"]==1
        products={"work1":dict(receipt["products"]["work1"],sha256="f"*64)}
        with pytest.raises(ValueError,match="result conflict"):
            process.record(host.root,"task_result",dict(receipt,products=products))
        assert process.advance(host.root,day,driver)["stop"]=="result_conflict"
