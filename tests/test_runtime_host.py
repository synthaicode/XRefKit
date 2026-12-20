"""T06/T07 isolated host dispatch and human overview."""
import json
import os
from io import BytesIO
from unittest.mock import Mock, call

import pytest

from xrefkit.runtime_control.host import render_overview, serve


KEY = ["C1", "D1"]
SECRET = "private-marker-903"
STATUS = {"status": "pending"}


def client(role):
    control = Mock()
    control._actor.return_value = role
    control.get_status.return_value = STATUS
    return control


def frame(method, args, rid="r1", **extra):
    message = dict(id=rid, method=method, args=args, **extra)
    return (json.dumps(message, ensure_ascii=False) + "\n").encode()


def exchange(control, data):
    output = BytesIO()
    serve(control, BytesIO(data), output)
    raw = output.getvalue().decode("utf-8")
    assert SECRET not in raw and raw.endswith("\n")
    return [json.loads(line) for line in raw.splitlines()]


def test_T06_pm_pipe_round_trip():
    control = client("pm")
    request = {"objective": "確認"}
    control.submit.return_value = {"execution_id": "E1"}
    rx, tx = os.pipe()
    with os.fdopen(rx, "rb") as reader, os.fdopen(tx, "wb") as sender:
        sender.write(frame("submit", [request]) + frame("get_status", [KEY], "r2"))
        sender.close()
        out, reply = os.pipe()
        with os.fdopen(out, "rb") as receiver, os.fdopen(reply, "wb") as writer:
            serve(control, reader, writer)
            writer.close()
            assert [json.loads(line) for line in receiver] == [
                {"id": "r1", "result": {"execution_id": "E1"}},
                {"id": "r2", "result": STATUS},
            ]
    control.submit.assert_called_once_with(request)
    control.get_status.assert_called_once_with(KEY)


@pytest.mark.parametrize("role,method,args", [
    ("monitor", "tick", ["monitor"]),
    ("controller", "reserve", [KEY, {"call_id": "c1"}]),
])
def test_T06_trusted_dispatch(role, method, args):
    control = client(role)
    operation = getattr(control, method)
    operation.return_value = {"status": "allowed"}
    assert exchange(control, frame(method, args)) == [{"id": "r1", "result": operation.return_value}]
    operation.assert_called_once_with(*args)


@pytest.mark.parametrize("role,method,args", [
    ("worker", "submit", [{}]),
    ("worker", "reserve", [KEY, {}]),
    ("worker", "get_status", [KEY]),
    ("worker", "get_overview", ["C1"]),
    ("worker", "events", [KEY]),
    ("worker", "acknowledge", ["I1"]),
    ("worker", "decide", ["I1", 1, "resume", []]),
    ("worker", "tick", ["monitor"]),
    ("pm", "reserve", [KEY, {}]),
    ("monitor", "tick", ["controller"]),
    ("monitor", "tick", ["updater"]),
    ("monitor", "tick", ["delivery"]),
    ("monitor", "submit", [{}]),
    ("controller", "close", []),
    ("controller", "_overview", []),
    (None, "submit", [{}]),
])
def test_T06_denied_before_dispatch(role, method, args):
    control = client(role)
    operation = getattr(control, method)
    operation.return_value = SECRET
    response, = exchange(control, frame(method, args))
    assert response["id"] == "r1" and response["error"] and "result" not in response
    operation.assert_not_called()


@pytest.mark.parametrize("bad", [
    ('{"method":"' + SECRET + '\n').encode(), b"\xff\n", b"[]\n",
    frame("get_status", "invalid"),
    frame("get_status", [KEY], actor="controller"),
    frame("submit", [{}], role="controller"),
])
def test_T06_invalid_frame_does_not_dispatch_or_break_next_request(bad):
    control = client("pm")
    error, ok = exchange(control, bad + frame("get_status", [KEY], "next"))
    assert error["error"] and "result" not in error
    assert ok == {"id": "next", "result": STATUS}
    assert control.get_status.call_args_list == [call(KEY)]
    control.submit.assert_not_called()


def test_T06_worker_cannot_impersonate_controller():
    control = client("worker")
    control.reserve.return_value = {"status": "allowed"}
    error, = exchange(control, frame("reserve", [KEY, {}], actor="controller"))
    assert error["error"] and "result" not in error
    control.reserve.assert_not_called()


def test_T06_private_exception():
    control = client("pm")
    control.get_status.side_effect = OSError(SECRET)
    error, = exchange(control, frame("get_status", [KEY]))
    control.get_status.assert_called_once_with(KEY)
    assert error["id"] == "r1" and error["error"] and "result" not in error


def test_T07_fixed_overview():
    totals = {"tokens": dict(limit=100, used=50, reserved=13, remaining=37)}
    work = dict(objective="Verify imports", status="blocked", omitted=["parser-B"],
                totals=totals, calls=[{"prompt": SECRET}], holds=["stall"], held=True,
                attempts=[], reasons=["stall"], next_action="review", receipts=[])
    incident = dict(incident_id="I1", scope=KEY, owner="owner", rule="stall",
                    reasons=["stall"], first_at=100, acknowledged=False, decide_at=120,
                    resume_conditions=["settlement", "admission"], evidence_refs=[])
    view = dict(works={"W1": work}, totals=totals, incidents=[incident],
                health={"detail": SECRET}, affected=["W1"], searchable=[])
    report = render_overview(view)
    assert isinstance(report, str) and report == render_overview(view)
    assert SECRET not in report and not report.lstrip().startswith(("{", "["))
    for value in ("Verify imports", "blocked", "37", "parser-B", "120", "settlement", "admission"):
        assert value in report
    incident["acknowledged"] = True
    acknowledged = render_overview(view)
    assert acknowledged != report
    incident.update(decision_id="choice-42", action="replan", conditions=[])
    decided = render_overview(view)
    assert "choice-42" in decided and SECRET not in decided
