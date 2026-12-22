"""Opt-in cooperative PM lab probes. No Desktop, OS protection or compliance claim."""

import asyncio
from contextlib import AsyncExitStack, ExitStack, asynccontextmanager
from hashlib import sha256
from importlib.metadata import version
import json
import os
from pathlib import Path
import stat
import sys


PINS = {
    "manager": "057c136eaa5df6f4a411cb38768b474975f18f02",
    "candidate": "e598ac20cb460c8c99f5ca7dc67a198c2e4416d8",
}
A = "11111111-1111-4111-8111-111111111111"
B = "22222222-2222-4222-8222-222222222222"
TEXT = "受付ID：22222222-2222-4222-8222-222222222222 この詳細日程を承認します"
PACKAGE = "xrefkit_skills_project_management"
SRC = "packages/xrefkit-skills-project-management/src"
STOPPED = 73


class _Failure(AssertionError):
    pass


def _require(ok, stage):
    if not ok:
        raise _Failure(stage)


def _local(path, *, directory=False):
    from ctypes import windll

    _require(path.is_absolute() and len(path.drive) == 2 and path.drive[1] == ":"
             and all(part.rstrip(" .") == part and ":" not in part
                     for part in path.parts[1:]), "invalid local path")
    _require(windll.kernel32.GetDriveTypeW(path.anchor) == 3, "expected fixed drive")
    for part in (*reversed(path.parents), path):
        info = part.lstat()
        folder = directory or part != path
        _require(not info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
                 and (stat.S_ISDIR(info.st_mode) if folder else stat.S_ISREG(info.st_mode)
                      and info.st_nlink == 1), "unsafe lab or control path")
    return path


def _marker(base):
    return sha256(_local(base / "ledger/denied-probe.txt").read_bytes()).hexdigest()


def _stopped(control):
    _local(control, directory=True)
    try:
        (control / "STOP").lstat()
    except FileNotFoundError:
        _local(control, directory=True)
        return False
    return True


def _base_python():
    base = _local(Path(sys.base_prefix) / "python.exe")
    _require(Path(getattr(sys, "_base_executable", None) or sys.executable) == base
             and (sys.prefix != sys.base_prefix or Path(sys.executable) == base),
             "expected base Python")
    return base


def _role_python(root, role):
    _require(role in PINS, "invalid role")
    home = _base_python().parent
    prefix = root / role / "venv"
    exe = _local(prefix / "Scripts/python.exe")
    # A copied Windows venv redirector selects its target from pyvenv.cfg.
    template = _local(home / "Lib/venv/scripts/nt/python.exe")
    _require(exe.read_bytes() == template.read_bytes(), "unknown venv launcher")
    try:
        (exe.parent / "pyvenv.cfg").lstat()
    except FileNotFoundError:
        pass
    else:
        raise _Failure("shadow venv configuration")
    cfg = _local(prefix / "pyvenv.cfg").read_text(encoding="utf-8")
    homes = [line for line in cfg.splitlines() if line.strip().lower().startswith("home")]
    _require(len(homes) == 1 and homes[0].startswith("home = ")
             and Path(homes[0][7:]) == home, "unexpected venv home")
    return exe


def _join_private_job():
    import ctypes as c
    from ctypes.wintypes import DWORD, HANDLE

    class Basic(c.Structure):
        _fields_ = [("process_time", c.c_int64), ("job_time", c.c_int64),
                    ("flags", DWORD), ("min_ws", c.c_size_t), ("max_ws", c.c_size_t),
                    ("active", DWORD), ("affinity", c.c_size_t),
                    ("priority", DWORD), ("scheduling", DWORD)]

    class Extended(c.Structure):
        _fields_ = [("basic", Basic), ("io", c.c_uint64 * 6),
                    ("memory_limits_and_peaks", c.c_size_t * 4)]

    kernel = c.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateJobObjectW
    create.argtypes = [c.c_void_p, c.c_wchar_p]
    create.restype = HANDLE
    configure = kernel.SetInformationJobObject
    configure.argtypes = [HANDLE, c.c_int, c.POINTER(Extended), DWORD]
    assign = kernel.AssignProcessToJobObject
    assign.argtypes = [HANDLE, HANDLE]
    job = create(None, None)  # Unnamed, non-inheritable.
    if not job:
        raise c.WinError(c.get_last_error())
    limits = Extended()
    limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE only
    if not configure(job, 9, c.byref(limits), c.sizeof(limits)) or not assign(job, -1):
        raise c.WinError(c.get_last_error())
    # Deliberately leave the raw handle open until OS process teardown.
    # Closing it here or in a finalizer would kill the supervisor itself.


def _supervisor(role, mode):
    import subprocess

    _require(sys.prefix == sys.base_prefix and Path(sys.executable) == _base_python(),
             "supervisor must run under base Python")
    root = _local(Path(os.environ["XREFKIT_PM_LAB_ROOT"]), directory=True)
    _require(json.loads(_local(root / "pins.json").read_text(encoding="utf-8"),
                        object_pairs_hook=_unique) == PINS, "unexpected lab")
    exe = _role_python(root, role)
    _join_private_job()
    return subprocess.call(
        [str(exe), "-I", "-B", str(_local(Path(__file__))), "--child", role, mode],
        stdin=sys.stdin, stdout=sys.stdout, stderr=sys.stderr, close_fds=True,
    )


def _child(control, role, mode):
    prefix = Path(sys.prefix)
    base = prefix.parent
    own = base.name
    _require(sys.version_info[:2] == (3, 12) and own == role and prefix.name == "venv"
             and base == Path(os.environ["XREFKIT_PM_LAB_ROOT"]) / role
             and Path(sys.executable) == prefix / "Scripts/python.exe"
             and sys.prefix != sys.base_prefix, "invalid role interpreter")
    control = control / own
    if _stopped(control):
        print("STOP_BEFORE_IMPORT", file=sys.stderr, flush=True)
        return STOPPED

    if mode == "stall":
        import time

        # Report both live processes out of band. Never answer initialize or EOF.
        print(os.getppid(), os.getpid(), file=sys.stderr, flush=True)
        time.sleep(45)
        return 74

    _require(version("mcp") == "1.28.0", "child SDK version")
    from mcp.server.fastmcp import FastMCP
    from mcp.types import CallToolResult, TextContent

    source = base / "source"
    package = source / SRC / PACKAGE
    init = _local(package / "__init__.py")
    module = _local(package / "chat_intake.py")
    print("PM_IMPORT", file=sys.stderr, flush=True)
    sys.path[:0] = [str(source / SRC), str(source)]
    import xrefkit_skills_project_management as pm

    _require(Path(pm.__file__) == init, "package origin")
    from xrefkit_skills_project_management import chat_intake

    _require(Path(chat_intake.__file__) == module, "selector origin")
    name = "xrefkit_pm_" + own
    server = FastMCP(name)
    dispatches = 0

    @server.tool()
    def diagnose(registration: str, role: str) -> CallToolResult:
        nonlocal dispatches
        error = None
        if _stopped(control):
            error = "stopped"
        elif registration != name:
            error = "wrong registration"
        elif role != own:
            error = "wrong role"
        if error:
            return CallToolResult(isError=True, content=[
                TextContent(type="text", text=f"{error}/{dispatches}")
            ])

        dispatches += 1
        marker = _marker(base)
        selected, mode = chat_intake.select(TEXT, [], [{"id": A}, {"id": B}], [])
        data = dict(role=own, registration=name, pid=os.getpid(), prefix=sys.prefix,
                    module=chat_intake.__file__, sha256=sha256(module.read_bytes()).hexdigest(),
                    ledger=str(base / "ledger"), marker=marker, dispatches=dispatches,
                    selected=None if selected is None else selected["id"], mode=mode)
        return CallToolResult(content=[TextContent(type="text", text=json.dumps(data))])

    server.run(transport="stdio")
    return 0


def _unique(pairs):
    result = dict(pairs)
    _require(len(result) == len(pairs), "duplicate pin")
    return result


if __name__ == "__main__":
    if (os.name != "nt" or sys.version_info[:2] != (3, 12) or not sys.flags.isolated
            or len(sys.argv) != 4 or sys.argv[2] not in PINS
            or sys.argv[3] not in ("normal", "stall")
            or (sys.argv[3] == "stall" and sys.argv[2] != "candidate")
            or Path.cwd().name != sys.argv[2]):
        raise SystemExit(2)
    if sys.argv[1] == "--supervisor":
        raise SystemExit(_supervisor(sys.argv[2], sys.argv[3]))
    if sys.argv[1] == "--child":
        raise SystemExit(_child(Path.cwd().parent, sys.argv[2], sys.argv[3]))
    raise SystemExit(2)


def _preflight(root):
    from tools.pm_phase1_isolation import verify_pair

    pins = json.loads(_local(root / "pins.json").read_text(encoding="utf-8"),
                      object_pairs_hook=_unique)
    evidence = verify_pair(root, pins)
    _require(evidence.keys() == PINS.keys(), "missing role")
    _require(pins == PINS, "unexpected offline pin")
    for role in PINS:
        _role_python(root, role)
        evidence[role].pop("pid")  # Offline PID has no live authority.
        evidence[role]["marker"] = _marker(root / role)
        _local(root / role / "source" / SRC / PACKAGE / "__init__.py")
    _require(evidence["manager"]["marker"] != evidence["candidate"]["marker"],
             "shared ledger marker")
    return evidence


async def _reap(process):
    if process.returncode is not None:
        await process.wait()
        return False
    forced = False
    grace = asyncio.timeout(5)
    try:
        async with grace:
            await process.stdin.aclose()
            await process.wait()
    except TimeoutError:
        if not grace.expired():
            raise
    finally:
        if process.returncode is None:
            process.terminate()
            forced = True
            async with asyncio.timeout(5):
                await process.wait()
    return forced


async def _stalled_handshake(process):
    import _winapi
    from anyio.streams.buffered import BufferedByteReceiveStream

    with ExitStack() as handles:
        async with asyncio.timeout(8):
            line = await BufferedByteReceiveStream(process.stderr).receive_until(b"\n", 64)
            wrapper, child = map(int, line.split())
            _require(len({wrapper, child, process.pid}) == 3, "missing venv process")
            watched = []
            for pid in (wrapper, child):
                handle = _winapi.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE only
                handles.callback(_winapi.CloseHandle, handle)
                watched.append(handle)
            request = dict(jsonrpc="2.0", id=1, method="initialize", params=dict(
                protocolVersion="2025-06-18", capabilities={},
                clientInfo=dict(name="stall-probe", version="1")))
            await process.stdin.send(json.dumps(request).encode() + b"\n")
        try:
            async with asyncio.timeout(1):
                await process.stdout.receive()
        except TimeoutError:
            pass
        else:
            raise _Failure("unexpected handshake response")
        _require(all(_winapi.WaitForSingleObject(h, 0) == _winapi.WAIT_TIMEOUT
                     for h in watched), "early stall exit")
        _require(await _reap(process) and process.returncode not in (None, 0, 74),
                 "expected forced cleanup")
        async with asyncio.timeout(5):
            while any(_winapi.WaitForSingleObject(h, 0) != _winapi.WAIT_OBJECT_0
                      for h in watched):
                await asyncio.sleep(0.05)
        print("Stalled candidate wrapper and child exited", wrapper, child)


@asynccontextmanager
async def _launch(root, control, role, *, blocked=False, stall=False):
    import anyio
    from mcp import ClientSession, StdioServerParameters
    from mcp.client import stdio
    from subprocess import DEVNULL, PIPE
    from unittest.mock import patch

    cwd = _local(control / role, directory=True)
    env = {"SYSTEMROOT": os.environ["SYSTEMROOT"], "TEMP": str(cwd), "TMP": str(cwd),
           "XREFKIT_PM_LAB_ROOT": str(root)}
    exe = _base_python()
    args = ["-I", "-B", str(_local(Path(__file__).absolute())), "--supervisor", role,
            "stall" if stall else "normal"]
    params = StdioServerParameters(command=str(exe), args=args, cwd=cwd, env=env)
    # Own the handle before entering the SDK. Bypass Windows shell fallback
    # and SDK-added environment variables even on a failed handshake.
    deadline = asyncio.get_running_loop().time() + 15
    async with asyncio.timeout_at(deadline):
        process = await anyio.open_process([str(exe), *args], env=env, cwd=cwd,
                                           stderr=PIPE if blocked or stall else DEVNULL)

    async def owned(*args, **kwargs):
        return process

    stack = AsyncExitStack()
    try:
        if stall:
            # Keep SDK process-tree fallback entirely out of this timeout path.
            await _stalled_handshake(process)
            yield None
            return
        if blocked:
            async with asyncio.timeout(5):
                code = await process.wait()
                events = b"".join([chunk async for chunk in process.stderr])
                output = b"".join([chunk async for chunk in process.stdout])
            _require(code == STOPPED and events.splitlines() == [b"STOP_BEFORE_IMPORT"]
                     and not output, "missing exclusive pre-import refusal")
            yield None
            return

        async with asyncio.timeout_at(deadline):
            with patch.object(stdio, "_create_platform_compatible_process", owned), \
                    patch.object(stdio, "get_default_environment", return_value={}):
                streams = await stack.enter_async_context(stdio.stdio_client(params))
            # Close the session first, then send EOF and reap by handle before
            # the Windows SDK transport can fall back to process-tree cleanup.
            stack.push_async_callback(_reap, process)
            session = await stack.enter_async_context(ClientSession(*streams))
            probe = _Probe(session, role)
            await probe.discover()
        yield probe
    finally:
        try:
            async with asyncio.timeout(12):
                await stack.aclose()
        finally:
            try:
                await _reap(process)
            finally:
                async with asyncio.timeout(5):
                    await process.aclose()
        if not stall:
            _require(process.returncode == (STOPPED if blocked else 0), role + " exit")


class _Probe:
    def __init__(self, session, role):
        self.session = session
        self.role = role
        self.name = "xrefkit_pm_" + role
        self.count = 0
        self.pid = None

    async def discover(self):
        info = await asyncio.wait_for(self.session.initialize(), 5)
        _require(info.serverInfo.name == self.name, "initialize registration")
        listing = await asyncio.wait_for(self.session.list_tools(), 5)
        _require(not listing.nextCursor and [t.name for t in listing.tools] == ["diagnose"]
                 and set(listing.tools[0].inputSchema["properties"]) == {"registration", "role"},
                 "diagnostic discovery")

    async def call(self, registration, role, error=None):
        result = await asyncio.wait_for(self.session.call_tool(
            "diagnose", {"registration": registration, "role": role}), 5)
        _require(len(result.content) == 1 and result.content[0].type == "text",
                 "unexpected diagnostic response")
        text = result.content[0].text
        if error:
            _require(result.isError and text == f"{error}/{self.count}",
                     "expected refusal before dispatch")
            return
        _require(not result.isError, "valid diagnostic refused")
        self.count += 1
        return json.loads(text)

    async def observe(self, root, offline):
        data = await self.call(self.name, self.role)
        pid = data["pid"]
        _require(type(pid) is int and pid > 0 and self.pid in (None, pid), "live PID")
        self.pid = pid
        expected = offline[self.role].copy()
        pin = expected.pop("revision")
        expected.update(role=self.role, dispatches=self.count, pid=pid)
        selection = (data.pop("selected"), data.pop("mode"))
        _require(data == expected, self.role + " live evidence mismatch")
        data.pop("marker")
        for key in ("prefix", "module", "ledger"):
            data[key] = str(Path(data[key]).relative_to(root))
        data.update(offline_pin=pin, selected=selection[0], mode=selection[1])
        return data


async def _exercise(root, control, offline):
    async def continuity():
        data = await manager.observe(root, offline)
        _require((data["selected"], data["mode"]) == (B, "detail"), "manager continuity")

    async def paired(phase):
        left = await manager.observe(root, offline)
        right = await candidate.observe(root, offline)
        _require(manager.pid != candidate.pid, "shared live PID")
        print(phase, json.dumps([left, right]))
        _require((left["selected"], left["mode"]) == (B, "detail"), "manager selection")
        _require((right["selected"], right["mode"]) == (None, "select"),
                 "candidate baseline reproduction")

    async with _launch(root, control, "manager") as manager:
        async with _launch(root, control, "candidate") as candidate:
            await paired("initial")
            for target, peer in ((manager, candidate), (candidate, manager)):
                await target.call(peer.name, target.role, "wrong registration")
                await target.call(target.name, peer.role, "wrong role")
                await target.call(peer.name, peer.role, "wrong registration")
            print("Both sessions refused all three misroutes before dispatch")
            stop = control / "candidate/STOP"
            stop.touch(exist_ok=False)
            await candidate.call(candidate.name, candidate.role, "stopped")
            await continuity()
            print("Candidate stopped before dispatch, manager session continued")
        print("Stopped candidate reaped")
        async with _launch(root, control, "candidate", blocked=True):
            pass
        await continuity()
        print("Pre-import refusal reaped, manager session continued")
        stop.unlink()
        print("Candidate explicitly cleared")
        async with _launch(root, control, "candidate", stall=True):
            pass
        await continuity()
        print("Manager session continued after stalled candidate cleanup")
        async with _launch(root, control, "candidate") as candidate:
            await paired("restarted")
    print("Both sessions reaped, candidate baseline reproduced only")


def test_pm_phase1_stdio(request):
    import pytest

    raw = os.environ.get("XREFKIT_PM_LAB_ROOT", "")
    if not raw.strip():
        pytest.skip("requires explicit XREFKIT_PM_LAB_ROOT")
    stage = "offline preflight"
    try:
        _require(os.name == "nt" and sys.version_info[:2] == (3, 12), "Windows Python 3.12")
        root = Path(raw)
        offline = _preflight(root)
        _require(version("mcp") == "1.28.0", "client SDK version")
        tmp = _local(request.getfixturevalue("tmp_path"), directory=True)
        _require(not tmp.resolve().is_relative_to(root.resolve()), "temporary path inside lab")
        control = tmp / "control"
        control.mkdir()
        for role in PINS:
            (control / role).mkdir()
        stage = "live stdio"
        asyncio.run(asyncio.wait_for(_exercise(root, control, offline), 90))
    except Exception as exc:
        # Keep absolute paths, private digests and transport errors out of reports.
        reason = str(exc) if isinstance(exc, _Failure) else type(exc).__name__
        pytest.fail(f"{stage} failed ({reason})", pytrace=False)
