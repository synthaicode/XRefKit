"""Formal review policy matching and the trusted, same-user workspace adapter."""

from collections.abc import Mapping
from contextlib import ExitStack
import math
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile


WARNING = "最低限の作業領域分離。領域外へのアクセス制限なし"
METHODS = ("workspace", "podman")
CONDITIONS = ("workspace", "source_readonly", "executor_hidden", "no_network", "guest_os")


def _choices(items, known):
    return (type(items) is list and bool(items) and all(i in known for i in items)
            and len(items) == len(set(items)))


def valid(policy):
    return (type(policy) is dict and policy.keys() == {"role", "requires", "method"}
            and type(policy["role"]) is str
            and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", policy["role"])
            and not policy["role"].endswith(".")
            and _choices(policy["requires"], CONDITIONS)
            and policy["method"] in (*METHODS, "auto"))


def select(policy, environment, observations):
    """Match supplied facts without probing the host or changing the arguments."""
    return _choose(policy, environment, lambda m: observations.get(m)
                   if isinstance(observations, Mapping) else None)


def _routes(policy, env, reasons):
    if (type(env) is not dict or env.keys() - {"priority", "allowed", "method",
                                               "workspace_command", "workspace_timeout"}
            or not _choices(env.get("priority"), METHODS)
            or not _choices(env.get("allowed"), METHODS)
            or env.get("method", "auto") not in (*METHODS, "auto")):
        reasons.append("missing or invalid host settings")
        return []
    pin, override = policy["method"], env.get("method", "auto")
    if pin != "auto" and override not in ("auto", pin):
        reasons.append(f"plan {pin} conflicts with host {override}")
        return []
    method = override if pin == "auto" else pin
    return env["priority"] if method == "auto" else [method]


def permits(policy, environment, selected):
    """Recheck an existing choice without probing or dispatching on replay."""
    return (selected in _routes(policy, environment, [])
            and selected in environment["allowed"])


def _choose(policy, env, observe):
    reasons, candidates = [], []
    result = dict(selected=None, warning=None, reasons=reasons, candidates=candidates)
    if not valid(policy):
        reasons.append("invalid isolation policy")
        return result
    result.update(role=policy["role"], requires=policy["requires"][:], method=policy["method"])
    for name in _routes(policy, env, reasons):
        candidates.append(name)
        if name not in env["allowed"]:
            reasons.append(f"{name}: disallowed")
            continue
        if name == "workspace" and policy["requires"] != ["workspace"]:
            reasons.extend(f"workspace: cannot enforce {key}" for key in policy["requires"]
                           if key != "workspace")
            continue
        facts = observe(name)
        if type(facts) is not dict:
            reasons.append(f"{name}: unavailable")
            continue
        missing = [key for key in policy["requires"] if facts.get(key) is not True]
        if missing:
            reasons.extend(f"{name}: {key} " + ("false" if facts.get(key) is False else "unknown")
                           for key in missing)
            continue
        result.update(selected=name, warning=WARNING if name == "workspace" else None)
        reasons.append(f"{name}: all required conditions confirmed")
        break
    return result


def evidence(plan, policy, reason):
    return dict(**policy, attempt_id=plan["attempt_id"], revision=plan["revision"],
                version=plan["version"], selected=None, warning=None, reasons=[reason],
                candidates=[], exit="not started", collection="none", cleanup="not required")


def decide(plan, policy, environment, podman_ready):
    """Probe only eligible candidates, stopping at the first verified match."""
    def observe(name):
        if name == "workspace":
            argv = environment.get("workspace_command")
            timeout = environment.get("workspace_timeout", 1200)
            if (type(argv) is list and argv and all(type(s) is str and "\0" not in s for s in argv)
                    and type(timeout) in (float, int) and 0 < timeout < math.inf
                    and Path(argv[0]).is_absolute() and Path(argv[0]).is_file()
                    and os.access(argv[0], os.X_OK)
                    and Path(argv[0]).suffix.lower() not in (".cmd", ".bat")):
                return {"workspace": True}
        else:
            # The live adapter checks the exact bind set and RO sources before start.
            facts = dict(workspace=True, source_readonly=True, executor_hidden=True,
                         no_network=False, guest_os=False)
            if not all(facts[k] for k in policy["requires"]) or podman_ready():
                return facts

    record = evidence(plan, policy, "selection pending")
    record.update(_choose(policy, environment, observe))
    return record


def _check_dirs(dirs):
    for path, original in dirs.items():
        info = path.lstat()
        if (not stat.S_ISDIR(info.st_mode) or not os.path.samestat(original, info)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or getattr(info, "st_birthtime_ns", None) != getattr(original, "st_birthtime_ns", None)):
            raise ValueError("workspace directory replaced")


def _collect(path, limit):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("unsafe workspace result")

    def opener(name, flags):
        return os.open(name, flags | getattr(os, "O_NOFOLLOW", 0))

    with open(path, "rb", opener=opener) as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())):
            raise ValueError("workspace result changed")
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("oversize workspace result")
    return raw.decode()


def run_workspace(parent, blobs, prompt, environment, record, limit):
    base = Path(tempfile.mkdtemp(dir=parent, prefix=".workspace-"))
    record["cleanup"] = "pending"
    dirs = {}
    with ExitStack() as stack:
        def remember(path):
            dirs[path] = path.lstat()
            if os.name != "nt":  # Prevent inode reuse after unlink.
                stack.callback(os.close, os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW))

        remember(parent)
        remember(base)
        try:
            for child in ("input", "work", "output"):
                (base / child).mkdir(mode=0o700)
                remember(base / child)
            for name, data in blobs.items():
                target = base / "input" / name
                for folder in reversed(target.parents):
                    if folder.is_relative_to(base) and folder not in dirs:
                        folder.mkdir()
                        remember(folder)
                with target.open("xb") as stream:
                    stream.write(data)
            (base / "request.json").write_bytes(prompt.encode())
            print(WARNING, file=sys.stderr, flush=True)
            proc = subprocess.Popen(environment["workspace_command"], cwd=base, shell=False,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL)
            record["exit"] = "unknown"
            try:
                code = proc.wait(timeout=environment.get("workspace_timeout", 1200))
            except subprocess.TimeoutExpired:
                record["reasons"].append("workspace timeout")
                proc.kill()
                if type(proc.wait(timeout=10)) is int:
                    record["exit"] = "timeout"
                raise
            if type(code) is not int or proc.returncode != code:
                raise ValueError("unknown workspace exit")
            record["exit"] = code
            if code != 0:
                raise ValueError("workspace failed")
            _check_dirs(dirs)
            raw = _collect(base / "output/result.json", limit)
            record["collection"] = "read"
            return raw
        finally:
            if record["exit"] == "unknown":
                record["reasons"].append("unconfirmed workspace exit")
            else:
                _check_dirs(dirs)
                shutil.rmtree(base)
                record["cleanup"] = "removed"
