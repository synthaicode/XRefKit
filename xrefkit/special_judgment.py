"""Scoped review ledger. Only host-defined requirements can be checked.

Use a private, persistent SQLite file per trust domain. Bind an authenticated
host, pass this service to aggregate_verified and gate affected work on its
results. Drive recover periodically and after restarts. The review event lives
in the decision row. Only lookup reads formal knowledge. External adapters must
deduplicate effect IDs durably and enforce execution authority at dispatch.

pending -> review -> applying -> published -> resumed. A return starts another
pending version. A single-use grant bypasses publication for selected links only.
An uncertain call stays on hold until resolve supplies a verifiable receipt.
If supplied, host.permit_call(call_id, role, phase) must return True before
each new submission, including comparisons. Resolution never spends a permit.
Use queue/detail to inspect the version and digest before respond. Restore both
ledger tables together with the host's effect receipts before running recover.
Never clear a reservation to force a retry. A new database can reuse published
rules but cannot reconstruct the outstanding work of an existing database.
"""
from collections import Counter
from contextlib import closing, contextmanager
from copy import deepcopy
import hashlib
import inspect
import json
import sqlite3
import time
from uuid import uuid4


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":"))


def _digest(value):
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def _require(ok, reason="invalid input"):
    if not ok:
        raise ValueError(reason)


def _text(value):
    return type(value) is str and bool(value.strip())


def _strings(values):
    return (type(values) is list and all(map(_text, values))
            and len(set(values)) == len(values))


def _fields(value, required, optional=""):
    keys = set(required.split())
    return (type(value) is dict and keys <= value.keys()
            and value.keys() <= keys.union(optional.split()))


def _known(value):
    if type(value) is dict:
        return all(_text(k) and _known(v) for k, v in value.items())
    if type(value) is list:
        return all(map(_known, value))
    return (type(value) in (bool, int, float)
            or (_text(value) and value.strip().lower() != "unknown"))


_SELECTORS = "scope kind target operation policy".split()
_LABELS = "request_id case_id run_id scope stage kind target operation policy normalizer revision question"
_META = "chat_id parent knowledge_key manifest input_rev"
_LOCAL = {"request_id", "case_id", "run_id", "question", "chat_id", "parent"}


def _validate(item):
    _require(_fields(item, _LABELS + " important gate trigger required facts evidence roles", _META))
    _require(all(_text(item[k]) for k in _LABELS.split()))
    _require(all(_known(item[k]) for k in _SELECTORS + ["revision", "normalizer", "stage"]))
    _require(all(_text(item[k]) for k in ("chat_id", "parent", "knowledge_key", "input_rev")
                 if k in item))
    if any(k in item for k in ("manifest", "input_rev", "knowledge_key")):
        _require({"manifest", "input_rev", "knowledge_key"} <= item.keys())
        _require(type(item["manifest"]) is dict and item["scope"] in item["manifest"]
                 and _known(item["manifest"]))
    _require(type(item["important"]) is bool and item["gate"] in ("allow", "stop", "human"))
    _require(item["trigger"] in (None, "new", "recheck", "irreversible", "disagreement"))
    _require(_strings(item["required"]) and _strings(item["evidence"])
             and _known(item["evidence"]))
    _require(type(item["facts"]) is dict and all(map(_text, item["facts"])))
    _require(type(item["roles"]) is dict)
    for role, spec in item["roles"].items():
        _require(_text(role) and role != "compare" and _fields(spec, "ask refs")
                 and _text(spec["ask"]) and _strings(spec["refs"]) and _known(spec["refs"]))
    _json(item)


def _identity(item):
    key = deepcopy({k: v for k, v in item.items() if k not in _LOCAL})
    key["required"].sort()
    key["evidence"].sort()
    for spec in key["roles"].values():
        spec["refs"].sort()
    return key


def _proposal(value):
    return _fields(value, "rule") and _text(value["rule"])


def _pin(value):
    return (_text(value["xid"]) and (_text(value["revision"]) or
            (type(value["revision"]) is int and value["revision"] > 0)))


def _matches(conditions, facts):
    """Three-valued conjunction. A definite mismatch dominates missing data."""
    missing = False
    for k, v in conditions.items():
        if not _known(facts.get(k)):
            missing = True
        elif _json(facts[k]) != _json(v):
            return False
    return None if missing else True


def _select(item, rules, now):
    _require(type(rules) is list)
    candidates, trace = [], []
    for r in rules:
        _require(_fields(r, "scope kind target operation policy xid revision approved "
                            "applies excludes expires priority proposal",
                         "decision_id digest version"))
        if any(r[k] != item[k] for k in _SELECTORS):
            continue
        _require(_pin(r) and type(r["approved"]) is bool and type(r["priority"]) is int
                 and (r["expires"] is None or type(r["expires"]) is int)
                 and _proposal(r["proposal"]))
        _require(all(type(r[k]) is dict and _known(r[k]) for k in ("applies", "excludes")))
        if not r["approved"] or (r["expires"] is not None and r["expires"] <= now):
            trace.append(dict(rule=r, match="inactive"))
            continue
        applies = _matches(r["applies"], item["facts"])
        excluded = bool(r["excludes"]) and _matches(r["excludes"], item["facts"])
        if applies is False or excluded is True:
            trace.append(dict(rule=r, match="excluded"))
            continue
        _require(applies is True and excluded is False, "unknown applicability")
        trace.append(dict(rule=r, match="match", rule_name=r["proposal"]["rule"],
                          reason="conditions_met_no_exclusion"))
        candidates.append(r)
    candidates.sort(key=lambda r: (-r["priority"], _json(r)))
    leaders = [r for r in candidates if r["priority"] == candidates[0]["priority"]]
    conflict = len({_json(r["proposal"]) for r in leaders}) > 1
    return (None if conflict or not leaders else leaders[0], conflict, leaders, trace)


def _check_reply(reply, item, role):
    if role == "compare":
        _require(_fields(reply, "outcome disputed reason", "tokens")
                 and reply["outcome"] in ("agreement", "conditional", "unresolved")
                 and _strings(reply["disputed"]) and _text(reply["reason"]), "invalid_comparison")
    else:
        _require(_fields(reply, "claim position proposal conditions refs reason counterexample "
                               "reservations unknowns", "tokens")
                 and _text(reply["claim"]) and _text(reply["reason"])
                 and reply["position"] in ("agree", "conditional", "disagree")
                 and _proposal(reply["proposal"])
                 and (reply["counterexample"] is None or _text(reply["counterexample"]))
                 and _strings(reply["reservations"]) and _strings(reply["unknowns"]),
                 "incomplete_opinion")
        _require(_strings(reply["refs"]) and reply["refs"] and
                 set(reply["refs"]) <= set(item["roles"][role]["refs"] + item["evidence"]),
                 "invalid_citation")
        _require(type(reply["conditions"]) is dict and _known(reply["conditions"])
                 and _matches(reply["conditions"], item["facts"]) is True
                 and set(item["required"]) <= reply["conditions"].keys(), "invalid_conditions")
    tokens = reply.get("tokens")
    _require(tokens is None or type(tokens) is int and tokens >= 0, "invalid_usage")


class _LostLease(Exception):
    pass


def _event(d, now, event, **data):
    d["history"].append(dict(event=event, at=now, **data))


def _card(d):
    active = [k for k, v in d["links"].items() if v["state"] in ("waiting", "once", "dispatch")]
    return dict(question=d["item"]["question"], reason=d["reason"], proposal=d["proposal"],
                rationale=d["rationale"], options=d["options"], scope=d["item"]["scope"],
                waiting=len(active), request_ids=list(d["links"]), active_ids=active,
                **{k: d[k] for k in ("decision_id generation previous_id version digest status "
                                     "outcome key history opinions event_id delivery xid revision "
                                     "item created").split()})


def _ticket(d, now):
    d.update(status="review", delivery="queued", event_id=uuid4().hex)
    content = {k: d[k] for k in ("decision_id generation version item key outcome proposal "
                                 "rationale options opinions reason calls").split()}
    d["digest"] = _digest(content)
    _event(d, now, "review", version=d["version"], digest=d["digest"],
           event_id=d["event_id"], proposal=d["proposal"], outcome=d["outcome"],
           rationale=d["rationale"], options=d["options"])


class SpecialJudgment:
    def __init__(self, path, host, *, clock=time.time, lease=60, rounds=1, checkpoint=None):
        _require(type(lease) is int and lease > 0 and type(rounds) is int and rounds >= 0)
        self.path, self.host, self.clock = path, host, clock
        self.lease, self.rounds = lease, rounds
        self.checkpoint = checkpoint or (lambda stage: None)
        with self._db() as db:
            db.execute("CREATE TABLE IF NOT EXISTS sj_decisions("
                       "id TEXT PRIMARY KEY, family TEXT, data TEXT NOT NULL)")
            db.execute("CREATE INDEX IF NOT EXISTS sj_family ON sj_decisions(family)")
            db.execute("CREATE TABLE IF NOT EXISTS sj_requests("
                       "id TEXT PRIMARY KEY, data TEXT NOT NULL)")

    def _now(self):
        return int(self.clock())

    @contextmanager
    def _db(self, write=True):
        with closing(sqlite3.connect(self.path, timeout=30)) as db, db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    @staticmethod
    def _get(db, key, *, request=False):
        query = (
            "SELECT data FROM sj_requests WHERE id=?"
            if request else "SELECT data FROM sj_decisions WHERE id=?"
        )
        row = db.execute(query, (key,)).fetchone()
        if row:
            return json.loads(row[0])
        if not request:
            raise PermissionError("decision unavailable")

    @staticmethod
    def _save(db, d):
        db.execute("UPDATE sj_decisions SET data=? WHERE id=?", (_json(d), d["decision_id"]))

    def _read(self, key):
        _require(_text(key))
        with self._db(False) as db:
            return self._get(db, key)

    def _all(self):
        with self._db(False) as db:
            return [json.loads(row[0]) for row in db.execute("SELECT data FROM sj_decisions")]

    def _authorized(self, resource, operation="read"):
        actor = self.host.authorize(operation, deepcopy(resource))
        return actor if _text(actor) else None

    def _auth(self, resource, operation="read"):
        actor = self._authorized(resource, operation)
        if actor is None:
            raise PermissionError(operation)
        return actor

    def detail(self, decision_id):
        card = _card(self._read(decision_id))
        self._auth(card)
        return card

    def queue(self):
        return [card for d in self._all() if d["status"] in ("review", "applying")
                and self._authorized(card := _card(d))]

    def _lookup(self, item):
        rules = self.host.lookup(deepcopy(item))
        return _select(item, rules, self._now())

    def _route(self, item, missing):
        # Precedence is independent of model verdicts and prompt wording.
        if item["gate"] != "allow":
            return "hold", item["gate"], None, [], []
        if missing:
            return "hold", "missing_receipts", None, [], []
        if not _known(item["facts"]) or not set(item["required"]) <= item["facts"].keys():
            return "hold", "missing_facts", None, [], []
        try:
            rule, conflict, leaders, trace = self._lookup(item)
        except (OSError, ValueError, RuntimeError):
            return "hold", "lookup_unavailable", None, [], []
        if item["trigger"] == "recheck":
            reason = "recheck"
        elif rule:
            return "reused", "approved", rule, leaders, trace
        elif conflict:
            reason = "conflict"
        elif item["trigger"] or item["important"]:
            reason = item["trigger"] or "no_applicable_rule"
        else:
            return "ordinary", "not_managed_miss", None, leaders, trace
        roles = list(item["roles"].values())
        if (not item["evidence"] or any(not r["refs"] for r in roles)
                or len({r["ask"] for r in roles}) < 2
                or len({tuple(sorted(r["refs"])) for r in roles}) < 2):
            return "hold", "insufficient_material", None, leaders, trace
        return "pending", reason, None, leaders, trace


    def assess(self, trial, revision, summary):
        _require(_text(trial) and _text(revision) and type(summary) is dict
                 and _strings(summary.get("missing")))
        items = deepcopy(list(self.host.items(trial, revision, deepcopy(summary))))
        for item in items:
            _validate(item)
            self._auth(item)
            if not summary["missing"]:
                _require(item["revision"] == revision and item["run_id"] == trial)
        _require(len({i["request_id"] for i in items}) == len(items))
        return [self._assess(i, bool(summary["missing"])) for i in items]

    def _assess(self, item, missing):
        status, reason, rule, leaders, trace = self._route(item, missing)
        rid, now = item["request_id"], self._now()
        key = dict(schema=1, inputs=_identity(item), rules=leaders)
        family = _json([item.get(k) for k in ("scope", "stage", "kind", "target",
                                              "operation", "knowledge_key")])
        owner = None
        with self._db() as db:
            prior = self._get(db, rid, request=True)
            if prior:
                if prior["item"]["scope"] != item["scope"]:
                    raise PermissionError("request unavailable")
                _require(_json(prior["item"]) == _json(item), "request changed")
                if prior["decision_id"] or prior["status"] == "cancelled":
                    if status == "hold":
                        return self._result(prior, None, "hold", reason)
                    return self._project(db, prior)
                if (prior["status"] == status and prior["reason"] == reason
                        and _json(prior["trace"]) == _json(trace)):
                    return self._project(db, prior)
            record = dict(item=item, status=status, reason=reason, decision_id=None,
                          rule=rule, trace=trace, at=now, route=status)
            if status == "pending":
                rows = db.execute("SELECT data FROM sj_decisions WHERE family=? ORDER BY rowid DESC",
                                  (family,))
                previous = None
                d = None
                for (raw,) in rows:
                    candidate = json.loads(raw)
                    previous = previous or candidate
                    if _json(candidate["key"]) == _json(key):
                        if candidate["status"] not in ("published", "resumed", "cancelled"):
                            d = candidate
                        break
                if d is None:
                    owner = uuid4().hex
                    d = dict(decision_id=uuid4().hex, key=key, item=item, created=now,
                             generation=previous["generation"] + 1 if previous else 1,
                             previous_id=previous["decision_id"] if previous else None,
                             version=1, digest=None, status="pending", reason=reason,
                             outcome=None, proposal=None, options=[], rationale=None,
                             history=[], calls={}, opinions={}, event_id=None, delivery=None,
                             xid=None, revision=None, links={}, owner=owner, until=now+self.lease,
                             roles=list(item["roles"]), rounds=self.rounds)
                    _event(d, now, "reserved", reason=reason, trace=trace, policy=item["policy"])
                    db.execute("INSERT INTO sj_decisions VALUES(?,?,?)",
                               (d["decision_id"], family, _json(d)))
                    record["route"] = "started"
                else:
                    record["route"] = "suppressed" if d["status"] == "rejected" else "joined"
                record["decision_id"] = d["decision_id"]
                d["links"][rid] = dict(item=item, state="waiting", effect_id=uuid4().hex)
                _event(d, now, record["route"], request_id=rid, case_id=item["case_id"],
                       run_id=item["run_id"])
                self._save(db, d)
            if prior:
                record["prior"] = prior.get("prior", []) + [
                    {k: prior[k] for k in ("status", "reason", "at", "rule")}]
            db.execute("INSERT OR REPLACE INTO sj_requests VALUES(?,?)", (rid, _json(record)))
        if owner:
            self.checkpoint("reserved")
            self._drive(record["decision_id"], owner)
        with self._db(False) as db:
            return self._project(db, self._get(db, rid, request=True))

    @staticmethod
    def _result(record, d, status, reason):
        source = d or record["rule"] or {}
        return dict(request_id=record["item"]["request_id"], policy=record["item"]["policy"],
                    status=status, reason=reason, decision_id=record["decision_id"],
                    generation=source.get("generation"), version=source.get("version"),
                    xid=source.get("xid"), revision=source.get("revision"))

    def _project(self, db, record):
        if not record["decision_id"]:
            if record["status"] == "cancelled":
                return self._result(record, None, "hold", "cancelled")
            return self._result(record, None, record["status"], record["reason"])
        d = self._get(db, record["decision_id"])
        state = d["links"][record["item"]["request_id"]]["state"]
        status, reason = d["status"], d["reason"]
        if state == "resumed":
            status, reason = "resumed", "delivered"
        elif state in ("cancelled", "reevaluate", "expired", "inactive"):
            status, reason = "hold", state
        elif status in ("published", "resumed"):
            status, reason = "hold", "resume_pending"
        return self._result(record, d, status, reason)

    @contextmanager
    def _owned(self, did, owner):
        now = self._now()
        with self._db() as db:
            d = self._get(db, did)
            if d["owner"] != owner or d["until"] <= now:
                raise _LostLease
            d["until"] = now + self.lease
            yield d, now
            self._save(db, d)

    def recover(self):
        for snapshot in self._all():
            card = _card(snapshot)
            if not self._authorized(card):
                continue
            if not (card["status"] in ("pending", "applying", "published")
                    or (card["status"] == "hold" and card["reason"] == "call_uncertain")
                    or card["delivery"] in ("queued", "failed")
                    or any(v["state"] in ("once", "dispatch") for v in snapshot["links"].values())):
                continue
            did, owner, now = card["decision_id"], uuid4().hex, self._now()
            with self._db() as db:
                d = self._get(db, did)
                if d != snapshot or d["until"] > now:
                    continue
                if d["owner"]:
                    _event(d, now, "lease_reclaimed")
                if d["status"] == "hold" and d["reason"] == "call_uncertain":
                    d.update(status="pending", reason=d["history"][0]["reason"])
                d.update(owner=owner, until=now + self.lease)
                self._save(db, d)
            self._drive(did, owner)

    def _drive(self, did, owner):
        try:
            initial = self._read(did)["status"]
            if initial == "pending":
                self._deliberate(did, owner)
            self._deliver(did, owner)
            if initial == "applying":
                self._publish(did, owner)
            for rid in self._read(did)["links"]:
                self._resume(did, owner, rid)
            with self._owned(did, owner) as (d, now):
                if d["status"] == "published" and not _card(d)["waiting"]:
                    d["status"] = "resumed"
                d.update(owner=None, until=0)
        except _LostLease:
            # The replacement worker owns all subsequent commits.
            return

    def _refresh(self, did, owner):
        snapshot = self._read(did)
        item = snapshot["item"]
        try:
            rule, _, leaders, trace = self._lookup(item)
        except (OSError, ValueError, RuntimeError):
            with self._owned(did, owner) as (d, now):
                _event(d, now, "deferred", reason="lookup_unavailable")
            return False
        with self._owned(did, owner) as (d, now):
            if _json(leaders) == _json(d["key"]["rules"]):
                return True
            if rule and item["trigger"] != "recheck":
                d.update(status="published", xid=rule["xid"], revision=rule["revision"],
                         reason="formal_rule_available")
                _event(d, now, "superseded", trace=trace, reason=d["reason"],
                       rule_name=rule["proposal"]["rule"])
            else:
                d.update(status="hold", reason="rules_changed")
                _event(d, now, "hold", reason=d["reason"], trace=trace)
            return False

    def _call(self, did, owner, step, role, phase, packet):
        # Durable intent precedes invocation. A prior intent without a receipt
        # is reconciled only via resolve, never blindly submitted again.
        with self._owned(did, owner) as (d, now):
            if d["status"] != "pending":
                return None
            slot = _json([d["version"], step, role])
            call = d["calls"].get(slot)
            if call and "reply" in call:
                return call["reply"]
        fresh = call is None
        cid = uuid4().hex if fresh else call["call_id"]
        if fresh:
            # The host may block or use the ledger itself. Fence again afterwards.
            missing = object()
            reason = None
            try:
                permit = getattr(self.host, "permit_call", missing)
                if permit is missing:
                    # A configured descriptor raising AttributeError is not an opt-out.
                    if inspect.getattr_static(self.host, "permit_call", missing) is not missing:
                        reason = "budget_unavailable"
                elif permit(cid, role, phase) is not True:
                    reason = "budget_denied"
            except Exception:
                reason = "budget_unavailable"
            with self._owned(did, owner) as (d, now):
                if d["status"] != "pending" or slot in d["calls"]:
                    return None
                if reason:
                    d.update(status="hold", reason=reason)
                    _event(d, now, "hold", reason=reason, role=role, phase=phase, call_id=cid)
                    return None
                call = dict(call_id=cid, role=role, phase=phase, packet=packet,
                            fingerprint=_digest(packet), seconds=None, tokens=None)
                d["calls"][slot] = call
                _event(d, now, "submitted", **call)
        start = time.monotonic()
        reply = None
        try:
            if fresh:
                if role == "compare":
                    reply = self.host.compare(cid, deepcopy(packet))
                else:
                    reply = self.host.invoke(cid, role, phase, deepcopy(packet))
        except (OSError, ValueError, KeyError, RuntimeError):
            pass
        elapsed = time.monotonic() - start if fresh else None
        if reply is None:
            try:
                reply = self.host.resolve(cid)
            except (OSError, ValueError, KeyError, RuntimeError):
                reply = None
        with self._owned(did, owner) as (d, now):
            call = d["calls"][slot]
            if fresh:
                call["seconds"] = elapsed
            try:
                _require(reply is not None, "call_uncertain")
                _check_reply(reply, d["item"], role)
            except ValueError as exc:
                d.update(status="hold", reason=str(exc))
                _event(d, now, "hold", reason=str(exc), call_id=cid)
                return None
            call.update(reply=reply, tokens=reply.get("tokens"))
            if role != "compare":
                d["opinions"][role] = reply
            _event(d, now, "compared" if role == "compare" else "opinion",
                   call_id=cid, role=role, phase=phase, reply=reply, seconds=elapsed)
        if role != "compare":
            self.checkpoint("role_saved")
        return reply

    def _deliberate(self, did, owner):
        if not self._refresh(did, owner):
            return
        d = self._read(did)
        item = d["item"]
        common = {k: item[k] for k in ("question", "revision", "facts", "scope", "evidence",
                                       "kind", "target", "operation", "policy")}
        opinions = dict(d.get("baseline", {}))
        roles, differences = d["roles"], d.get("investigation", [])
        for step in range(d["rounds"] + 1):
            for role in roles:
                packet = dict(common, **item["roles"][role], differences=differences)
                reply = self._call(did, owner, step, role,
                                   "initial" if not step and not differences else "recheck", packet)
                if not reply:
                    return
                opinions[role] = reply
            comparison = self._call(did, owner, step, "compare", "compare", opinions)
            if not comparison:
                return
            disputed = set(comparison["disputed"])
            claims = {v["claim"] for v in opinions.values()}
            if not disputed <= claims or set(opinions) != set(item["roles"]):
                with self._owned(did, owner) as (current, now):
                    current.update(status="hold", reason="invalid_coverage")
                    _event(current, now, "hold", reason="invalid_coverage")
                return
            dissent = {v["claim"] for v in opinions.values()
                       if v["position"] != "agree" or v["counterexample"]
                       or v["reservations"] or v["unknowns"]}
            disputed.update(dissent)
            if not disputed or step == d["rounds"]:
                break
            roles = [r for r, v in opinions.items() if v["claim"] in disputed]
            audit = dict(version=d["version"], step=step + 1)
            if not any(e["event"] == "recheck" and all(e.get(k) == v for k, v in audit.items())
                       for e in d["history"]):
                with self._owned(did, owner) as (current, now):
                    _event(current, now, "recheck", **audit, reason=comparison["reason"],
                           disputed=sorted(disputed), dissent=sorted(dissent),
                           claims=[dict(role=r, claim=opinions[r]["claim"],
                                        rule_name=opinions[r]["proposal"]["rule"],
                                        conditions=opinions[r]["conditions"],
                                        reason=opinions[r]["reason"]) for r in roles])
            # Share only the challenged claims, never sibling material paths.
            differences = [{k: opinions[r][k] for k in ("claim", "position", "conditions",
                                                        "counterexample", "reservations")}
                           for r in roles]

        outcome = comparison["outcome"]
        if outcome == "agreement" and disputed:
            outcome = "unresolved"
        proposals = [v["proposal"] for v in opinions.values() if v["position"] != "disagree"]
        if not proposals or any(v["unknowns"] for v in opinions.values()):
            outcome = "unresolved"
        options = [dict(role=r, proposal=v["proposal"], position=v["position"],
                        impact=v["counterexample"] or v["reservations"] or v["reason"],
                        conditions=v["conditions"]) for r, v in opinions.items()]
        if not self._refresh(did, owner):
            return
        with self._owned(did, owner) as (current, now):
            if current["status"] != "pending":
                return
            current.update(outcome=outcome, rationale=comparison["reason"], options=options,
                           proposal=None if outcome == "unresolved" else proposals[0])
            _ticket(current, now)
        self.checkpoint("review_saved")

    def _deliver(self, did, owner):
        with self._owned(did, owner) as (d, now):
            if d["delivery"] not in ("queued", "failed"):
                return
            card = _card(d)
            event = d["event_id"]
            _event(d, now, "notify", event_id=event)
        try:
            self.host.notify(event, card)
            delivery = "sent"
        except (OSError, ValueError, RuntimeError):
            delivery = "failed"
        with self._owned(did, owner) as (d, now):
            if event == d["event_id"]:
                d["delivery"] = delivery
                _event(d, now, delivery, event_id=event)

    def respond(self, decision_id, version, digest, action, reason, *, request_ids=(), proposal=None):
        _require(type(version) is int and version > 0 and _text(digest) and _text(reason))
        _require(action in ("approve", "reject", "revise", "return", "once", "reopen"))
        _require(type(request_ids) in (list, tuple) and _strings(list(request_ids)))
        _require(bool(request_ids) == (action == "once"))
        if action == "return":
            _require(_fields(proposal, "roles") and _strings(proposal["roles"]) and proposal["roles"])
        elif action == "revise":
            _require(_proposal(proposal))
        else:
            _require(proposal is None)
        card = self.detail(decision_id)
        args = dict(version=version, digest=digest, action=action, reason=reason,
                    request_ids=sorted(request_ids), proposal=deepcopy(proposal))
        proposal = args["proposal"]
        actor = self._auth(dict(card, action=action, arguments=args), "respond")
        now = self._now()
        with self._db() as db:
            d = self._get(db, decision_id)
            if any(e.get("response") == args and e.get("actor") == actor for e in d["history"]):
                return _card(d)
            _require(d["version"] == version and d["digest"] == digest
                     and d["status"] == ("rejected" if action == "reopen" else "review"),
                     "stale response")
            _require(_json(card) == _json(_card(d)), "review changed")
            _require(not any(v["state"] in ("once", "dispatch") for v in d["links"].values()),
                     "delivery pending")
            _event(d, now, "response", actor=actor, response=args, original=d["proposal"])
            if action in ("approve", "once"):
                _require(d["proposal"] is not None, "resolve before approval")
            if action == "approve":
                d.update(status="applying", adoption=uuid4().hex)
                # Retry the identical approved input even after new waiters join.
                d["approved_card"] = deepcopy(_card(d))
            elif action == "once":
                for rid in args["request_ids"]:
                    _require(rid in d["links"] and d["links"][rid]["state"] == "waiting")
                    d["links"][rid]["state"] = "once"
            elif action == "reject":
                d.update(status="rejected", reason=reason)
            else:
                d.update(version=version + 1, reason=reason)
                if action == "return":
                    _require(set(proposal["roles"]) <= d["item"]["roles"].keys())
                    d.update(status="pending", roles=proposal["roles"], baseline=d["opinions"].copy(),
                             investigation=[dict(reason=reason)], outcome=None, proposal=None,
                             options=[], digest=None, rationale=None, event_id=None, delivery=None)
                else:
                    if action == "revise":
                        d.update(proposal=proposal, rationale=reason, outcome="conditional")
                    _ticket(d, now)
            self._save(db, d)
        if action == "approve":
            self.checkpoint("approved")
        return _card(d)

    def cancel(self, request_id):
        _require(_text(request_id))
        with self._db(False) as db:
            record = self._get(db, request_id, request=True)
        if not record:
            raise PermissionError("request unavailable")
        actor = self._auth(record["item"], "cancel")
        now = self._now()
        with self._db() as db:
            _require(self._get(db, request_id, request=True) == record, "request changed")
            if not record["decision_id"]:
                record.update(status="cancelled", cancelled_by=actor)
                db.execute("UPDATE sj_requests SET data=? WHERE id=?", (_json(record), request_id))
                return
            d = self._get(db, record["decision_id"])
            link = d["links"][request_id]
            if link["state"] == "cancelled":
                return
            _require(link["state"] not in ("resumed", "dispatch"), "already dispatched")
            link["state"] = "cancelled"
            _event(d, now, "cancelled", actor=actor, request_id=request_id)
            if not _card(d)["waiting"] and d["status"] in ("pending", "review"):
                d.update(status="cancelled", owner=None, until=0, delivery=None)
            self._save(db, d)

    def _publish(self, did, owner):
        snapshot = self._read(did)
        effect = snapshot["adoption"]
        try:
            rule, _, leaders, trace = self._lookup(snapshot["item"])
            if _json(leaders) != _json(snapshot["key"]["rules"]):
                if not rule or not snapshot.get("attempted") or rule["proposal"] != snapshot["proposal"]:
                    with self._owned(did, owner) as (d, now):
                        _event(d, now, "publication_blocked", reason="rules_changed", trace=trace)
                    return
            with self._owned(did, owner) as (d, now):
                d["attempted"] = True
                _event(d, now, "adopt", effect_id=effect)
            pin = self.host.adopt(effect, deepcopy(snapshot["approved_card"]))
            _require(_fields(pin, "xid revision") and _pin(pin), "invalid publication")
            rule, _, _, trace = self._lookup(snapshot["item"])
            _require(rule and all(rule[k] == v for k, v in pin.items())
                     and rule["proposal"] == snapshot["proposal"], "publication not verified")
        except (OSError, ValueError, RuntimeError, KeyError) as exc:
            with self._owned(did, owner) as (d, now):
                _event(d, now, "publication_failed", effect_id=effect, error=type(exc).__name__)
            return
        with self._owned(did, owner) as (d, now):
            d.update(status="published", **pin)
            _event(d, now, "published", effect_id=effect, trace=trace, **pin)

    def _eligibility(self, d, link):
        original = link["item"]
        current = self.host.current(original["request_id"])
        _require(type(current) is dict and type(current.get("active")) is bool
                 and type(current.get("permitted")) is bool and type(current.get("deadline")) is int)
        if current.get("request_id") != original["request_id"] or current.get("scope") != original["scope"]:
            return "reevaluate", current
        if not current["active"]:
            return "inactive", current
        if current["deadline"] <= self._now():
            return "expired", current
        if not current["permitted"]:
            return "denied", current
        item = {k: v for k, v in current.items() if k not in ("active", "deadline", "permitted")}
        _validate(item)
        if (any(item[k] != original[k] for k in ("request_id", "case_id", "run_id", "scope"))
                or _json(_identity(item)) != _json(d["key"]["inputs"])):
            return "reevaluate", current
        self._auth(item)
        rule, _, leaders, _ = self._lookup(item)
        if d["xid"]:
            if not rule or (rule["xid"], rule["revision"]) != (d["xid"], d["revision"]):
                return "reevaluate", current
        elif _json(leaders) != _json(d["key"]["rules"]):
            return "reevaluate", current
        return "eligible", current

    def _resume(self, did, owner, rid):
        snapshot = self._read(did)
        link = snapshot["links"][rid]
        if link["state"] not in ("once", "dispatch") and not (
                snapshot["status"] == "published" and link["state"] == "waiting"):
            return
        effect = link["effect_id"]
        try:
            result, current = self._eligibility(snapshot, link)
            with self._owned(did, owner) as (d, now):
                live = d["links"][rid]
                if live != link:
                    return
                if result != "eligible" or current["deadline"] <= now:
                    if result == "eligible":
                        result = "expired"
                    if result != "denied":
                        live["state"] = result
                    _event(d, now, "resume_blocked", request_id=rid, reason=result)
                    return
                live["state"] = "dispatch"
                _event(d, now, "dispatch", request_id=rid, effect_id=effect)
            self.host.resume(effect, current, _card(snapshot))
        except (OSError, ValueError, RuntimeError, KeyError) as exc:
            with self._owned(did, owner) as (d, now):
                _event(d, now, "resume_failed", request_id=rid, effect_id=effect,
                       error=type(exc).__name__)
            return
        with self._owned(did, owner) as (d, now):
            d["links"][rid]["state"] = "resumed"
            _event(d, now, "resumed", request_id=rid, effect_id=effect,
                   xid=d["xid"], revision=d["revision"])
        self.checkpoint("resumed")


    def metrics(self):
        with self._db(False) as db:
            requests = [json.loads(r[0]) for r in db.execute("SELECT data FROM sj_requests")]
            decisions = [json.loads(r[0]) for r in db.execute("SELECT data FROM sj_decisions")]
        requests = [r for r in requests if self._authorized(r["item"])]
        decisions = [d for d in decisions if self._authorized(_card(d))]
        routes = Counter(r["route"] for r in requests)
        reasons = Counter(r["reason"] for r in requests)
        calls, seconds, tokens, ages = Counter(), {}, {}, {}
        events = resumes = tickets = 0
        now = self._now()
        for d in decisions:
            issued = sum(e["event"] == "review" for e in d["history"])
            tickets += bool(issued)
            events += issued
            resumes += sum(e["event"] == "resumed" for e in d["history"])
            if d["status"] in ("review", "applying"):
                ages[d["decision_id"]] = max(0, now - d["created"])
            for e in d["history"]:
                if e["event"] in ("hold", "resume_blocked", "deferred"):
                    reasons[e["reason"]] += 1
            for call in d["calls"].values():
                role = call["role"]
                calls[role] += 1
                for totals, field in ((seconds, "seconds"), (tokens, "tokens")):
                    value = call[field]
                    previous = totals.get(role, 0)
                    totals[role] = None if value is None or previous is None else previous + value
        comparison = dict(calls=calls.pop("compare", 0), seconds=seconds.pop("compare", None),
                          tokens=tokens.pop("compare", None))
        return dict(requests=len(requests), reused=routes["reused"], started=routes["started"],
                    joined=routes["joined"], suppressed=routes["suppressed"],
                    decisions=len(decisions), tickets=tickets, events=events, resumes=resumes,
                    calls=dict(calls), seconds=seconds, tokens=tokens, open=len(ages),
                    comparison=comparison, wait_seconds=ages, reasons=dict(reasons))
