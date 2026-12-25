"""Opt-in Linux review adapter. Host mappings do not enforce egress filtering."""

import argparse
from datetime import datetime, timezone
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import sys
import tempfile

from . import pm_coverage
from .pm_review_runner import _check_names, _invalid, _unique, run, select


IMAGE = "0e5f10e5de2b14379e457261a748add8e527b1829d85fcaf4178bcc2daa9213b"
CLI_SHA = "edfc602904a8b44824d8741ee1c38574ba880734157e17181de72aa56deac316"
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


class _StartFailed(ValueError):
    """An attached start returned nonzero. The container may have exited."""


def _podman(*args):
    result = subprocess.run(
        ["podman", "--remote=false", *args], stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=300)
    if result.returncode:
        if args[:2] == ("start", "-a"):
            raise _StartFailed("Podman start failed")
        raise ValueError("Podman command failed")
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


def _inspect_exit(cid, record):
    record["stage"] = "inspect"
    state = json.loads(_podman("container", "inspect", cid))[0]["State"]
    code = state["ExitCode"]
    if type(code) is not int:
        raise ValueError("invalid exit code")
    record["exit_code"] = code
    if state["Status"] != "exited" or code != 0:
        raise ValueError("container failed")


def _step(args, sources, prompt, record, hashes):
    record["stage"] = "setup"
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
            auth = _auth(args.auth)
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
        cid = _podman(
            "create", "--userns=keep-id", "--cap-drop", "all", "--read-only",
            "--security-opt", "no-new-privileges", "--http-proxy=false", "--pull=never",
            "--log-driver=none", "--env", f"HOME={HOME}", "--env", f"CODEX_HOME={HOME}/.codex",
            "--env", f"MODEL={args.model}", "--env", f"CLI_SHA={CLI_SHA}",
            "--env", f"SOURCE_ENTRIES={len(hashes) + len(directories)}",
            *network, *binds, "--entrypoint", "/bin/sh", IMAGE, "-ec",
            CHECK + ("test ! -s /home/j5/.codex/auth.json\n" if args.probe else "")
            + VERSION + ("" if args.probe else EXEC)
        ).strip()
        if not re.fullmatch("[0-9a-f]{64}", cid):
            raise ValueError("missing full container ID")
        record["container_id"] = cid
        succeeded = False
        try:
            record["stage"] = "mounts"
            inspected, = json.loads(_podman("container", "inspect", cid))
            if inspected["Id"] != cid or inspected["Image"].removeprefix("sha256:") != IMAGE:
                raise ValueError("container identity mismatch")
            validate_mounts(inspected["Mounts"], expected)
            record["mounts"] = [
                dict(Destination=dest, Source="<redacted>" if dest == AUTH else src, RW=rw)
                for dest, (src, rw) in expected.items()
            ]
            record["stage"] = "start"
            try:
                events = _podman("start", "-a", cid)
            except _StartFailed:
                # Inspection is diagnostic only. Keep the original start failure.
                try:
                    _inspect_exit(cid, record)
                except Exception:
                    pass
                record["stage"] = "start"
                raise
            _inspect_exit(cid, record)
            reply = ""
            if not args.probe:
                record["stage"] = "events"
                record["reconnects"] = _events(events)
                record["stage"] = "result"
                if getattr(args, "mr02", False) is True:
                    reply = read_result(output, mr02=True)
                else:
                    reply = read_result(output)
            succeeded = True
            return reply
        finally:
            previous = record["stage"]
            record["stage"] = "cleanup"
            try:
                _podman("rm", "-f", cid)
            except Exception:
                if succeeded:
                    raise
                record["cleanup_failed"] = True
            finally:
                if not succeeded:
                    record["stage"] = previous


def _save(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, sort_keys=True, indent=2)
        stream.write("\n")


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
    if _podman("info", "--format", "{{.Host.Security.Rootless}}").strip() != "true":
        raise ValueError("rootless Podman required")
    manifest = write_manifest(args, files, view_id)
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        sources = Path(tmp)
        for name, data in files.items():
            target = sources / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as stream:
                stream.write(data)
        step = 0

        def invoke(prompt):
            nonlocal step
            step += 1
            record = dict(started=_utc(), model=args.model, prompt_sha256=_digest(prompt.encode()),
                          status="failed")
            try:
                response = _step(args, sources, prompt, record, manifest["files"])
                record.update(response_sha256=_digest(response.encode()), status="completed")
                return response
            finally:
                record["ended"] = _utc()
                _save(args.output / f"step-{step}.json", record)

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
