"""P3c 7–8. Lose the runner process on either side of container deletion."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from tools import pm_attempts as pm


CID = "ab" * 32
CRASH = 73


def _output(aid):
    return (json.dumps({"attempt": aid, "value": "original"}) + "\n").encode()


def _verify(root, aid, code, cleanup):
    store = pm.Attempts(root)
    raw = None if code else _output(aid)
    assert store.evidence(aid) == {
        "cid": CID, "status": "exited", "exit_code": code,
        "execution": "failed" if code else "succeeded",
        "decision": "rejected" if code else "accepted",
        "reason": "nonzero" if code else None, "cleanup": cleanup,
        "digest": hashlib.sha256(raw).hexdigest() if raw else None,
    }
    assert store.receipt(aid) == raw
    with store._transaction() as db:
        assert tuple(db.execute("SELECT count(*), count(receipt) FROM attempts").fetchone()) == (
            1, int(raw is not None)
        )
    if cleanup == "removing":
        assert store.begin("next", "rev", True) is None


def _child(root, phase, code):
    marker = root / CID
    identity = root / "aid"
    runner = pm.PodmanRunner(root, lambda case, rev: True)

    def event(name):
        print(name, flush=True)  # os._exit skips buffered stream cleanup.

    def observe(name, args):
        if name == "open" and str(args[0]).endswith("result.json") and args[1] in ("r", "rb"):
            event("read")

    def podman(*args):
        if args[0] == "info":
            return "true"
        if args[0] == "create":
            event("create")
            identity.write_text(args[-1], encoding="ascii")
            marker.write_text("created", encoding="ascii")
            return CID
        aid = identity.read_text(encoding="ascii")
        if args == ("start", CID):
            event("start")
            (root / aid / "output" / "result.json").write_bytes(_output(aid))
            marker.write_text("exited", encoding="ascii")
            return CID
        if args == ("container", "inspect", CID):
            if not marker.exists():
                event("absent")
                return None
            status = marker.read_text(encoding="ascii")
            event(status)
            return json.dumps([{
                "Id": CID, "Name": "p3c-" + aid, "Image": pm._IMAGE,
                "Config": {"Labels": {pm._LABEL: aid}},
                "HostConfig": {"RestartPolicy": {"Name": "no"}},
                "State": {"Status": status, "Running": False, "Pid": 0,
                          "Restarting": False, "ExitCode": code},
            }])
        if args == ("ps", "-aq", "--no-trunc", "--filter", "id=" + CID):
            event("ps")
            _verify(root, aid, code, "removing")
            if phase == "ambiguous":
                return None
            return CID if marker.exists() else ""
        if args == ("rm", CID):
            event("rm")
            _verify(root, aid, code, "removing")
            if phase == "before":
                os._exit(CRASH)
            marker.unlink()
            if phase == "after":
                os._exit(CRASH)
            return ""
        raise AssertionError(args)

    pm._podman = podman
    sys.addaudithook(observe)  # Confined to this short-lived interpreter.
    if phase in ("before", "after"):
        aid = runner.begin("case", "rev", "ok", 60)
        runner.check(aid)
        raise AssertionError("missed crash point")
    runner.recover()


if __name__ == "__main__":
    _child(Path(sys.argv[1]), sys.argv[2], int(sys.argv[3]))


@pytest.mark.parametrize("code", [0, 7])
@pytest.mark.parametrize("phase", ["before", "after"])
def test_crash_during_removal(tmp_path, phase, code):
    def run(action, expected=0):
        result = subprocess.run(
            [sys.executable, "-B", "-c",
             "import runpy, sys; runpy.run_path(sys.argv.pop(1), run_name='__main__')",
             str(Path(__file__).resolve()), str(tmp_path), action, str(code)],
            cwd=Path(pm.__file__).resolve().parents[1], timeout=30,
            capture_output=True, text=True,
        )
        assert result.returncode == expected, (result.stdout, result.stderr)
        return result.stdout.splitlines()

    reads = [] if code else ["read"]
    assert run(phase, CRASH) == ["create", "created", "start", "exited", *reads, "rm"]
    aid = (tmp_path / "aid").read_text(encoding="ascii")
    assert (tmp_path / CID).exists() == (phase == "before")
    _verify(tmp_path, aid, code, "removing")

    if phase == "after":
        assert run("ambiguous") == ["absent", "ps"]
        _verify(tmp_path, aid, code, "removing")

    retry = ["exited", "rm"] if phase == "before" else ["absent", "ps"]
    assert run("recover") == retry
    assert not (tmp_path / CID).exists()
    _verify(tmp_path, aid, code, "done")
    assert run("recover") == []
    _verify(tmp_path, aid, code, "done")
    assert pm.Attempts(tmp_path).begin("next", "rev", True)
