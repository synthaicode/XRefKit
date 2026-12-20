"""Local single-host execution ledger. All port dispatch follows committed intent."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager
from copy import deepcopy
from pathlib import Path

from .policy import evaluate, configured, held, quantity


OPEN_CALLS = {"reserved", "running", "unknown", "stop_requested", "metering"}
TERMINAL_OUTCOMES = {"success", "failure", "failed", "blocked", "interrupted", "stopped",
                     "cancelled", "canceled", "incomplete"}


def matches_call(call, reply):
    """Check every supplied identity before consuming an adapter response."""
    if not isinstance(reply, dict):
        return False
    pm = reply.get("pm_result")
    if pm is not None and (not isinstance(pm, dict)
                           or pm.get("dispatch_id", call["key"][1]) != call["key"][1]):
        return False
    return all(
        name not in reply or reply[name] == call[name]
        for name in ("call_id", "attempt_id", "generation", "external_id", "physical_attempt_id")
        if name in call
    )


def encode(value):
    return json.dumps(value, separators=(",", ":"), sort_keys=True, allow_nan=False)


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def select(data, fields):
    return {k: deepcopy(data[k]) for k in fields.split() if k in data}


def gaps(numbers):
    previous = 0
    for n in sorted(set(numbers)):
        if n > previous + 1:
            yield [previous + 1, n - 1]
        previous = n


class State:
    """Short-lived transaction view. Keep entity order and flush changed rows only."""

    def __init__(self, db):
        self.db = db
        self.original = {}
        self.data = {}
        for kind, key, body in db.execute("SELECT kind,id,body FROM entity ORDER BY rowid"):
            self.original[kind, key] = body
            self.data.setdefault(kind, {})[key] = json.loads(body)
        self.jobs = self.bucket("execution")
        self.calls = self.bucket("call")
        self.incidents = self.bucket("incident")
        self.health = self.bucket("system").setdefault("health", dict(
            watermark=0, last_good=None, blind_intervals=[]))

    def bucket(self, kind):
        return self.data.setdefault(kind, {})

    def flush(self):
        for kind, items in self.data.items():
            for key, value in items.items():
                body = encode(value)
                if body != self.original.get((kind, key)):
                    self.db.execute("INSERT INTO entity VALUES(?,?,?) ON CONFLICT(kind,id) "
                                    "DO UPDATE SET body=excluded.body", (kind, key, body))

    def log(self, key, kind, now, payload, **meta):
        event = dict(kind=kind, received_at=now, payload=payload, **meta)
        self.db.execute("INSERT INTO journal(scope,body) VALUES(?,?)", (encode(key), encode(event)))

    def related(self, job):
        return [c for c in self.calls.values() if c["key"] == job["key"]]

    def owns_external_id(self, call):
        """Fail closed for ambiguous bindings in an older snapshot."""
        external = call.get("external_id")
        return bool(external) and not any(
            other is not call and other.get("external_id") == external
            for other in self.calls.values()
        )


class Ledger:
    """Persistence and execution API. Each operation owns a separate connection."""

    def __init__(self, db, *, clock=time.time, ids=None, policy=None, ports=None):
        self.path = Path(db)
        self.clock = clock
        self.ids = ids or (lambda kind: kind + uuid.uuid4().hex)
        self.policy = deepcopy(policy or {})
        self.ports = dict(ports or {})
        self._inputs = {}
        self.closed = False
        with closing(sqlite3.connect(self.path)) as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS entity(
                    kind TEXT, id TEXT, body TEXT NOT NULL, PRIMARY KEY(kind,id));
                CREATE TABLE IF NOT EXISTS journal(
                    seq INTEGER PRIMARY KEY, scope TEXT NOT NULL, body TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS by_scope ON journal(scope,seq);
            """)

    def close(self):
        """Refuse new operations on this handle."""
        self.closed = True
        self._inputs.clear()

    @staticmethod
    def restore(source, destination):
        """Copy a verified SQLite snapshot to a new path. Never replace live state."""
        with closing(sqlite3.connect(Path(source).resolve().as_uri() + "?mode=ro", uri=True)) as src:
            if src.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                raise ValueError("invalid snapshot")
            src.execute("SELECT kind,id,body FROM entity LIMIT 0")
            Path(destination).touch(exist_ok=False)
            with closing(sqlite3.connect(destination)) as dst:
                src.backup(dst)

    def backup(self, destination):
        """Use the online backup API for a consistent point-in-time copy."""
        self.restore(self.path, destination)

    @contextmanager
    def transaction(self, group=None):
        if self.closed:
            raise RuntimeError("closed ledger")
        with closing(sqlite3.connect(self.path, timeout=15)) as db, db:
            db.execute("BEGIN IMMEDIATE" if group else "BEGIN")
            state = State(db)
            yield state
            if group:
                state.flush()
                if "before_commit" in self.ports:
                    self.ports["before_commit"](group)

    def _health(self):
        try:
            report = deepcopy(self.ports["health"]())
            if (isinstance(report, dict) and isinstance(report.get("capabilities"), dict)
                    and isinstance(report.get("down"), list)):
                return dict(report, principal=self._actor())
        except (KeyError, OSError, TypeError):
            pass
        return {"down": ["health"], "capabilities": {}}

    def _actor(self):
        return self.ports.get("principal", lambda: None)()

    def events(self, key):
        """Read committed events in local receive order."""
        with self.transaction() as s:
            return [json.loads(body) | {"ledger_seq": n} for n, body in s.db.execute(
                "SELECT seq,body FROM journal WHERE scope=? ORDER BY seq", (encode(key),))]

    def get_status(self, key):
        """Lookup is always independent of admission and retry budgets."""
        with self.transaction() as s:
            j = s.jobs.get(encode(key))
            if not j:
                return {"status": "absent"}
            reply = self._status(j)
            # PM recovery polls unknown outcomes. Keep the actual running lease
            # in the ledger and return it directly to the original starter.
            if reply["status"] == "running" and j.get("pm_dispatch"):
                reply["status"] = "unknown"
            return reply

    @staticmethod
    def _status(j):
        reply = select(j, "status execution_id generation expires_at result reasons pm_result "
                       "external_id physical_attempt_id")
        if j["status"] == "completed" and isinstance(j.get("pm_result"), dict):
            reply["status"] = {"done": "succeeded", "blocked": "blocked"}.get(
                j["pm_result"].get("status"), "held")
        if j["holds"]:
            reply["reasons"] = sorted(set(j["holds"]))
        return reply

    def submit(self, request):
        """Bind a case-local dispatch to immutable inputs before consulting readers."""
        if self._actor() not in ("controller", "pm"):
            return held("authority")
        req = select(request, "case_id work_id dispatch_id plan_rev input_rev rules_rev objective "
                     "criteria route required declared knowledge deadline thread turn owner independent runner")
        req.setdefault("knowledge", {})
        req.setdefault("route", "unobserved")
        if not isinstance(req["knowledge"], dict) or not all(req.get(k) for k in ("case_id", "work_id", "dispatch_id", "plan_rev",
                                        "input_rev", "rules_rev", "objective", "criteria")):
            return held("request")
        key = [req["case_id"], req["dispatch_id"]]
        now = self.clock()
        try:
            with self.transaction("submit") as s:
                old = s.jobs.get(encode(key))
                if old:
                    if old["binding"] != digest(req):
                        s.log(key, "denied", now, held("dispatch_conflict"))
                        return held("dispatch_conflict")
                    return self._status(old)
                knowledge = req.get("knowledge") or {}
                holds = []
                if not configured(self.policy):
                    holds.append("configuration")
                if not knowledge.get("excluded") and not (knowledge.get("keys") and knowledge.get("scope")):
                    holds.append("knowledge")
                if "blind" in s.health:
                    holds.append("blind")
                pending = bool(knowledge.get("scope"))
                if pending:
                    holds.append("validating")
                j = dict(key=key, request=req, binding=digest(req), execution_id=self.ids("execution"),
                         pm_dispatch=bool(req.get("runner") == "pm" or
                                          (request.get("plan_hash") and request.get("input_hash"))),
                         generation="g1", status="held" if holds else "pending", holds=holds,
                         created=now, omitted=[], artifacts={}, replacement_evidence={},
                         remaining_stages=[], streams=deepcopy(s.bucket("probes").get(key[1], {})),
                         usage={}, progress={}, exclusions=[])
                s.jobs[encode(key)] = j
                s.log(key, "submitted", now, self._status(j))
        except (OSError, sqlite3.Error):
            self._fallback(key, now)
            raise
        if pending and holds == ["validating"]:
            self._validate(key, "submit")
        return self.get_status(key)

    @staticmethod
    def _totals(limits, calls, jobs):
        totals = {}
        for unit, limit in limits.items():
            used = sum(j["usage"].get(unit, 0) for j in jobs)
            reserved = 0
            unknown = any(j["request"]["route"] == "unobserved" and unit not in j["usage"]
                          for j in jobs)
            for c in calls:
                usage = c.get("result", {}).get("usage", {})
                if unit in usage:
                    used += usage[unit]
                elif c["status"] != "unsent":
                    reserved += c["quote"].get(unit, 0)
            totals[unit] = dict(used=None if unknown else used, reserved=reserved,
                                remaining=None if unknown else limit - used - reserved, limit=limit)
        return totals

    def _overview(self, s, case, now):
        jobs = [j for j in s.jobs.values() if j["key"][0] == case]
        calls = [c for c in s.calls.values() if c["key"][0] == case]
        works = {}
        for j in jobs:
            wid = j["request"]["work_id"]
            if wid in works:
                continue
            history = [x for x in jobs if x["request"]["work_id"] == wid]
            j = history[-1]
            rows = [c for c in calls if c["work_id"] == wid]
            active = 0
            attempts = {}
            for c in rows:
                if "started" not in c or c["status"] == "unsent":
                    continue
                active += max(0, c.get("ended", now) - c["started"])
                a = attempts.setdefault(c["attempt_id"], select(c, "attempt_id hypothesis delta"))
                if "result" in c:
                    a.update(result=c["result"]["outcome"], evidence_refs=c["result"].get("evidence_refs", []))
            holes = [gap for x in history for stream in x["streams"].values() for gap in gaps(stream)]
            holds = sorted({reason for x in history for reason in x["holds"]})
            w = select(j, "status generation execution_id reasons validity pins investigate omitted artifacts "
                       "replacement_evidence remaining_stages exclusions next_action progress_at")
            w.update(route=j["request"]["route"], coverage=j.get("coverage", "unknown"),
                     objective=j["request"]["objective"], held=bool(holds), holds=holds,
                     calls=rows, attempts=list(attempts.values()), active_seconds=active,
                     warning=j.get("warning", False), gaps=holes, complete=not holes,
                     unresolved=any(c["status"] in ("unknown", "stop_requested") for c in rows),
                     attempt_limit=self.policy.get("attempts"),
                     totals=self._totals(self.policy.get("work", {}), rows, history))
            self._collection_view(s, j, w)
            works[wid] = w
        return dict(works=works, totals=self._totals(self.policy.get("case", {}), calls, jobs),
                    health=s.health, incidents=[i for i in s.incidents.values() if i["scope"][0] == case],
                    searchable=[], affected=sorted({j["request"]["work_id"] for j in jobs if j.get("affected")}))

    def get_overview(self, case_id):
        """Project case totals and work histories from one consistent read."""
        with self.transaction() as s:
            return self._overview(s, case_id, self.clock())

    def _decision(self, s, j, now, health, call=None):
        view = self._overview(s, j["key"][0], now)
        req = j["request"]
        d = evaluate(view, req, self.policy, now, health.get("capabilities", {}), call)
        errors = set(d["blockers"])
        if health.get("down") != []:
            errors.add("health")
        if not callable(self._starter(j)) or health.get("principal") not in ("controller", "pm"):
            errors.add("authority")
        if req.get("knowledge", {}).get("scope") and not callable(
                getattr(self.ports.get("reader"), "check_knowledge_validity", None)):
            errors.add("reader")
        if call and (call.get("expected") or req["knowledge"].get("evidence")) and (
                not callable(self.ports.get("evidence")) or not all(
                    callable(getattr(self.ports.get("core"), name, None))
                    for name in ("record_discovery", "get_discovery"))):
            errors.add("collection")
        current = view["works"][req["work_id"]]
        if j["generation"] != current["generation"] or j["execution_id"] != current["execution_id"]:
            errors.add("generation")
        if any(t["remaining"] is not None and t["remaining"] < 0
               for level in (view, current) for t in level["totals"].values()):
            errors.add("budget_exceeded")
        if errors:
            d.update(held(*errors))
        return d

    def _starter(self, j):
        if j["request"].get("runner") == "pm":
            return self.ports.get("pm_runner")
        return getattr(self.ports.get("executor"), "start", None)

    def run_pm(self, request: dict, call: dict) -> dict:
        """Run an explicitly configured pm_runner(call, permit) through normal admission.

        The trusted runner supplies outcome, usage, evidence and a final pm_result.
        It owns physical execution. No shell or implicit model fallback is used.
        """
        if not callable(self.ports.get("pm_runner")):
            return held("runner")
        saved = self.submit(dict(request, runner="pm"))
        if saved["status"] not in ("running", "unknown", "stop_requested", "pending"):
            return saved
        key = [request["case_id"], request["dispatch_id"]]
        if saved["status"] != "pending":
            return self.reconcile(key)
        permit = self.reserve(key, call)
        if permit["status"] != "allowed":
            return permit
        return self.start(call["call_id"], permit["generation"])

    def reserve(self, key, call):
        """Atomically charge both scopes and issue a single-use permit."""
        if self._actor() not in ("controller", "pm"):
            return held("authority")
        now, health = self.clock(), self._health()
        with self.transaction("reserve") as s:
            j = s.jobs.get(encode(key))
            if not j or not all(call.get(k) for k in ("call_id", "attempt_id", "stage")):
                return held("request")
            cid = call["call_id"]
            if cid in s.calls:
                return held("call_conflict")
            physical = select(call, "call_id attempt_id stage hypothesis delta expected scope quote model external_id request_id")
            physical.setdefault("external_id", cid)
            external = physical["external_id"]
            if (not isinstance(external, str) or not external.strip()
                    or any(c.get("external_id") == external for c in s.calls.values())):
                s.log(key, "denied", now, held("external_id_conflict"))
                return held("external_id_conflict")
            if any(c["key"][0] == key[0] and c["work_id"] == j["request"]["work_id"]
                   and c["status"] in OPEN_CALLS for c in s.calls.values()):
                return held("reconciliation")
            scope = self._scope(j, physical)
            decision = self._decision(s, j, now, health, physical)
            if decision["status"] != "allowed":
                j["reasons"] = decision["reasons"]
                s.log(key, "denied", now, decision)
                return decision
            permit = dict(status="allowed", generation=j["generation"], call_id=cid,
                          expires_at=decision["next_at"], **scope)
            permit.update(select(j["request"], "thread turn owner independent required"))
            if scope:
                j["analysis"] = dict(generation=j["generation"], call_id=cid,
                                     required=scope["investigate"])
                j.update(omitted=scope["reuse"], remaining_stages=["review", "test", "approval"])
                j["replacement_evidence"] = {k: j["validity"]["evidence"][k] for k in j["omitted"]}
                j["artifacts"].update(j["replacement_evidence"])
                if not scope["investigate"]:
                    s.log(key, "omitted", now, permit)
                    return permit
            s.calls[cid] = dict(physical, key=key, binding=digest(call), status="reserved",
                                principal=health["principal"],
                                permit=permit, work_id=j["request"]["work_id"], reserved_at=now,
                                generation=j["generation"], lookups=0)
            if "text" in call:
                self._inputs[cid] = call["text"]
                s.calls[cid]["needs_text"] = True
            j.update(status="reserved", expires_at=permit["expires_at"])
            for field in ("result", "pm_result", "external_id", "physical_attempt_id"):
                j.pop(field, None)
            s.log(key, "reserved", now, dict(permit, case=physical["quote"], work=physical["quote"],
                                              capabilities=health["capabilities"]))
            return permit

    def _release(self, s, c, reasons):
        j = s.jobs[encode(c["key"])]
        c["status"] = "unsent"
        if j["status"] in ("reserved", "unknown"):
            j["status"] = "held" if j["holds"] else "pending"
        reply = held(*(reasons or ["unsent"])) | {"settlement": "unsent"}
        s.log(c["key"], "unsent", self.clock(), dict(reply, call_id=c["call_id"]))
        return reply

    def start(self, call_id, generation):
        """Fence competing starters by committing unknown before adapter entry."""
        if self._actor() not in ("controller", "pm"):
            return held("authority")
        with self.transaction() as s:
            c = s.calls.get(call_id)
            if not c or c["status"] != "reserved" or generation != c["generation"]:
                return held("permit")
            key = c["key"]
        self._validate(key, "start")
        health, now = self._health(), self.clock()
        with self.transaction("send") as s:
            c, j = s.calls[call_id], s.jobs[encode(key)]
            if c["status"] != "reserved" or generation != j["generation"]:
                return held("generation")
            if not s.owns_external_id(c):
                return held("external_id_conflict")
            if c.get("needs_text") and call_id not in self._inputs:
                return held("input_required")
            d = self._decision(s, j, now, health)
            if d["status"] != "allowed" or now >= c["permit"]["expires_at"]:
                return self._release(s, c, d["blockers"] or ["expired"])
            c.update(status="unknown", started=now)
            j.update(status="unknown", progress_at=j.get("progress_at", now),
                     lease_end=min(now + self.policy["lease"], j["request"].get("deadline", float("inf"))))
            s.log(key, "send_intent", now, select(c, "call_id generation external_id permit"))
            physical = select(c, "call_id attempt_id stage hypothesis delta expected scope quote model external_id request_id")
        if c.get("needs_text"):
            physical["text"] = self._inputs.pop(call_id)
        try:
            reply = self._starter(j)(physical, deepcopy(c["permit"]))
        except OSError:
            return {"status": "unknown"}
        if not isinstance(reply, dict):
            return {"status": "unknown"}
        with self.transaction("started") as s:
            c, j = s.calls[call_id], s.jobs[encode(key)]
            if c["status"] != "unknown":
                return self._status(j)
            if not matches_call(c, reply):
                return held("identity")
            if reply.get("settlement") == "unsent":
                return self._release(s, c, reply.get("reasons"))
            c.update(select(reply, "physical_attempt_id"))
            j.update(select(c, "external_id physical_attempt_id"))
            if reply.get("status") == "running":
                c["status"] = j["status"] = "running"
            s.log(key, "adapter", self.clock(), select(c, "call_id status external_id physical_attempt_id"))
        if isinstance(reply.get("usage"), dict) or "pm_result" in reply or "outcome" in reply:
            status = reply.get("status")
            if status is None and isinstance(reply.get("pm_result"), dict):
                status = reply["pm_result"].get("status")
            outcome = "success" if status in ("done", "success", "completed", "succeeded") else status
            return self.record_result(call_id, generation, {"outcome": outcome} | reply)
        return self._status(j)

    @staticmethod
    def _progress(j, evidence, now):
        for name in j["request"]["criteria"]:
            if evidence.get(name) and evidence[name] not in j["progress"].setdefault(name, []):
                j["progress"][name].append(evidence[name])
                j.update(progress_at=now, warning=False)

    def record_result(self, call_id, generation, result):
        """Settle once against the original generation, including after cancellation."""
        actor = self._actor()
        if actor not in ("controller", "pm"):
            return held("authority")
        return self._settle(call_id, generation, result, actor=actor)

    def _settle(self, call_id, generation, result, *, actor=None):
        """Apply a trusted submission or a receipt retrieved from the bound port."""
        now = self.clock()
        with self.transaction("result") as s:
            c = s.calls.get(call_id)
            if not c or generation != c["generation"] or "started" not in c or c["status"] == "unsent":
                return held("generation")
            if actor == "pm" and c.get("principal") != actor:
                return held("authority")
            j = s.jobs[encode(c["key"])]
            if not s.owns_external_id(c) or not matches_call(c, result):
                return held("identity")
            if result.get("status") == "unknown":
                result = dict(result, outcome="unknown")
            usage = result.get("usage")
            if usage is None:
                usage = {}
                result = dict(result, usage=usage)
            if (not isinstance(usage, dict) or not all(map(quantity, usage.values()))
                    or not isinstance(result.get("artifacts", {}), dict)
                    or not isinstance(result.get("outcome"), str) or not result["outcome"]):
                return held("result")
            if "result" in c:
                if digest(result) == c["result_hash"]:
                    return self._status(j)
                # A final outcome may arrive separately from the bill. Preserve
                # every measured unit and reject changes to an established bill.
                saved = c["result"]
                prior = saved.get("usage", {})
                if any(usage.get(k, v) != v for k, v in prior.items()):
                    return held("result_conflict")
                if saved["outcome"] in TERMINAL_OUTCOMES:
                    if (set(c["quote"]) <= prior.keys() or not usage.keys() - prior.keys()
                            or any(result.get(k, v) != v for k, v in saved.items() if k != "usage")):
                        return held("result_conflict")
                    result = saved | result
                else:
                    binding = select(saved, "external_id receipt_id physical_attempt_id")
                    if any(result.get(k, v) != v for k, v in binding.items()):
                        return held("result_conflict")
                    result = binding | result
                usage = prior | usage
                result["usage"] = usage
            if result.get("receipt_id"):
                receipts = s.bucket("billing")
                rid = result["receipt_id"]
                if receipts.setdefault(rid, call_id) != call_id:
                    self._incident(s, j, "billing_conflict", now)
                    return held("billing_conflict")
            data = select(result, "outcome external_id receipt_id usage evidence_refs verified "
                          "artifacts storage_needed pm_result physical_attempt_id")
            c.update(result=data, result_hash=digest(result))
            if data.get("physical_attempt_id"):
                c["physical_attempt_id"] = data["physical_attempt_id"]
            terminal = data["outcome"] in TERMINAL_OUTCOMES
            if terminal:
                c.setdefault("ended", now)
            stopping = c["status"] in ("stop_requested", "stopped")
            if data["outcome"] == "stopped":
                c["status"] = "stopped"
            elif not stopping:
                c["status"] = "completed" if terminal and set(c["quote"]) <= usage.keys() else "unknown"
            if (j["generation"] == generation
                    and j["status"] in ("running", "unknown", "stop_requested", "stopped")
                    and not any(other is not c and other["status"] in OPEN_CALLS
                                for other in s.related(j))):
                j.update(result=data, status=c["status"])
                if not stopping and c["status"] == "completed":
                    self._progress(j, data.get("verified", {}), now)
                    j["artifacts"].update(data.get("artifacts", {}))
                    self._compare(s, j, c, now)
                    if "pm_result" in data:
                        j["pm_result"] = data["pm_result"]
                    if c["stage"] in j["remaining_stages"] and data["outcome"] == "success":
                        j["remaining_stages"].remove(c["stage"])
            s.log(c["key"], "result", now, dict(call_id=call_id, generation=generation, result=data))
            return self._status(j)

    def renew(self, call_id, generation):
        """Extend a running lease only with current health and authority."""
        if self._actor() not in ("controller", "pm"):
            return held("authority")
        now, health = self.clock(), self._health()
        with self.transaction("renew") as s:
            c = s.calls.get(call_id)
            if not c or c["status"] != "running" or c["generation"] != generation:
                return held("generation")
            j = s.jobs[encode(c["key"])]
            d = self._decision(s, j, now, health)
            if d["status"] != "allowed" or now >= c["permit"]["expires_at"]:
                return held(*(d["blockers"] or ["expired"]))
            c["permit"]["expires_at"] = j["expires_at"] = d["next_at"]
            j["lease_end"] = min(now + self.policy["lease"], j["request"].get("deadline", float("inf")))
            s.log(c["key"], "renewed", now, c["permit"])
            return c["permit"]

    def reconcile(self, key):
        """Claim bounded read-only lookups without issuing replacement sends."""
        if self._actor() not in ("controller", "pm", "monitor"):
            return held("authority")
        pending = []
        with self.transaction("reconcile") as s:
            j = s.jobs.get(encode(key))
            if not j:
                return {"status": "absent"}
            if s.health.get("watermark", 0) > s.health.get("blind_mark", 0):
                j["holds"] = [r for r in j["holds"] if r != "blind"]
            adapter = self.ports.get("pm_runner" if j["request"].get("runner") == "pm" else "executor")
            lookup = getattr(adapter, "lookup", None)
            for c in s.related(j):
                if (callable(lookup) and c["status"] in ("running", "unknown", "stop_requested")
                        and s.owns_external_id(c)
                        and c["lookups"] < self.policy.get("retries", 0)):
                    c["lookups"] += 1
                    pending.append(c)
                    s.log(key, "lookup", self.clock(), select(c, "call_id external_id lookups"))
        for c in pending:
            try:
                reply = lookup(c["external_id"])
            except (OSError, AttributeError, KeyError):
                continue
            if not matches_call(c, reply):
                continue
            if "outcome" not in reply and (isinstance(reply.get("usage"), dict)
                                            or reply.get("status") in ("completed", "succeeded", "done")):
                reply = dict(reply, outcome="success" if reply.get("status") in
                             ("completed", "succeeded", "done") else reply.get("status"))
            if "outcome" in reply:
                self._settle(c["call_id"], c["generation"], reply)
            if reply.get("status") == "stopped" or reply.get("outcome") == "stopped":
                with self.transaction("stopped") as s:
                    current = s.calls[c["call_id"]]
                    # A delayed lookup must not overwrite a newer stage's result.
                    if current["status"] not in ("running", "unknown", "stop_requested", "stopped"):
                        continue
                    current["status"] = "stopped"
                    current.setdefault("ended", self.clock())
                    j = s.jobs[encode(key)]
                    if (j["generation"] == c["generation"]
                            and j["status"] in ("running", "unknown", "stop_requested")
                            and not any(other is not current and other["status"] in OPEN_CALLS
                                        for other in s.related(j))):
                        j["status"] = "stopped"
                    s.log(key, "stopped", self.clock(), select(reply, "external_id evidence_refs"))
        return self.get_status(key)
