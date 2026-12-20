"""Event ingestion and injected Knowledge ports. No direct administrative transport."""

from __future__ import annotations

import hashlib
from copy import deepcopy

from .ledger import OPEN_CALLS, digest, encode, select
from .policy import budget_errors, configured, held, quantity


class Knowledge:
    """Capture discoveries atomically and project the evidence needed for acceptance."""

    def ingest(self, event):
        """Verify external bindings before committing an immutable source sequence."""
        source, subject, seq = event["source"], event["subject"], event["seq"]
        kind, payload = event["kind"], event["payload"]
        now, actor = self.clock(), self._actor()
        if not actor or not source or not event["event_id"] or not quantity(seq) or not seq:
            return held("event")
        if kind in ("probe", "criterion", "usage", "invalidated", "collection_complete", "violation") and actor not in (
                "controller", "monitor", "adapter"):
            return held("authority")
        eid = encode([source, event["event_id"]])
        with self.transaction() as s:
            candidates = [j["key"] for j in s.jobs.values() if j["key"][1] == subject
                          and event.get("case_id", j["key"][0]) == j["key"][0]]
            if len(candidates) != 1 and kind != "probe":
                return held("subject")
            key = candidates[0] if candidates else []
            old = s.bucket("source").get(eid)
            if old:
                return {"status": "duplicate"} if old == digest(event) else held("event_conflict")
        identity = None
        if kind == "observation":
            try:
                evidence = self.ports["evidence"](payload["evidence_ref"])
                if hashlib.sha256(evidence).hexdigest() != payload["hash"]:
                    return held("hash")
            except (KeyError, OSError, TypeError):
                return held("evidence")
        elif kind == "candidate":
            if actor != "controller" or not self._proposal_valid(payload):
                return held("candidate")
            try:
                identity = self.ports["reader"].resolve_knowledge_identity(
                    {"key": payload["candidate"]["key"].strip()})
            except (AttributeError, KeyError, OSError):
                return held("identity")
        elif kind in ("admin", "managed_write"):
            return held("authority")
        elif kind == "exclude" and (not payload.get("reason") or actor != self.policy.get("owner")):
            return held("exclusion")
        elif kind == "usage" and not all(map(quantity, payload.values())):
            return held("usage")
        targets = []
        response = {"status": "recorded"}
        with self.transaction("incident" if kind == "violation" else kind) as s:
            ids = s.bucket("source")
            if eid in ids:
                return {"status": "duplicate"} if ids[eid] == digest(event) else held("event_conflict")
            j = s.jobs.get(encode(key))
            if kind == "probe":
                s.health["watermark"] = max(s.health["watermark"], payload["watermark"])
                if j:
                    j["streams"].setdefault(source, []).append(seq)
                else:
                    s.bucket("probes").setdefault(subject, {}).setdefault(source, []).append(seq)
            elif j:
                stream = j["streams"].setdefault(source, [])
                if seq in stream:
                    return held("sequence")
                if kind == "observation":
                    c = s.calls.get(payload.get("call_id"))
                    if (not c or c["key"] != key or "started" not in c
                            or payload.get("work_ref") != c["work_id"]
                            or not all(payload.get(k) for k in ("observation_id", "visibility", "type", "summary"))):
                        return held("observation")
                    items = s.bucket("discovery")
                    oid = encode([source, payload["observation_id"]])
                    if oid in items and items[oid]["binding"] != digest(payload):
                        self._incident(s, j, "observation_conflict", now)
                        return held("observation_conflict")
                    items.setdefault(oid, dict(source=source, key=key, seq=seq, created=now,
                                               binding=digest(payload), item=select(payload,
                                               "observation_id call_id work_ref type summary evidence_ref "
                                               "hash visibility xid revision logical_key skill_run "
                                               "conditions related_observation_ids")))
                elif kind == "exclude":
                    j["exclusions"].append(dict(actor=actor, **select(payload, "observation_id reason")))
                elif kind == "usage":
                    for unit, count in payload.items():
                        j["usage"][unit] = j["usage"].get(unit, 0) + count
                elif kind == "criterion" and payload.get("verified") is True:
                    self._progress(j, payload, now)
                elif kind == "collection_complete":
                    j["coverage"] = "empty" if payload.get("count") == 0 else "observed"
                elif kind == "violation":
                    self._incident(s, j, payload["rule"], now, payload.get("evidence_refs"))
                    targets = self._stop(s, j, payload["rule"], now)
                elif kind == "resolved" and actor == "controller":
                    for i in s.incidents.values():
                        if i["scope"] == key and i["rule"] == payload["rule"]:
                            i["resolved"] = True
                elif kind in ("candidate", "host_verification", "review"):
                    response = self._review_event(s, j, kind, payload, actor, identity, now)
                    if response["status"] == "held":
                        return response
                elif kind not in ("heartbeat", "log", "criterion", "invalidated"):
                    return held("event_kind")
                stream.append(seq)
            ids[eid] = digest(event)
            safe = {} if kind in ("log", "heartbeat") else payload
            if kind in ("candidate", "review"):
                safe = select(payload, "receipt_id operation_id request_hash revision gate_id approved")
            s.log(key, kind, now, safe, actor=actor, **select(
                event, "source subject seq event_id cause_id observed_at"))
        self._cancel(targets)
        if kind == "invalidated":
            self._invalidate(payload)
        return response

    def _collection_view(self, s, j, w):
        items = [d for d in s.bucket("discovery").values() if d["key"] == j["key"]]
        receipts = [d["receipt"] for d in items if "receipt" in d]
        pending = [d for d in items if "receipt" not in d]
        missing = set(j["request"]["knowledge"].get("evidence", []))
        missing.difference_update(r["observation_id"] for r in receipts)
        dates = [d["created"] for d in pending]
        for c in s.related(j):
            if c["status"] == "unsent":
                continue
            absent = set(c.get("expected", [])) - {d["receipt"]["observation_id"] for d in items
                      if "receipt" in d and d["item"]["call_id"] == c["call_id"]}
            if absent:
                missing.update(absent)
                dates.append(c["reserved_at"])
        if missing and not dates:
            dates.append(j["created"])
        owner = self.policy.get("owner")
        due = self.policy.get("decide_at", 0)
        excluded = {e["observation_id"] for e in j["exclusions"]}
        unclassified = [dict(owner=owner, due_at=d["created"] + due,
                             observation_id=d["item"]["observation_id"]) for d in items
                        if d["item"]["type"] == "unclassified" and d["item"]["observation_id"] not in excluded]
        review = s.bucket("review").get(j.get("review_key"), {})
        w.update(receipts=receipts, missing=sorted(missing), unclassified=unclassified,
                 oldest_outstanding=min(dates, default=None), pending_delivery=bool(pending),
                 last_collected_seq=max((d["seq"] for d in items if "receipt" in d), default=0),
                 review=dict(owner=owner, due_at=j["created"] + due,
                             **select(review, "xid origins status revision gate_id")),
                 publication=review.get("publication", {}))

    def _deliver(self):
        core = self.ports.get("core")
        if not core:
            return
        with self.transaction() as s:
            pending = [k for k, d in s.bucket("discovery").items() if "receipt" not in d]
        for k in pending:
            now = self.clock()
            with self.transaction("delivery_intent") as s:
                d = s.bucket("discovery")[k]
                if "receipt" in d:
                    continue
                may_send = d.get("lease", -1) <= now
                if may_send:
                    d["lease"] = now + self.policy.get("lease", 0)
                source, item = d["source"], d["item"]
                oid = item["observation_id"]
                s.log(d["key"], "delivery_intent", now, dict(source=source, observation_id=oid))
            # A previous process may have died after Core committed its receipt.
            try:
                receipt = core.get_discovery(source, oid)
                if receipt.get("status") == "absent":
                    if not may_send:
                        continue
                    receipt = core.record_discovery(source, deepcopy(item))
            except (OSError, AttributeError, ValueError):
                continue
            with self.transaction("receipt") as s:
                d = s.bucket("discovery")[k]
                if (receipt.get("source") == source and receipt.get("observation_id") == oid
                        and ("item_digest" not in receipt or receipt["item_digest"] == digest(item))
                        and receipt.get("hash") == item["hash"] and receipt.get("receipt_id")):
                    d["receipt"] = select(receipt, "source observation_id receipt_id hash")
                    s.log(d["key"], "receipt", self.clock(), d["receipt"])
                else:
                    self._incident(s, s.jobs[encode(d["key"])], "receipt_conflict", now)

    @staticmethod
    def _normalize(answer, knowledge):
        full = set(knowledge["scope"])
        reuse = set(answer.get("reuse", []))
        investigate = set(answer.get("investigate", []))
        pins = answer.get("pins", [])
        verdict = answer.get("verdict")
        valid = (verdict in ("reusable", "partial", "indeterminate", "no_match",
                             "reinvestigate", "prohibited")
                 and all(isinstance(answer.get(k), list) and len(set(answer[k])) == len(answer[k])
                         for k in ("reuse", "investigate"))
                 and not reuse & investigate and reuse | investigate == full
                 and len({p.get("xid") for p in pins}) == len(pins)
                 and (not reuse or (answer.get("decision_id") and pins and
                      all(p.get("xid") and p.get("revision") and p.get("manifest") for p in pins)
                      and all(answer.get("evidence", {}).get(k) for k in reuse)))
                 and (verdict != "reusable" or reuse == full)
                 and (verdict != "partial" or (reuse and investigate))
                 and (verdict in ("reusable", "partial") or not reuse))
        if not valid:
            return dict(verdict="indeterminate", reuse=[], investigate=sorted(full),
                        reasons=["contradiction"], pins=[], decision_id=None)
        return select(answer, "decision_id verdict reuse investigate pins reasons evidence")

    def _validate(self, key, phase):
        now = self.clock()
        with self.transaction() as s:
            j = s.jobs[encode(key)]
            req = j["request"]
            k = req["knowledge"]
            if not k.get("scope"):
                return
            previous = j.get("validity")
        query = dict(select(k, "scope keys evidence type manifest links"),
                     input_rev=req["input_rev"], rules_rev=req["rules_rev"], evaluated_at=now)
        if "validity_quote" in k:
            quote = k["validity_quote"]
            health = self._health()
            with self.transaction("reserve") as s:
                j = s.jobs[encode(key)]
                view = self._overview(s, key[0], now)
                errors = budget_errors(view, view["works"][req["work_id"]], quote)
                last = s.health["last_good"]
                if (errors or not configured(self.policy) or health.get("down") != []
                        or health.get("principal") not in ("controller", "pm")
                        or last is None or not 0 <= now - last < self.policy["freshness"]
                        or req["rules_rev"] != self.policy["rules_rev"]
                        or not callable(getattr(self.ports.get("reader"), "check_knowledge_validity", None))
                        or health.get("capabilities", {}).get("tokens") != "strict"):
                    self._incident(s, j, "validity_budget", now)
                    return
                cid = self.ids("validity")
                query["permit"] = dict(status="allowed", call_id=cid, generation=j["generation"],
                                       expires_at=min(now + self.policy["lease"], last + self.policy["freshness"]))
                s.calls[cid] = dict(key=key, work_id=req["work_id"], quote=quote, status="metering",
                                    call_id=cid, reserved_at=now, attempt_id=cid, stage="validity")
                s.log(key, "reserved", now, dict(call_id=cid, case=quote, work=quote))
        answer = None
        try:
            answer = self.ports["reader"].check_knowledge_validity(query)
            validity = self._normalize(answer, k)
        except (AttributeError, OSError, KeyError, TypeError, ValueError):
            validity = dict(verdict="indeterminate", reasons=["communication_failure"],
                            reuse=[], investigate=sorted(k["scope"]), pins=[], decision_id=None)
        with self.transaction("validity") as s:
            j = s.jobs[encode(key)]
            if "validity_quote" in k:
                usage = answer.get("usage") if isinstance(answer, dict) else None
                if isinstance(usage, dict) and quote.keys() <= usage.keys() and all(map(quantity, usage.values())):
                    s.calls[cid].update(status="completed", result=dict(outcome="success", usage=usage))
                    s.log(key, "validity_usage", now, dict(call_id=cid, usage=usage))
            if j.get("validity") != previous and j.get("validity") != validity:
                self._incident(s, j, "validity_race", now)
                return
            if "validating" in j["holds"]:
                j["holds"].remove("validating")
                j["status"] = "pending"
            pins = validity.get("pins", [])
            split = any(r.get("status") in ("unknown", "applied") and r.get("xid") in {p.get("xid") for p in pins}
                        for r in s.bucket("review").values())
            investigate = sorted(k["scope"] if split else validity["investigate"])
            if validity["verdict"] == "prohibited" or "contradiction" in validity.get("reasons", []):
                self._incident(s, j, "validity", now, block=k.get("fallback") is not True)
            review = s.bucket("review").get(j.get("review_key"), {})
            # A planned version transition is independently gated by readback.
            own_transition = (
                review.get("status") in ("applied", "published")
                and previous and validity.get("verdict") == previous.get("verdict") == "reusable"
                and validity.get("evidence") == previous.get("evidence")
                and len(pins) == len(previous.get("pins", [])) == 1
                and pins[0]["xid"] == previous["pins"][0]["xid"] == review["xid"]
                and pins[0]["revision"] == review["revision"]
                and pins[0]["manifest"] == review["proposal"]["candidate"]["manifest"]
                and pins[0].get("dependencies") == previous["pins"][0].get("dependencies"))
            if previous and not own_transition and (select(previous, "pins verdict reuse investigate evidence") !=
                             select(validity, "pins verdict reuse investigate evidence")
                             or (split and j.get("omitted"))):
                j["affected"] = True
                self._incident(s, j, "invalidated", now)
            j.update(validity=validity, pins=pins, investigate=investigate)
            s.log(key, "validity", now, dict(validity, phase=phase, investigate=investigate))

    def _invalidate(self, payload):
        xid, rev = payload["xid"], payload["revision"]
        try:
            parents = self.ports["reader"].dependents(xid, rev)
        except (OSError, KeyError, AttributeError, ValueError):
            parents = None
        with self.transaction() as s:
            keys = [j["key"] for j in s.jobs.values() if any(
                parents is None or p["xid"] in parents or (p["xid"], p["revision"]) == (xid, rev)
                or p.get("dependencies", {}).get(xid) == rev for p in j.get("pins", []))]
        for key in keys:
            self._validate(key, "invalidation")

    def _compare(self, s, j, c, now):
        if c["stage"] != "analysis":
            return
        for unit, expected in j.get("validity", {}).get("evidence", {}).items():
            if unit in c.get("scope", []) and c["result"].get("artifacts", {}).get(unit) != expected:
                self._incident(s, j, "evidence_mismatch", now)

    @staticmethod
    def _analysis_complete(s, j):
        """Only the authorized analysis can supply its investigation outputs."""
        plan = j.get("analysis")
        if not plan:
            # Pre-upgrade snapshots already persisted the authorized scope
            # on the physical permit. Create-only dispatches have no such plan.
            prior = next((c for c in reversed(s.related(j))
                          if c["stage"] == "analysis" and "investigate" in c.get("permit", {})), None)
            if prior is None:
                return True
            plan = dict(call_id=prior["call_id"], generation=prior["generation"],
                        required=prior["permit"]["investigate"])
        if plan["generation"] != j["generation"]:
            return False
        if not plan["required"]:
            return True
        call = s.calls.get(plan["call_id"])
        if (not call or call["key"] != j["key"] or call["generation"] != j["generation"]
                or call["status"] != "completed" or call["stage"] != "analysis"
                or call["result"]["outcome"] != "success"):
            return False
        outputs = call["result"].get("artifacts", {})
        return all(isinstance(outputs.get(unit), str) and outputs[unit].strip()
                   and outputs[unit] == j["artifacts"].get(unit) for unit in plan["required"])

    def _scope(self, j, physical):
        k = j["request"]["knowledge"]
        if physical["stage"] != "analysis" or not k.get("scope"):
            return {}
        scope = k["scope"]
        if (k.get("type") in self.policy.get("omission", []) and
                all(p.get("manifest") == k.get("manifest") for p in j.get("pins", []))):
            scope = j.get("investigate", scope)
        omitted = sorted(set(k["scope"]) - set(scope))
        physical["scope"] = list(scope)
        if omitted:
            prices = k.get("prices", {})
            if (set(physical.get("quote", {})) == {"tokens"} and
                    all(quantity(prices.get(x)) for x in scope)):
                physical["quote"] = {"tokens": sum(prices[x] for x in scope)}
            elif scope:
                physical["quote"] = {}
        return dict(reuse=omitted, investigate=list(scope))

    def check_acceptance(self, key):
        """Return eligibility only. Final artifact acceptance stays with PM."""
        if self._actor() not in ("controller", "pm"):
            return held("authority")
        self._validate(key, "acceptance")
        with self.transaction("acceptance") as s:
            j = s.jobs[encode(key)]
            w = self._overview(s, key[0], self.clock())["works"][j["request"]["work_id"]]
            reasons = set(w["holds"])
            if w["execution_id"] != j["execution_id"]:
                reasons.add("superseded")
            if j.get("result", {}).get("outcome") in ("interrupted", "unknown", "stopped"):
                reasons.add("outcome")
            if (j["status"] != "completed" or w["unresolved"] or w["gaps"]
                    or any(c["status"] in OPEN_CALLS for c in w["calls"])):
                reasons.add("reconciliation")
            if not self._analysis_complete(s, j):
                reasons.add("analysis")
            if w["missing"] or w["pending_delivery"]:
                reasons.add("collection")
            if j["remaining_stages"]:
                reasons.add("stages")
            if j["request"]["knowledge"].get("publication") and w["review"].get("status") != "published":
                reasons.add("publication")
            result = held(*reasons) if reasons else dict(status="eligible", result=j["result"])
            s.log(key, "acceptance", self.clock(), select(result, "status reasons"))
            return result

    @staticmethod
    def _proposal_valid(p):
        candidate = p.get("candidate", {})
        return (all(p.get(k) for k in ("receipt_id", "operation_id", "request_hash"))
                and isinstance(candidate.get("key"), str) and candidate["key"].strip()
                and all(k in candidate for k in ("content", "conditions", "scope", "links", "manifest"))
                and candidate.get("evidence") and digest(candidate) == p["request_hash"])

    def _review_event(self, s, j, kind, payload, actor, identity, now):
        reviews = s.bucket("review")
        ops = s.bucket("operation")
        if kind == "candidate":
            rid = payload["receipt_id"]
            if not any(d["key"] == j["key"] and d.get("receipt", {}).get("receipt_id") == rid
                       for d in s.bucket("discovery").values()):
                return held("receipt")
            candidate = payload["candidate"]
            logical = candidate["key"].strip()
            normalized = digest(dict(candidate, key=logical))
            op = payload["operation_id"]
            if ops.get(op, digest(payload)) != digest(payload):
                return held("operation_conflict")
            ops[op] = digest(payload)
            if identity.get("status") != "absent" and identity.get("catalog") != "local":
                self._incident(s, j, "foreign_catalog", now)
                return held("foreign_catalog")
            for name, review in reviews.items():
                if review["key"] != logical and not (identity.get("xid") and identity["xid"] == review.get("xid")):
                    continue
                if (normalized == review["normalized"] and
                        payload.get("expected_revision") == review["proposal"].get("expected_revision")):
                    if rid not in review["origins"]:
                        review["origins"].append(rid)
                    j["review_key"] = name
                    return {"status": "linked"}
                if review["status"] != "published":
                    s.bucket("competing")[op] = payload
                    self._incident(s, j, "revision_conflict", now)
                    return held("revision_conflict")
            if identity.get("xid") and identity.get("revision") != payload.get("expected_revision"):
                self._incident(s, j, "stale_revision", now)
                return held("stale_revision")
            reviews[op] = dict(key=logical, normalized=normalized, proposal=payload, origins=[rid],
                               generation=j["generation"], xid=identity.get("xid"), status="queued", scope=j["key"])
            j["review_key"] = op
            return {"status": "queued"}
        r = reviews.get(j.get("review_key"))
        if (not r or r["status"] != "prepared" or r["scope"] != j["key"]
                or r.get("generation") != j["generation"]):
            return held("review")
        if (payload.get("gate_id") != r["gate_id"] or payload.get("revision") != r["revision"]
                or payload.get("request_hash") != r["proposal"]["request_hash"]):
            return held("binding")
        if kind == "host_verification":
            if actor != "host":
                return held("authority")
            r["verified"] = payload.get("verified") is True
            return {"status": "recorded"}
        if actor != self.policy.get("owner") or actor == "host":
            return held("authority")
        if payload.get("approved") is False:
            j["next_action"] = "replan"
            r["status"] = "rejected"
            return {"status": "rejected"}
        if (not r.get("verified") or payload.get("host_verified") is not True
                or payload.get("approved") is not True or not self._proposal_valid(payload)
                or not payload.get("review_id") or payload["operation_id"] in ops
                or any(payload.get(k) != r["proposal"].get(k) for k in
                       ("receipt_id", "candidate", "expected_revision"))):
            return held("approval")
        ops[payload["operation_id"]] = digest(payload)
        r.update(approval=payload, status="approved", generation=j["generation"])
        return {"status": "approved"}

    def _save_review(self, name, expected, **changes):
        with self.transaction("publication") as s:
            r = s.bucket("review")[name]
            if r["status"] != expected:
                return False
            r.update(changes)
            s.log(r["scope"], "publication", self.clock(), select(r, "status xid revision gate_id publication"))
            return True

    def _may_write(self, name, status):
        """Re-read the committed intent after any lookup and immediately before a mutation."""
        health = self._health()
        if (health.get("principal") != "updater" or health.get("down") != []
                or not configured(self.policy) or self.policy.get("updates") is not True):
            return False
        with self.transaction() as s:
            live = s.bucket("review")[name]
            job = s.jobs[encode(live["scope"])]
            last = s.health["last_good"]
            return (live["status"] == status and live.get("generation") == job["generation"]
                    and not job["holds"] and job.get("review_key") == name
                    and "blind" not in s.health and last is not None and s.health.get("probe_id")
                    and 0 <= self.clock() - last < self.policy["freshness"])

    def _update(self):
        if self._actor() != "updater" or not self.ports.get("updater"):
            return held("authority")
        enabled = configured(self.policy) and self.policy.get("updates") is True
        with self.transaction() as s:
            entries = list(s.bucket("review").items())
        for name, r in entries:
            # Even a disabled updater must reconcile outstanding operations.
            if not enabled and r["status"] not in ("staging", "reserved", "preparing", "unknown", "applied"):
                continue
            try:
                self._advance_review(name, r)
            except (OSError, AttributeError, KeyError, TypeError, ValueError):
                # The last committed intent determines recovery, never exception text.
                pass
            with self.transaction("review_watch") as s:
                live = s.bucket("review")[name]
                if live["status"] in ("staging", "reserved", "preparing", "unknown", "applied", "conflict", "stale"):
                    now = self.clock()
                    if now >= live.setdefault("due_at", now + self.policy.get("decide_at", 0)):
                        self._incident(s, s.jobs[encode(live["scope"])], "knowledge_reconciliation",
                                       now, [name], block=False)
        return {"status": "processed"} if enabled else held("authority")

    @staticmethod
    def _matches_operation(result, proposal):
        return all(k not in result or result[k] == proposal.get(k)
                   for k in ("operation_id", "request_hash", "xid", "revision") if k in proposal)

    def _prepare_gate(self, name, proposal, *, recovering):
        admin = self.ports["updater"]
        gate = (admin.get_knowledge_operation(proposal["operation_id"]) if recovering
                else {"status": "unexecuted"})
        if not self._matches_operation(gate, proposal):
            return
        if gate.get("status") == "unexecuted":
            if not self._may_write(name, "preparing"):
                return
            gate = admin.prepare_update_gate(proposal)
        elif gate.get("request_hash") != proposal["request_hash"]:
            return
        if (gate.get("status") == "prepared" and gate.get("gate_id")
                and self._matches_operation(gate, proposal)):
            self._save_review(name, "preparing", status="prepared", gate_id=gate["gate_id"])

    def _advance_review(self, name, r):
        admin, reader = self.ports["updater"], self.ports["reader"]
        status = r["status"]
        if status == "preparing":
            proposal = deepcopy(r["proposal"]) | select(r, "operation_id xid revision")
            self._prepare_gate(name, proposal, recovering=True)
            return
        if status in ("queued", "staging", "reserved"):
            proposal = deepcopy(r["proposal"])
            if r["xid"]:
                proposal["xid"] = r["xid"]
            if status == "reserved":
                # A completed reservation is not itself an initial revision.
                # Persist the distinct follow-up operation before issuing it.
                if not self._may_write(name, status):
                    return
                proposal["operation_id"] = self.ids("revision")
                if not self._save_review(name, status, status="staging", revision_op=proposal["operation_id"]):
                    return
            elif status == "queued":
                if not self._may_write(name, status) or not self._save_review(name, status, status="staging"):
                    return
            response = {"status": "unexecuted"}
            if status == "staging":
                proposal["operation_id"] = r.get("revision_op", proposal["operation_id"])
                response = admin.get_knowledge_operation(proposal["operation_id"])
                if (not self._matches_operation(response, proposal)
                        or response.get("status") not in ("staged", "reserved", "unexecuted")
                        or (response["status"] != "unexecuted"
                            and response.get("request_hash") != proposal["request_hash"])):
                    return
            if response.get("status") == "unexecuted":
                if not self._may_write(name, "staging"):
                    return
                response = (admin.stage_knowledge_revision(proposal) if r["xid"]
                            else admin.stage_knowledge(proposal))
            if not self._matches_operation(response, proposal) or response.get("status") == "unknown":
                return
            if not r["xid"]:
                if (response.get("catalog") != "local" or not response.get("xid")
                        or response.get("status") not in (None, "staged", "reserved")):
                    self._save_review(name, "staging", status="conflict")
                    return
                if not response.get("revision"):
                    self._save_review(name, "staging", status="reserved", xid=response["xid"])
                    return
            elif (response.get("status") != "staged" or response.get("xid") != r["xid"]
                  or not response.get("revision")):
                self._save_review(name, "staging", status="conflict")
                return
            proposal.update(select(response, "xid revision"))
            proposal["operation_id"] = self.ids("gate")
            if self._save_review(name, "staging", status="preparing",
                                 **select(proposal, "xid revision operation_id")):
                self._prepare_gate(name, proposal, recovering=False)
            return
        if status not in ("approved", "unknown", "applied", "published"):
            return
        approval = deepcopy(r["approval"])
        if status in ("approved", "unknown"):
            response = (admin.get_knowledge_operation(approval["operation_id"]) if status == "unknown"
                        else {"status": "unexecuted"})
            if not self._matches_operation(response, approval | {"xid": r["xid"]}):
                return
            if response.get("status") == "unexecuted":
                if not self._may_write(name, status):
                    return
                current = reader.readback(r["xid"])
                if current.get("xid") != r["xid"] or current.get("revision") != approval["expected_revision"]:
                    self._save_review(name, status, status="stale")
                    return
                with self.transaction("activation") as s:
                    live = s.bucket("review")[name]
                    j = s.jobs[encode(r["scope"])]
                    if (live["status"] != status or live.get("sends", 0) != r.get("sends", 0)
                            or j["holds"] or j["generation"] != r["generation"]):
                        return
                    live.update(status="unknown", sends=live.get("sends", 0) + 1)
                    s.log(r["scope"], "activation_intent", self.clock(),
                          select(approval, "operation_id request_hash revision"))
                if not self._may_write(name, "unknown"):
                    return
                response = admin.activate_local_knowledge(dict(approval, xid=r["xid"]))
            if (response.get("status") != "applied" or response.get("request_hash") != approval["request_hash"]
                    or response.get("xid") != r["xid"] or response.get("revision") != r["revision"]):
                return
            if not self._save_review(name, "unknown", status="applied"):
                return
            status = "applied"
        current = reader.readback(r["xid"])
        candidate = approval["candidate"]
        valid = (current.get("xid") == r["xid"] and current.get("revision") == r["revision"]
                 and all(current.get(k) == candidate[k] for k in ("manifest", "links", "conditions")))
        observed = current.get("generations", {})
        expected = observed.get("graph")
        with self.transaction() as s:
            j = s.jobs[encode(r["scope"])]
            affected = sorted({x["request"]["work_id"] for x in s.jobs.values()
                               if any(p["xid"] == r["xid"] for p in x.get("pins", []))})
        if j["request"]["knowledge"].get("type") == "Graph":
            valid = (valid and current.get("service_xid") == r["xid"] and expected is not None
                     and all(observed.get(k) == expected for k in ("graph", "document", "service", "index")))
        publication = dict(xid=r["xid"], expected=expected, observed=observed, affected=affected)
        previous = approval.get("expected_revision")
        if valid and previous and status == "applied":
            # Revalidation is read-only and can be replayed after a crash before publication.
            self._invalidate({"xid": r["xid"], "revision": previous})
        self._save_review(name, status, status="published" if valid else "applied", publication=publication)
