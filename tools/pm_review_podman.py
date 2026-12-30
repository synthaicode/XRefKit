"""Opt-in Linux review adapter. Host mappings do not enforce egress filtering."""

import argparse
import ast
from contextvars import ContextVar
from datetime import datetime, timezone
import hashlib
import ipaddress
import json
import logging
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import sys
import tempfile
from threading import Timer
import time
from time import sleep as _backoff_sleep
from uuid import uuid4

from . import pm_coverage, pm_review_cleanup
from .pm_review_runner import _check_names, _invalid, _unique, run, select


IMAGE = "0e5f10e5de2b14379e457261a748add8e527b1829d85fcaf4178bcc2daa9213b"
CLI_SHA = "edfc602904a8b44824d8741ee1c38574ba880734157e17181de72aa56deac316"
SOFT_SECONDS = 600
HARD_SECONDS = 1200
_deadline = ContextVar("review_deadline", default=None)
_formal_state = ContextVar("formal_review_state", default=None)
CA = "/etc/ssl/certs/ca-certificates.crt"
HOME = "/home/j5"
AUTH = HOME + "/.codex/auth.json"
CHECK = """
test -r /input/request && test -d /sources && test -w /output || exit 1
test -f /home/j5/.codex/auth.json && test -r /home/j5/.codex/auth.json || exit 1
test -s /etc/ssl/certs/ca-certificates.crt
test -s /input/request
find /sources -mindepth 1 ! -type d ! -type f -print > /tmp/invalid
test ! -s /tmp/invalid
find /sources -mindepth 1 -print > /tmp/entries
count=$(wc -l < /tmp/entries)
test "$count" -eq "$SOURCE_ENTRIES"
sha256sum -c /input/sources.sha256 >/dev/null
test "$(sha256sum /opt/cli/bin/codex)" = "$CLI_SHA  /opt/cli/bin/codex"
"""
VERSION = """test "$(/opt/cli/bin/codex --version)" = 'codex-cli 0.179.0'
"""
EXEC = """
exec /opt/cli/bin/codex exec --ephemeral --ignore-user-config --ignore-rules \
 --skip-git-repo-check --sandbox read-only --json -c 'approval_policy="never"' \
 -c 'web_search="disabled"' -c project_doc_max_bytes=0 -c 'mcp_servers={}' \
 --disable apps --disable plugins --disable hooks --disable browser_use \
 --disable browser_use_external --disable computer_use --disable multi_agent \
 --disable multi_agent_v2 --disable memories --disable shell_tool \
 --disable unified_exec --disable code_mode --disable skill_mcp_dependency_install \
 -m "$MODEL" -o /output/result.json - </input/request
"""


def validate_mounts(mounts: list[dict], expected: dict[str, tuple[str, bool]]) -> None:
    """Require a one-to-one match for all inspected bind mounts."""
    if not isinstance(mounts, list):
        raise ValueError("missing mount list")
    remaining = expected.copy()
    for mount in mounts:
        if not isinstance(mount, dict) or mount.get("Type") != "bind":
            raise ValueError("unexpected mount")
        dest = mount.get("Destination")
        if not isinstance(dest, str) or dest not in remaining:
            raise ValueError("unexpected destination")
        source, writable = remaining.pop(dest)
        if mount.get("Source") != source or mount.get("RW") is not writable:
            raise ValueError("incorrect bind")
    if remaining:
        raise ValueError("missing bind")


def read_result(folder: Path, *, mr02=False) -> str:
    """Read a single bounded regular file after the container has stopped."""
    limit = 262144 if mr02 is True else 16384
    try:
        path = folder / "result.json"
        if folder.is_symlink() or list(folder.iterdir()) != [path]:
            raise ValueError("unexpected output directory")
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or not 1 <= info.st_size <= limit):
            raise ValueError("unsafe result")
        with path.open("rb") as stream:
            if not os.path.samestat(info, os.fstat(stream.fileno())):
                raise ValueError("changed result")
            data = stream.read(limit + 1)
        if len(data) != info.st_size:
            raise ValueError("changed result size")
        return data.decode()
    except OSError:
        raise ValueError("inaccessible result") from None


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _utc():
    return datetime.now(timezone.utc).isoformat()


def _retry_wait():
    _backoff_sleep(1)


class _CreateNotSpawned(ValueError):
    """The OS could not launch Podman for create."""


class _CommandFailed(ValueError):
    def __init__(self, code):
        super().__init__("Podman command failed")
        self.code = code


class _StartFailed(ValueError):
    """An attached start returned nonzero. The container may have exited."""

    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


def _podman(*args, **options):
    deadline = _deadline.get()
    attached = args[:2] == ("start", "-a") and deadline is not None
    timeout = 300
    if attached or (deadline is not None and args[:2] == ("container", "inspect")):
        timeout = deadline - time.monotonic()
        if timeout <= 0:
            raise subprocess.TimeoutExpired(["podman", *args], 0)
    info = args[0] == "info"
    try:
        result = subprocess.run(
            ["podman", "--remote=false", *args], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE if attached or info else subprocess.DEVNULL,
            timeout=timeout, **options)
    except FileNotFoundError:
        if deadline is not None and args[0] == "create":
            raise _CreateNotSpawned("Podman executable unavailable") from None
        raise
    if result.returncode:
        if (attached or info) and re.search(
                rb"auth|login|credential|token|401|403|forbidden", result.stderr or b"", re.I):
            raise ValueError("untrusted Podman failure")
        if args[:2] == ("start", "-a"):
            # Never treat an untrusted event stream or authentication error
            # as a plain process crash. Keep diagnostics out of the history.
            if attached and result.stdout:
                raise ValueError("untrusted start failure")
            raise _StartFailed("Podman start failed", result.returncode)
        raise _CommandFailed(result.returncode)
    return result.stdout.decode()


def _auth(path):
    path = path.absolute()
    parent = path.parent
    if (path != path.resolve(strict=True) or Path("/dev/shm") not in parent.parents
            or parent.stat().st_uid != os.getuid() or parent.stat().st_mode & 0o077):
        raise ValueError("private auth directory required")
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) not in (0o400, 0o600)
            or not info.st_size):
        raise ValueError("unsafe auth file")
    return path


def _events(output):
    """Allow only a single successful text turn and reasoning events."""
    state = "thread.started"
    messages = reconnects = 0
    for line in output.splitlines():
        event = json.loads(line, object_pairs_hook=_unique, parse_constant=_invalid)
        if not isinstance(event, dict):
            raise ValueError("invalid event")
        kind = event.get("type")
        if state == "turn.completed" and kind == "error":
            message = event.get("message")
            if (not isinstance(message, str) or not re.fullmatch(
                    r"Reconnecting\.\.\. [1-5]/5(?: \S[^\r\n]*)?", message)):
                raise ValueError("unexpected error event")
            reconnects += 1
        elif state == "turn.completed" and kind in ("item.started", "item.completed"):
            if not isinstance(event.get("item"), dict):
                raise ValueError("invalid item")
            item = event["item"].get("type")
            if item not in ("agent_message", "reasoning"):
                raise ValueError("unexpected tool or item")
            if kind == "item.completed" and item == "agent_message":
                text = event["item"].get("text")
                if not isinstance(text, str) or not text.strip():
                    raise ValueError("missing message text")
                messages += 1
        elif kind == state and state:
            state = {"thread.started": "turn.started", "turn.started": "turn.completed",
                     "turn.completed": None}[state]
        else:
            raise ValueError("unexpected event")
    if state is not None or not messages:
        raise ValueError("incomplete turn")
    return reconnects


def _remaining(deadline, cid):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise subprocess.TimeoutExpired(["podman", "container", "inspect", cid], 0)
    return remaining


def _inspect_exit(cid, record, *, poll=False):
    record["stage"] = "inspect"
    deadline = _deadline.get()
    while True:
        if deadline is not None:
            _remaining(deadline, cid)
        inspected, = json.loads(_podman("container", "inspect", cid),
                                object_pairs_hook=_unique, parse_constant=_invalid)
        if deadline is not None and inspected.get("Id") != cid:
            raise ValueError("container identity mismatch")
        state = inspected["State"]
        status = state.get("Status")
        code = state.get("ExitCode")
        record["inspection_count"] = record.get("inspection_count", 0) + 1
        if not isinstance(status, str) or status not in ("created", "running", "stopped", "exited"):
            raise ValueError("unexpected container status")
        if "ExitCode" in state and type(code) is not int:
            raise ValueError("invalid exit code")
        if deadline is not None and state.get("Error"):
            raise ValueError("container runtime error")
        record.update(exit_status=status, exit_code=code)
        if (deadline is not None and not poll and status == "created"
                and state.get("StartedAt") == "0001-01-01T00:00:00Z"
                and state.get("Error") == "" and state.get("Running") is False
                and code == 0):
            record["never_started"] = True
            return
        if poll and deadline is not None:
            _remaining(deadline, cid)
        if status == "exited" and code is not None:
            if code != 0:
                raise ValueError("container failed")
            return
        if deadline is None or not poll:
            raise ValueError("container exit unconfirmed")
        time.sleep(min(1.0, _remaining(deadline, cid)))


def _step(args, sources, prompt, record, hashes):
    record["stage"] = "setup"
    state = _formal_state.get()
    if state is None or args.probe:
        return _run_step(args, sources, prompt, record, hashes, None)
    source = _auth(args.auth)
    job = None
    try:
        with pm_review_cleanup.lease(state, source) as job:
            reply = _run_step(args, sources, prompt, record, hashes, job)
            record["stage"] = "cleanup"
            return reply
    except pm_review_cleanup.CleanupError:
        record.update(stage="cleanup", cleanup_failed=True, cleanup_stage="reservation")
        raise
    finally:
        if job is not None:
            record.update(cleanup_confirmed=job.confirmed, cleanup_stage=job.cleanup_stage,
                          cleanup_code=job.cleanup_code)


def _run_step(args, sources, prompt, record, hashes, job):
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        base = Path(tmp)
        home, request, output = base / "home", base / "request", base / "output"
        (home / ".codex").mkdir(parents=True)
        (home / ".codex/auth.json").touch()
        output.mkdir()
        request.write_bytes(prompt.encode())
        checks = base / "sources.sha256"
        checks.write_bytes("".join(
            f"{digest}  /sources/{name}\n" for name, digest in hashes.items()
        ).encode())
        # Every verified file also requires its ancestor directories. Together
        # with the type check, an exact entry count excludes any extra paths.
        directories = {parent for name in hashes for parent in Path(name).parents
                       if parent != Path(".")}
        if args.probe:
            auth = base / "empty"
            auth.touch(mode=0o600)
            network = ["--network", "none"]
        else:
            auth = _auth(job.auth if job else args.auth)
            ip = ipaddress.IPv4Address(socket.gethostbyname("chatgpt.com"))
            network = ["--network", "slirp4netns", "--dns", "none",
                       "--add-host", "auth.openai.com:127.0.0.1",
                       "--add-host", "api.openai.com:127.0.0.1",
                       "--add-host", f"chatgpt.com:{ip}"]
        expected = {
            HOME: (str(home), True), AUTH: (str(auth), False),
            "/opt/cli": (str(args.cli_dir), False), CA: (CA, False),
            "/input/sources.sha256": (str(checks), False),
            "/sources": (str(sources), False), "/input/request": (str(request), False),
            "/output": (str(output), True),
        }
        binds = []
        for dest, (src, rw) in expected.items():
            if ":" in src or "," in src:
                raise ValueError("ambiguous mount")
            binds.extend(["--volume", f"{src}:{dest}:{'rw' if rw else 'ro'}"])
        record["stage"] = "create"
        controlled = _deadline.get() is not None
        script = CHECK + ("test ! -s /home/j5/.codex/auth.json\n" if args.probe else "") + VERSION
        if controlled:
            # Reserve a terminal exit for shell preflight failures before exec.
            script = "trap 'exit 125' EXIT\n" + script + "trap - EXIT\n"
        ownership = ["--name", job.name, "--label", job.label] if job else []
        options = {"pass_fds": (job.fd,)} if job else {}
        cid = _podman(
            "create", *ownership, "--userns=keep-id", "--cap-drop", "all", "--read-only",
            "--security-opt", "no-new-privileges", "--http-proxy=false", "--pull=never",
            "--log-driver=none", "--env", f"HOME={HOME}", "--env", f"CODEX_HOME={HOME}/.codex",
            "--env", f"MODEL={args.model}", "--env", f"CLI_SHA={CLI_SHA}",
            "--env", f"SOURCE_ENTRIES={len(hashes) + len(directories)}",
            *network, *binds, "--entrypoint", "/bin/sh", IMAGE, "-ec",
            script + ("" if args.probe else EXEC), **options
        ).strip()
        if not re.fullmatch("[0-9a-f]{64}", cid):
            raise ValueError("missing full container ID")
        record["container_id"] = cid
        if job:
            job.created(cid)
        succeeded = False
        try:
            record["stage"] = "mounts"
            inspected, = json.loads(_podman("container", "inspect", cid),
                                    object_pairs_hook=_unique, parse_constant=_invalid)
            if inspected["Id"] != cid or inspected["Image"].removeprefix("sha256:") != IMAGE:
                raise ValueError("container identity mismatch")
            if job:
                job.verify(inspected)
            validate_mounts(inspected["Mounts"], expected)
            record["mounts"] = [
                dict(Destination=dest, Source="<redacted>" if dest == AUTH else src, RW=rw)
                for dest, (src, rw) in expected.items()
            ]
            record["stage"] = "start"
            try:
                events = _podman("start", "-a", cid)
            except _StartFailed:
                # Preserve the attach failure and collect independent execution evidence.
                try:
                    _inspect_exit(cid, record)
                except Exception:
                    pass
                record["stage"] = "start"
                raise
            _inspect_exit(cid, record, poll=controlled)
            reply = ""
            if not args.probe:
                record["stage"] = "events"
                record["reconnects"] = _events(events)
                record["stage"] = "result"
                if getattr(args, "mr02", False) is True:
                    reply = read_result(output, mr02=True)
                else:
                    reply = read_result(output)
                if controlled:
                    record["_reply_ready"] = time.monotonic()
            succeeded = True
            return reply
        finally:
            if job is None:
                _unmanaged_cleanup(record, cid, controlled, succeeded)


def _unmanaged_cleanup(record, cid, controlled, succeeded):
    previous = record["stage"]
    record["stage"] = "cleanup"
    try:
        _podman("rm", "-f", cid)
        if controlled:
            record["cleanup_stage"] = "exists"
            exists = subprocess.run(
                ["podman", "--remote=false", "container", "exists", cid],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, timeout=300)
            record["cleanup_code"] = exists.returncode
            if exists.returncode != 1:
                raise ValueError("container removal unconfirmed")
            record["cleanup_confirmed"] = True
    except Exception as exc:
        record["cleanup_failed"] = True
        record.setdefault("cleanup_stage", "rm")
        if isinstance(exc, _CommandFailed):
            record["cleanup_code"] = exc.code
        if succeeded:
            raise
    finally:
        if not succeeded:
            record["stage"] = previous


def _save(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, sort_keys=True, indent=2)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())


def _fields(value, **types):
    return (isinstance(value, dict) and value.keys() == types.keys()
            and all(type(value[key]) is kind for key, kind in types.items()))


def _well_formed(raw, conditions):
    """Intercept format errors before either runner's legacy retry loop.

    The runners still own path, range, navigation and citation authorization.
    """
    if not isinstance(raw, str):
        return False
    try:
        request = json.loads(raw, object_pairs_hook=_unique, parse_constant=_invalid)
        json.dumps(request, ensure_ascii=False, allow_nan=False).encode()
    except (ValueError, RecursionError):
        return False
    if not isinstance(request, dict):
        return False
    op = request.get("op")
    if op == "search":
        return _fields(request, op=str, query=str)
    if op == "read":
        eof = conditions is not None and request.get("end") == "EOF"
        return _fields(request, op=str, path=str, start=int, end=str if eof else int)
    if op != "finish":
        return False
    if conditions is None:
        return (_fields(request, op=str, verdict=str, path=str, line=int, reason=str)
                and request["verdict"] in ("pass", "fail") and bool(request["reason"].strip()))

    if "suggestions" in request:
        suggestions = request.pop("suggestions")
        if not isinstance(suggestions, list) or len(suggestions) > 5:
            return False
        for item in suggestions:
            if (not _fields(item, related_id=str, path=str, line=int, proposal=str)
                    or not item["proposal"].strip()):
                return False
    if not _fields(request, op=str, checks=list) or len(request["checks"]) != len(conditions):
        return False
    for check in request["checks"]:
        if (not _fields(check, id=str, status=str, path=str, line=int, reason=str)
                or check["status"] not in ("covered", "gap", "unknown")
                or not check["reason"].strip()):
            return False
    return {check["id"] for check in request["checks"]} == set(conditions)


def _attempt(args, sources, prompt, record, manifest, validate):
    """Return None only for retryable outcomes. Cleanup is gated by the caller."""
    started = time.monotonic()
    deadline = started + HARD_SECONDS
    alarm = Timer(SOFT_SECONDS, logging.warning,
                  args=("Review attempt %s exceeded soft wait", record["attempt_id"]))
    alarm.daemon = True
    alarm.start()
    token = _deadline.set(deadline)
    try:
        response = _step(args, sources, prompt, record, manifest["files"])
    except _CreateNotSpawned:
        record.update(status="startup_failed", error_class="create_not_spawned",
                      cleanup_required=False)
        return None
    except subprocess.TimeoutExpired:
        if record.get("stage") not in ("start", "inspect"):
            raise
        record["status"] = "timeout"
        return None
    except _StartFailed as exc:
        record["command_code"] = exc.code
        if record.get("stage") == "start" and record.get("never_started") is True:
            record.update(status="startup_failed", error_class="container_never_started")
            return None
        code = record.get("exit_code")
        if (record.get("stage") != "start" or record.get("exit_status") != "exited"
                or type(code) is not int or not 1 <= code <= 255 or code in (125, 126, 127)):
            raise
        record["status"] = "abnormal_exit"
        return None
    finally:
        _deadline.reset(token)
        alarm.cancel()
        ended = record.pop("_reply_ready", None)
        if ended is None:
            ended = time.monotonic()
        record["soft_wait"] = ended - started >= SOFT_SECONDS

    if ended >= deadline:
        record["status"] = "timeout"
        return None
    record["stage"] = "validation"
    if not validate(response):
        record["status"] = "malformed"
        return None
    return response


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--probe", action="store_true")
    parser.add_argument("--auth", type=Path)
    for name in ("repo", "cli-dir", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    for name in ("revision", "root", "question", "model"):
        parser.add_argument("--" + name, required=True)
    args = parser.parse_args()
    if args.probe == (args.auth is not None):
        parser.error("use --probe alone or supply --auth for live review")
    run_selected(args, select(args.repo, args.revision, args.root))


def write_manifest(args, files, view_id=None):
    manifest = dict(revision=args.revision,
                    files={name: _digest(data) for name, data in files.items()})
    if view_id is None:
        manifest["root"] = args.root
    else:
        manifest["view_id"] = view_id
        manifest["question"] = args.question
        manifest["conditions"] = pm_coverage.conditions(view_id)
    if not getattr(args, "plan_only", False):
        manifest.update(model=args.model, image=IMAGE, cli_sha256=CLI_SHA, probe=args.probe)
    if args.output.absolute() != args.output.resolve():
        raise ValueError("unsafe output path")
    args.output.mkdir(mode=0o700)
    _save(args.output / "manifest.json", manifest)
    return manifest


def _rootless():
    return _podman("info", "--format", "{{.Host.Security.Rootless}}").strip() == "true"


def _preflight(record):
    record.update(stage="info", cleanup_required=False)
    try:
        rootless = _rootless()
    except (_CommandFailed, OSError, subprocess.TimeoutExpired) as exc:
        if isinstance(exc, _CommandFailed):
            record.update(error_class="info_command_failed", exit_code=exc.code)
        elif isinstance(exc, subprocess.TimeoutExpired):
            record["error_class"] = "info_timeout"
        else:
            record["error_class"] = "info_os_error"
        record["status"] = "startup_failed"
        return False
    if not rootless:
        record["error_class"] = "rootless_unconfirmed"
        raise ValueError("rootless Podman required")
    record.update(stage="setup", cleanup_required=True)
    return True


def _cleanup_unconfirmed(record):
    return record.get("cleanup_failed") or (
        record.get("cleanup_required", True) and record.get("cleanup_confirmed") is not True)


def _notification(args, manifest, attempts, reason):
    revision = getattr(args, "revision", None) or manifest.get("revision")
    cleanup = reason == "cleanup_unconfirmed"
    return dict(
        reason=reason, attempt_id=attempts[-1]["attempt_id"], step=len(attempts),
        project=getattr(args, "project", None) or revision, revision=revision,
        test_id=getattr(args, "test_id", None) or getattr(args, "root", None) or "review",
        attempts=attempts, execution="failed", invariants="unknown", requirements="unknown",
        owner="runtime",
        impact=("コンテナが残っている可能性があり、レビューを停止しました。" if cleanup else
                "再試行の上限に達し、レビュー結果を確定できませんでした。"),
        recovery=("実行記録とコンテナ一覧を照合し、対象の停止と削除を確認してください。" if cleanup else
                  "各試行の記録で失敗した段階と終了コードを確認し、原因を解消してください。"),
        recommendation="実行環境の復旧と再実行の安全性を確認してから、同じ版でレビューをやり直してください。",
    )


def review_invoker(args, sources, manifest, *, validate=None):
    """Share two extra attempts across all prompts in one review."""
    if validate is None:
        def validate(raw):
            return _well_formed(raw, manifest.get("conditions"))

    step = 0
    retries = 2
    attempts = []
    stopped = None
    check_info = manifest.get("_check_rootless", False)

    def invoke(prompt):
        nonlocal step, retries, stopped, check_info
        if stopped:
            raise ValueError(stopped)
        while True:
            step += 1
            record = dict(started=_utc(), model=args.model, prompt_sha256=_digest(prompt.encode()),
                          status="failed")
            notify = None
            try:
                if args.probe:
                    response = _step(args, sources, prompt, record, manifest["files"])
                else:
                    record.update(attempt_id=uuid4().hex, soft_wait=False,
                                  cleanup_required=True, cleanup_confirmed=False)
                    if check_info and not _preflight(record):
                        response = None
                    else:
                        check_info = False
                        response = _attempt(args, sources, prompt, record, manifest, validate)
                    if _cleanup_unconfirmed(record):
                        raise ValueError("review cleanup unconfirmed")
                    if response is None:
                        if not retries:
                            notify = "retries_exhausted"
                            raise ValueError("review retries exhausted")
                        retries -= 1
                if args.probe or response is not None:
                    record.update(response_sha256=_digest(response.encode()), status="completed")
                    return response
            except _CommandFailed as exc:
                record.update(error_class="podman_command_failed", command_code=exc.code)
                raise
            finally:
                if not args.probe and record.get("stage") != "setup" and _cleanup_unconfirmed(record):
                    notify = "cleanup_unconfirmed"
                    record["status"] = "failed"
                if notify:
                    stopped = notify
                record["ended"] = _utc()
                filename = f"step-{step}.json"
                if not args.probe:
                    record.setdefault("stage", "review")
                    record.setdefault("error_class", None if record["status"] == "completed"
                                      else record["status"])
                    summary = {key: record.get(key) for key in (
                        "attempt_id", "started", "ended", "stage", "status", "error_class",
                        "exit_code", "command_code", "cleanup_stage", "cleanup_code",
                        "cleanup_required", "cleanup_confirmed")}
                    attempts.append(dict(summary, evidence=filename))
                _save(args.output / filename, record)
                if notify:
                    _save(args.output / "notification.json",
                          _notification(args, manifest, attempts, notify))
            _retry_wait()

    return invoke


def _mechanism_format(raw):
    """Check only the response envelope and Python syntax."""
    if not isinstance(raw, str):
        return False
    text = raw.strip()
    if text.startswith("```"):
        fence = re.fullmatch(r"```(?:json)?(.*)```", text, re.I | re.S)
        if not fence:
            return False
        text = fence.group(1).strip()
    try:
        data = json.loads(text, object_pairs_hook=_unique, parse_constant=_invalid)
        if not isinstance(data, dict):
            return False
        for key in ("inputs", "invariants", "hypothesis"):
            value = data.get(key)
            if isinstance(value, str):
                value = value.strip()
            if not isinstance(value, (str, list, dict)) or not value:
                return False
        script = data.get("script")
        if not isinstance(script, str) or not script.strip():
            return False
        ast.parse(script)
    except (ValueError, SyntaxError, RecursionError, OverflowError):
        return False
    return True


def run_mechanism(args, sources, manifest, prompt):
    """Return the original MR02 reply without running or grading its script."""
    if getattr(args, "mr02", False) is not True:
        raise ValueError("MR02 mode required")
    invoke = review_invoker(args, sources, manifest, validate=_mechanism_format)
    return invoke(prompt)


def run_selected(args, files, view_id=None):
    """Run a single isolated review using only the caller's selected blobs."""
    if args.probe == (args.auth is not None) or not files:
        raise ValueError("invalid execution inputs")
    _check_names(files)
    if any(not name.endswith(".py") for name in files):
        raise ValueError("expected Python files")
    if sys.platform != "linux" or os.getuid() != 1003 or os.geteuid() != 1003:
        raise ValueError("requires Linux user 1003")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", args.model):
        raise ValueError("invalid model")
    args.cli_dir = args.cli_dir.resolve(strict=True)
    cli = args.cli_dir / "bin/codex"
    if (cli.resolve(strict=True) != cli or not cli.is_file()
            or _digest(cli.read_bytes()) != CLI_SHA):
        raise ValueError("unverified CLI")
    if not args.probe:
        auth = _auth(args.auth)
        if args.cli_dir in auth.parents or auth.parent in args.cli_dir.parents:
            raise ValueError("overlapping mounts")
    if args.probe and not _rootless():
        raise ValueError("rootless Podman required")
    manifest = write_manifest(args, files, view_id)
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        sources = Path(tmp)
        for name, data in files.items():
            target = sources / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as stream:
                stream.write(data)
        invoke = review_invoker(args, sources, dict(manifest, _check_rootless=not args.probe))
        if args.probe:
            invoke("offline probe")
        else:
            if view_id is None:
                candidate = run(files, args.question, invoke)
            else:
                candidate = pm_coverage.run(view_id, files, args.question, invoke, preload=True)
            _save(args.output / "candidate.json", candidate)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit("Review adapter failed. No verified result.")
