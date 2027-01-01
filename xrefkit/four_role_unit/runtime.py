"""Synchronous UNIT side. A durable reservation precedes each external effect."""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

from .contract import (
    Artifact, Authority, Control, Host, Notice, Plan, Receipt, Start, Target, fingerprint,
)
from .control import (
    Stop, advance, new_round, public_outputs, require, validate_receipt,
)


def key(target: Target):
    return fingerprint([target.project, target.plan, target.unit])


def token():
    return uuid4().hex


def hold(state, reason, condition="resolve the cause and authorize recovery"):
    if state.get("terminal"):
        condition = "resolve findings under an authorized plan change; preserve consumed limits"
        if reason == "repair exhausted":
            condition = "human decision; additional correction requires a separately approved UNIT ID"
    state["state"] = "held"
    latest = state["rounds"][-1]
    state["hold"] = {"id": token(), "reason": reason, "condition": condition,
                     "submitted": len(state["rounds"]), "used": state["used"].copy(),
                     "pending": state.get("pending"), "unresolved": state["unresolved"],
                     "target": state["start"]["target"], "launch": state["start"]["launch"]}
    state["hold"]["last_record"] = {"submission": latest["version"],
                                    "records": list(latest["records"])}
    state["events"].append(state["hold"])


def notice(state):
    start = state["start"]
    request = Start.model_validate(start)
    status = state["state"]
    common = dict(target=request.target, launch=request.launch, operation=request.operation,
                  state=status, unresolved=bool(state["unresolved"]))
    if status in ("candidate", "received"):
        current = state["rounds"][-1]
        return Notice(**common, reference=state["candidate"], submission=current["version"],
                      outputs=public_outputs(current), business_result=current["business_result"],
                      evidence_ref=state["evidence"])
    if status in ("held", "invalidated"):
        issue = state["hold"]
        return Notice(**common, reference=issue["id"], reason=issue["reason"],
                      human_detail_ref=issue["id"],
                      decision_by="human", resume_condition=issue["condition"],
                      submission=str(issue["submitted"]) if issue["submitted"] else None)
    return Notice(**common, reference=state.get("pending", {}).get("id", request.launch))


class Unit:
    """One durable journal per database, one logical history per project/plan/UNIT."""

    def __init__(self, path: Path, authority: Authority, host: Host):
        self.path = path
        self.authority = authority
        self.host = host
        with self._transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS units (id TEXT PRIMARY KEY, body TEXT, digest TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS snapshots (id TEXT PRIMARY KEY, body TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS rejected (id TEXT PRIMARY KEY, body TEXT)")

    @contextmanager
    def _transaction(self):
        db = sqlite3.connect(self.path, timeout=10)
        try:
            with db:
                db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            db.close()

    @staticmethod
    def _read(db, uid):
        row = db.execute("SELECT body,digest FROM units WHERE id=?", (uid,)).fetchone()
        if row is None:
            return None
        state = json.loads(row[0])
        require(fingerprint(state) == row[1], "history damaged; restore authoritative records")
        return state

    @staticmethod
    def _save(db, uid, state):
        db.execute("INSERT OR REPLACE INTO units VALUES (?,?,?)",
                   (uid, json.dumps(state, ensure_ascii=False), fingerprint(state)))

    def history(self, target: Target):
        """Restricted IF08 / audit access. Never part of PM progress."""
        with self._transaction() as db:
            return self._read(db, key(target))

    def hold_detail(self, target: Target, reference: str):
        """Restricted IF06 human view, including the last confirmed handoff."""
        with self._transaction() as db:
            item = db.execute("SELECT body FROM rejected WHERE id=?", (reference,)).fetchone()
            if item:
                record = json.loads(item[0])
                require(record["target"] == target.model_dump(), "rejection target mismatch")
                return record
        s = self.history(target)
        require(s, "missing UNIT history")
        issue = next((event for event in s["events"] if event.get("id") == reference
                      and "condition" in event), None)
        require(issue and issue["target"] == target.model_dump(), "unknown hold for target")
        rounds = s["rounds"][:issue["submitted"]]
        current = rounds[-1]
        return {"target": target.model_dump(), "hold": issue,
                "outstanding": [{"submission": r["version"], "finding": item}
                                for r in rounds for k, item in r.get("findings", {}).items()
                                if k in issue["unresolved"]],
                "submission": current["version"], "inventory": current.get("inventory"),
                "findings": current.get("findings", {}), "classification": current.get("classification"),
                "orders": [r["order"] for r in rounds if r["order"]],
                "last_record": issue.get("last_record"), "approval": target.approval}

    def evidence(self, ref: str):
        with self._transaction() as db:
            item = db.execute("SELECT body FROM snapshots WHERE id=?", (ref,)).fetchone()
            require(item and fingerprint(json.loads(item[0])) == ref, "unavailable evidence")
            return json.loads(item[0])

    def _approved(self, req):
        approved = self.authority.resolve(req.target)
        plan = Plan.model_validate_json(approved.model_dump_json(warnings=False))
        require(plan.target == req.target and fingerprint(plan) == req.plan_digest,
                "approval reference or contract mismatch")
        require(plan.inputs == req.inputs, "input set, version or fingerprint mismatch")
        require(self.authority.permits(req.model_copy(deep=True)) is True, "invalid start authority or proof")
        return plan

    def start(self, request: Start) -> Notice:
        req = Start.model_validate_json(request.model_dump_json())
        require(isinstance(request, Start) and request == req, "invalid start request")
        uid = key(req.target)
        with self._transaction() as db:
            s = self._read(db, uid)
            try:
                p = self._approved(req)
            except (ValueError, LookupError, Stop, RuntimeError, OSError, AttributeError) as exc:
                # A rejected request cannot change a valid running UNIT or expose
                # confidential criteria in a public Pydantic error.
                ref = fingerprint([req.target.model_dump(), fingerprint(req), str(exc)])
                detail = {"target": req.target.model_dump(), "reason": str(exc), "step": "T00"}
                db.execute("INSERT OR IGNORE INTO rejected VALUES (?,?)",
                           (ref, json.dumps(detail, ensure_ascii=False)))
                return Notice(target=req.target, launch=req.launch, operation=req.operation,
                              state="held", reference=ref, reason="T01: admission blocked",
                              human_detail_ref=ref,
                              decision_by="plan author and human",
                              resume_condition="valid approval, matching inputs and start proof")
            if s is None and req.continuation:
                return Notice(target=req.target, launch=req.launch, operation=req.operation,
                              state="held", reference=fingerprint(req), reason="missing prior history",
                              decision_by="human", resume_condition="restore committed history")
            if s is None:
                s = {"used": {"supplement": 0, "repair": 0}, "rounds": [], "events": [],
                     "operations": {}, "unresolved": [], "state": "waiting"}
            if req.operation in s["operations"]:
                if s["operations"][req.operation] != fingerprint(req):
                    raise Stop("operation ID conflict")
                if s["start"]["operation"] != req.operation:
                    return notice(s)
            elif "start" in s:
                prior = Start.model_validate(s["start"])
                if req.plan_digest == prior.plan_digest:
                    require(req.continuation == prior.continuation and req.resource == prior.resource,
                            "conflicting continuation or resource")
                    s["operations"][req.operation] = fingerprint(req)
                    self._save(db, uid, s)
                    return notice(s)
                require(s["state"] == "invalidated" and req.continuation == s["hold"]["id"]
                        and req.target.revision != prior.target.revision
                        and req.launch != prior.launch and "pending" not in s,
                        "revision requires explicit invalidation and continuity")
                s["events"].append({"previous": s["start"], "prior_hold": s["hold"],
                                    "prior_candidate": s.pop("candidate", None)})
                s["unresolved"] = []
                s["terminal"] = False
            if "start" not in s or s["start"]["operation"] != req.operation:
                s["start"] = req.model_dump(mode="json")
                s["events"].append({"accepted": fingerprint(req), "launch": req.launch,
                                    "plan": req.plan_digest, "approval": req.target.approval})
                s["operations"][req.operation] = fingerprint(req)
                s["state"] = "waiting"
                new_round(p, s)
                self._save(db, uid, s)
        return self._drive(req)

    def control(self, request: Control) -> Notice:
        request = Control.model_validate_json(request.model_dump_json())
        uid = key(request.target)
        with self._transaction() as db:
            s = self._read(db, uid)
            require(s and s["start"]["target"] == request.target.model_dump()
                    and request.launch == s["start"]["launch"], "stale operation")
            if request.operation in s["operations"]:
                require(s["operations"][request.operation] == fingerprint(request), "operation conflict")
                return notice(s)
            require(self.authority.permits(request) is True, "unauthorized control")
            action = request.action
            if action == "receive":
                require(s["state"] == "candidate" and request.subject == s["candidate"],
                        "no matching candidate")
                self._approved(Start.model_validate(s["start"]))
                s["state"] = "received"
            elif action == "resume":
                require(s["state"] == "held" and request.subject == s["hold"]["id"],
                        "wrong hold")
                require(not s["unresolved"] and not s.get("terminal"), "plan decision required")
                self._approved(Start.model_validate(s["start"]))
                s["state"] = "waiting"
            elif action == "invalidate":
                require(request.subject == notice(s).reference, "stale invalidation")
                hold(s, "invalidated by approved change", "authorized replacement revision")
                s["state"] = "invalidated"
            else:
                require(s["state"] in ("waiting", "candidate") and
                        request.subject == notice(s).reference, "wrong hold target")
                hold(s, "external hold")
            s["operations"][request.operation] = fingerprint(request)
            s["events"].append(request.model_dump(mode="json"))
            self._save(db, uid, s)
            reply = notice(s)
        return self._drive(Start.model_validate(s["start"])) if action == "resume" else reply

    def _inspect(self, task_id, records):
        expected = {k: Artifact.model_validate({field: item[field] for field in Artifact.model_fields})
                    for k, item in records.items()}
        actual = self.host.inspect(task_id, expected.copy())
        require(actual == expected, "artifact unavailable, substituted or wrong version")
        return {"inventory_for": task_id, "fingerprints": {k: a.digest for k, a in actual.items()}}

    def _drive(self, req):
        uid = key(req.target)
        while True:
            with self._transaction() as db:
                s = self._read(db, uid)
                if s["state"] != "waiting" or s["start"] != req.model_dump(mode="json"):
                    return notice(s)
                try:
                    plan = self._approved(req)
                    task = advance(plan, s)
                    if s["state"] == "candidate":
                        # Bind the candidate to the current observed inventory, even
                        # if the last reviewer could only see a subset of it.
                        items = s["rounds"][-1]["outputs"]
                        s["events"].append(self._inspect(s["candidate"], items))
                        snap = {"start": s["start"], "rounds": s["rounds"], "used": s["used"],
                                "events": s["events"], "candidate": s["candidate"]}
                        s["evidence"] = fingerprint(snap)
                        db.execute("INSERT INTO snapshots VALUES (?,?)",
                                   (s["evidence"], json.dumps(snap, ensure_ascii=False)))
                        self._save(db, uid, s)
                        return notice(s)
                    if task is None:
                        self._save(db, uid, s)
                        continue
                    recover = "pending" in s
                    if recover:
                        require(s["pending"] == task.model_dump(mode="json"), "dispatch history mismatch")
                    else:
                        s["pending"] = task.model_dump(mode="json")
                        s["events"].append({"requested": task.id, "role": task.role,
                                            "expected_delivery": fingerprint(task),
                                            "axis": task.axis, "submission": task.submission})
                    self._save(db, uid, s)
                except (Stop, RuntimeError, ValueError, LookupError, OSError, AttributeError) as exc:
                    s["terminal"] = isinstance(exc, Stop)
                    s.pop("candidate", None)
                    hold(s, str(exc) if isinstance(exc, Stop) else "approval or evidence unavailable")
                    self._save(db, uid, s)
                    return notice(s)
            # A crash after reservation cannot authorize another execution.
            error = None
            observed = None
            inventory = []
            dispatched = recover
            try:
                fields = ("inputs", "previous") if task.role == "Executor" else ("inputs", "outputs")
                for field in fields:
                    records = task.payload.get(field)
                    if records:
                        inventory.append(self._inspect(task.id, records))
                if recover:
                    observed = self.host.lookup(task.id)
                else:
                    copy = task.model_copy(deep=True)
                    require(self.host.prepare(copy) == task.assignment and copy == task,
                            "environment or assignment mismatch")
                    dispatched = True
                    observed = self.host.execute(copy)
                if observed is not None:
                    observed = Receipt.model_validate_json(observed.model_dump_json(warnings=False))
                    validate_receipt(task, observed, [])
                    if task.role == "Executor":
                        if task.payload["order"]:
                            require(self.host.allowed_delta(
                                task.id, deepcopy(task.payload["order"]), observed.result.model_copy(deep=True)
                            ) is True, "actual edits exceed authorized order")
                        records = observed.result.model_dump(mode="json")["outputs"]
                        inventory.append(self._inspect(task.id, records))
            except (Stop, RuntimeError, ValueError, LookupError, OSError, AttributeError) as exc:
                error = str(exc) if isinstance(exc, (Stop, OSError)) else type(exc).__name__
            with self._transaction() as db:
                s = self._read(db, uid)
                if s.get("pending", {}).get("id") != task.id or s["state"] != "waiting":
                    return notice(s)
                s["events"].extend(inventory)
                if error:
                    s["events"].append({"task": task.id, "failure": error, "recovery": recover})
                    if not dispatched:
                        del s["pending"]
                    if isinstance(observed, Receipt):
                        s["events"].append({"refused": observed.model_dump(mode="json", warnings=False)})
                    hold(s, error, "restore the recorded outcome or determine the last safe operation"
                         if dispatched else "restore approved resources before dispatch")
                elif observed is None:
                    return notice(s)
                else:
                    s["rounds"][-1]["records"][task.id] = observed.model_dump_json()
                    s["events"].append({"recorded": task.id, "observed": fingerprint(observed)})
                    del s["pending"]
                self._save(db, uid, s)
                if error:
                    return notice(s)
