"""Pre-plan fragments and in-memory handoff for a single trusted PM coordinator.

As in the existing proposal path, public_binding.prepare may resolve the pinned
public Skill at runtime through its trusted resolver. Tests mock that resolver.
A snapshot or synthetic handoff grants no approval, startup or execution.
The coordinator remains responsible for process.validate and operational gates.
"""

from graphlib import TopologicalSorter
from hashlib import sha256
import json
from types import MappingProxyType
from typing import NamedTuple

from . import public_binding as binding


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _bytes(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode()


def _copy(value):
    """Detach plain data before comparisons, including nested evidence."""
    if type(value) is dict:
        _require(all(type(k) is str for k in value), "invalid key")
        return {k: _copy(v) for k, v in value.items()}
    if type(value) in (list, tuple):
        return [_copy(v) for v in value]
    _require(value is None or type(value) in (int, float, bool, str), "invalid data")
    return value


def _freeze(value):
    if isinstance(value, dict):
        return MappingProxyType({k: _freeze(v) for k, v in value.items()})
    if isinstance(value, list):
        return tuple(map(_freeze, value))
    return value


def _text(value):
    return type(value) is str and bool(value.strip())


def _fields(row, names):
    _require(type(row) is dict and all(_text(row.get(k)) for k in names.split()),
             f"expected text fields {names}")


def _names(values, *, optional=False):
    _require(type(values) is list and (optional or values) and
             all(map(_text, values)) and len(set(values)) == len(values),
             "expected distinct names")
    return values


def _evidence(row):
    refs = row.get("evidence")
    _require(type(refs) is list and refs, "missing evidence")
    for ref in refs:
        _fields(ref, "ref")


def _report(row, role, objects):
    _fields(row, "role recipient status")
    _require(row["role"] == role["id"] and row["recipient"] == role["recipient"],
             "incorrect report routing")
    if row["status"] == "unanswered":
        _fields(row, "question")
        return
    _require(row["status"] == "answered" and type(row.get("dissent")) is str,
             "invalid report status or dissent")
    _fields(row, "impact consequence uncertainty")
    _evidence(row)
    _require(set(_names(row.get("investigated_scope"))) == objects,
             "incomplete or unrelated investigation")


class Batch(NamedTuple):
    scope: tuple
    revision: str
    reports: tuple


class Summary(NamedTuple):
    findings: tuple
    unanswered: tuple


class Envelope(NamedTuple):
    plan_bytes: bytes
    evidence_bytes: bytes
    digest: str
    approved: bool = False
    started: bool = False


def build_plan(tasks):
    """Prepare a schema-2 task fragment through the standard public binding."""
    return binding.prepare({"schema_version": 2, "work_groups": [{"tasks": tasks}]})


def _tasks(snapshot):
    return snapshot["plan"]["work_groups"][0]["tasks"]


def _affected(tasks, obj, previous=()):
    blocked = set(previous).union(t["id"] for t in tasks if t["object"] == obj)
    _require(blocked, "impact outside planned work")
    while True:
        dependents = {t["id"] for t in tasks if blocked.intersection(t["depends_on"])}
        if dependents <= blocked:
            return blocked
        blocked.update(dependents)


class Registry:
    """Keep issued handles and holds private to this serialized coordinator."""

    def __init__(self, roles, resolve, verify, read_current):
        self._resolve = resolve
        self._verify = verify
        self._read = read_current
        self._roles = {}
        self._batches = {}
        self._heads = {}
        self._pending = {}
        self._history = {}
        self._sent = set()
        roles = _copy(roles)
        _require(type(roles) is list, "expected roles")
        for role in roles:
            _fields(role, "id version responsibility authority recipient")
            name = role["id"]
            _require(name not in self._roles and role["authority"] == "report",
                     "duplicate role or invalid authority")
            for key in ("managed_objects", "applicability", "allowed_skills"):
                _names(role.get(key))
            self._roles[name] = role
        _require(self._roles, "empty registry")

    def collect(self, scope, revision, runner):
        scope = tuple(_names(_copy(scope)))
        _require(_text(revision), "missing revision")
        reports = []
        for name, role in self._roles.items():
            objects = set(scope).intersection(role["applicability"])
            if objects:
                row = _copy(runner(name, scope, revision))
                _report(row, role, objects)
                _require(row.get("revision", revision) == revision, "stale report")
                reports.append(row)
        _require(reports, "no applicable roles")
        batch = Batch(scope, revision, _freeze(reports))
        self._batches[id(batch)] = batch, _bytes(reports)
        return batch

    def synthesize(self, batch):
        _require(id(batch) in self._batches, "unknown report batch")
        reports = _freeze(json.loads(self._batches[id(batch)][1]))
        return Summary(reports, tuple(r["role"] for r in reports if r["status"] == "unanswered"))

    def _current(self, snapshot):
        decision = snapshot["decision"]
        _fields(decision, "id actor policy revision")
        scope = snapshot["scope"]
        _require(decision.get("kind") == "human" and decision.get("authority") == "policy"
                 and decision.get("extra_investigation") is False
                 and decision.get("scope") == scope
                 and decision["revision"] == snapshot["revision"], "invalid scoped policy")
        state = _copy(self._read(tuple(scope)))
        _require(type(state) is dict and state.get("revision") == snapshot["revision"],
                 "obsolete revision")
        for key in ("reports", "decision", "delta"):
            _require(_bytes(state.get(key)) == _bytes(snapshot.get(key)), f"stale {key}")
        _require(self._verify(_copy(decision)) is True, "unverified human policy")
        return state

    def _pin(self, skill):
        pin = _copy(self._resolve(skill))
        _fields(pin, "skill_id version")
        _require(pin["skill_id"] == skill, "wrong Skill")
        if skill in binding.BROWNFIELD_SKILLS:
            binding.validate_public_skill_lock(pin)
        return pin

    def _prepare(self, scope, tasks):
        _require(type(tasks) is list and tasks, "missing tasks")
        graph, pins = {}, {}
        for task in tasks:
            _fields(task, "id object role skill goal skill_version")
            key, obj, skill = task["id"], task["object"], task["skill"]
            role = self._roles.get(task["role"])
            _require(role and obj in scope and obj in role["managed_objects"]
                     and obj in role["applicability"] and skill in role["allowed_skills"],
                     "task outside registered responsibility")
            _require(key not in graph, "duplicate task")
            graph[key] = _names(task.get("depends_on"), optional=True)
            if skill not in pins:
                pins[skill] = self._pin(skill)
            pin = pins[skill]
            public = skill in binding.BROWNFIELD_SKILLS
            allowed = {"public-stable", pin["version"]}
            if public:
                allowed.add(pin["definition_sha256"])
            _require(task["skill_version"] in allowed, "Skill version substitution")
            if "public_skill_lock" in task:
                _require(public and _bytes(task["public_skill_lock"]) == _bytes(pin),
                         "Skill lock substitution")
            if public:
                task["public_skill_lock"] = _copy(pin)
            else:
                task["skill_version"] = pin["version"]
        _require(set(TopologicalSorter(graph).static_order()) == set(graph),
                 "unknown dependency")
        return pins

    def _issue(self, snapshot, tasks):
        self._current(snapshot)
        scope = frozenset(snapshot["scope"])
        history = self._history.setdefault(scope, {})
        decision_id = snapshot["decision"]["id"]
        _require(snapshot["revision"] not in history and decision_id not in history.values(),
                 "replayed revision or policy")
        tasks = _copy(tasks)
        pins = self._prepare(snapshot["scope"], tasks)
        plan = build_plan(tasks)
        snapshot.update(plan=plan, pins=pins, roles=self._roles)
        for task in _tasks(snapshot):
            if task["skill"] in binding.BROWNFIELD_SKILLS:
                binding.validate_task(task)
                _require(task["public_skill_lock"] == pins[task["skill"]], "changed lock")
        evidence = _bytes(snapshot)
        envelope = Envelope(_bytes(plan), evidence, sha256(evidence).hexdigest())
        self._heads[scope] = envelope
        history[snapshot["revision"]] = decision_id
        return envelope

    def propose(self, batch, decision, tasks):
        _require(not self.synthesize(batch).unanswered, "unanswered required roles")
        scope = frozenset(batch.scope)
        _require(scope not in self._pending, "pending impact requires revision")
        snapshot = dict(scope=list(batch.scope), revision=batch.revision,
                        reports=json.loads(self._batches[id(batch)][1]), decision=_copy(decision))
        return self._issue(snapshot, tasks)

    def _issued(self, envelope):
        for scope, head in self._heads.items():
            if head is envelope:
                return scope, json.loads(head.evidence_bytes)
        raise ValueError("foreign or superseded envelope")

    def notify(self, envelope, impact):
        scope, snapshot = self._issued(envelope)
        impact = _copy(impact)
        _fields(impact, "id object impact")
        _evidence(impact)
        blocked = _affected(_tasks(snapshot), impact["object"])
        pending = self._pending.setdefault(scope, {})
        _require(impact["id"] not in pending, "duplicate impact")
        pending[impact["id"]] = impact, blocked
        return envelope

    def revise(self, envelope, delta, decision, tasks):
        scope, prior = self._issued(envelope)
        delta, decision = _copy(delta), _copy(decision)
        _fields(delta, "role revision impact_id")
        _fields(decision, "id revision")
        pending = self._pending.get(scope, {})
        _require(delta["impact_id"] in pending, "unknown impact")
        impact, _ = pending[delta["impact_id"]]
        obj = impact["object"]
        role = self._roles.get(delta["role"])
        _require(role and obj in role["managed_objects"] and obj in role["applicability"],
                 "unregistered delta responsibility")
        _report(delta, role, {obj})
        _require(delta["status"] == "answered" and delta["impact"] == impact["impact"]
                 and _bytes(delta["evidence"]) == _bytes(impact["evidence"]),
                 "delta does not address impact")
        revision = delta["revision"]
        for row in (decision, delta):
            _require(row.get("prior_digest") == envelope.digest
                     and row.get("impact_id") == impact["id"], "wrong impact lineage")
        snapshot = dict(scope=prior["scope"], reports=prior["reports"], revision=revision,
                        decision=decision, impact=impact, delta=delta)
        revised = self._issue(snapshot, tasks)
        del pending[impact["id"]]
        if not pending:
            del self._pending[scope]
        return revised

    def dispatch(self, envelope, task_id, host):
        """Consume an independent, exact grant for one synthetic handoff."""
        scope, snapshot = self._issued(envelope)
        _require(_text(task_id), "invalid task id")
        tasks = _tasks(snapshot)
        work = next((t for t in tasks if t["id"] == task_id), None)
        _require(work is not None, "unknown task")
        for skill, pin in snapshot["pins"].items():
            _require(_bytes(self._pin(skill)) == _bytes(pin), "Skill pin changed")
        if work["skill"] in binding.BROWNFIELD_SKILLS:
            binding.validate_task(work)
        state = self._current(snapshot)
        grant = (envelope.digest, task_id)
        eligible = state.get("eligible")
        _require(type(eligible) is list and list(grant) in eligible and grant not in self._sent,
                 "missing or consumed dispatch grant")
        _require(self._heads.get(scope) is envelope, "superseded plan")
        for impact, blocked in self._pending.get(scope, {}).values():
            _require(task_id not in _affected(tasks, impact["object"], blocked),
                     "work suspended by impact")
        self._sent.add(grant)
        return host({"work": work})
