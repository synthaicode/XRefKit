"""Durable role decisions for one project. Host adapters remain process-local.

The project directory is private to the trusted host. Journal changes precede
the matching PM history replacement under the same writer lock. A torn pair
requires reconciliation, never automatic reissue.
"""

import json
from copy import deepcopy
from pathlib import Path
from typing import NamedTuple

from . import process as pm, process_blocks as blocks, public_binding, reservations, role_registry as rr
from .role_registry import _bytes, _copy, _fields, _require, _text


class Issue(NamedTuple):
    issue_id: str
    digest: str
    evidence_bytes: bytes
    plan_hash: str
    held: tuple


def _hash(value):
    return pm._hash(pm._bytes(value))


def _journal(root):
    return root / ".role-process.json"


def _read(root):
    path = _journal(root)
    try:
        _require(path.resolve() == path, "redirected role journal")
        doc = pm._read(path)
        data = doc["data"]
        pm._fields(data, ("schema", "root", "id", "snapshot", "managed", "approval",
                          "claims", "impacts", "archive", "policies", "previous",
                          "version", "count", "history"), ("reserved_tasks",))
        _require(doc["checksum"] == _hash(data) and data["root"] == str(root)
                 and data["schema"] == 1 and type(data["count"]) is int and data["count"] > 0
                 and len(data["managed"]) == len(data["archive"]) + 1, "invalid role journal")
        return data
    except (OSError, KeyError, TypeError) as exc:
        raise ValueError("unavailable role journal") from exc


def _save(root, data, events):
    data.update(count=len(events), history=_hash(events))
    pm._save_json(root, _journal(root).name, dict(data=data, checksum=_hash(data)))


def guard_record(root, events, operation, value, gate):
    _require(operation != "dispatch", "use role start")
    managed = [_hash(e["value"]) for e in events if pm._role_proposal(e)]
    _require(managed == _read(root)["managed"], "role history changed")
    _require(gate is not None or value.get("plan_hash") not in managed,
             "independent role approval required")


def _gated(gate, method, *args, start=None, **kwargs):
    if start is not None:
        root, runner, service = start
        gate = pm._StartGate(root, runner, service, gate)
    token = pm._role_gate.set(gate)
    try:
        return method(*args, **kwargs)
    finally:
        pm._role_gate.reset(token)


def _envelope(snapshot):
    evidence = _bytes(snapshot)
    return rr.Envelope(_bytes(snapshot["plan"]), evidence, pm._hash(evidence))


def _issue(data):
    envelope = _envelope(data["snapshot"])
    held = set()
    for impact in data["impacts"]:
        held.update(rr._affected(rr._tasks(data["snapshot"]), impact["object"]))
    return Issue(data["id"], envelope.digest, envelope.evidence_bytes,
                 data["managed"][-1], tuple(sorted(held)))


def _match(snapshot, plan):
    _require(plan["schema_version"] == 2 and any(
        row.get("decision_ref") == snapshot["decision"]["id"] for row in plan["policies"]),
        "template needs the scoped policy")
    tasks = blocks._tasks(plan)
    registered = rr._tasks(snapshot)
    _require(len(tasks) == len(registered), "incomplete task registration")
    producers = {out: task["id"] for task in tasks.values() for out in task["outputs"]}
    for row in registered:
        task = tasks.get((row.get("detail_plan"), row["id"]))
        metadata = {k: v for k, v in row.items() if k not in ("role", "object", "depends_on")}
        _require(task and _bytes(metadata) == _bytes(task)
                 and row["depends_on"] == list(dict.fromkeys(producers[i] for i in task["inputs"])),
                 "registered task differs from template")


def _receipt(grant):
    _fields(grant, "reason")
    _require("previous" in grant, "missing prior approval")
    return dict(plan_hash=grant["plan_hash"], previous=grant["previous"],
                reason=grant["reason"], decisions=[dict(id=grant["actor"], record_ref=grant["id"])])


class RoleProcess:
    def __init__(self, root, registry, host):
        self.root = Path(root).resolve()
        self.registry = registry
        self.host = host
        self.journal_path = _journal(self.root)

    def _human(self, purpose, key):
        _require(_text(key) and key in self.host.permissions(), "missing permission")
        row = _copy(self.host.lookup(purpose, key))
        _fields(row, "id actor revision")
        _require(row["id"] == key and row.get("kind") == "human"
                 and row.get("authority") == purpose
                 and _bytes(row.get("roles")) == _bytes(list(self.registry._roles.values())),
                 "invalid human authority or roles")
        return row

    def _policy(self, key, scope, reports):
        row = self._human("policy", key)
        _require(row.get("scope") == list(scope) and _bytes(row.get("reports")) == _bytes(reports),
                 "policy does not cover the collected evidence")
        return row

    def _grant(self, data, purpose, key):
        row = self._human(purpose, key)
        snap = data["snapshot"]
        policy = snap["decision"]
        issue = _issue(data)
        expected = dict(actor=policy["actor"], scope=snap["scope"], revision=snap["revision"],
                        version=data["version"], digest=issue.digest, plan_hash=issue.plan_hash)
        _require(key != policy["id"] and all(_bytes(row.get(k)) == _bytes(v)
                 for k, v in expected.items()), "grant does not match issue")
        return row

    def _fresh(self, snapshot):
        policy = self._policy(snapshot["decision"]["id"], snapshot["scope"], snapshot["reports"])
        _require(_bytes(policy) == _bytes(snapshot["decision"])
                 and snapshot["roles"] == self.registry._roles, "policy changed")
        self.registry._current(snapshot)
        for skill, pin in snapshot["pins"].items():
            _require(_bytes(self.registry._pin(skill)) == _bytes(pin), "changed skill pin")

    def _restore(self, key, events, *, updating=False):
        data = _read(self.root)
        issue = _issue(data)
        _require(_text(key) and key == issue.issue_id
                 and _hash(events[:data["count"]]) == data["history"], "stale role history")
        plans, current, _, executions = pm._replay(events)
        proposals = [e for e in events if e["operation"] == "propose"]
        snap = data["snapshot"]
        plan = plans.get(issue.plan_hash)
        _require(plan and len(proposals) == data["version"]
                 and proposals[-1].get("source_ref") == "pm-role:" + issue.issue_id
                 and _hash(proposals[-1]["value"]) == issue.plan_hash
                 and issue.issue_id == _hash([str(self.root), issue.digest, issue.plan_hash])
                 and snap["roles"] == self.registry._roles, "superseded or foreign plan")
        _match(snap, plan)
        pm._check_details(self.root, plan)
        approval = data["approval"]
        _require(current == (issue.plan_hash if approval else data["previous"]),
                 "approval history changed")
        if approval:
            receipts = [e["value"] for e in events if e["operation"] == "approve"
                        and e["value"]["plan_hash"] == issue.plan_hash]
            _require(receipts == [_receipt(approval)], "approval receipt mismatch")
        if not updating:
            self._fresh(snap)
            if approval:
                live = self._grant(data, "approve", approval["id"])
                _require(_bytes(live) == _bytes(approval), "approval changed")
        claimed = [(row["task"], digest) for digest, row in executions.items()
                   if row["plan_hash"] == issue.plan_hash]
        _require(len(claimed) == len(data["claims"]) and dict(claimed) == {
            name: claim["dispatch"] for name, claim in data["claims"].items()
        }, "dispatch history changed")
        return data

    def _checked(self, issue, events, *, updating=False):
        _require(type(issue) is Issue, "invalid issue")
        data = self._restore(issue.issue_id, events, updating=updating)
        _require(issue == _issue(data), "issue changed")
        return data

    def load(self, key):
        with pm._lock(self.root):
            return _issue(self._restore(key, pm._events(self.root)))

    def _resume(self, data):
        # Reconstitute only Registry's data handles, retaining trusted adapters.
        snap = data["snapshot"]
        scope = frozenset(snap["scope"])
        envelope = _envelope(snap)
        registry = self.registry
        registry._heads[scope] = envelope
        registry._history[scope] = data["policies"].copy()
        registry._pending.pop(scope, None)
        for impact in data["impacts"]:
            registry.notify(envelope, impact)
        return envelope

    def propose(self, batch, policy_ref, tasks):
        events = pm._events(self.root)
        _require(not pm._managed(self.root, events), "existing issue requires revision")
        self.registry.synthesize(batch)
        reports = json.loads(self.registry._batches[id(batch)][1])
        policy = self._policy(policy_ref, batch.scope, reports)
        envelope = self.registry.propose(batch, policy, tasks)
        return self._publish(envelope, events, None, [])

    def _publish(self, envelope, events, prior, impacts):
        managed = prior["managed"] if prior else []
        snap = json.loads(envelope.evidence_bytes)
        plan = public_binding.prepare(_copy(self.host.template(envelope)))
        pm.validate(plan)
        _match(snap, plan)
        digest = _hash(plan)
        key = _hash([str(self.root), envelope.digest, digest])
        data = dict(schema=1, root=str(self.root), id=key, snapshot=snap,
                    managed=managed + [digest], approval=None, claims={}, impacts=impacts,
                    archive=prior["archive"] + [{k: v for k, v in prior.items()
                                                if k != "archive"}] if prior else [],
                    policies=self.registry._history[frozenset(snap["scope"])].copy(),
                    previous=pm._replay(events)[1],
                    version=1 + sum(e["operation"] == "propose" for e in events))

        def commit(root, history, event):
            _require(root == self.root and history[-1] is event and _hash(event["value"]) == digest,
                     "proposal changed")
            if managed:
                _require(_read(root) == prior, "role journal changed")
            else:
                _require(not pm._managed(root, history[:-1]), "already managed")
            self._fresh(snap)
            pm._check_details(root, plan)
            _save(root, data, history)

        _gated(commit, pm.record, self.root, "propose", plan,
               source_ref="pm-role:" + key, analysis_basis=_hash(events))
        return _issue(data)

    def approve(self, issue, key):
        events = pm._events(self.root)
        data = self._checked(issue, events)
        _require(not data["approval"] and not issue.held, "approval unavailable")
        grant = self._grant(data, "approve", key)
        receipt = _receipt(grant)

        def commit(root, history, event):
            _require(history[-1] is event and root == self.root, "duplicate approval")
            live = self._checked(issue, history[:-1])
            _require(not live["approval"] and self._grant(live, "approve", key) == grant,
                     "approval changed")
            live["approval"] = grant
            _save(root, live, history)

        return _gated(commit, pm.record, self.root, "approve", receipt, analysis_basis=_hash(events))

    def notify(self, issue, impact):
        with pm._lock(self.root):
            events = pm._events(self.root)
            data = self._checked(issue, events, updating=True)
            self.registry.notify(self._resume(data), impact)
            data["impacts"].append(_copy(impact))
            _save(self.root, data, events)
            return _issue(data)

    def revise(self, issue, delta, policy_ref, tasks):
        events = pm._events(self.root)
        data = self._checked(issue, events, updating=True)
        snap = data["snapshot"]
        policy = self._policy(policy_ref, snap["scope"], snap["reports"])
        envelope = self.registry.revise(self._resume(data), delta, policy, tasks)
        remaining = [i for i in data["impacts"] if i["id"] != delta["impact_id"]]
        return self._publish(envelope, events, data, remaining)

    def _start_check(self, issue, task, key, events):
        data = self._checked(issue, events)
        approval = data["approval"]
        _require(approval and key != approval["id"], "separate start required")
        grant = self._grant(data, "start", key)
        name = task["task"]
        _require(grant.get("task") == task and name not in issue.held and any(
            (row["detail_plan"], row["id"]) == (task["detail_plan"], name)
            for row in rr._tasks(data["snapshot"])), "wrong or suspended task")
        state = self.registry._current(data["snapshot"])
        _require([issue.digest, name] in state.get("eligible", []), "start no longer eligible")
        if name in data["claims"]:
            execution = pm._replay(events)[3][data["claims"][name]["dispatch"]]
            _require(execution["status"] == "running", "start already consumed")
        return data, grant

    def start(self, issue, task, key, as_of, runner, *, reservation=None):
        service, pins = reservation if reservation is not None else (None, None)
        reservations.require_service(self.root, service)
        task = _copy(task)
        _fields(task, "detail_plan task")
        _require(len(task) == 2 and callable(runner), "invalid start")

        def checked_start(events):
            reservations.require_service(self.root, service)
            start = self._start_check(issue, task, key, events)
            reservations.require_service(self.root, service)
            return start

        checked_start(pm._events(self.root))
        execution = None
        if reservation is not None:
            binding = deepcopy(pins)

        def send(message):
            reservations.require_service(self.root, service)
            if reservation is None:
                return runner(message)
            _require(execution is not None, "no reserved dispatch")
            dispatch = message["dispatch_id"]

            def check():
                data, grant = checked_start(pm._events(self.root))
                claim = data["claims"].get(task["task"])
                _require(claim == dict(dispatch=dispatch, grant=grant, execution=execution),
                         "reserved start changed")

            with pm._lock(self.root):
                service.sending(execution, dispatch, check)
            reservations.require_service(self.root, service)
            return runner(message)

        def authorize(root, events, requests, *, reserve=False):
            nonlocal execution
            if requests is None:
                checked_start(events)
                return
            _require(root == self.root and len(requests) == 1
                     and requests[0]["plan_hash"] == issue.plan_hash
                     and all(requests[0][k] == v for k, v in task.items()),
                     "start must cover the entire scheduled stage")
            if reserve:
                data, grant = checked_start(events)
                name = task["task"]
                _require(name not in data["claims"], "duplicate start")
                dispatch_id = _hash(requests[0])
                if reservation is None:
                    _require(name not in data.get("reserved_tasks", []), "reservation required")
                else:
                    # Persist intent before the independent SQLite commit. A
                    # torn journal/ledger pair cannot fall back to legacy start.
                    reserved = data.setdefault("reserved_tasks", {})
                    if name not in reserved:
                        reserved[name] = service.repo
                        # Dependency observations in events are still staged.
                        _save(root, data, pm._events(root))
                    _require(reserved[name] == service.repo, "reservation repository changed")
                    plan = pm._replay(events)[0][issue.plan_hash]

                    def check():
                        _require(checked_start(events) == (data, grant),
                                 "start changed during admission")

                    execution = service.reserve(
                        binding, dispatch_id, check, project=plan["project"], task=task,
                        plan_hash=issue.plan_hash, evidence_digest=issue.digest,
                        authority=key, operation="start", ticket=None)
                    reservations.require_service(root, service)

                def claim(request):
                    _require(request["work"]["detail_plan"] == task["detail_plan"], "wrong detail")
                    _require(_bytes(self._grant(data, "start", key)) == _bytes(grant),
                             "start changed during reservation")
                    reservations.require_service(root, service)
                    data["claims"][name] = dict(dispatch=dispatch_id, grant=grant)
                    if execution is not None:
                        data["claims"][name]["execution"] = execution
                    dispatch = dict(operation="dispatch", value=requests[0])
                    _save(root, data, [*events, dispatch])

                self.registry.dispatch(self._resume(data), name, claim)

        send.source_write_tasks = getattr(runner, "source_write_tasks", ())
        result = _gated(authorize, pm.advance, self.root, as_of, send,
                        start=(self.root, send, service), expected_revision=issue.plan_hash)
        reservations.require_service(self.root, service)
        if execution is not None:
            service.observe(execution)
        return result
