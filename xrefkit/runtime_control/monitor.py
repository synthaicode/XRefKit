"""Lease supervision, fixed-format incident outbox and human decisions."""

from __future__ import annotations

import sqlite3

from .ledger import encode, select
from .policy import held, configured


class Monitor:
    """Operations shared by the host controller and independently scheduled monitor."""

    def _fallback(self, key, now):
        message = dict(incident_id=self.ids("incident"), scope=key, first_at=now,
                       channel="alternate", recipient=self.policy.get("delegate"), reason="db")
        if "fallback" in self.ports:
            self.ports["fallback"].append(message)
        if "notify" in self.ports:
            self.ports["notify"](dict(message))

    def _incident(self, s, j, rule, now, refs=None, *, block=True, iid=None):
        if block and rule not in j["holds"]:
            j["holds"].append(rule)
        for i in s.incidents.values():
            if i["scope"] == j["key"] and i["rule"] == rule and not i.get("closed"):
                return i
        p = self.policy
        iid = iid or self.ids("incident")
        item = dict(incident_id=iid, scope=j["key"], owner=p.get("owner"), version=1,
                    receipt_deadline=now + p.get("delegate_at", 0),
                    first_at=now, decide_at=now + p.get("decide_at", 0), reasons=[rule],
                    rule=rule, evidence_refs=refs or [], acknowledged=False, sent=[],
                    resume_conditions=["resolution", "settlement", "admission"],
                    generation=j["generation"])
        s.incidents[iid] = item
        s.log(j["key"], "incident", now, item)
        return item

    def _notify(self):
        now, p = self.clock(), self.policy
        messages = []
        if not configured(p) or "notify" not in self.ports:
            return held("configuration")
        with self.transaction("outbox") as s:
            for i in s.incidents.values():
                if i.get("closed") or i.get("decision_id"):
                    continue
                age = now - i["first_at"]
                deadline = i.setdefault("receipt_deadline", i["first_at"] + p["delegate_at"])
                schedule = []
                if not i["acknowledged"]:
                    if not i.get("delivered") and now < deadline:
                        due = [t for t in [0] + p["retry_at"] if t <= age]
                        schedule.append((str(max(due)), i["owner"], i["rule"]))
                    elif now >= deadline:
                        schedule.append(("delegate", p["delegate"], "unacknowledged"))
                        if not i["sent"]:
                            schedule.append(("initial", i["owner"], i["rule"]))
                if now >= i["decide_at"]:
                    schedule.append(("decision", p["delegate"], "undecided"))
                for slot, recipient, reason in schedule:
                    if slot not in i["sent"]:
                        i["sent"].append(slot)
                        messages.append(dict(i, recipient=recipient, reason=reason, channel="primary"))
        for msg in messages:
            try:
                delivered = self.ports["notify"](msg) is True
            except OSError:
                delivered = False
            with self.transaction("notification") as s:
                if delivered and msg["recipient"] == msg["owner"]:
                    s.incidents[msg["incident_id"]]["delivered"] = True
                s.log(msg["scope"], "notification", now, dict(
                    select(msg, "incident_id recipient reason"), delivered=delivered))

    def _stop(self, s, j, reason, now):
        if reason not in j["holds"]:
            j["holds"].append(reason)
        cancels = []
        j["status"] = "stopped"
        for c in s.related(j):
            if c["status"] == "reserved":
                self._release(s, c, [reason])
            elif c["status"] in ("running", "unknown", "stop_requested"):
                if c["status"] != "stop_requested" and s.owns_external_id(c):
                    port = "pm_runner" if j["request"].get("runner") == "pm" else "executor"
                    cancels.append((port, c["external_id"]))
                c.setdefault("ended", now)
                c["status"] = j["status"] = "stop_requested"
        s.log(j["key"], j["status"], now, dict(reason=reason, targets=cancels))
        return cancels

    def _cancel(self, targets):
        for port, target in targets:
            try:
                self.ports[port].cancel(target)
            except (KeyError, AttributeError, OSError):
                continue

    def stop(self, key, reason):
        """Request cancellation immediately. Confirmation requires reconciliation."""
        actor = self._actor()
        if not actor or actor not in ("controller", "monitor", "pm", self.policy.get("owner")):
            return held("authority")
        with self.transaction("stop") as s:
            j = s.jobs[encode(key)]
            targets = self._stop(s, j, reason, self.clock())
        self._cancel(targets)
        return self.get_status(key)

    def tick(self, component):
        """Run one externally scheduled component cycle without model calls."""
        if component == "updater":
            return self._update()
        if component == "delivery":
            actor = self._actor()
            if not actor or actor not in ("controller", "delivery", self.policy.get("owner")):
                return held("authority")
            self._deliver()
            self._notify()
            return {"status": "processed"}
        if self._actor() != component:
            return held("authority")
        if component not in ("monitor", "controller") or not configured(self.policy):
            return held("configuration")
        try:
            return self._supervise(component)
        except (sqlite3.Error, OSError):
            self._fallback([], self.clock())
            raise

    def _supervise(self, component):
        now, health, p = self.clock(), self._health(), self.policy
        down = health.get("down", ["health"])
        targets = []
        fallback = list(self.ports.get("fallback", []))
        if component == "monitor" and not down:
            probe = self.ids("probe")
            with self.transaction("probe") as s:
                s.log([], "monitor_probe", now, dict(probe_id=probe))
                seq = s.db.execute("SELECT last_insert_rowid()").fetchone()[0]
        with self.transaction(component) as s:
            h = s.health
            if component == "monitor" and not down:
                row = s.db.execute("SELECT body FROM journal WHERE seq=?", (seq,)).fetchone()
                if not row or row[0] != encode(dict(kind="monitor_probe", received_at=now,
                                                   payload=dict(probe_id=probe))):
                    return held("persistence")
                h["probe_id"] = probe
            last = h["last_good"]
            expired = last is not None and now - last >= p["freshness"]
            failure = next((m for m in fallback if m["incident_id"] not in s.incidents), None)
            if expired or failure or down:
                if "blind" not in h:
                    h["blind"] = last if last is not None else now
                    h["blind_mark"] = h["watermark"]
            for j in s.jobs.values():
                if expired or failure:
                    if "blind" not in j["holds"]:
                        j["holds"].append("blind")
                    if failure:
                        if failure["incident_id"] not in s.incidents:
                            self._incident(s, j, "db", failure["first_at"], block=False,
                                           iid=failure["incident_id"])
                    else:
                        self._incident(s, j, down[0] if down else "health", now, block=False)
                    if j["status"] in ("running", "reserved", "unknown"):
                        targets.extend(self._stop(s, j, "blind", now))
                if j["status"] == "running":
                    elapsed = now - j["progress_at"]
                    j["warning"] = elapsed >= p["warning"]
                    if elapsed >= p["stall"] or (component == "controller" and now >= j["lease_end"]):
                        reason = "stall" if elapsed >= p["stall"] else "expired"
                        self._incident(s, j, reason, now)
                        targets.extend(self._stop(s, j, reason, now))
            if component == "monitor" and not down:
                if "blind" in h:
                    h["blind_intervals"].append([h.pop("blind"), now])
                h["last_good"] = now
        self._cancel(targets)
        return {"status": "processed"}

    def acknowledge(self, incident_id):
        """Record personal receipt independently of delivery and disposition."""
        actor = self._actor()
        with self.transaction("acknowledge") as s:
            i = s.incidents.get(incident_id)
            if not i or not actor or actor != i["owner"]:
                return held("authority")
            i["acknowledged"] = True
            s.log(i["scope"], "acknowledged", self.clock(), dict(actor=actor, incident_id=incident_id))
            return {"status": "acknowledged"}

    def decide(self, incident_id, version, action, conditions):
        """Bind the authenticated owner's choice to this incident revision."""
        actor = self._actor()
        with self.transaction("decision") as s:
            i = s.incidents.get(incident_id)
            if (not i or not actor or actor != i["owner"] or version != i["version"]
                    or not i["acknowledged"] or action not in ("resume", "terminate", "replan")
                    or i.get("decision_id")):
                return held("decision")
            i.update(decision_id=self.ids("decision"), action=action, conditions=conditions)
            s.log(i["scope"], "decision", self.clock(), dict(i, actor=actor))
            return select(i, "decision_id action")

    def resume(self, key, decision_id):
        """Recheck authority, knowledge and settlement before rotating generation."""
        if self._actor() not in ("controller", "pm"):
            return held("authority")
        self._validate(key, "resume")
        now, health = self.clock(), self._health()
        with self.transaction("resume") as s:
            j = s.jobs[encode(key)]
            i = next((v for v in s.incidents.values() if v.get("decision_id") == decision_id
                      and v["scope"] == key and v.get("action") == "resume"), None)
            if not i or i.get("closed") or i["generation"] != j["generation"]:
                return held("decision")
            if i["rule"] == "invalidated":
                if not j.get("investigate") or i["conditions"].get("scope") != j["investigate"]:
                    return held("scope")
            elif not i.get("resolved"):
                return held("resolution")
            for c in s.related(j):
                if c["status"] not in ("completed", "unsent", "stopped") or (
                        c["status"] == "stopped" and not set(c["quote"]) <= c.get("result", {}).get("usage", {}).keys()):
                    return held("reconciliation")
            holds = j["holds"]
            j["holds"] = [r for r in holds if r != i["rule"]]
            d = self._decision(s, j, now, health)
            if d["status"] != "allowed":
                j["holds"] = holds
                return d
            i["closed"] = True
            j.update(status="pending", generation="g" + str(int(j["generation"][1:]) + 1),
                     progress_at=now, affected=False)
            for name in ("result", "pm_result", "expires_at"):
                j.pop(name, None)
            s.log(key, "resumed", now, dict(decision_id=decision_id, generation=j["generation"]))
            return self._status(j)


def run_monitor(control, interval, stop_event):
    """Host entrypoint for a separately supervised process with trusted ports."""
    if interval <= 0:
        raise ValueError("positive interval required")
    while not stop_event.is_set():
        control.tick("monitor")
        if stop_event.wait(interval):
            break
