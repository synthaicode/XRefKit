"""Offline W7 acceptance probes for dispatch and execution history."""

from importlib import import_module, metadata
import re
import sys
from unittest.mock import patch

import test_management_views as m
from test_management_views import http, native, projects, inputs


with patch.object(sys, "path", [str(m.PM / "src"), *sys.path]), patch.object(
    metadata, "version", m.source_version
):
    r = import_module(f"packages.{m.PM.name}.tests.test_reservations")

offline = r.offline
X = m.ledger.Resource("capability", "X")
fa, fb, fc = (m.ledger.Resource("file", name) for name in ("a", "b", "c"))


def seed_ac(tmp_path):
    a = r.request("A", fa, X, effect="remove")
    evidence = r.seed(tmp_path, a, r.request("C", fc))
    with r.connect(tmp_path) as db:
        assert m.ledger.inbox(db, "R", a.owner) == (evidence,)
    return a


def test_t2_uncompared_reader_blocks_dispatch(tmp_path):
    b = r.request("B", fb, reads=(X,))
    with r.connect(tmp_path) as db:
        m.ledger.save(db, "R", b, expected=0)
    a = seed_ac(tmp_path)
    with r.connect(tmp_path) as db:
        assert not m.ledger.inbox(db, "R", b.owner)

    job = r.Job(tmp_path, a)
    try:
        job.start()
    except r.DENIED as exc:
        outcome = f"denied ({exc})"
        denied = True
    else:
        outcome = "returned normally"
        denied = False

    sends = len(job.sent())
    with r.connect(tmp_path) as db:
        pairs = {q.owner: [e.pair for e in m.ledger.inbox(db, "R", q.owner)] for q in (a, b)}
    assert denied and sends == 0, (
        f"Expected denial before dispatch with A–B absent. Job.start {outcome}, "
        f"sends={sends}, inbox pairs={pairs}"
    )


def test_t2_complete_unrelated_pair_allows_dispatch(tmp_path):
    job = r.Job(tmp_path, seed_ac(tmp_path))
    job.start()
    assert job.sent() == [job.dispatch()]


def test_t20_execution_explains_missing_run_log(http, inputs, projects, monkeypatch):
    history = m.history
    t = inputs[m.A]["trace"]
    dispatch = projects["dispatch_id"]

    def retains_dispatch(trace):
        return any(row.get("run_id") == "R" and row.get("dispatch_id") == dispatch
                   for row in trace["mappings"])

    assert dispatch and retains_dispatch(t)
    t["sources"].remove(history.source(t, history.RUN))
    t["sources"].append(dict(t["scope"], workspace="private", kind="skill_run",
                             path="secret.md", content=history.markdown("CANARY", "x", "inquiry")))
    t["mappings"].append(dict(t["scope"], workspace="private", mapping_id="hidden",
                              relationship="inquiry", request_id="SECRET", request_revision=1,
                              run_id="CANARY", source_ref="hidden/ref"))

    rebuild = history.trace_history.rebuild
    calls = []

    def observe(**kwargs):
        snapshot = rebuild(**kwargs)
        calls.append((kwargs, snapshot))
        return snapshot

    monkeypatch.setattr(history.trace_history, "rebuild", observe)
    body = m.ok(http(area="runtime", scope="execution", pm_project=m.A))
    assert all(token not in body for token in ("SECRET", "CANARY", "secret.md", "hidden/ref")), (
        "Private trace identifiers leaked into execution HTML"
    )
    snapshots = [
        snap for args, snap in calls
        if args["authorized_workspaces"] == {"."} and retains_dispatch(args)
    ]
    assert snapshots, f"No authorized rebuild retaining R among {len(calls)} calls"
    reasons = [snap.reasons for snap in snapshots]
    assert any(not snap.complete and "missing_run_log" in snap.reasons for snap in snapshots), reasons

    visible = " ".join(m.View(body).text.split())
    missing = re.search(
        r"missing_run_log|(?:Run|実行)\s*ログ[がはの ：:]*"
        r"(?:欠落|欠け|不足|なし|無い|ない|ありません|見つかりません|見つからない|"
        r"存在し(?:ない|ません)|未提供|未取得)",
        visible, re.IGNORECASE,
    )
    assert missing, f"Missing Run log for R unexplained. Rebuild reasons={reasons}, visible={visible!r}"
