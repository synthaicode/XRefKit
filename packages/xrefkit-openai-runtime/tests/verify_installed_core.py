"""Windows acceptance check for an explicit Runtime wheel and the locked local Core wheelhouse."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from time import monotonic, sleep
from uuid import uuid4
from zipfile import ZipFile


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify(wheel, wheelhouse, root):
    root.mkdir(parents=True, exist_ok=False)
    profile = root / "profile" / "XRefKit"
    profile.mkdir(parents=True)
    (profile / "api.json").write_text('{"enabled":true}')
    task = root / "input.txt"
    task.write_text("Local admission check")
    thread = str(uuid4())
    sessions = root / "codex" / "sessions"
    sessions.mkdir(parents=True)
    rollout = sessions / f"rollout-{thread}.jsonl"
    report = {"wheel_sha256": sha256(wheel), "cases": {}}
    env = dict(os.environ, CODEX_HOME=str(sessions.parent), CODEX_THREAD_ID=thread,
               LOCALAPPDATA=str(profile.parent), PIP_NO_INDEX="1", PIP_CONFIG_FILE=os.devnull,
               PYTHONPATH="", PYTHONNOUSERSITE="1")
    env.pop("OPENAI_API_KEY", None)
    scripts = root / "venv" / "Scripts"
    py = scripts / "python.exe"

    def command(argv):
        return subprocess.run(argv, cwd=root, env=env, capture_output=True, check=True,
                              text=True, timeout=120).stdout

    command([sys.executable, "-I", "-m", "venv", root / "venv"])
    command([py, "-I", "-m", "pip", "install", "--no-index", "--find-links", wheelhouse, wheel])
    installed = root / "venv/Lib/site-packages/xrefkit_openai_runtime"
    contract = installed / "windows_profile/startup-contract.md"
    with ZipFile(wheel) as archive:
        for name in archive.namelist():
            if name.startswith("xrefkit_openai_runtime/") and not name.endswith("/"):
                assert archive.read(name) == (installed.parent / name).read_bytes()
    lock = installed / "windows_profile/core-lock.json"
    journal = profile / "desktop-runtime.sqlite"
    cache = root / "cache"

    def count():
        if not journal.exists():
            return 0
        with sqlite3.connect(journal) as db:
            return db.execute("SELECT COUNT(*) FROM desktop_request_v1").fetchone()[0]

    def event(kind, **payload):
        with rollout.open("a", encoding="utf-8") as f:
            print(json.dumps(dict(type=kind, payload=payload)), file=f)

    def run(name, flags=(), *, reason=None, source=None, interrupt=False):
        before = count()
        turn = str(uuid4())
        event("turn_context", turn_id=turn, model="fixture-model")
        args = [scripts / "xrefkit-openai-runtime-desktop.exe", "--admit-assignment", name,
                "--turn-id", turn, "--request-input", task, "--core-cache-dir", cache, *flags]
        origin = json.dumps(dict(hostId="local", threadId=thread, turnId=turn, status="inProgress"))
        with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              env=env, cwd=root, text=True) as p:
            try:
                p.stdin.write((origin + "\n") * 3)
                p.stdin.flush()
                if interrupt:
                    deadline = monotonic() + 90
                    while not list(cache.rglob("artifacts.json")):
                        assert p.poll() is None and monotonic() < deadline, "verified wheel stage not reached"
                        sleep(0.02)
                    event("event_msg", type="turn_aborted", turn_id=turn)
                out, err = p.communicate(timeout=120)
            finally:
                if p.poll() is None:
                    p.kill()
        events = [json.loads(line) for line in out.splitlines()]
        record = {"code": p.returncode, "events": [{k:v for k,v in e.items() if k not in
                  {"thread_id", "turn_id", "execution_id"}} for e in events], "new_rows": count() - before}
        report["cases"][name] = record
        (root / "report.json").write_text(json.dumps(report, indent=2))
        if reason:
            assert p.returncode == 2 and events[-1] == {"status":"hold", "reason":reason}, (name,record,err)
            assert record["new_rows"] == 0
        else:
            assert p.returncode == 0 and events[-1]["status"] == "admission_checked", (name, record, err)
            ready, = [e for e in events if e["status"] == "core_runtime_ready"]
            assert ready == {"status":"core_runtime_ready", "source":source, "version":"0.7.13",
                             "target":"cpython-3.12.9-win-amd64", "binding_schema_version":1,
                             "lock_sha256":sha256(lock), "startup_xid":"C3A1F78D9B22",
                             "startup_sha256":sha256(contract)}
            assert record["new_rows"] == 1
        print(name, "PASS", flush=True)

    original = contract.read_bytes()
    try:
        contract.write_bytes(original + b"\n")
        run("tampered_digest", reason="core_startup_contract_mismatch")
        contract.write_bytes(original.replace(b"C3A1F78D9B22", b"000000000000"))
        run("tampered_xid", reason="core_startup_contract_mismatch")
    finally:
        contract.write_bytes(original)
    run("empty_cache", reason="core_offline_cache_miss")
    run("incompatible_explicit", ["--core-python", py], reason="core_local_incompatible")

    damaged = root / "damaged"
    damaged.mkdir()
    for path in wheelhouse.glob("*.whl"):
        shutil.copy(path, damaged)
    with next(damaged.glob("xrefkit-0.7.13-*.whl")).open("ab") as f:
        f.write(b"incorrect digest")
    run("wrong_wheel", ["--core-wheelhouse", damaged], reason="core_integrity_mismatch")
    run("acquisition_stop", ["--core-wheelhouse", wheelhouse], interrupt=True, reason="core_acquisition_stopped")
    assert not list(cache.rglob("ready.json"))
    artifacts, = cache.rglob("artifacts.json")
    before = artifacts.read_bytes()
    run("resume_verified_wheels", source="wheelhouse")
    assert before == artifacts.read_bytes()
    run("reuse_cache", source="cache")
    ready, = cache.rglob("ready.json")
    core = ready.parent / json.loads(ready.read_text())["generation"] / "env/Scripts/python.exe"
    run("explicit_local", ["--core-python", core], source="local")

    log = root / "work/run.md"
    log.parent.mkdir()
    def core_cli(*args):
        return command([core, "-I", "-B", "-m", "xrefkit", *args])
    core_cli("workflow", "run", "--root", root, "--task", "Offline fixture", "--out", log,
             "--use-default-completion-conditions")
    workitem = ["skill", "workitem", "--log", log, "--item", "WI-1", "--role", "instruction:executor",
                "--completion-criterion", "checked output", "--text", "Offline fixture"]
    core_cli(*workitem, "--status", "pending")
    request = root / "binding-request.json"
    request.write_text(json.dumps(dict(work_item_id="WI-1", source_mode="filesystem", purpose="Offline fixture",
        capability="analysis", tuning="local", responsibility="read only", instruction_basis="Offline fixture",
        scope_in=["report"], scope_out=["publication"], stop_conditions=["missing evidence"], protocols=["workflow"],
        knowledge_access=dict(mode="on_demand", catalog="knowledge/index.md"))))
    binding = json.loads(core_cli("workflow", "bind-execution", "--log", log, "--request", request, "--json"))
    reference = root / "reference.json"
    ref = dict(log=str(log), binding=binding, scope="report")
    flags = ["--workflow-reference", reference, "--core-python", core]
    reference.write_text(json.dumps(ref))
    run("current_workflow", flags, source="local")
    reference.write_text(json.dumps(ref | {"scope":"publication"}))
    run("excluded_workflow_scope", flags, reason="core_workflow_unconfirmed")
    reference.write_text(json.dumps(ref))
    core_cli(*workitem, "--status", "in_progress")
    run("stale_workflow", flags, reason="core_workflow_unconfirmed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("wheel", "wheelhouse", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    options = parser.parse_args()
    verify(options.wheel.resolve(), options.wheelhouse.resolve(), options.output.resolve())
