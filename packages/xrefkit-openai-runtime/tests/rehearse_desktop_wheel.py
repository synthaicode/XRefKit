"""Run Windows installed-CLI rehearsals against one wheel and an offline Core cache.

    py rehearse_desktop_wheel.py WHEEL CORE_CACHE
"""

from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from threading import Timer
import time
from uuid import uuid4
import venv
from zipfile import ZipFile


def install_fixture():
    """Loaded by the isolated installation, including detached watcher processes."""
    root = Path(os.environ["XR_REHEARSAL"])

    def deny(event, args):
        if event in {"socket.connect", "socket.getaddrinfo", "socket.gethostbyname", "socket.sendto"}:
            with (root / "blocked").open("a") as stream:
                print(event, file=stream)
            raise PermissionError("offline wheel rehearsal")

    sys.addaudithook(deny)
    from xrefkit_openai_runtime import desktop_host
    assert Path(desktop_host.__file__).resolve().is_relative_to(Path(sys.prefix).resolve())
    scenario = root.name
    response = "resp_" + scenario
    endpoint = "/v1/responses"

    def wire(method, path, timeout, body, *, project):
        assert project == "proj_offline"
        with (root / "wire").open("a") as stream:
            print(method, path, file=stream)
        if (method, path) == ("POST", endpoint + "/input_tokens"):
            return 200, dict(object="response.input_tokens", input_tokens=5)
        state = dict(id=response, model="fixture", status="in_progress", background=True)
        if (method, path) == ("POST", endpoint):
            if scenario in {"delay", "stop"}:
                return 200, state
        elif (method, path) == ("GET", endpoint + "/" + response):
            if scenario == "stop" or not (root / "delay_seen").exists():
                return 200, state
        elif (method, path) == ("POST", endpoint + "/" + response + "/cancel") and scenario == "stop":
            return 200, dict(state, status="cancelled")
        else:
            raise AssertionError((method, path))
        return 200, dict(state, status="completed", model="fixture", service_tier="default",
                         usage=dict(input_tokens=5, output_tokens=1, input_tokens_details=dict(cached_tokens=0)),
                         output=[dict(type="message", role="assistant",
                                      content=[dict(type="output_text", text=scenario + " result")])])

    desktop_host._background_request = wire


def abort(rollout, turn):
    with rollout.open("a") as stream:
        print(json.dumps(dict(type="event_msg", payload=dict(type="turn_aborted", turn_id=turn))), file=stream)


def rehearse(root, cli, cache):
    scenario = root.name
    profile = root / "profile" / "XRefKit"
    profile.mkdir(parents=True)
    codex = root / "codex"
    sessions = codex / "sessions"
    sessions.mkdir(parents=True)
    thread, turn = str(uuid4()), str(uuid4())
    rollout = sessions / f"rollout-test-{thread}.jsonl"
    rollout.write_text(json.dumps(dict(type="turn_context", payload=dict(turn_id=turn, model="fixture"))) + "\n")
    (profile / "api.json").write_text('{"enabled":true}')
    (profile / "desktop-purpose.json").write_text(json.dumps(dict(
        project="proj_offline", purpose="rehearsal", budget_microusd=1000, model="fixture", max_lookups=4,
        cancel_seconds=4 if scenario == "recovery" else 30, max_input_tokens=100, max_output_tokens=32,
        input_nanousd_per_token=1000, output_nanousd_per_token=1000, standard_input_threshold=100,
        input_ceiling_nanousd_per_token=1000, output_ceiling_nanousd_per_token=1000,
    )))
    task = root / "input"
    task.write_text("offline wheel rehearsal")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("OPENAI_", "XREFKIT_", "PYTHON"))}
    env.update(LOCALAPPDATA=str(profile.parent), CODEX_HOME=str(codex), CODEX_THREAD_ID=thread,
               OPENAI_API_KEY="offline-fixture", XR_REHEARSAL=str(root), PIP_NO_INDEX="1")
    args = ["--run-assignment", scenario, "--core-cache-dir", str(cache), "--request-input", str(task),
            "--turn-id", turn, "--wait-seconds", "0.05" if scenario == "delay" else "5", "--reconcile-seconds", "1"]
    journal = profile / "desktop-runtime.sqlite"
    def query(sql):
        with closing(sqlite3.connect(journal.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            return db.execute(sql).fetchall()

    events = []
    def run(arguments, *, stop_before_offer=False):
        with subprocess.Popen([cli, *arguments], env=env, cwd=root, text=True, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE) as child:
            timeout = Timer(40, child.kill)
            timeout.start()
            try:
                for line in child.stdout:
                    event = json.loads(line)
                    events.append(event)
                    status = event["status"]
                    if status == "verify_origin":
                        if stop_before_offer and any(e["status"] == "core_runtime_ready" for e in events):
                            assert query("SELECT result_text FROM desktop_result_v1") == [("recovery result",)]
                            child.kill()
                            break
                        reply = dict(hostId="local", threadId=thread, turnId=turn, status="inProgress")
                    elif status == "result_offer":
                        assert event["thread_id"] == thread and event["turn_id"] == turn
                        assert event["result"] == scenario + " result"
                        reply = dict(status="result_accepted", execution_id=event["execution_id"],
                                     thread_id=thread, turn_id=turn)
                    else:
                        if status == "in_progress" and scenario == "stop":
                            abort(rollout, turn)
                        if status == "wait_expired" and scenario == "delay":
                            (root / "delay_seen").touch()
                        continue
                    child.stdin.write(json.dumps(reply) + "\n")
                    child.stdin.flush()
                return child.wait(timeout=5)
            finally:
                timeout.cancel()

    code = run(args, stop_before_offer=scenario == "recovery")
    ready, = [e for e in events if e["status"] == "core_runtime_ready"]
    assert ready["version"] == "0.7.13", ready
    execution, response, state, cost, reservation = query(
        "SELECT execution,response_id,provider_status,cost,reservation FROM desktop_submission_v1")[0]
    assert response == "resp_" + scenario
    if scenario == "recovery":
        assert code != 0 and state == "completed" and cost == 6
        expires = query("SELECT expires FROM desktop_authority_v1")[0][0]
        time.sleep(max(0, expires - time.time()) + 0.5)
        abort(rollout, turn)
        assert run(["--turn-id", turn, "--recover-saved-result", execution]) == 0, events[-1]
        assert events[-1]["result"] == "recovery result"
        assert query("SELECT count(*) FROM desktop_recovery_audit_v1") == [(1,)]
    elif scenario == "stop":
        assert code == 2 and events[-1]["status"] == "stopped", events
        until = time.monotonic() + 5
        while query("SELECT provider_status FROM desktop_submission_v1") != [("cancelled",)]:
            assert time.monotonic() < until
            time.sleep(0.05)
        assert query("SELECT cancel_claimed FROM desktop_stop_v1") == [(1,)]
        with closing(sqlite3.connect(profile / "desktop-api-host.sqlite")) as db:
            assert db.execute("SELECT enabled FROM desktop_admission_v1").fetchall() == [(0,)]
        assert cost is None and reservation == 132
    else:
        assert code == 0 and state == "completed" and cost == 6, events
        assert run(args) == 0
        assert query("SELECT completed FROM desktop_handoff_v1") == [(1,)]
        assert query("SELECT count(*) FROM desktop_result_v1") == [(1,)]
    statuses = [e["status"] for e in events]
    assert statuses.count("result_offer") == int(scenario in {"normal", "delay"})
    if scenario == "delay":
        assert statuses.index("wait_expired") < statuses.index("result_offer")
    if scenario == "normal":
        assert "wait_expired" not in statuses
    assert not (root / "blocked").exists()
    wire = (root / "wire").read_text().splitlines()
    assert wire.count("POST /v1/responses") == 1
    assert wire.count("POST /v1/responses/input_tokens") == 1
    assert sum(call.endswith("/cancel") for call in wire) == int(scenario == "stop")
    print(json.dumps(dict(scenario=scenario, core=ready, statuses=statuses, wire=wire,
                          external_connections=0, evidence=str(root))), flush=True)


def main():
    wheel, cache = (Path(arg).resolve() for arg in sys.argv[1:])
    root = Path(tempfile.mkdtemp(prefix="xr238-rehearsal-"))
    scripts = root / "venv" / "Scripts"
    venv.EnvBuilder(with_pip=True).create(root / "venv")
    with ZipFile(wheel) as archive:
        lock = archive.read("xrefkit_openai_runtime/windows_profile/core-lock.json")
    cache_entry = cache / "0.7.13" / sha256(lock).hexdigest()
    manifest = json.loads((cache_entry / "artifacts.json").read_bytes())
    wheelhouse = cache_entry / manifest["wheel_generation"] / "wheels"
    allowed = {digest for pkg in json.loads(lock)["packages"].values() for digest in pkg["sha256"]}
    assert wheelhouse.resolve().is_relative_to(cache_entry.resolve())
    assert {sha256(path.read_bytes()).hexdigest() for path in wheelhouse.glob("*.whl")} == allowed
    subprocess.run([scripts / "python.exe", "-m", "pip", "--isolated", "install", "--no-index",
                    "--find-links", wheelhouse, "--only-binary=:all:", "--disable-pip-version-check", wheel], check=True)
    subprocess.run([scripts / "python.exe", "-m", "pip", "--isolated", "check"], check=True)
    site = root / "venv" / "Lib" / "site-packages" / "sitecustomize.py"
    site.write_text("import runpy\ntry:\n    runpy.run_path(" + repr(str(Path(__file__).resolve())) +
                    ")['install_fixture']()\nexcept Exception as exc:\n"
                    "    raise SystemExit('offline fixture initialization failed') from exc\n")
    print(json.dumps(dict(wheel_sha256=sha256(wheel.read_bytes()).hexdigest(), evidence=str(root))), flush=True)
    for scenario in ("normal", "delay", "stop", "recovery"):
        rehearse(root / scenario, scripts / "xrefkit-openai-runtime-desktop.exe", cache)


if __name__ == "__main__":
    main()
