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


    def test_amend_schedule_from_chat(tmp_path):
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

        from xrefkit_skills_project_management.desktop_documents import reusable
        before=first["plan_hash"]
        for index,labels in enumerate((["要件整理","判断事項の整理","検証条件"],["要件整理","検証条件"])):
            change="詳細日程を変更。"+"、".join(chr(ord("①")+i)+title for i,title in enumerate(labels))+"の順で進める"
            request=dict(request=change,base=before,labels=labels,ref="desktop/approval/"+str(index))
            item["schedule_amendment"]=request
            run=uid()
            result=h.turn("change",run=run,text=change,**chat.analysis(h.root,item,run,change,"rules.md",respond))
            assert result["stop"]=="awaiting_plan_approval",result
            proposal=process._replay(process._events(h.root))[0][result["plan_hash"]]
            assert [r["text"] for r in proposal["requirements"]]==labels
            accepted={"x":{"task":"work1","detail_plan":"delivery","status":"done"}}
            assert reusable(initial,proposal,accepted)==["x"]
            altered=deepcopy(proposal)
            altered["policies"][0]["text"]+="不同"
            assert reusable(initial,altered,accepted)==[]
            assert process.current(h.root)["plan_hash"]==before
            approve(result,before)
            initial=proposal
            before=result["plan_hash"]
        assert len(schedule.read_history(h.root)["entries"])==3


    @pytest.mark.parametrize("invalidate", [False, True], ids=["ordinary", "H05"])
    def test_mid_run_insert_remove_with_skill_logs(tmp_path,monkeypatch,invalidate):
        """Only Responses text and human decisions are simulated. Use real PM task and Skill logs."""
        from datetime import date
        from xrefkit_skills_project_management import task_runner, desktop_documents
        host=Host(tmp_path)
        item=dict(id=host.project,title=host.plan["project"],source="",detail="fixture/start",
                  schedule="本日①要件整理、②引継事項の整理、③検証条件の順で")
        text="要件整理と引継事項の整理と検証条件"
        def analysis(prompt,stage,index):
            if stage=="requirements_analysis":
                return "要件整理\n検証条件"
            return "要件整理\n要件整理の根拠\n要件整理\n引継事項の整理\n引継事項の根拠\n引継事項の整理\n検証条件\n検証方法\n検証条件"
        def options(run,body):
            return chat.analysis(host.root,item,run,body,"rules.md",analysis)
        def approve(proposal,prior):
            rec=dict(plan_hash=proposal["plan_hash"],previous=prior,reason="isolated only",
                     decisions=[dict(id="requester",record_ref="fixture/approval")])
            if prior:
                rec["reuse_dispatches"]=proposal["reuse_dispatches"]
            assert host.turn("approve",decision=rec)["stop"]=="approved"

        def reply(mode,folder,name,instructions,payload):
            if name=="execution":
                return dict(status="done",products={payload["work"]["outputs"][0]:"isolated test document"})
            return dict(status="pass",reason="fixture review")
        monkeypatch.setattr(task_runner,"_ask",reply)
        proposal=host.turn("new",text=text,**options(host.project,text))
        approve(proposal,None)
        calls=[]
        snapshots=[]
        claims = []

        def execute(job):
            if invalidate:
                from xrefkit_skills_project_management.runtime_bridge import PMBridge

                class History:
                    invalid = True
                    answer = None

                    def get_status(self, key):
                        if key[1] == job["dispatch_id"]:
                            return dict(status="succeeded", result=self.answer)
                        reasons = ["invalidated"] if self.invalid and key[1] == claims[0]["dispatch_id"] else []
                        return dict(status="succeeded", reasons=reasons)

                    def check_acceptance(self, key):
                        return dict(status="eligible")

                    def submit(self, request):
                        pytest.fail("no new dispatch while an input is invalidated")

                control = History()
                bridge = PMBridge(control, host.root)
                if claims:
                    with pytest.raises(OSError, match="not current"):
                        bridge.runner(claims[-1])
                    with pytest.raises(OSError, match="revalidation"):
                        bridge.runner(job)
                    control.invalid = False
                claims.append(deepcopy(job))
            calls.append(job["work"]["skill"])
            if len(calls)<=2:
                extra="③引継事項の整理、④" if len(calls)==1 else "③"
                change="詳細日程を変更。①要件整理、②判断事項の整理、"+extra+"検証条件の順で"
                item["schedule_amendment"]=dict(base=job["plan_hash"],ref="fixture/"+str(len(calls)),labels=chat.stages(change),request=change)
                run=uid()
                host.session=uid()
                result=host.turn("change",run=run,text=change,**options(run,change))
                assert result["stop"]=="awaiting_plan_approval",result
                board=project_snapshot(host.root)
                host.session=uid()
                inquiry=host.turn("status")
                assert inquiry["snapshot_id"]==board["snapshot_id"]
                assert inquiry["current"]==job["plan_hash"] and inquiry["proposal"]==board["proposal"]
                assert (inquiry["handoff"]["received"],inquiry["handoff"]["total"])==(len(calls)-1,2+len(calls))
                assert len(inquiry["handoff"]["proposed"])==5-len(calls)
                snapshots.append((change,board))
            result = task_runner.run(host.root, "responses", job)
            if invalidate:
                control.answer = result
                return bridge.runner(job)
            return result
        for n in (1,2,3):
            rev=proposal["plan_hash"]
            driver=desktop_documents.Assignment(host.project,rev,lambda *a:True,execute)
            result=process.advance(host.root,date.today().isoformat(),driver,expected_revision=rev)
            assert len(calls)==n,result
            if n<3:
                run=uid()
                proposal=host.turn("replan",run=run,text=snapshots[-1][0],**options(run,snapshots[-1][0]))
                assert len(proposal.get("reuse_dispatches",[]))==n,proposal
                approve(proposal,rev)
                assert len(project_snapshot(host.root)["stages"])==5-n
        assert calls==["requirements_discovery_coordination","pm_decision_coordination","requirements_discovery_coordination"]
        assert [row[0]["pm_status"] for row in project_snapshot(host.root)["stages"]]==["done"]*3


    def test_grant_separates_approval_and_role(monkeypatch,tmp_path):
        from xrefkit_skills_project_management import task_runner, task_skill
        monkeypatch.setattr(task_skill,"open_task",lambda *a:(None,"procedure"))
        monkeypatch.setattr(task_skill,"inputs",lambda *a:{})
        monkeypatch.setattr(task_skill,"finish",lambda *a:{"path":"log"})
        grant=dict(approved_plan="a"*64,authorized_task="work1",scope="要件整理")
        def respond(mode,folder,name,instructions,payload):
            assert "host approval record" in instructions
            assert payload.get("assignment",payload)["approved_scope"]==grant
            assert "progress_log" not in payload and "dispatch_id" not in payload
            return dict(status="blocked",reason="authority: missing input")
        monkeypatch.setattr(task_runner,"_ask",respond)
        result=task_runner.run(tmp_path,"responses",dict(project_id="test",plan_hash="a"*64,
            task="work1",stage="skill_run",work=dict(detail_plan="delivery",outputs=["work1"]),
            dispatch_id="b"*64,approved_scope=grant))
        assert result["status"]=="blocked"
        assert process._read(next(tmp_path.rglob("attempt.json")))["cause"]=="authority"


    def test_schedule_question_is_not_the_approval(tmp_path):
        h=Host(tmp_path)
        item=dict(id=h.project,title=h.plan["project"],source="",detail="fixture/confirmed",
                  schedule="本日①要件整理、②検証条件の順で詳細日程を承認しますか？後日撤回予定。")
        calls=[]
        def respond(prompt,stage,index):
            assert "後日撤回予定" not in prompt and "承認しますか" not in prompt
            calls.append((stage,index))
            if stage=="requirements_analysis":
                return "要件整理\n"+("提示日程は承認を求める文面です" if not index else "優先順位は運用責任者の判断待ち")
            prefix="承認済みの範囲は確認できないため、" if not index else ""
            return prefix+"要件整理\n要件の根拠\n要件整理\n検証条件\n検証方法\n検証条件"
        text="要件整理と検証条件"
        result=h.turn("new",text=text,**chat.analysis(h.root,item,h.project,text,"rules.md",respond))
        assert result["stop"]=="awaiting_plan_approval",result
        assert calls==[(stage,i) for stage in ("requirements_analysis","planning") for i in (0,1)]
        assert len(process._events(h.root))==1
