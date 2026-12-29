"""Offline Linux trial. Run with python -B -m tests.p3c_podman_trial."""

import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from time import monotonic, sleep

from tools.pm_attempts import Attempts, PodmanRunner


IMAGE = "0e5f10e5de2b14379e457261a748add8e527b1829d85fcaf4178bcc2daa9213b"
CASE, REV = "trial", "same-revision"
ID = re.compile("[0-9a-f]{32}")


def require(condition):
    if not condition:
        raise AssertionError


def command(*args, timeout=10):
    return subprocess.run(args, capture_output=True, text=True, check=True,
                          timeout=timeout).stdout.strip()


def check_absent(keys):
    # Includes exited containers. Lookup errors must fail the trial.
    names = command("podman", "ps", "-a", "--format", "{{.Names}}")
    require(set(names.splitlines()).isdisjoint("p3c-" + key for key in keys))


def inspect_container(key):
    return json.loads(command("podman", "container", "inspect", "p3c-" + key))[0]


def exited(key):
    state = inspect_container(key)["State"]
    return state["Status"] == "exited" and state["ExitCode"] == 0


def inspect_wait(key, output):
    info = inspect_container(key)
    config = info["Config"]
    require(info["Image"].removeprefix("sha256:") == IMAGE)
    require(info["HostConfig"]["NetworkMode"] == "none")
    require(not config.get("Secrets") and not info.get("Secrets"))
    for entry in config["Env"]:
        require(entry.partition("=")[0] in {
            "PATH", "HOME", "HOSTNAME", "TERM", "container", "LANG", "PWD", "USER"
        })
    mounts = info["Mounts"]
    require(len(mounts) == 1 and mounts[0]["Type"] == "bind")
    require(mounts[0]["RW"] is True and Path(mounts[0]["Source"]).samefile(output))
    name = "p3c-" + key
    require(Path(info["Path"]).name == "sh" or
            (Path(info["Path"]).name == "busybox" and info["Args"][0] == "sh"))
    require("sh" in command("podman", "exec", name, "busybox", "--list").splitlines())
    rows = command("podman", "top", name, "pid", "ppid", "comm").splitlines()[1:]
    children = [pid for pid, ppid, comm in map(str.split, rows)
                if ppid == "1" and comm in {"sh", "ash", "busybox"}]
    require(children)
    return info, children


def resist_term(info, children, output):
    require(info["HostConfig"]["PidMode"] in ("", "private"))
    cid = info["Id"]
    require(re.fullmatch("[0-9a-f]{64}", cid))
    child, = children
    require(re.fullmatch("[1-9][0-9]*", child) and int(child) > 1)
    inside = ("podman", "exec", cid, "busybox")

    def identities():
        rows = command(*inside, "cat", "/proc/1/stat", f"/proc/{child}/stat")
        starts = []
        for row, pid, parent in zip(rows.splitlines(), ("1", child), ("0", "1")):
            require(row.split()[0] == pid)
            fields = row.rsplit(") ", 1)[1].split()
            require(fields[0] in {"R", "S", "D"} and fields[1] == parent)
            starts.append(fields[19])  # Linux stat field 22, start time.
        require(len(starts) == 2)
        return starts

    before = identities()
    command(*inside, "kill", "-TERM", "1", child)
    interval = growth(output)
    require(identities() == before)
    return interval


def until(probe, limit=12):
    deadline = monotonic() + limit
    while monotonic() < deadline:
        result = probe()
        require(monotonic() < deadline)
        if result:
            return result
        sleep(0.1)
    raise TimeoutError


def growth(output):
    def sizes():
        return {p: p.stat().st_size for p in output.iterdir() if p.is_file()}

    first = until(lambda: sizes() if len(list(output.iterdir())) >= 2 else None)
    start = monotonic()
    beat = until(lambda: next((p for p, n in sizes().items()
                               if p in first and n > first[p]), None))
    middle = beat.stat().st_size
    until(lambda: beat.stat().st_size > middle)
    require(any(p != beat and n > 0 for p, n in sizes().items()))
    print("heartbeat", first[beat], middle, beat.stat().st_size, flush=True)
    return max(0.3, monotonic() - start)


def snapshot(output):
    return {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in output.iterdir()}


def blocked(root):
    require(Attempts(root).begin("other", REV, True) is None)
    require(PodmanRunner(root, lambda *_: True).begin("other", REV, "ok", 30) is None)


def worker(action, root):
    runner = PodmanRunner(root, lambda *_: True)
    if action == "launch":
        key = runner.begin(CASE, REV, "wait", 120)
        require(ID.fullmatch(key) and runner.check(key) == "running")
        print(key)  # Private pipe to the trial process.
    else:
        require(action == "recover")
        blocked(root)
        runner.recover()


def replacement(action, root):
    return command(sys.executable, "-B", "-m", "tests.p3c_podman_trial",
                   action, str(root), timeout=45)


def trial(root, empty, seen):
    permission = True

    def authorize(case, revision):
        if permission is None:
            raise RuntimeError
        return permission if (case, revision) == (CASE, REV) else False

    runner = PodmanRunner(root, authorize)
    store = Attempts(root)

    def begin(mode, seconds=90):
        key = runner.begin(CASE, REV, mode, seconds)
        require(ID.fullmatch(key) and key not in seen)
        seen.add(key)
        return key

    def output(key):
        return root / key / "output"

    def terminal(key, expected, earliest=0):
        def poll():
            state = runner.check(key)
            require(state == "running" or state in expected)
            if state != "running":
                require(monotonic() >= earliest)
            return state if state != "running" else None

        state = until(poll, 25)
        require(runner.check(key) == "inactive")
        check_absent([key])
        print(state, "inactive", flush=True)

    def success(stale=None):
        key = begin("ok")
        if stale:
            runner.stop(stale)
        terminal(key, {"accepted"})
        result = output(key) / "result.json"
        require(list(output(key).iterdir()) == [result])
        data = result.read_bytes()
        require(json.loads(data.decode()) == {"attempt": key, "value": "ok"})
        require(store.finish(key, True, 0, True) is False)
        require(store.receipt(key) == data and isinstance(store.receipt(key), bytes))
        return key, data

    print("admission", flush=True)
    for permission in (False, 1, None):
        require(runner.begin(CASE, REV, "ok", 10) is None)
    permission = True
    for mode, seconds in (("unsupported", 10), ("ok", 0), ("ok", -1)):
        require(runner.begin(CASE, REV, mode, seconds) is None)
    require(not any(ID.fullmatch(p.name) for p in root.iterdir()))
    original, receipt = success()

    print("malformed", flush=True)
    key = begin("bad")
    until(lambda: exited(key))
    terminal(key, {"rejected"})
    require(store.receipt(key) is None)
    try:
        json.loads((output(key) / "result.json").read_bytes())
    except ValueError:
        pass
    else:
        raise AssertionError

    for scenario in ("replay", "revoke-exited"):
        print(scenario, flush=True)
        key = begin("ok")
        until(lambda: exited(key))
        result = output(key) / "result.json"
        require(json.loads(result.read_bytes()) == {"attempt": key, "value": "ok"})
        if scenario == "replay":
            result.write_bytes(receipt)
        else:
            permission = False
        before = snapshot(output(key))
        terminal(key, {"rejected", "inactive"} if not permission else {"rejected"})
        permission = True
        require(snapshot(output(key)) == before and store.receipt(key) is None)
        require(Attempts(root).receipt(original) == receipt)
        success(key)

    for scenario in ("stop", "term", "revoke", "timeout", "lost-path", "replacement"):
        print(scenario, flush=True)
        start = monotonic()
        if scenario == "replacement":
            key = replacement("launch", root)
            require(ID.fullmatch(key) and key not in seen)
            seen.add(key)
        else:
            key = begin("wait", 8 if scenario == "timeout" else 90)
            require(runner.check(key) == "running")
        folder = output(key)
        interval = growth(folder)
        blocked(root)
        info, children = inspect_wait(key, folder)
        live = snapshot(folder)
        if scenario == "replacement":
            replacement("recover", root)
        elif scenario == "lost-path":
            path = os.environ["PATH"]
            try:
                os.environ["PATH"] = str(empty)
                runner.stop(key)
                require(Attempts(root).stop(key) is False)
                require(Attempts(root).begin("other", REV, True) is None)
                require(runner.check(key) == "held")
                print("held", flush=True)
                require(Attempts(root).receipt(key) is None)
                require(Attempts(root).begin("other", REV, True) is None)
                interval = max(interval, growth(folder))
            finally:
                os.environ["PATH"] = path
            blocked(root)
            runner.recover()
        elif scenario in ("stop", "term"):
            if scenario == "term":
                interval = max(interval, resist_term(info, children, folder))
            runner.stop(key)
        else:
            if scenario == "revoke":
                permission = False
            else:
                require(monotonic() - start < 8)
                require(runner.check(key) == "running")
            terminal(key, {"rejected", "inactive"}, start + 8 if permission else 0)
            permission = True
        check_absent([key])
        require(runner.check(key) == "inactive" and store.receipt(key) is None)
        stopped = snapshot(folder)
        require(all(stopped[p][1].startswith(data) for p, (_, data) in live.items()))
        for _ in range(3):
            sleep(interval)
            require(snapshot(folder) == stopped)
        print("inactive stable", round(monotonic() - start, 2), flush=True)
        success(key)
    require(Attempts(root).receipt(original) == receipt)


def main():
    require(sys.platform == "linux" and os.getuid() == 1003)
    if len(sys.argv) == 3:
        worker(sys.argv[1], Path(sys.argv[2]))
        return
    require(len(sys.argv) == 1)
    command("podman", "image", "exists", IMAGE)
    path = os.environ["PATH"]
    seen = set()
    tmp = Path(tempfile.mkdtemp(prefix="p3c-", dir="/tmp"))
    root, empty = tmp / "store", tmp / "empty"
    root.mkdir(mode=0o700)
    empty.mkdir()
    try:
        signal.alarm(300)
        trial(root, empty, seen)
    finally:
        try:
            signal.alarm(60)
            os.environ["PATH"] = path
            try:
                PodmanRunner(root, lambda *_: False).recover()
            finally:
                seen.update(p.name for p in root.iterdir() if ID.fullmatch(p.name))
                check_absent(seen)
            require(Attempts(root).recover() is None)
        except BaseException:
            print("cleanup failed, recovery store", root, flush=True)
            raise
        finally:
            signal.alarm(0)
        shutil.rmtree(tmp)
        print("cleanup passed", flush=True)


if __name__ == "__main__":
    def expired(*_):
        raise TimeoutError

    signal.signal(signal.SIGALRM, expired)
    try:
        main()
    except Exception:
        # Keep command arguments, inspection data and exceptions out of evidence.
        print("trial failed", flush=True)
        sys.exit(1)
    if len(sys.argv) == 1:
        print("trial passed")
