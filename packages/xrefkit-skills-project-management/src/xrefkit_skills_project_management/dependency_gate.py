"""Host-owned dependency evidence for process history and review admission."""

import json
import os
import re
import subprocess
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from pathlib import Path, PureWindowsPath
from uuid import uuid4

from .schedule import _bytes, _fields, _hash, _lock, _require, _text

_COLLECTION_ERRORS = (ImportError, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError)
_policy = ContextVar("dependency_policy", default=None)


@contextmanager
def bind_policy(*, revision, evaluator):
    """Bind trusted host callbacks for this execution context only."""
    _require(callable(revision) and callable(evaluator), "policy callbacks required")
    token = _policy.set((revision, evaluator))
    try:
        yield
    finally:
        _policy.reset(token)


def policy_sha256(root):
    policy = _policy.get()
    if policy is None:
        return None
    digest = policy[0](root)
    return digest if isinstance(digest, str) and re.fullmatch("[0-9a-f]{64}", digest) else None


def evaluate(root, report, binding):
    policy = _policy.get()
    if policy is not None and binding["policy_sha256"]:
        return policy[1](root, deepcopy(report), deepcopy(binding))
    return dict(state="pending", reason="policy_not_configured",
                decision_ref=binding["decision_ref"])


def ref(row):
    return {k: row[k] for k in ("detail_plan", "task")}


def key(row):
    return row["detail_plan"], row["task"]


def validate(plan):
    specs = plan.get("dependency_checks", [])
    _require(isinstance(specs, list), "dependency_checks must be a list")
    tasks, producers = {}, set()
    for group in plan["work_groups"]:
        for task in group["tasks"]:
            task_id = task["detail_plan"], task["id"]
            tasks[task_id] = task, group["to"]
            _require(type(task.get("source_change", False)) is bool, "invalid source_change")
            if task.get("source_change"):
                producers.add(task_id)
    stages = {key(step): i for i, stage in enumerate(plan.get("execution_order", []))
              for step in (stage if plan["schema_version"] == 2 else [stage])}
    for spec in specs:
        _fields(spec, ("producer", "roots", "baseline_ref", "reviews", "milestone"))
        _fields(spec["producer"], ("detail_plan", "task"))
        producer = key(spec["producer"])
        for part in producer:
            _text(part, "dependency producer")
        _require(producer in producers and producer in stages, "invalid dependency producer or order")
        producers.remove(producer)
        task, milestone = tasks[producer]
        _require(spec["milestone"] == milestone, "wrong dependency check milestone")
        _require(spec["baseline_ref"] == "dispatch_start", "dependency baseline required")
        roots = spec["roots"]
        _require(isinstance(roots, list) and roots, "dependency roots required")
        for path in roots:
            _text(path, "dependency root")
            _require(not PureWindowsPath(path).anchor and ".." not in PureWindowsPath(path).parts
                     and ":" not in path and "\x00" not in path, "unsafe dependency root")
        _require(len(set(roots)) == len(roots), "duplicate dependency root")
        reviews = spec["reviews"]
        _require(isinstance(reviews, list) and reviews, "dependency reviews required")
        seen = set()
        for review in reviews:
            _fields(review, ("detail_plan", "task"))
            reviewer = key(review)
            for part in reviewer:
                _text(part, "dependency review")
            _require(stages.get(reviewer, -1) > stages[producer] and reviewer not in seen,
                     "dependency review must follow producer")
            seen.add(reviewer)
        if plan["schema_version"] == 2:
            outputs = set(task["outputs"])
            consumers = {identity for identity, (other, _) in tasks.items()
                         if outputs.intersection(other["inputs"])}
            _require(seen == consumers, "dependency reviews must cover exactly the producer's consumers")
    _require(not producers, "source_change requires dependency_checks")


def check_paths(root, plan):
    for spec in plan.get("dependency_checks", []):
        for path in spec["roots"]:
            _require((root / path).resolve().is_relative_to(root), "dependency root escapes project")


def _raise(error):
    raise error


def _observe(root):
    """Observe source and resolution files even for nominally text-only dispatches."""
    try:
        from xrefkit.dependency_license import _LOCKS, _SKIP
    except ImportError:
        # Legacy plans can run with older Core releases that lack collection.
        _SKIP = {".git", ".venv", ".next", ".packages", "__pycache__", ".pytest_cache", "node_modules"}
        _LOCKS = {"pnpm-lock.yaml", "yarn.lock", "npm-shrinkwrap.json", "bun.lock", "bun.lockb"}

    files = {}
    for folder, dirs, names in os.walk(root, onerror=_raise):
        base = Path(folder)
        dirs[:] = [d for d in dirs if d.lower() not in _SKIP
                   and (base.name.lower(), d.lower()) != ("work", "dependency-license")]
        for directory in dirs:
            child = base / directory
            _require(child.resolve() == child, "redirected source directory")
        for name in names:
            path = base / name
            if (path.suffix.lower() in {
                    ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".cts", ".mts", ".vue",
                    ".cs", ".vb", ".fs", ".csproj", ".vbproj", ".fsproj", ".props", ".targets",
                    ".nuspec", ".py", ".razor", ".fsx", ".svelte", ".cshtml", ".html", ".css",
                    ".scss", ".less", ".xaml", ".resx", ".sln", ".slnx"}
                    or name.lower() in _LOCKS
                    or name.lower() in {"package.json", "package-lock.json", "project.assets.json",
                                        "packages.config", "packages.lock.json", "nuget.config",
                                        "global.json", "tsconfig.json", "jsconfig.json", ".npmrc"}):
                _require(path.resolve() == path and path.is_file(), "unsafe source path")
                files[path.relative_to(root).as_posix()] = _hash(path.read_bytes())
    return files


def _version(snapshot):
    return {k: snapshot[k] for k in ("source_sha256", "inputs")}


def _complete(snapshot):
    return (snapshot["targets"] and not snapshot["issues"]
            and all(t["status"] == "complete" for t in snapshot["targets"]))


def _new(master, producer, dispatch_id, spec):
    return dict(plan_hash=master["plan_hash"], producer=producer, dispatch_id=dispatch_id,
                roots=spec.get("roots", []), baseline=None, current=None,
                decision_ref=master["plan"]["rules_ref"], policy_sha256=None,
                state="collecting", reason="awaiting_implementation", artifacts={})


def _put(events, row):
    events.append(dict(operation="dependency_check", value=row))


def rows(events, digest):
    latest = {}
    for event in events:
        row = event["value"]
        if event["operation"] == "dependency_check" and row["plan_hash"] == digest:
            latest[key(row["producer"])] = row
    return list(latest.values())


def _file(root, item):
    from xrefkit import dependency_license as core

    path = core._inside(root, item["path"])
    _require(path.is_file(), "missing dependency evidence")
    data = path.read_bytes()
    _require(_hash(data) == item["sha256"], "dependency evidence hash mismatch")
    return data


def _save(root, report, baseline=None):
    from xrefkit import dependency_license as core

    out = core._inside(root, f"work/dependency-license/{uuid4().hex}")
    out.mkdir(parents=True)
    index = core.write_report(report, out)
    names = ["snapshot.json", "components.csv"]
    if baseline is not None:
        diff = out / "diff.json"
        diff.write_bytes(_bytes(core.compare(baseline, report)))
        index[diff.name] = {"sha256": _hash(diff.read_bytes())}
        names.append(diff.name)
    artifacts = {}
    for name in names:
        item = dict(path=(out / name).relative_to(root).as_posix(), sha256=index[name]["sha256"])
        _file(root, item)
        artifacts[name] = item
    return artifacts


def prepare(root, master, events, requests, runner):
    """Append observations and baselines in the same transaction as stage claims."""
    plan = master["plan"]
    specs = {key(s["producer"]): s for s in plan.get("dependency_checks", [])}
    for producer in getattr(runner, "source_write_tasks", ()):
        if key(producer) not in specs:
            row = _new(master, producer, None, {})
            _put(events, dict(row, state="pending", reason="plan_revision_required"))
            return False
    check_paths(root, plan)
    before = _observe(root)
    dispatches = {_hash(_bytes(req)): ref(req) for req in requests}
    pending = []
    cache = {}
    for dispatch_id, producer in dispatches.items():
        spec = specs.get(key(producer))
        if not spec:
            continue
        row = _new(master, producer, dispatch_id, spec)
        try:
            from xrefkit import dependency_license as core
            roots = tuple(spec["roots"])
            if roots not in cache:
                snapshot = core.collect(root, roots=roots)
                cache[roots] = snapshot, _save(root, snapshot)
            snapshot, artifacts = cache[roots]
            row.update(baseline=_version(snapshot), baseline_artifacts=artifacts)
            _require(_complete(snapshot), "baseline_incomplete")
            _require(before == _observe(root), "baseline_changed")
        except _COLLECTION_ERRORS as exc:
            _put(events, dict(row, dispatch_id=None, state="failed", reason=str(exc) or "baseline_failed"))
            return False
        pending.append(row)
    for row in pending:
        _put(events, row)
    events.append(dict(operation="dependency_watch", value=dict(
        plan_hash=master["plan_hash"], dispatches=dispatches, files=before)))
    return True


def observe_result(root, events, result):
    """Attribute changes to the stage, since parallel writers share one checkout."""
    from . import process as p

    watch = next((e["value"] for e in reversed(events) if e["operation"] == "dependency_watch"
                  and result["dispatch_id"] in e["value"]["dispatches"]), None)
    if not watch:
        return
    plans, digest, _, executions = p._replay(events)
    if any(executions[d]["status"] == "running" for d in watch["dispatches"]):
        return
    specs = [s for s in plans[digest].get("dependency_checks", [])
             if s["producer"] in watch["dispatches"].values()]
    outside = _outside(watch["files"], _observe(root), specs)
    if outside:
        master = dict(plan_hash=digest, plan=plans[digest])
        for dispatch_id, producer in watch["dispatches"].items():
            row = next((r for r in rows(events, digest) if r["dispatch_id"] == dispatch_id), None)
            if row or not specs:
                _put(events, dict(row or _new(master, producer, dispatch_id, {}), state="pending",
                                  reason="plan_revision_required", affected_paths=outside))


def _outside(before, after, specs):
    roots = [folder for spec in specs for folder in spec["roots"]]
    return sorted(path for path in before.keys() | after.keys()
                  if before.get(path) != after.get(path)
                  and not any(Path(path).is_relative_to(folder) for folder in roots))


def _fingerprint(root):
    return _hash(_bytes(_observe(root)))


def _fresh(root, row):
    if row["state"] != "passed":
        return False
    try:
        from xrefkit import dependency_license as core

        if (not row["policy_sha256"] or row["policy_sha256"] != policy_sha256(root)
                or row["observed"] != _fingerprint(root)):
            return False
        for item in row["baseline_artifacts"].values():
            _file(root, item)
        for name in ("snapshot.json", "components.csv", "diff.json"):
            _file(root, row["artifacts"][name])
        ctx = core._Collection(root)
        for item in row["current"]["inputs"]:
            raw = item["path"]
            path = core._cache(ctx, raw) if Path(raw).is_absolute() else core._inside(root, raw)
            ctx.read(path)
            if ctx.inputs[raw] != item["sha256"]:
                return False
        # Recorded inputs can also include indirect evidence such as NuGet cache files.
        return all(ctx.ref(path) in ctx.inputs
                   for path in core._source_files(root, row["roots"], _raise))
    except _COLLECTION_ERRORS:
        return False


def projection(root, events, digest):
    result = []
    for row in rows(events, digest):
        if row["state"] == "passed" and not _fresh(root, row):
            row = dict(row, state="pending", reason="stale_dependency_evidence")
        result.append(row)
    return result


def blocked(master, request=None, milestone=None):
    checks = master["dependency_checks"]
    if any(row["reason"] == "plan_revision_required" for row in checks):
        return True
    for spec in master["plan"].get("dependency_checks", []):
        if milestone != spec["milestone"] and request not in spec["reviews"]:
            continue
        row = next((r for r in checks if r["producer"] == spec["producer"]), None)
        if not row or row["state"] != "passed":
            return True
        execution = master["executions"].get(row["dispatch_id"])
        if not execution or execution["status"] != "done" or ref(execution) != spec["producer"]:
            return True
    return False


def _collect(root, row):
    from xrefkit import dependency_license as core
    baseline = json.loads(_file(root, row["baseline_artifacts"]["snapshot.json"]))
    _require(_version(baseline) == row["baseline"] and _complete(baseline), "baseline_invalid")
    report = core.collect(root, roots=tuple(row["roots"]))
    row.update(current=_version(report), artifacts=_save(root, report, baseline))
    if not _complete(report):
        codes = sorted({issue["code"] for issue in report["issues"]})
        row.update(state="failed", reason=", ".join(codes) or "collection_incomplete")
        return
    decision = evaluate(root, report, row)
    _require(isinstance(decision, dict), "invalid_policy_response")
    row.update(state="pending", reason=decision.get("reason") or "decision_required",
               decision_ref=decision.get("decision_ref") or row["decision_ref"])
    if decision.get("state") == "passed":
        if (row["policy_sha256"] and decision.get("policy_sha256") == row["policy_sha256"]
                and decision.get("source_sha256") == row["current"]["source_sha256"]
                and decision.get("decision_ref") and decision.get("reason")):
            row["state"] = "passed"
        else:
            row["reason"] = "decision_binding_mismatch"


def refresh(root, revision):
    """Collect outside the writer lock. Publish only against the same durable claim."""
    from . import process as p

    events = p._events(root)
    plans, digest, _, executions = p._replay(events)
    if digest != revision or any(e["status"] != "done" for e in executions.values()
                                 if e["plan_hash"] == digest):
        return
    watches = {dispatch: e["value"]["files"] for e in events
               if e["operation"] == "dependency_watch" and e["value"]["plan_hash"] == digest
               for dispatch in e["value"]["dispatches"]}
    for original in rows(events, digest):
        if (original["reason"] == "plan_revision_required" or not original["dispatch_id"]
                or _fresh(root, original)):
            continue
        for attempt in range(3):
            files = _observe(root)
            outside = _outside(watches[original["dispatch_id"]], files, plans[digest]["dependency_checks"])
            claim = dict(original, state="collecting", reason="post_implementation_verification",
                         collection_id=uuid4().hex, decision_ref=plans[digest]["rules_ref"],
                         current=None, artifacts={}, policy_sha256=policy_sha256(root),
                         observed=_hash(_bytes(files)))
            with _lock(root):
                history = p._events(root)
                _, active, _, runs = p._replay(history)
                if (active != digest or original not in rows(history, digest)
                        or any(run["plan_hash"] == digest and run["status"] != "done"
                               for run in runs.values())):
                    return
                if outside:
                    _put(history, dict(original, state="pending", reason="plan_revision_required",
                                       affected_paths=outside))
                    p._save_events(root, history)
                    break
                _put(history, claim)
                p._save_events(root, history)
            result = dict(claim)
            try:
                check_paths(root, plans[digest])
                _collect(root, result)
            except _COLLECTION_ERRORS as exc:
                result.update(state="failed", reason=str(exc) or "collection_failed")
            with _lock(root):
                history = p._events(root)
                _, active, _, runs = p._replay(history)
                if active != digest or claim not in rows(history, digest) or runs != executions:
                    return
                if (claim["observed"] != _fingerprint(root)
                        or claim["policy_sha256"] != policy_sha256(root)
                        or result["state"] == "passed" and not _fresh(root, result)):
                    original = claim
                    if attempt < 2:
                        continue
                    result.update(state="pending", reason="stale_dependency_evidence")
                _put(history, result)
                p._save_events(root, history)
                break


def progress(master, tasks):
    rows = master["dependency_checks"]
    for task in tasks:
        if task["status"] in ("ready", "planned", "waiting") and blocked(master, ref(task)):
            task["status"] = "waiting"
            task["reasons"].append("post_implementation_verification")
            if any(r["state"] == "pending" for r in rows):
                task["reasons"].append("human_decision")
    return any(r["state"] == "pending" for r in rows)
