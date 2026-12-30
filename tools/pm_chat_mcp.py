"""Gateway metadata helpers and isolated new/continue worker."""

import json
import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import pm_chat


_WORKER_ACTIONS = ("new", "continue")


def _unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate metadata key")
    return obj


def _identity(meta, nested, name, alias, nested_name, *, require_top=False):
    values = [meta[key] for key in (name, alias) if key in meta]
    if require_top and not values:
        raise ValueError("missing top-level identity")
    if nested_name in nested:
        values.append(nested[nested_name])
    if not values or any(type(value) is not str or not value.strip()
                         or value != values[0] for value in values):
        raise ValueError("missing or conflicting metadata")
    return values[0]


def _validate_attempt(summary):
    pm_chat.fixed._exact(summary, "attempt_id revision status provenance verdict".split())
    pm_chat.fixed._revision(summary["revision"])
    pm_chat._require(pm_chat.fixed._TOKEN.fullmatch(summary["attempt_id"]))
    pm_chat._require(summary["provenance"] == "deterministic")
    if summary["status"] == "hold":
        pm_chat._require(summary["verdict"] is None)
    else:
        pm_chat._require(summary["status"] == "completed" and
                         summary["verdict"] in ("pass", "fail", "unknown"))


def _validate_result(result, action, case, scope):
    if result == {"status": "denied"}:
        return
    status = result["status"]
    if status == "needs_choice":
        pm_chat.fixed._exact(result, ("status", "cases"))
        choices = result["cases"]
        pm_chat._require(action == "continue" and not case and
                         type(choices) is list and len(choices) != 1)
        pm_chat._require(len({pm_chat._uuid(item) for item in choices}) == len(choices))
        return
    selected = pm_chat._uuid(result["case"])
    pm_chat._require(not case or selected == case)
    pm_chat._require(status == "routed" and type(result["scope"]) is str)
    if action == "new":
        pm_chat.fixed._exact(result, ("status", "case", "scope"))
        pm_chat._require(not case and scope.strip() and result["scope"] == scope)
    else:
        pm_chat._require(action == "continue")
        pm_chat.fixed._exact(result, ("status", "case", "scope", "last_attempt"))
        if result["last_attempt"] is not None:
            _validate_attempt(result["last_attempt"])


def _run_worker(home, chat, action, case, scope):
    if action not in _WORKER_ACTIONS:
        return dict(status="denied")
    try:
        if not sys.executable or not Path(sys.executable).is_absolute():
            raise ValueError("expected absolute interpreter")
        child = subprocess.run(
            [sys.executable, "-I", "-B", "-X", "utf8", str(Path(__file__).resolve()),
             "--worker", str(home), chat, action, case, scope],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            shell=False, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        if child.returncode != 0:
            return dict(status="denied")
        result = json.loads(child.stdout.decode("utf-8"), object_pairs_hook=_unique_object)
        _validate_result(result, action, case, scope)
        return result
    except Exception:
        return dict(status="denied")


def main():
    if sys.argv[1:2] == ["--worker"]:
        if len(sys.argv) != 7 or not Path(sys.argv[2]).is_absolute():
            raise SystemExit("invalid worker arguments")
        if sys.argv[4] in _WORKER_ACTIONS:
            result = pm_chat.turn(Path(sys.argv[2]), *sys.argv[3:])
        else:
            result = dict(status="denied")
        print(json.dumps(result, allow_nan=False))
        return

    raise SystemExit("expected --worker")


if __name__ == "__main__":
    main()
