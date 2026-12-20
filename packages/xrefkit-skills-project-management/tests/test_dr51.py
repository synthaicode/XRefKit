"""DR5.1 acceptance. All decisions and incident effects use isolated stores."""
from .desktop_compat import PUBLISHED_LEGACY


if not PUBLISHED_LEGACY:
    import pytest
    from xrefkit_skills_project_management import pm_incidents as inc, process, schedule
    from xrefkit_skills_project_management import desktop_documents as docs, process_blocks as blocks
    from .test_desktop_documents import Host, uid, allowed, Assignment, project_snapshot


    def incident(**extra):
        return dict(dict(receipt="r",target="task",cause="unclassified",expected="saved",observed="absent",
                         evidence=["event/1"]),**extra)


    def inspect():
        return dict(analysis_allowed=True,current=True,authorized=True,within_limits=True,safe=True,read=True,
                    operation_allowed=True,cause_removed=True)


    def suggestion(op):
        return dict(hypothesis="delayed",counterevidence="not recorded",missing="history",operation=op)


    @pytest.mark.parametrize("op",["FORCE_UNLOCK","RETRY","GRANT","APPROVE","EXTERNAL_SEND"])
    def test_f16_reject_operation(tmp_path,op):
        effects=[]
        result=inc.recover(tmp_path,incident(),analyze=lambda _:suggestion(op),inspect=inspect,
                           procedures={op:lambda:effects.append(op)},verify=lambda _:True)
        assert not effects and result["status"]=="hold" and result["reason"]


    @pytest.mark.parametrize("invalid",[None,"timeout","malformed","bad_postcondition"])
    def test_f10_failure_stops(tmp_path,invalid):
        calls=[]
        def analyze(data):
            calls.append("AI")
            if invalid=="timeout":
                raise TimeoutError()
            return suggestion("REFRESH") if invalid=="bad_postcondition" else invalid
        def refresh():
            calls.append("refresh")
            return "refreshed"

        def verify(result):
            calls.append(("verify", result))
            return False

        expected = ["AI"]
        if invalid == "bad_postcondition":
            expected.extend(["refresh", ("verify", "refreshed")])
        for _ in range(2):
            result=inc.recover(tmp_path,incident(),analyze=analyze,inspect=inspect,
                               procedures={"REFRESH":refresh},verify=verify)
            assert calls == expected
            assert (result["status"], result["code"]) == ("hold", "H06")
            ticket, = inc.outstanding(tmp_path)
            assert (ticket["code"], ticket["target"]) == ("H06", "task")
            assert len(ticket["events"]) == 1


    def test_recovery_limits_and_severe(tmp_path):
        calls=[]
        def recover(**params):
            return inc.recover(tmp_path,incident(**params),analyze=lambda _:suggestion("REFRESH"),inspect=inspect,
                               procedures={"REFRESH":lambda:calls.append(1)},verify=lambda _:True)
        assert recover(severe=True)["code"]=="H10"
        assert recover(ai_failure=True)["code"]=="H06"
        assert recover(owner_code="H05")["code"]=="H05"
        assert not calls
        assert recover()["status"]==recover()["status"]=="recovered"
        assert calls==[1] and inc.metrics(tmp_path)["proposed"]["recovered"]==1


    def ticket(root,code,**extra):
        return inc.report(root,code,"work1",code,receipt="r",facts=["hold"],missing=["proof"],
                          evidence=["receipt"],**extra)


    def resolve(root,key):
        inc.respond(root,key,"authorized",allowed)
        inc.respond(root,key,"authorized",allowed,resolution="verified",verify=allowed)


    def test_f15_deadline_and_deduplication(tmp_path):
        options=dict(due="2026-12-20T02:00:00+00:00",delegate="代理担当",at="2026-12-20T01:00:00+00:00")
        key=ticket(tmp_path,"H06",**options)
        for _ in range(2):
            inc.escalate_due(tmp_path,"2026-12-20T03:00:00+00:00")
            assert ticket(tmp_path,"H06",**options)==key
        row,=inc.outstanding(tmp_path)
        assert row["owner"]=="代理担当" and len(row["events"])==1
        assert not row["acknowledged"] and not row["resolved"]
        with pytest.raises(ValueError):
            inc.respond(tmp_path,key,"unauthorized",lambda *args:False)
        resolve(tmp_path,key)
        assert not inc.outstanding(tmp_path)


    def test_f11_f12_independent_holds(tmp_path):
        host=Host(tmp_path)
        proposal=host.turn("new",document=host.doc)
        one,two=[ticket(host.root,code) for code in ("H05","H06")]
        before=project_snapshot(host.root)["handoff"]
        assert {d["code"] for d in before["decisions"]}=={"H03","H05","H06"}
        assert [d["code"] for d in before["requester"]]==["H03"]
        resolve(host.root,two)
        assert project_snapshot(host.root)["handoff"]["current"] is None
        host.decide(proposal,None)
        driver=Assignment(host.project,proposal["plan_hash"],allowed,lambda _:pytest.fail("blocked"))
        assert process.advance(host.root,"2026-12-21",driver)["stop"]=="technical_hold"
        assert [i["code"] for i in inc.outstanding(host.root)]==["H05"]
        assert not process.current(host.root)["executions"]


    def test_f08_missing_dispatch_commit(tmp_path,monkeypatch):
        h=Host(tmp_path)
        proposal=h.turn("new",document=h.doc)
        h.decide(proposal,None)
        monkeypatch.setattr(process,"_save_events",lambda *args:None)
        driver=Assignment(h.project,proposal["plan_hash"],allowed,lambda _:pytest.fail("uncommitted dispatch"))
        result=process.advance(h.root,"2026-12-21",driver)
        assert result["stop"]=="technical_hold"
        assert not process.current(h.root)["executions"] and not h.turn("status")["questions"]
        assert inc.outstanding(h.root)[0]["code"]=="H06"


    def test_f02_unknown_writer(tmp_path):
        h=Host(tmp_path)
        proposal=h.turn("new",document=h.doc)
        h.decide(proposal,None)
        path=h.root/".schedule.lock"
        path.write_bytes(b"unowned")
        h.change="追加"
        r=h.turn("change")
        assert r["stop"]=="technical_hold" and not r["questions"]
        assert path.read_bytes()==b"unowned"
        status=h.turn("status")
        assert not status["handoff"]["requester"]
        assert status["handoff"]["decisions"][0]["code"]=="H06"


    @pytest.mark.parametrize("committed",[False,True])
    def test_f13_receipt_restart(tmp_path,monkeypatch,committed):
        h=Host(tmp_path)
        proposal=h.turn("new",document=h.doc)
        h.decide(proposal,None)
        original=process.record
        def crash(*args,**kwargs):
            if committed:
                original(*args,**kwargs)
            raise InterruptedError("kill after journal")
        def execute(job):
            return dict(dispatch_id=job["dispatch_id"],status="blocked",reason="input",evidence_refs=["e"])
        driver=Assignment(h.project,proposal["plan_hash"],allowed,execute)
        with monkeypatch.context() as patch:
            patch.setattr(process,"record",crash)
            result=process.advance(h.root,"2026-12-21",driver)
            assert result["stop"]=="technical_hold"
        for _ in range(2):
            blocks._receipt_journal(h.root)
        assert len([e for e in process._events(h.root) if e["operation"]=="task_result"])==1


    def test_f09_different_revision(tmp_path,monkeypatch):
        h=Host(tmp_path)
        proposal=h.turn("new",document=h.doc)
        h.decide(proposal,None)
        def execute(job):
            return dict(dispatch_id=job["dispatch_id"],plan_hash="a"*64,status="done",evidence_refs=["e"])
        driver=Assignment(h.project,proposal["plan_hash"],allowed,execute)
        result=process.advance(h.root,"2026-12-21",driver)
        assert result["stop"]=="reconciliation_required"
        status=h.turn("status")
        assert not status["handoff"]["requester"] and status["handoff"]["received"]==0


    def test_queued_change_not_permission_denial(tmp_path):
        h=Host(tmp_path)
        proposal=h.turn("new",document=h.doc)
        h.decide(proposal,None)
        def queued(*args):
            raise docs.PendingInput()
        driver=Assignment(h.project,proposal["plan_hash"],queued,lambda _:pytest.fail("not ready"))
        assert process.advance(h.root,"2026-12-21",driver)["stop"]=="receiving_change"
        s=h.turn("status")
        assert s["progress"]=="変更受付中" and not s["handoff"]["decisions"]


    def test_known_recovery(tmp_path):
        calls=[]
        for _ in range(2):
            result=inc.recover(tmp_path, incident(known="RECONCILE"), analyze=None,inspect=inspect,
                               procedures={"RECONCILE":lambda:calls.append(1)},verify=lambda _:True)
            assert result["status"]=="recovered"
        assert calls==[1] and inc.metrics(tmp_path)["known"]["recovered"]==1


    def test_f13_lost_index_reply(tmp_path,monkeypatch):
        from .test_schedule import plan, metadata
        replace=schedule.os.replace
        def lost(*args):
            replace(*args)
            raise OSError("lost commit reply")
        monkeypatch.setattr(schedule.os,"replace",lost)
        entry=schedule.save(tmp_path,plan(),metadata())
        assert schedule.read_history(tmp_path)["entries"]==[entry]


    @pytest.mark.parametrize("first",["schedule","receipt"])
    def test_f01_commit_order(tmp_path,monkeypatch,first):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event, current_thread
        from contextlib import contextmanager
        from .test_schedule import plan, metadata
        h=Host(tmp_path)
        initial=h.turn("new",document=h.doc)
        h.decide(initial)
        monkeypatch.setattr(blocks,"verify_run",lambda *a:None)
        acquired,contended=Event(),Event()
        lock=schedule._lock
        order=[]
        @contextmanager
        def competing(root):
            side="schedule" if current_thread().name.startswith("schedule") else "receipt"
            if side!=first:
                assert acquired.wait(5)
                contended.set()
            with lock(root):
                order.append(side)
                if side==first:
                    acquired.set()
                    assert contended.wait(5)
                yield
        calls=[]
        def worker(job):
            calls.append(job["task"])
            h.change="第3工程に確認列を追加"
            proposal=h.turn("change")
            assert not proposal.get("questions")
            path=h.root/job["dispatch_id"]
            path.write_bytes(b"accepted")
            product=dict(path=path.name,sha256=schedule._hash(path.read_bytes()))
            monkeypatch.setattr(schedule,"_lock",competing)
            monkeypatch.setattr(process,"_lock",competing)
            futures.append(pool.submit(schedule.save,h.root,plan(),metadata()))
            return dict(dispatch_id=job["dispatch_id"],status="done",evidence_refs=[path.name],
                        products={job["task"]:product},skill_run=product,finished_on=job["as_of"])
        futures=[]
        with ThreadPoolExecutor(1,thread_name_prefix="schedule") as pool:
            process.advance(h.root,"2026-12-21",Assignment(h.project,initial["plan_hash"],allowed,worker))
            futures[0].result()
        assert order[0]==first and len(order)>=2
        assert calls==["k1"]
        assert len([e for e in process._events(h.root) if e["operation"]=="task_result"])==1
        assert len(h.turn("status")["revisions"])==2
        assert not inc.outstanding(h.root)


    def test_expired_owner_and_analysis_budget(tmp_path):
        key=ticket(tmp_path,"H06",due="2000-01-01T00:00:00+00:00",delegate="backup")
        assert inc.outstanding(tmp_path)[0]["owner"]=="backup"
        with pytest.raises(ValueError):
            inc.respond(tmp_path,key,"former",lambda a,owner,k:owner!="backup")
        inc.respond(tmp_path,key,"backup",lambda a,owner,k:owner==a)
        assert inc.outstanding(tmp_path)[0]["acknowledged"]
        result=inc.recover(tmp_path,incident(),analyze=lambda _:pytest.fail("budget"),
                           inspect=lambda:dict(inspect(),within_limits=False),procedures={},verify=allowed)
        assert not result["analyzed"] and result["status"]=="hold"


    @pytest.mark.parametrize("required",[False,True])
    def test_f17_decision_scope(tmp_path,required):
        h=Host(tmp_path)
        analyze=h.analyze
        def scope(request):
            answer=analyze(request)
            if answer.get("operation")=="propose":
                answer["record"]["work_groups"][0]["tasks"][0]["goal"]+=(
                    "。優先順位の決定が必須" if required else "。優先順位は未決と記載")
            return answer
        h.analyze=scope
        initial=h.turn("new",document=h.doc)
        h.decide(initial)
        calls=[]
        def worker(job):
            calls.append(job["task"])
            return dict(dispatch_id=job["dispatch_id"],status="blocked",reason="input",evidence_refs=["e"])
        result=process.advance(h.root,"2026-12-21",Assignment(h.project,initial["plan_hash"],allowed,worker))
        handoff=project_snapshot(h.root)["handoff"]
        assert not handoff["requester"]
        if required:
            assert not calls and result["stop"]=="decision_hold"
            assert [d["code"] for d in handoff["decisions"]]==["H02"]
        else:
            assert calls==["k1"]
