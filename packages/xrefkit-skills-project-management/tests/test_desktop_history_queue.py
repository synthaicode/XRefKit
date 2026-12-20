from .desktop_compat import PUBLISHED_LEGACY


if not PUBLISHED_LEGACY:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    import pytest

    from xrefkit_skills_project_management import schedule, desktop_documents as docs


    def test_history_writers_queue_without_removing_stale_lock(tmp_path):
        (tmp_path/docs.FILE).write_text("{}")
        order = []
        entered = Event()
        def second():
            entered.set()
            with schedule._lock(tmp_path):
                order.append(2)
        with ThreadPoolExecutor() as pool:
            with schedule._lock(tmp_path):
                future = pool.submit(second)
                assert entered.wait(3)
                order.append(1)
            future.result()
        assert order == [1,2]
        lock = tmp_path/".schedule.lock"
        lock.write_bytes(b"owner")
        with pytest.raises(ValueError,match="history locked"):
            with schedule._lock(tmp_path):
                pytest.fail("entered stale history")
        assert lock.read_bytes() == b"owner"


    def test_retry_only_original_pending_change(tmp_path, monkeypatch):
        error = ["history locked; inspect owner before recovering a stale lock"]
        row = dict(stop="needs_clarification",questions=error,receipt="r")
        state = dict(row,results={"r":row},base="v",pending=["r"])
        runs = {}
        monkeypatch.setattr(docs.pm,"_events",lambda r:[])
        monkeypatch.setattr(docs.pm,"_replay",lambda e:({}, "v", {}, runs))
        assert docs.retryable_history_conflict(tmp_path,state,"r","change")
        assert not docs.retryable_history_conflict(tmp_path,state,"r","approve")
        assert not docs.retryable_history_conflict(tmp_path,state,"x","change")
        assert not docs.retryable_history_conflict(tmp_path,dict(state,base="v2"),"r","change")
        runs["d"]={"status":"running"}
        assert not docs.retryable_history_conflict(tmp_path,state,"r","change")
