"""Runtime control v0.2. Ports take JSON values, except evidence.read returns bytes.

The clock, authenticated principal and fault boundary are trusted host inputs.
A start returns an external ID or raises OSError after an uncertain send.
Overview works are keyed by work_id. Each exposes totals and ordered histories.
"""
import hashlib
import json
import multiprocessing
import subprocess
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from threading import Barrier, Event, Lock
from types import SimpleNamespace

import pytest

from xrefkit.runtime_control import Control, evaluate


T = 1797724800
KEY = ["C1", "D1"]
OTHER = ["C1", "D2"]
F = ["A", "B", "E"]
FULL = {"A": "a1", "B": "b2", "E": "e2"}
PRICE = {"A": 4, "B": 3, "E": 2}
CAPS = dict(tokens="strict", stop=True, tools=True, artifacts=True, writes=True)
PIN = dict(xid="X", revision="v1", dependencies={"Y": "d1"}, manifest="M1")
SECRET = "SECRET-f370"
PROMPT = "private prompt 883a"


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def request(n=1, **changes):
    return dict(case_id="C1", work_id=f"W{n}", dispatch_id=f"D{n}",
                plan_rev="p1", input_rev="i1", rules_rev="r1", objective="verify graph",
                criteria=["edge"], route="managed", required=["stop"],
                knowledge={"excluded": "arithmetic only"}) | changes


def knowledge(**changes):
    return dict(scope=F, keys=["graph"], evidence=[], fallback=True,
                publication=False, type="Graph", manifest="M1", prices=PRICE) | changes


def call(cid="c1", **changes):
    return dict(call_id=cid, attempt_id="a" + cid, stage="create", hypothesis="h" + cid,
                delta="change " + cid, expected=[], scope=F, quote={"microUSD": 60},
                model="m1", external_id="ext-" + cid) | changes


def result(cid="c1", cost=45, **changes):
    return dict(outcome="success", external_id="ext-" + cid, receipt_id="bill-" + cid,
                usage={"microUSD": cost}, evidence_refs=["proof/" + cid],
                verified={"edge": "H"}) | changes


def finding(oid="O1", cid="c1"):
    return dict(observation_id=oid, call_id=cid, work_ref="W" + cid[1:],
                type="tool", summary="edge found", evidence_ref=oid,
                hash=hashlib.sha256(oid.encode()).hexdigest(), visibility="restricted")


def validity(verdict="reusable", reuse=F, reason="validated_inputs", **changes):
    return dict(decision_id="V1", pins=[deepcopy(PIN)], verdict=verdict, reuse=reuse,
                investigate=sorted(set(F) - set(reuse)), reasons=[reason],
                evidence={k: {"A": "a1", "B": "b2", "E": "e2"}[k] for k in reuse}) | changes


class Provider:
    def __init__(self, root):
        self.log = root / "starts.jsonl"
        self.answers = {}
        self.lookups = []
        self.cancels = []
        self.lost = False
        self.unsent = None
        self.pause = None
        self.capabilities = CAPS.copy()

    @property
    def starts(self):
        if not self.log.exists():
            return []
        return [json.loads(row) for row in self.log.read_text().splitlines()]

    def start(self, call, permit):
        if self.unsent:
            return dict(status="held", settlement="unsent", reasons=[self.unsent])
        with self.log.open("a") as stream:
            print(json.dumps(call | {"permit": permit}), file=stream)
        if self.pause:
            self.pause()
        if self.lost:
            raise OSError(SECRET)
        return {"external_id": "ext-" + call["call_id"], "status": "running"}

    def lookup(self, external_id):
        self.lookups.append(external_id)
        return self.answers.get(external_id, {"status": "unknown"})

    def cancel(self, external_id):
        self.cancels.append(external_id)
        return {"status": "requested"}


class Core:
    """Independent receipt and operation stores survive controller replacement."""
    def __init__(self, root):
        self.root = root
        self.trace = []
        self.audit = []
        self.before_validity = None
        self.identity = None
        self.valid = validity()
        self.current = dict(xid="X", revision="v1", manifest="M1", conditions=["local"],
                            links=[], service_xid="X")
        self.generations = dict(graph=2, document=2, service=2, index=2)
        self.operations = {}
        self.read_override = {}
        self.loss = None
        self.unknown = 0
        self.pause = None
        self.barrier = None

    def discovery_path(self, source, oid):
        return self.root / digest([source, oid])

    def record_discovery(self, source, item):
        oid = item["observation_id"]
        self.trace.append(("record", source, oid))
        rid = "R" + oid[1:] if source == "S" and oid in ("O1", "O2") else "R-" + digest([source, oid])
        receipt = dict(source=source, observation_id=oid, receipt_id=rid, hash=item["hash"])
        with self.discovery_path(source, oid).open("x") as stream:
            json.dump(receipt, stream)
        if self.pause:
            self.pause()
        return receipt

    def get_discovery(self, source, oid):
        self.trace.append(("get", source, oid))
        path = self.discovery_path(source, oid)
        return json.loads(path.read_text()) if path.exists() else {"status": "absent"}

    def resolve_knowledge_identity(self, query):
        self.trace.append(("resolve", deepcopy(query)))
        answer = self.identity
        if self.barrier:
            self.barrier.wait(10)
        return {"status": "absent"} if answer is None else dict(answer)

    def check_knowledge_validity(self, query):
        if self.before_validity:
            self.before_validity(query)
        self.trace.append(("validity", deepcopy(query)))
        if self.valid is None:
            raise TimeoutError
        return deepcopy(self.valid)

    def dependents(self, xid, revision):
        self.trace.append(("reverse", xid, revision))
        return ["X"] if (xid, revision) == ("Y", "d1") else []

    def readback(self, xid):
        override = self.read_override if self.operations else {}
        snapshot = deepcopy(self.current | {"generations": self.generations} | override)
        self.trace.append(("read", xid, deepcopy(snapshot)))
        return snapshot

    def stage_knowledge(self, proposal):
        self.trace.append(("reserve", deepcopy(proposal)))
        self.identity = {"xid": "X", "revision": None, "catalog": "local"}
        return self.identity

    def stage_knowledge_revision(self, proposal):
        self.trace.append(("stage", deepcopy(proposal)))
        if proposal["expected_revision"] != self.current["revision"]:
            return {"status": "stale"}
        return {"status": "staged", "xid": "X", "revision": "v2"}

    def prepare_update_gate(self, proposal):
        self.trace.append(("gate", deepcopy(proposal)))
        return {"gate_id": "G", "status": "prepared"}

    def activate_local_knowledge(self, proposal):
        self.trace.append(("activate", deepcopy(proposal)))
        if self.loss == "before":
            raise OSError
        op = proposal["operation_id"]
        assert op not in self.operations
        self.operations[op] = dict(status="applied", request_hash=proposal["request_hash"],
                                   xid="X", revision="v2")
        self.current.update(revision="v2", manifest="M2", links=proposal["candidate"]["links"])
        if self.loss == "after":
            raise OSError
        return self.operations[op]

    def get_knowledge_operation(self, op):
        self.trace.append(("lookup", op))
        if self.unknown:
            self.unknown -= 1
            return {"status": "unknown"}
        return self.operations.get(op, {"status": "unexecuted"})

    def entries(self, name):
        return [row[1] for row in self.trace if row[0] == name]


class Lab:
    def __init__(self, root, *, bootstrap_monitor=True, **policy):
        self.root = root
        self.now = T
        self.id_file = root / "ids.json"
        self.ids = Counter(json.loads(self.id_file.read_text()) if self.id_file.exists() else {})
        self.id_lock = Lock()
        self.seq = Counter()
        self.provider = Provider(root)
        self.core = Core(root)
        self.notices = []
        self.fallback = []
        self.down = set()
        self.fail = None
        self.actor = "controller"
        self.delivered = False
        limits = dict(microUSD=1000, tokens=1000)
        self.policy = dict(case=limits.copy(), work=limits.copy(), attempts=10, retries=2, lease=10,
                           warning=20, stall=30, freshness=30, retry_at=[3, 6],
                           delegate_at=10, decide_at=20, owner="owner", delegate="backup",
                           summary=False, omission=[], rules_rev="r1") | policy
        self.db = root / "control.sqlite"
        if bootstrap_monitor and not self.db.exists():
            self.monitor()
        self.c = self.connect()

    def new_id(self, kind):
        with self.id_lock:
            self.ids[kind] += 1
            self.id_file.write_text(json.dumps(self.ids))
            return f"{kind}{self.ids[kind]}"

    def notify(self, message):
        self.notices.append((self.now - T, deepcopy(message)))
        return self.delivered

    def before_commit(self, group):
        if self.fail == group or "db" in self.down:
            raise OSError(SECRET)

    def connect(self, principal=None):
        def bind(role, name):
            def invoke(*args, **kwargs):
                self.core.audit.append((role, name))
                return getattr(self.core, name)(*args, **kwargs)
            return invoke

        def expose(role, *names):
            return SimpleNamespace(**{name: bind(role, name) for name in names})

        reader = expose("reader", "resolve_knowledge_identity", "check_knowledge_validity",
                        "dependents", "readback")
        updater = SimpleNamespace()
        if principal == "updater":
            updater = expose("updater", "stage_knowledge", "stage_knowledge_revision",
                             "prepare_update_gate", "activate_local_knowledge", "get_knowledge_operation")
        ports = dict(executor=self.provider, core=expose("delivery", "record_discovery", "get_discovery"),
                     reader=reader, updater=updater,
                     principal=lambda: principal or self.actor, before_commit=self.before_commit,
                     health=lambda: dict(down=sorted(self.down), capabilities=self.provider.capabilities),
                     notify=self.notify, fallback=self.fallback,
                     evidence=lambda ref: ref.encode())
        return Control(self.db, clock=lambda: self.now, ids=self.new_id,
                       policy=self.policy, ports=ports)

    def monitor(self):
        with closing(self.connect("monitor")) as monitor:
            monitor.tick("monitor")

    def update(self):
        with closing(self.connect("updater")) as updater:
            updater.tick("updater")

    def reopen(self):
        self.c.close()
        self.c = self.connect()

    def submit(self, n=1, **changes):
        reply = self.c.submit(request(n, **changes))
        assert reply["execution_id"]
        return reply["execution_id"]

    def start(self, cid="c1", key=KEY, **changes):
        permit = self.c.reserve(key, call(cid, **changes))
        assert permit["status"] == "allowed", permit
        gen = permit["generation"]
        reply = self.c.start(cid, gen)
        assert reply["status"] == ("unknown" if self.provider.lost else "running")
        return gen

    def event(self, kind, payload, subject="D1", source="S", seq=None, event_id=None):
        stream = source, subject
        if seq is None:
            self.seq[stream] += 1
            seq = self.seq[stream]
        return self.c.ingest(dict(source=source, subject=subject, seq=seq, event_id=event_id or f"{subject}/e{seq}",
                                  cause_id="cause", observed_at=self.now, kind=kind, payload=payload))

    def at(self, second, *components):
        target = T + second
        assert target >= self.now
        while self.now < target:
            self.now = min(target, self.now + 10)
            if "monitor" not in self.down:
                self.monitor()
        for component in components:
            if component == "monitor":
                self.monitor()
            else:
                self.c.tick(component)

    def overview(self):
        return self.c.get_overview("C1")

    def work(self, n=1):
        return self.overview()["works"][f"W{n}"]

    def totals(self, n=0, unit="microUSD"):
        return (self.work(n) if n else self.overview())["totals"][unit]

    def events(self, kind):
        return [e for e in self.c.events(KEY) if e["kind"] == kind]

    def acceptance(self, status, key=KEY):
        reply = self.c.check_acceptance(key)
        assert reply["status"] == status, reply
        return reply

    def collect(self, oid="O1", n=1):
        self.event("observation", finding(oid, f"c{n}"), f"D{n}")
        self.c.tick("delivery")


@pytest.fixture
def lab(tmp_path):
    opened = []

    def make(**policy):
        path = tmp_path / str(len(opened))
        path.mkdir()
        item = Lab(path, **policy)
        opened.append(item)
        return item

    yield make
    for item in opened:
        item.c.close()


def denied(reply, reason=None):
    assert reply["status"] in ("held", "denied"), reply
    assert reply["reasons"] == sorted(set(reply["reasons"])) and reply["reasons"]
    if reason:
        assert reason in reply["reasons"]


def test_common_import_is_independent():
    subprocess.run([sys.executable, "-c", """
import sys
sys.modules['xrefkit_openai_runtime'] = None
sys.modules['xrefkit_skills_project_management'] = None
import xrefkit.runtime_control
"""], check=True)


def cut_worker(root, cut, reached, release):
    h = Lab(root, retries=3)
    execution = None

    def pause(boundary):
        reached.send((boundary, execution))
        if not release.wait(60):
            raise TimeoutError(boundary)
        raise AssertionError("expected termination at " + boundary)

    if cut == "dispatch":
        pause("dispatch")
    execution = h.submit(session="old")
    if cut == "accepted":
        pause("accepted")
    if cut == "provider":
        h.provider.pause = lambda: pause("provider")
    gen = h.start()
    if cut in ("observation", "receipt"):
        h.event("observation", finding())
        if cut == "observation":
            pause("observation")
        h.core.pause = lambda: pause("receipt")
        h.c.tick("delivery")
    elif cut == "result":
        h.c.record_result("c1", gen, result())
        pause("result")
    raise AssertionError("missed boundary " + cut)


def terminate(child):
    if child.is_alive():
        child.terminate()
    child.join(10)
    if child.is_alive():
        child.kill()
        child.join(5)
    assert not child.is_alive()


def crash(root, cut):
    ctx = multiprocessing.get_context("spawn")
    reader, sender = ctx.Pipe(duplex=False)
    release = ctx.Event()
    child = ctx.Process(target=cut_worker, args=(root, cut, sender, release))
    child.start()
    sender.close()
    try:
        assert reader.poll(20), "worker failed to reach " + cut
        boundary, execution = reader.recv()
        assert boundary == cut
        probe = Lab(root, retries=3)
        with closing(probe.c):
            saved = probe.c.get_status(KEY)
            if cut == "dispatch":
                assert execution is None and saved["status"] == "absent"
            else:
                assert saved["execution_id"] == execution
            if cut in ("provider", "observation", "receipt", "result"):
                assert len(probe.events("send_intent")) == len(probe.provider.starts) == 1
                assert probe.provider.starts[0]["external_id"] == "ext-c1"
            if cut == "result":
                assert saved["result"] == result()
            if cut in ("observation", "receipt"):
                assert len(probe.events("observation")) == 1 and probe.work()["pending_delivery"]
                receipt = probe.core.get_discovery("S", "O1")
                if cut == "receipt":
                    assert receipt["receipt_id"] == "R1" and receipt["hash"] == finding()["hash"]
                else:
                    assert receipt == {"status": "absent"}
        assert child.is_alive()
        return execution
    finally:
        reader.close()
        terminate(child)


@pytest.mark.parametrize("cut", ["dispatch", "accepted", "provider", "result"])
def test_T01_recover(tmp_path, cut):
    original = crash(tmp_path, cut)
    h = Lab(tmp_path, retries=3)
    try:
        saved = h.c.get_status(KEY)
        if cut == "dispatch":
            assert saved["status"] == "absent"
            execution = h.submit(session="new")
        else:
            execution = saved["execution_id"]
            assert execution == original
            assert h.submit(session="new") == execution
        if cut in ("accepted", "dispatch"):
            h.c.record_result("c1", h.start(), result())
        if cut == "provider":
            for _ in range(2):
                h.c.reconcile(KEY)
                assert h.c.get_status(KEY)["status"] == "unknown"
                h.acceptance("held")
                h.reopen()
            assert h.provider.lookups == ["ext-c1"] * 2
            h.provider.answers["ext-c1"] = result()
        for _ in range(2):
            h.c.reconcile(KEY)
            assert h.c.get_status(KEY)["execution_id"] == execution
            h.acceptance("eligible")
        if cut == "provider":
            assert h.provider.lookups == ["ext-c1"] * 3
        denied(h.c.submit(request(input_rev="changed")))
        assert len(h.work()["attempts"]) == len(h.provider.starts) == 1
        assert h.c.get_status(KEY)["result"]["receipt_id"] == "bill-c1"
        assert len(h.events("send_intent")) == 1
    finally:
        h.c.close()


@pytest.mark.parametrize("order", [(OTHER, KEY), (KEY, OTHER)])
def test_T01_external_id_bound_before_start(lab, order):
    h = lab()
    h.submit()
    h.submit(2)
    h.provider.lost = True
    h.start()
    h.provider.answers["ext-c1"] = result()
    h.reopen()
    conflict = h.c.reserve(OTHER, call("c2", external_id="ext-c1"))
    assert conflict["status"] == "held", conflict
    assert not h.work(2)["calls"] and h.totals(2)["reserved"] == 0
    for key in order:
        before = len(h.provider.lookups)
        h.c.reconcile(key)
        assert h.provider.lookups[before:] == (["ext-c1"] if key == KEY else [])
    assert not h.provider.cancels
    assert [s["call_id"] for s in h.provider.starts] == ["c1"]
    assert h.acceptance("eligible")["result"] == result()
    h.acceptance("held", OTHER)
    assert not h.c.get_status(OTHER).get("result")
    assert h.totals()["used"] == h.totals(1)["used"] == 45
    assert h.totals(2)["used"] == h.totals()["reserved"] == 0


def test_T01_metered_unknown_needs_terminal_receipt(lab):
    h = lab()
    h.submit()
    h.provider.lost = True
    h.start()
    h.provider.answers["ext-c1"] = dict(status="unknown", usage={"microUSD": 45})
    h.c.reconcile(KEY)
    h.reopen()
    assert h.c.get_status(KEY)["status"] == "unknown" and h.work()["unresolved"]
    assert h.totals()["used"] == h.totals(1)["used"] == 45
    h.acceptance("held")
    denied(h.c.reserve(KEY, call("c2")))
    h.provider.answers["ext-c1"] = result()
    h.c.reconcile(KEY)
    assert h.provider.lookups == ["ext-c1"] * 2 and len(h.provider.starts) == 1
    assert not h.work()["unresolved"]
    assert h.acceptance("eligible")["result"] == result()
    for n in (0, 1):
        assert h.totals(n)["used"] == 45 and h.totals(n)["reserved"] == 0


def test_T02_replay(lab):
    views = []
    for order in ([1, 3, 3, 2], [1, 2, 3]):
        h = lab()
        h.submit()
        for index, seq in enumerate(order):
            h.event("usage", {"tokens": {1: 2, 2: 3, 3: 5}[seq]}, seq=seq)
            if seq == 3 and index == 1:
                assert h.work()["gaps"] == [[2, 2]]
                assert not h.work()["complete"]
                denied(h.c.reserve(KEY, call()))
            if index == 2 and seq == 3 and order[1] == 3:
                h.reopen()
        assert len(h.events("usage")) == 3
        assert h.totals(1, "tokens")["used"] == 10
        assert h.work()["complete"] and not h.work()["gaps"]
        views.append(evaluate(h.overview(), request(), h.policy, T, CAPS))
        h.submit(2)
        h.event("usage", {"tokens": 4}, "D2", "other", 1, event_id="D1/e1")
        assert h.totals(2, "tokens")["used"] == 4
    assert "next_at" in views[0] and views[0] == views[1]


BUDGET = dict(case={"microUSD": 100}, work={"microUSD": 80})


def test_T03_worker_cannot_settle_running_call(lab):
    h = lab()
    h.submit()
    gen = h.start()
    with closing(h.connect("worker")) as worker:
        denied(worker.record_result("c1", gen, result(cost=0)))
    assert h.c.get_status(KEY)["status"] == "running" and not h.events("result")
    h.acceptance("held")
    for n in (0, 1):
        assert h.totals(n)["reserved"] == 60 and h.totals(n)["used"] == 0
    h.c.record_result("c1", gen, result())
    assert h.acceptance("eligible")["result"] == result()
    for n in (0, 1):
        assert h.totals(n)["used"] == 45 and h.totals(n)["reserved"] == 0


@pytest.mark.parametrize("first", [0, 1, 2], ids=["race", "W1", "W2"])
def test_T03_shared_cap(tmp_path, first):
    bounded(tmp_path, shared_cap, first, **BUDGET)


def run_probe(root, probe, args, policy):
    h = Lab(root, **policy)
    with closing(h.c):
        probe(h, *args)


def bounded(root, probe, *args, **policy):
    ctx = multiprocessing.get_context("spawn")
    child = ctx.Process(target=run_probe, args=(root, probe, args, policy))
    child.start()
    try:
        child.join(35)
        assert child.exitcode == 0, (probe.__name__, child.exitcode)
    finally:
        terminate(child)


def shared_cap(h, first):
    h.submit()
    h.submit(2)
    barrier, done = Barrier(2), Event()

    def contend(n):
        with closing(h.connect()) as c:
            barrier.wait(10)
            if first and first != n:
                assert done.wait(10)
            reply = c.reserve(["C1", f"D{n}"], call(f"c{n}"))
            done.set()
            return reply

    with ThreadPoolExecutor(2) as pool:
        replies = list(pool.map(contend, [1, 2]))
    winner, = [i for i, r in enumerate(replies, 1) if r["status"] == "allowed"]
    loser = 3 - winner
    denied(replies[loser - 1])
    assert not first or first == winner
    assert [h.totals(i)["reserved"] for i in (0, winner, loser)] == [60, 60, 0]
    cid, key = f"c{winner}", ["C1", f"D{winner}"]
    h.provider.lost = True
    h.c.start(cid, replies[winner - 1]["generation"])
    h.at(10, "controller")
    assert h.c.get_status(key)["status"] == "unknown"
    assert h.totals()["reserved"] == 60
    assert SECRET not in str(h.c.events(key)) + str(h.overview()) + str(h.notices)
    denied(h.c.reserve(["C1", f"D{loser}"], call("retry")))
    h.provider.answers["ext-" + cid] = result(cid)
    for _ in range(2):
        h.c.record_result(cid, replies[winner - 1]["generation"], result(cid))
        h.c.reconcile(key)
    for n in (0, winner):
        assert (h.totals(n)["used"], h.totals(n)["reserved"]) == (45, 0)
    assert h.totals()["remaining"] == 55
    assert len(h.provider.starts) == 1
    assert h.c.reserve(["C1", f"D{loser}"], call("fit", quote={"microUSD": 55}))["status"] == "allowed"


def test_T03_atomic_and_child_limit(lab):
    h = lab(**BUDGET)
    h.submit()
    denied(h.c.reserve(KEY, call(quote={"microUSD": 81})))
    h.fail = "reserve"
    with pytest.raises(OSError):
        h.c.reserve(KEY, call())
    h.reopen()
    assert not h.work()["calls"] and not h.events("send_intent")
    assert not h.provider.starts
    assert h.totals()["reserved"] == h.totals(1)["reserved"] == 0


@pytest.mark.parametrize("reason", ["budget_exceeded", "generation_preflight_failed"])
def test_T03_unsent_release(lab, reason):
    h = lab(**BUDGET)
    h.submit()
    h.provider.unsent = reason
    permit = h.c.reserve(KEY, call())
    assert h.totals()["reserved"] == h.totals(1)["reserved"] == 60
    reply = h.c.start("c1", permit["generation"])
    denied(reply, reason)
    h.reopen()
    assert reply["settlement"] == "unsent" and not h.provider.starts
    for n in (0, 1):
        assert h.totals(n)["reserved"] == h.totals(n)["used"] == 0


def test_T03_unrelated_writer_during_send(tmp_path):
    bounded(tmp_path, unrelated_writer)


def unrelated_writer(h):
    h.submit()
    entered, release = Event(), Event()

    def pause():
        entered.set()
        assert release.wait(15)

    h.provider.pause = pause

    def send():
        with closing(h.connect()) as sender:
            permit = sender.reserve(KEY, call())
            assert permit["status"] == "allowed"
            assert sender.start("c1", permit["generation"])["status"] == "running"

    def write():
        with closing(h.connect()) as writer:
            return writer.submit(request(2))

    with ThreadPoolExecutor(2) as pool:
        sending = pool.submit(send)
        try:
            assert entered.wait(10)
            assert pool.submit(write).result(10)["execution_id"]
        finally:
            release.set()
        sending.result()
    assert h.c.get_status(OTHER)["status"] == "pending"


def test_T04_cumulative(lab):
    h = lab(attempts=3)
    for i in range(3):
        d = f"D{i+1}"
        key = ["C1", d]
        h.submit(dispatch_id=d, plan_rev=f"p{i+1}", session=str(i), assignee=f"user{i}")
        for stage in ("create", "review"):
            cid = stage + str(i)
            gen = h.start(cid, key, stage=stage, attempt_id=f"a{i}", hypothesis=f"h{i}",
                          delta=f"delta{i}", quote={"tokens": 10})
            h.at(h.now - T + 5)
            h.c.record_result(cid, gen, result(cid, usage={"tokens": 10}))
        h.reopen()
    h.submit(dispatch_id="D4", plan_rev="p4")
    denied(h.c.reserve(["C1", "D4"], call("four")), "attempt_limit")
    w = h.work()
    assert [a["delta"] for a in w["attempts"]] == ["delta0", "delta1", "delta2"]
    assert all(a["result"] and a["evidence_refs"] for a in w["attempts"])
    assert len(w["calls"]) == len(h.provider.starts) == 6
    assert w["active_seconds"] == 30 and h.totals(1, "tokens")["used"] == 60
    assert h.c.get_status(["C1", "D3"])["result"] == result("review2", usage={"tokens": 10})


@pytest.mark.parametrize("stage", ["planning", "confirmation", "create"])
def test_T04_interrupted(lab, stage):
    h = lab()
    h.submit()
    h.provider.lost = True
    h.start(stage=stage)
    h.reopen()
    denied(h.c.reserve(KEY, call("again", stage=stage, attempt_id="ac1")))
    for _ in range(5):
        h.c.reconcile(KEY)
    assert len(h.work()["attempts"]) == len(h.provider.starts) == 1
    assert h.provider.lookups == ["ext-c1"] * 2
    assert h.provider.starts[0]["stage"] == stage


def test_T04_repeated_creation(lab):
    h = lab()
    h.submit()
    gen = h.start()
    h.c.record_result("c1", gen, result())
    denied(h.c.reserve(KEY, call("repeat", attempt_id="ac1")), "duplicate_stage")
    assert len(h.provider.starts) == 1


@pytest.mark.parametrize("change", ["repeat", "unrelated", "verified"])
def test_T05_progress(lab, change):
    h = lab(lease=100)
    h.submit()
    h.submit(2)
    h.start()
    h.event("criterion", {"edge": "H", "verified": True})
    for t in (10, 19, 20):
        h.at(t)
        h.event("heartbeat", {})
        h.event("log", {"text": PROMPT})
        if t >= 19 and change != "repeat":
            h.event("criterion", {"edge" if change == "verified" else "other": "H2", "verified": True})
        else:
            h.event("criterion", {"edge": "H", "verified": True})
    warn = 39 if change == "verified" else 20
    if warn == 39:
        h.at(38, "controller")
        assert not h.work()["warning"]
    h.at(warn, "controller")
    assert h.work()["warning"]
    h.at(warn + 9, "controller")
    assert not h.work()["held"]
    h.at(warn + 10, "controller")
    assert h.work()["held"]
    active = h.work()["active_seconds"]
    h.at(90, "controller")
    assert h.work()["active_seconds"] == active
    assert len(h.provider.starts) == 1
    assert PROMPT not in str(h.c.events(KEY))
    assert PROMPT not in str(h.overview()) + str(h.notices)
    h.start("c2", OTHER)


def test_T06_controller_cannot_supply_monitor_proof(lab):
    h = lab(bootstrap_monitor=False)
    h.submit()
    denied(h.c.reserve(KEY, call()))
    denied(h.c.tick("monitor"))
    assert h.overview()["health"]["last_good"] is None
    assert not h.events("reserved") and not h.provider.starts
    h.monitor()
    assert h.overview()["health"]["last_good"] == T
    for second in (10, 20, 30):
        h.now = T + second
        h.c.tick("controller")
        denied(h.c.tick("monitor"))
        assert h.overview()["health"]["last_good"] == T
    denied(h.c.reserve(KEY, call("c2")))
    assert not h.events("reserved") and not h.provider.starts


@pytest.mark.parametrize("fault", ["pm", "monitor", "controller", "persistence", "db", "idle"])
def test_T06_outage(lab, fault):
    h = lab(lease=30, stall=120)
    h.event("probe", {"watermark": 7})
    h.monitor()
    h.reopen()
    assert h.overview()["health"]["watermark"] == 7
    if fault == "idle":
        h.at(10)
        assert h.overview()["health"]["last_good"] == T + 10
        assert not h.overview()["works"]
        return
    h.submit()
    gen = h.start()
    h.down.add(fault)
    if fault == "db":
        h.now += 10
        with pytest.raises(OSError):
            h.c.submit(request(2))
        assert len(h.fallback) == 1
        assert any(m["channel"] == "alternate" for _, m in h.notices)
        assert SECRET not in str(h.fallback + h.notices)
    else:
        h.at(10)
        if fault == "persistence":
            h.event("heartbeat", {})
        h.at(29, "controller" if fault != "controller" else "monitor")
        assert h.overview()["health"]["last_good"] == T
        if fault == "monitor":
            assert h.c.get_status(KEY)["expires_at"] <= T + 30
            assert not h.provider.cancels
        h.at(30, "monitor" if fault == "controller" else "controller", "delivery")
        if fault == "pm":
            assert any(m["recipient"] == "owner" for _, m in h.notices)
        if fault == "monitor":
            denied(h.c.renew("c1", gen))
            denied(h.c.reserve(KEY, call("new")))
            assert h.provider.cancels == ["ext-c1"]
            assert h.c.get_status(KEY)["status"] == "stop_requested"
    h.down.clear()
    h.now = T + 40
    for _ in range(2):
        h.reopen()
        h.monitor()
        denied(h.c.reserve(KEY, call("restart")))
    assert h.overview()["health"]["blind_intervals"] == [[T, T + 40]]
    if fault == "db":
        assert h.c.get_status(OTHER)["status"] == "absent"
        assert [i["incident_id"] for i in h.overview()["incidents"]] == [h.fallback[0]["incident_id"]]
    h.event("probe", {"watermark": 8})
    h.c.reconcile(KEY)
    assert h.overview()["health"]["watermark"] == 8


@pytest.mark.parametrize("blind", [False, True])
def test_T06_restart_without_outstanding_call(lab, blind):
    h = lab(stall=120)
    h.event("probe", {"watermark": 7})
    h.monitor()
    h.submit()
    if blind:
        h.down.add("monitor")
    h.at(40)
    h.down.clear()
    h.reopen()
    h.monitor()
    if blind:
        denied(h.c.reserve(KEY, call()))
        assert not h.events("reserved") and not h.provider.starts
        h.event("probe", {"watermark": 8})
        h.c.reconcile(KEY)
        assert h.overview()["health"]["watermark"] == 8
    assert h.c.reserve(KEY, call())["status"] == "allowed"


def incident(h):
    h.event("violation", {"rule": "unsafe", "owner": "owner", "evidence_refs": ["proof"]})
    item, = h.overview()["incidents"]
    return item["incident_id"]


def authorize(h, iid):
    h.actor = "owner"
    if not h.overview()["incidents"][0]["acknowledged"]:
        h.c.acknowledge(iid)
    decision = h.c.decide(iid, 1, "resume", {"rule": "unsafe"})
    h.actor = "controller"
    h.event("resolved", {"rule": "unsafe"})
    h.monitor()
    return decision["decision_id"]


@pytest.mark.parametrize("delivered", [False, True])
def test_T07_escalation(lab, delivered):
    h = lab(lease=30)
    h.submit()
    h.start()
    h.delivered = delivered
    iid = incident(h)
    for t in (0, 2, 3, 4, 5, 6, 9, 10, 10):
        h.at(t, "delivery")
        if t == 4:
            assert incident(h) == iid
    assert [t for t, m in h.notices if m["recipient"] == "owner"] == ([0] if delivered else [0, 3, 6])
    assert [t for t, m in h.notices if m["recipient"] == "backup"] == [10]
    report = h.notices[0][1]
    assert report["first_at"] == T and report["decide_at"] == T + 20
    assert report["scope"] == KEY and report["owner"] == "owner"
    assert "unsafe" in report["reasons"] and "proof" in report["evidence_refs"]
    assert report["resume_conditions"] and h.work()["held"]
    denied(h.c.acknowledge(iid))
    assert not h.overview()["incidents"][0]["acknowledged"]
    h.at(11)
    h.actor = "owner"
    h.c.acknowledge(iid)
    assert h.work()["held"]
    h.at(20, "delivery")
    assert any(t == 20 and m["reason"] == "undecided" for t, m in h.notices)
    denied(h.c.decide(iid, 0, "resume", {}))
    decision = authorize(h, iid)
    denied(h.c.resume(KEY, decision))
    h.provider.answers["ext-c1"] = result(outcome="stopped")
    h.c.reconcile(KEY)
    assert h.c.resume(KEY, decision)["generation"] == "g2"
    assert len(h.provider.starts) == 1


@pytest.mark.parametrize("group", ["incident", "observation"])
def test_T07_T10_failed_commit(lab, group):
    h = lab()
    h.submit()
    h.start()
    h.fail = group
    with pytest.raises(OSError):
        h.event("violation" if group == "incident" else group,
                {"rule": "unsafe"} if group == "incident" else finding())
    h.fail = None
    h.reopen()
    h.c.tick("delivery")
    assert not h.overview()["incidents"] and not h.work()["held"]
    assert not h.events("observation") and not h.work()["pending_delivery"]
    assert not h.notices and not h.core.entries("record")


def test_T08_late_success(lab):
    h = lab()
    h.submit()
    g = h.start()
    iid = incident(h)
    h.c.stop(KEY, "unsafe")
    assert h.provider.cancels and h.c.get_status(KEY)["status"] == "stop_requested"
    denied(h.c.reserve(KEY, call("new")))
    for _ in range(2):
        h.c.record_result("c1", g, result(cost=7))
    h.provider.answers["ext-c1"] = dict(status="stopped", external_id="ext-c1",
                                          evidence_refs=["stop/c1"])
    h.c.reconcile(KEY)
    assert h.totals()["used"] == 7
    saved = h.c.get_status(KEY)
    assert saved["generation"] == g == "g1" and saved["status"] == "stopped"
    assert saved["result"] == result(cost=7)
    assert h.provider.lookups == ["ext-c1"]
    h.acceptance("held")
    assert not h.core.operations
    assert h.c.resume(KEY, authorize(h, iid))["generation"] == "g2"
    denied(h.c.start("c1", g))
    denied(h.c.renew("c1", g))
    assert len(h.provider.starts) == 1


@pytest.mark.parametrize("mode", ["unmetered", "exit", "unknown", "contradiction", "strict"])
def test_T09_capabilities(lab, mode):
    h = lab()
    if mode not in ("unknown", "strict"):
        h.provider.capabilities["tokens"] = mode if mode != "contradiction" else "exit"
    declared = CAPS.copy() if mode == "contradiction" else h.provider.capabilities.copy()
    h.submit(required=list(CAPS), declared=declared)
    quote = {"tokens": None if mode == "unknown" else 10}
    if mode == "strict":
        h.start(quote=quote)
        assert len(h.provider.starts) == 1
    else:
        denied(h.c.reserve(KEY, call(quote=quote)), "quote" if mode == "unknown" else "capability")
        assert not h.events("reserved") and not h.provider.starts
        assert h.totals(1, "tokens")["reserved"] == 0


def test_T09_observation_coverage(lab):
    h = lab()
    for n, route in enumerate(["managed", "observed_only", "unobserved"], 1):
        h.submit(n, route=route, required=[])
        assert h.work(n)["route"] == route
    h.event("usage", {"tokens": 0}, "D2")
    h.event("collection_complete", {"count": 0}, "D2")
    assert h.totals(2, "tokens")["used"] == 0
    assert h.totals(3, "tokens")["used"] is None
    assert h.work(2)["coverage"] == "empty" and h.work(3)["coverage"] == "unknown"


@pytest.mark.parametrize("cut", ["observation", "receipt"])
def test_T10_interrupted_delivery(tmp_path, cut):
    original = crash(tmp_path, cut)
    h = Lab(tmp_path, retries=3)
    try:
        assert h.c.get_status(KEY)["execution_id"] == original
        for _ in range(2):
            h.c.tick("delivery")
            h.reopen()
        if cut == "receipt":
            assert ("get", "S", "O1") in h.core.trace
            assert not h.core.entries("record")
        stored = h.core.get_discovery("S", "O1")
        assert stored["receipt_id"] == "R1" and stored["hash"] == finding()["hash"]
        h.event("observation", finding(), seq=2)
        h.c.tick("delivery")
        assert h.work()["receipts"] == [stored] and not h.work()["pending_delivery"]
        # Valid bytes under a conflicting binding must still be refused.
        changed = finding("changed") | {"observation_id": "O1"}
        denied(h.event("observation", changed, seq=3))
        assert h.work()["held"] and h.work()["receipts"] == [stored]
        assert "O1" not in h.overview()["searchable"]
    finally:
        h.c.close()


@pytest.mark.parametrize("outcome", ["success", "failure", "interrupted"])
@pytest.mark.parametrize("bad", ["missing", "corrupt"])
def test_T11_evidence(lab, outcome, bad):
    h = lab()
    h.submit(knowledge=knowledge(evidence=["A", "B"]))
    g = h.start(expected=["A", "B"])
    h.collect("A")
    if bad == "corrupt":
        # Rejection consumes neither the sequence nor the observation binding.
        denied(h.event("observation", finding("B") | {"hash": digest("wrong")},
                       seq=2, event_id="bad-B"))
        h.reopen()
        h.c.tick("delivery")
        assert len(h.events("observation")) == 1 and not h.work()["pending_delivery"]
        assert h.core.get_discovery("S", "B") == {"status": "absent"}
        assert ("record", "S", "B") not in h.core.trace
    h.c.record_result("c1", g, result(outcome=outcome, storage_needed=False))
    h.acceptance("held")
    w = h.work()
    assert w["missing"] == ["B"] and w["oldest_outstanding"] == T
    assert w["last_collected_seq"] == 1 and w["receipts"][0]["observation_id"] == "A"
    if outcome == "success":
        # A fresh event ID fills the uncommitted slot. Committed IDs remain immutable (T10).
        h.collect("B")
        h.reopen()
        assert not h.work()["gaps"] and h.work()["last_collected_seq"] == 2
        receipts = h.work()["receipts"]
        assert len(receipts) == len({r["receipt_id"] for r in receipts}) == 2
        for oid in ("A", "B"):
            stored = h.core.get_discovery("S", oid)
            assert stored in receipts and stored["hash"] == finding(oid)["hash"]
            assert (stored["source"], stored["observation_id"]) == ("S", oid)
        h.acceptance("eligible")
    else:
        h.c.stop(KEY, "interrupted")
        assert h.c.get_status(KEY)["status"] in ("stop_requested", "stopped")


def test_T11_unclassified(lab):
    h = lab()
    h.submit()
    h.start()
    h.event("observation", finding() | {"type": "unclassified"})
    item, = h.work()["unclassified"]
    assert item["owner"] == "owner" and item["due_at"] > T
    h.actor = "owner"
    denied(h.event("exclude", {"observation_id": "O1"}))
    h.event("exclude", {"observation_id": "O1", "reason": "duplicate"})
    assert h.work()["exclusions"] == [dict(actor="owner", observation_id="O1", reason="duplicate")]


def test_T11_cancel_during_collection(lab):
    h = lab()
    h.submit(knowledge=knowledge(evidence=["A", "B"]))
    h.start(expected=["A", "B"])
    h.event("observation", finding("A"))
    assert h.work()["pending_delivery"]
    h.c.stop(KEY, "operator")
    assert h.provider.cancels == ["ext-c1"]
    assert h.c.get_status(KEY)["status"] == "stop_requested"
    h.acceptance("held")


MANUAL = dict(xid="X", revision="v1", catalog="local")


def proposal(n=1, **changes):
    candidate = dict(key="graph", scope=F, evidence=["proof"], content="graph",
                     manifest="M2", conditions=["local"], links=[]) | changes
    return dict(candidate=candidate, receipt_id=f"R{n}", expected_revision="v1",
                operation_id=f"stage{n}", request_hash=digest(candidate))


def prepare(h, required=True, n=1, **changes):
    cid, key = f"c{n}", ["C1", f"D{n}"]
    h.submit(n, knowledge=knowledge(publication=required, evidence=[f"O{n}"], **changes))
    g = h.start(cid, key, expected=[f"O{n}"])
    h.event("observation", finding(f"O{n}", cid), f"D{n}")
    h.c.record_result(cid, g, result(cid))
    h.acceptance("held", key)
    h.c.tick("delivery")


def stage(h, n=1, **changes):
    h.event("candidate", proposal(n, **changes), f"D{n}")
    h.update()


def approval(**changes):
    return proposal() | dict(operation_id="U", review_id="review1", gate_id="G",
                             revision="v2", host_verified=True, approved=True) | changes


def approve(h, omit=None, **changes):
    request_hash = changes.get("request_hash", proposal()["request_hash"])
    if omit != "host":
        h.actor = "host"
        h.core.trace.append(("host_verification", h.actor, request_hash))
        h.event("host_verification", dict(gate_id="G", revision="v2", request_hash=request_hash,
                                          verified=changes.get("host_verified", True)))
    # The same affirmative payload cannot substitute for the owner's identity.
    h.actor = "reviewer" if omit == "owner" else "owner"
    h.core.trace.append(("review", h.actor, request_hash))
    reply = h.event("review", approval(**changes))
    if omit == "owner":
        denied(reply)
    h.actor = "controller"
    h.update()
    return reply


@pytest.mark.parametrize("policy", [{}, *[{"updates": x} for x in (False, None, "true", 0, 1, True)]])
def test_H01_update_requires_explicit_boolean(lab, policy):
    h = lab(**policy)
    h.core.identity = MANUAL
    prepare(h)
    stage(h)
    assert ("delivery", "record_discovery") in h.core.audit
    assert ("reader", "resolve_knowledge_identity") in h.core.audit
    approve(h)
    writes = [name for role, name in h.core.audit if role == "updater" and name != "get_knowledge_operation"]
    if policy.get("updates") is True:
        assert writes == ["stage_knowledge_revision", "prepare_update_gate", "activate_local_knowledge"]
    else:
        assert writes == []
        h.acceptance("held")


@pytest.mark.parametrize("method", ["stage_knowledge_revision", "prepare_update_gate"])
def test_H06_resume_unexecuted_with_original_id(lab, monkeypatch, method):
    h = lab(updates=True)
    h.core.identity = MANUAL
    prepare(h)
    attempted = []

    def interrupted(payload):
        attempted.append(deepcopy(payload))
        raise OSError

    with monkeypatch.context() as patch:
        patch.setattr(h.core, method, interrupted)
        stage(h)
    h.reopen()
    h.update()
    assert h.core.entries("lookup") == [attempted[0]["operation_id"]]
    assert h.core.entries("stage" if method == "stage_knowledge_revision" else "gate") == attempted
    approve(h)
    h.acceptance("eligible")


def test_H06_proof_expires_before_gate(lab, monkeypatch):
    h = lab(updates=True)
    h.core.identity = MANUAL
    prepare(h)
    original = h.core.stage_knowledge_revision

    def expire(payload):
        response = original(payload)
        h.now += h.policy["freshness"]
        return response

    monkeypatch.setattr(h.core, "stage_knowledge_revision", expire)
    stage(h)
    assert len(h.core.entries("stage")) == 1
    assert not h.core.entries("gate")


def test_H06_resume_reserved_after_restart(lab):
    h = lab(updates=True)
    h.core.current["revision"] = None
    prepare(h)
    h.event("candidate", proposal() | {"expected_revision": None})
    h.update()
    h.reopen()
    h.update()
    assert len(h.core.entries("reserve")) == 1
    assert len(h.core.entries("stage")) == len(h.core.entries("gate")) == 1
    assert not h.core.entries("activate")


@pytest.mark.parametrize("field", ["graph", "document", "service", "index", "conditions"])
@pytest.mark.parametrize("required", [True, False])
def test_H07_publication_consistency(lab, field, required):
    h = lab(updates=True)
    h.core.identity = MANUAL
    prepare(h, required)
    stage(h)
    if field == "conditions":
        h.core.read_override = {"conditions": ["other"]}
    else:
        h.core.generations[field] = 1
    approve(h)
    assert len(h.core.entries("activate")) == 1
    h.acceptance("held" if required else "eligible")
    h.core.read_override.clear()
    h.core.generations.update(dict.fromkeys(h.core.generations, 2))
    h.update()
    h.acceptance("eligible")
    assert len(h.core.entries("activate")) == 1


def pending(lab):
    h = lab(updates=True)
    h.core.identity = MANUAL
    prepare(h)
    stage(h)
    assert len(h.core.entries("stage")) == 1
    return h


@pytest.mark.parametrize("required", [False, True])
def test_T12_publication(lab, required):
    h = lab(updates=True)
    h.core.identity = MANUAL
    prepare(h, required, type="Note")
    review = h.work()["review"]
    assert review["owner"] == "owner" and review["due_at"] > T
    h.acceptance("held" if required else "eligible")
    stage(h)
    if required:
        h.acceptance("held")
    h.core.read_override = {"manifest": "wrong"}
    approve(h)
    assert len(h.core.operations) == 1
    h.acceptance("held" if required else "eligible")
    h.core.read_override.clear()
    h.update()
    h.acceptance("eligible")


@pytest.mark.parametrize("exists", [False, True])
def test_T13_identity(tmp_path, exists):
    bounded(tmp_path, identity_race, exists, updates=True)


def identity_race(h, exists):
    h.core.identity = MANUAL if exists else None
    for n in (1, 2):
        prepare(h, n=n)
    h.core.barrier = Barrier(2)

    def propose(n):
        with closing(h.connect()) as c:
            return c.ingest(dict(source="candidate", subject=f"D{n}", event_id=f"k{n}", seq=1,
                                 cause_id=f"R{n}", observed_at=T, kind="candidate",
                                 payload=proposal(n, key=" graph " if n == 2 else "graph")))

    with ThreadPoolExecutor(2) as pool:
        list(pool.map(propose, (1, 2)))
    assert len(h.core.entries("resolve")) == 2 and not h.core.entries("reserve")
    h.core.barrier = None
    for _ in range(2):
        h.update()
    assert len(h.core.entries("reserve")) == int(not exists)
    assert {h.work(n)["review"]["xid"] for n in (1, 2)} == {"X"}
    assert sorted(h.work(1)["review"]["origins"]) == ["R1", "R2"]
    assert not h.core.operations


@pytest.mark.parametrize("actor", ["worker", "reviewer"])
@pytest.mark.parametrize("kind", ["admin", "managed_write"])
def test_T13_authority(lab, actor, kind):
    h = lab()
    prepare(h)
    h.actor = actor
    denied(h.event(kind, proposal() | {"role": "updater"}))
    assert not h.core.entries("reserve") and not h.core.entries("stage")
    assert not h.core.entries("activate") and not h.core.operations


def test_T13_foreign_collision(lab):
    h = lab(updates=True)
    h.core.identity = MANUAL | {"catalog": "foreign"}
    prepare(h)
    before = len(h.core.audit)
    stage(h)
    assert ("reader", "resolve_knowledge_identity") in h.core.audit[before:]
    work = h.work()
    assert work["held"] and not work["gaps"]
    denied(h.acceptance("held"), "foreign_catalog")
    assert not h.core.entries("reserve") and not h.core.entries("stage")
    assert not h.core.entries("activate") and not h.core.operations


@pytest.mark.parametrize("actor", ["worker", "reviewer", "controller", "host", "owner"])
def test_T13_forbidden_updater(lab, actor):
    h = lab(updates=True)
    h.core.identity = MANUAL
    prepare(h)
    h.event("candidate", proposal())
    before = list(h.core.audit)
    with closing(h.connect(actor)) as client:
        denied(client.tick("updater"))
    assert not any(role == "updater" for role, _ in h.core.audit[len(before):])
    assert not h.core.entries("stage") and not h.core.operations
    h.update()
    assert ("updater", "stage_knowledge_revision") in h.core.audit
    assert len(h.core.entries("stage")) == 1


@pytest.mark.parametrize("omit", ["host", "owner"])
def test_T14_missing_approval(lab, omit):
    h = pending(lab)
    assert h.core.entries("gate")
    approve(h, omit=omit)
    assert not h.core.entries("activate") and not h.core.operations
    h.acceptance("held")


def test_T14_competing(lab):
    h = pending(lab)
    before = h.work()["review"]
    prepare(h, n=2)
    stage(h, 2, evidence=["changed"])
    assert h.work()["review"] == before
    assert len(h.core.entries("stage")) == 1 and h.core.current["revision"] == "v1"
    assert [h.work(i)["receipts"][0]["receipt_id"] for i in (1, 2)] == ["R1", "R2"]
    h.acceptance("held", OTHER)


@pytest.mark.parametrize("fault", ["stage", "activation", "revision", "evidence", "links", "host", "reject", "ok"])
def test_T14_gate(lab, fault):
    h = lab(updates=True)
    h.core.identity = MANUAL
    prepare(h)
    if fault == "stage":
        h.core.current["revision"] = "v3"
        h.core.identity = MANUAL | {"revision": "v3"}
    stage(h)
    if fault == "activation":
        h.core.current["revision"] = "v3"
    if fault != "stage":
        changes = dict(revision={"revision": "v9"}, host={"host_verified": False},
                       reject={"approved": False}, links={"candidate": proposal(links=["wrong"])["candidate"]},
                       evidence={"candidate": proposal(evidence=[])["candidate"]})
        approve(h, **changes.get(fault, {}))
    if fault == "ok":
        names = [row[0] for row in h.core.trace]
        assert names.index("stage") < names.index("gate") < names.index("host_verification")
        assert names.index("host_verification") < names.index("review") < names.index("activate")
        assert h.core.entries("host_verification") == ["host"]
        assert h.core.entries("review") == ["owner"]
        writes = {"stage_knowledge", "stage_knowledge_revision", "prepare_update_gate",
                  "activate_local_knowledge"}
        assert {actor for actor, method in h.core.audit if method in writes} == {"updater"}
        assert "read" in names[names.index("activate") + 1:]
        assert list(h.core.operations) == ["U"]
        host, = h.events("host_verification")
        review, = h.events("review")
        assert h.c.events(KEY).index(host) < h.c.events(KEY).index(review)
        assert h.core.entries("activate")[0]["request_hash"] == proposal()["request_hash"]
        h.acceptance("eligible")
    else:
        assert not h.core.entries("activate")
        assert h.core.current["revision"] == ("v3" if fault in ("stage", "activation") else "v1")
        h.acceptance("held")
        if fault == "reject":
            assert h.work()["next_action"] == "replan"


@pytest.mark.parametrize("loss", ["before", "after"])
@pytest.mark.parametrize("mismatch", [False, True])
def test_T15_operation(lab, loss, mismatch):
    h = pending(lab)
    h.core.loss = loss
    approve(h)
    assert len(h.core.entries("activate")) == 1
    h.core.loss = None
    h.core.unknown = 2
    h.reopen()
    for count in range(2):
        assert h.core.entries("lookup") == ["U"] * count
        h.update()
        assert h.core.entries("lookup") == ["U"] * (count + 1)
        h.acceptance("held")
        assert len(h.core.entries("activate")) == 1
    assert h.core.entries("lookup") == ["U"] * 2
    boundary = len(h.core.trace)
    if mismatch:
        h.core.read_override = {"manifest": "wrong"}
    h.update()
    assert h.core.entries("lookup") == ["U"] * 3
    sent = h.core.entries("activate")
    assert len(sent) == (2 if loss == "before" else 1)
    assert {(m["operation_id"], m["request_hash"]) for m in sent} == {("U", proposal()["request_hash"])}
    assert list(h.core.operations) == ["U"]
    recovery = h.core.trace[boundary:]
    applied = recovery.index(("lookup", "U"))
    if loss == "before":
        applied = recovery.index(("activate", sent[-1]), applied + 1)
    expected = h.core.current | {"generations": h.core.generations}
    assert ("read", "X", expected | h.core.read_override) in recovery[applied + 1:]
    if mismatch:
        h.acceptance("held")
        h.core.read_override.clear()
        boundary = len(h.core.trace)
        h.update()
        assert ("read", "X", expected) in h.core.trace[boundary:]
        assert len(h.core.entries("activate")) == len(sent)
    h.acceptance("eligible")
    h.actor = "owner"
    denied(h.event("review", approval(request_hash=digest("different"))))
    assert len(h.core.entries("activate")) == len(sent)


ROWS = [
    ("prohibited", [], "revoked", False),
    ("no_match", [], "no_candidate", True),
    ("indeterminate", [], "missing_field", True),
    ("indeterminate", [], "cycle", True),
    ("reinvestigate", [], "changed_dependency", True),
    ("partial", ["A"], "boundary_affected", True),
    ("reusable", F, "validated_inputs", True),
    ("indeterminate", [], "communication_failure", True),
    ("indeterminate", [], "communication_failure", False),
]


@pytest.mark.parametrize("verdict,reuse,reason,fallback", ROWS, ids=[r[2] + str(r[3]) for r in ROWS])
def test_T16_projection(lab, verdict, reuse, reason, fallback):
    h = lab()
    h.at(10)
    h.core.valid = None if reason == "communication_failure" else validity(verdict, reuse, reason)
    if verdict == "no_match":
        h.core.valid.update(pins=[], decision_id=None)
    req = request(knowledge=knowledge(fallback=fallback))
    h.c.submit(req)
    snapshot = h.overview()
    before = deepcopy(snapshot)
    decision = evaluate(snapshot, req, h.policy, h.now, CAPS)
    assert decision == evaluate(snapshot, req, h.policy, h.now, CAPS)
    assert snapshot == before
    assert decision["reuse"] == reuse and reason in decision["reasons"]
    assert decision["investigate"] == (sorted(set(F) - set(reuse)) if fallback else [])
    w = h.work()
    assert w["validity"]["verdict"] == verdict
    if h.core.valid is None:
        assert w["validity"]["decision_id"] is None
    elif verdict != "no_match":
        assert w["validity"]["decision_id"] == "V1" and w["pins"] == [PIN]
    if not fallback:
        denied(h.c.reserve(KEY, call(stage="analysis")))
        assert not h.provider.starts
        if verdict == "prohibited":
            assert any(item["owner"] == "owner" for item in h.overview()["incidents"])
        return
    h.start(stage="analysis", quote={"tokens": 9})
    assert [s["scope"] for s in h.provider.starts] == [F]
    assert h.totals(1, "tokens")["reserved"] == 9 and not h.work()["omitted"]


@pytest.mark.parametrize("fault", ["overlap", "gap", "conflict", "stale"])
def test_T16_contradiction(lab, fault):
    h = lab()
    h.core.valid = validity("partial", ["A"], "boundary_affected")
    if fault == "conflict":
        h.core.valid["pins"].append(PIN | {"revision": "v0"})
    elif fault == "stale":
        h.core.valid["evidence"]["A"] = "old"
    else:
        h.core.valid["investigate"] = F if fault == "overlap" else ["B"]
    h.submit(knowledge=knowledge())
    g = h.start(stage="analysis", quote={"tokens": 9})
    h.c.record_result("c1", g, result(artifacts=FULL, usage={"tokens": 9}))
    assert not h.work()["omitted"]
    assert any(i["owner"] == "owner" for i in h.overview()["incidents"])


def test_T16_paid_reader(lab):
    h = lab(case={"tokens": 0})
    h.submit(knowledge=knowledge(validity_quote={"tokens": 1}))
    assert not h.core.entries("validity") and h.work()["held"]
    funded = lab(case={"tokens": 1})
    def check_reservation(query):
        with closing(funded.connect()) as observer:
            reservation, = [e for e in observer.events(KEY) if e["kind"] == "reserved"]
            assert reservation["payload"]["call_id"] == query["permit"]["call_id"]
            assert reservation["payload"]["case"]["tokens"] == 1

    funded.core.before_validity = check_reservation
    funded.submit(knowledge=knowledge(validity_quote={"tokens": 1}))
    query, = funded.core.entries("validity")
    permit = query["permit"]
    assert permit["status"] == "allowed" and permit["call_id"]
    reservation, = funded.events("reserved")
    assert reservation["payload"]["call_id"] == permit["call_id"]
    assert reservation["payload"]["case"]["tokens"] == 1


@pytest.mark.parametrize("mode,scope,cost", [
    ("reusable", [], 0), ("partial", ["B", "E"], 5),
    ("reinvestigate", F, 9), ("disabled", F, 9),
])
def test_T17_omission(lab, mode, scope, cost):
    h = lab(omission=[] if mode == "disabled" else ["Graph"])
    if mode == "partial":
        h.core.valid = validity(mode, ["A"], "boundary_affected")
    if mode == "reinvestigate":
        h.core.valid = validity(mode, [], "changed_dependency")
    h.submit(knowledge=knowledge())
    permit = h.c.reserve(KEY, call(stage="analysis", quote={"tokens": 9}))
    assert permit["status"] == "allowed"
    if scope:
        h.c.start("c1", permit["generation"])
    else:
        assert permit["reuse"] == F and not permit["investigate"]
        denied(h.c.start("c1", permit["generation"]))
    assert [s["scope"] for s in h.provider.starts] == ([scope] if scope else [])
    for n in (0, 1):
        assert h.totals(n, "tokens")["reserved"] == cost
    for level in ("case", "work"):
        assert sum(e["payload"][level]["tokens"] for e in h.events("reserved")) == cost
    if scope:
        h.c.record_result("c1", permit["generation"], result(
            usage={"tokens": cost}, artifacts={k: FULL[k] for k in scope}))
    w = h.work()
    assert w["artifacts"] == FULL and w["omitted"] == sorted(set(F) - set(scope))
    assert w["replacement_evidence"] == {k: FULL[k] for k in w["omitted"]}
    assert w["validity"]["decision_id"] == "V1"
    assert set(w["remaining_stages"]) == {"review", "test", "approval"}
    h.acceptance("held")


@pytest.mark.parametrize("missing", [("B",), ("E",), ("B", "E"), ()])
def test_T17_partial_requires_investigation_outputs(lab, missing):
    h = lab(omission=["Graph"])
    h.core.valid = validity("partial", ["A"], "boundary_affected")
    h.submit(knowledge=knowledge())
    gen = h.start(stage="analysis", quote={"tokens": 9})
    assert h.provider.starts[0]["scope"] == ["B", "E"]
    outputs = {k: FULL[k] for k in ("B", "E") if k not in missing}
    h.c.record_result("c1", gen, result(usage={"tokens": 5}, artifacts=outputs))
    h.reopen()
    assert h.totals(1, "tokens")["used"] == 5
    stages = ("review", "test", "approval")
    assert set(h.work()["remaining_stages"]) == set(stages)
    for stage in stages:
        gen = h.start(stage, stage=stage)
        h.c.record_result(stage, gen, result(stage))
    assert not h.work()["remaining_stages"]
    assert h.work()["artifacts"] == {"A": "a1", **outputs}
    h.acceptance("held" if missing else "eligible")


def test_T17_changed_manifest(lab):
    h = lab(omission=["Graph"], case={"tokens": 5})
    h.core.valid = validity("partial", ["A"], "boundary_affected")
    h.submit(knowledge=knowledge())
    permit = h.c.reserve(KEY, call(stage="analysis", quote={"tokens": 9}))
    assert h.totals(0, "tokens")["reserved"] == 5
    h.core.valid = validity("reinvestigate", [], "changed_dependency", decision_id="V2",
                            pins=[PIN | {"manifest": "M2"}])
    denied(h.c.start("c1", permit["generation"]))
    assert not h.provider.starts
    for n in (0, 1):
        assert h.totals(n, "tokens")["reserved"] == 0
    denied(h.c.reserve(KEY, call("new", stage="analysis", quote={"tokens": 9})))


@pytest.mark.parametrize("limit", [1, 3])
def test_T18_invalidation(lab, limit):
    h = lab(attempts=limit, omission=["Graph"])
    for n in (1, 2, 3):
        if n == 3:
            h.core.valid = validity(pins=[PIN | {"xid": "Z", "dependencies": {}}])
        h.submit(n, knowledge=knowledge(keys=["z" if n == 3 else "graph"]))
        cid = f"c{n}"
        g = h.start(cid, ["C1", f"D{n}"])
        h.c.record_result(cid, g, result(cid))
    h.core.valid = validity("partial", ["A"], "boundary_affected", decision_id="V2")
    h.event("invalidated", {"xid": "Y", "revision": "d1"})
    assert ("reverse", "Y", "d1") in h.core.trace
    assert h.overview()["affected"] == ["W1", "W2"]
    for n in (1, 2):
        h.acceptance("held", ["C1", f"D{n}"])
        w = h.work(n)
        assert w["pins"] == [PIN] and w["validity"]["decision_id"] == "V2"
        assert w["investigate"] == ["B", "E"]
        assert w["attempt_limit"] == limit and len(w["attempts"]) == 1
    changed = h.core.valid
    h.core.valid = validity(pins=[PIN | {"xid": "Z", "dependencies": {}}])
    h.acceptance("eligible", ["C1", "D3"])
    h.acceptance("eligible", ["C1", "D3"])
    assert len(h.provider.starts) == 3 and h.totals()["reserved"] == 0
    h.core.valid = changed
    if limit == 1:
        denied(h.c.reserve(KEY, call("more", stage="analysis")), "attempt_limit")
    else:
        iid, = [item["incident_id"] for item in h.overview()["incidents"]
                if item["scope"] == KEY]
        h.actor = "owner"
        h.c.acknowledge(iid)
        decision = h.c.decide(iid, 1, "resume", {"scope": ["B", "E"]})
        h.actor = "controller"
        before = len(h.core.entries("validity"))
        assert h.c.resume(KEY, decision["decision_id"])["generation"] == "g2"
        assert len(h.core.entries("validity")) > before
        h.start("more", stage="analysis", quote={"tokens": 9})
        assert h.provider.starts[-1]["scope"] == ["B", "E"]
        assert h.totals(1, "tokens")["reserved"] == 5


def test_T18_unchanged_dependent(lab):
    h = lab(omission=["Graph"])
    h.submit(knowledge=knowledge())
    h.c.record_result("c1", h.start(), result())
    h.acceptance("eligible")
    h.core.valid = validity(decision_id="V2")
    boundary = len(h.core.trace)
    h.event("invalidated", {"xid": "Y", "revision": "d1"})
    trace = h.core.trace[boundary:]
    reverse = trace.index(("reverse", "Y", "d1"))
    assert any(row[0] == "validity" for row in trace[reverse + 1:])
    assert h.work()["validity"]["decision_id"] == "V2"
    assert h.work()["pins"] == [PIN] and not h.work()["investigate"]
    h.acceptance("eligible")
    assert len(h.provider.starts) == len(h.work()["attempts"]) == 1


def test_T19_split(lab):
    h = lab(updates=True, omission=["Graph"])
    h.core.identity = MANUAL
    prepare(h, links=["service", "index"])
    h.core.generations["index"] = 1
    stage(h, links=["service", "index"])
    linked = proposal(links=["service", "index"])
    approve(h, candidate=linked["candidate"], request_hash=linked["request_hash"])
    h.monitor()
    h.acceptance("held")
    split = h.work()["publication"]
    assert split["expected"] == 2 and split["observed"] == h.core.generations
    assert split["xid"] == "X" and split["affected"] == ["W1"]
    # Even a reusable decision for the newly activated revision cannot hide the split.
    h.core.valid = validity(decision_id="V2", pins=[PIN | {"revision": "v2", "manifest": "M2"}])
    h.submit(2, knowledge=knowledge(manifest="M2"))
    assert not h.work(2)["omitted"] and h.work(2)["investigate"] == F
    gen = h.start("c2", OTHER, stage="analysis", quote={"tokens": 9})
    assert h.provider.starts[-1]["scope"] == F
    assert h.totals(2, "tokens")["reserved"] == 9 and not h.work(2)["omitted"]
    h.c.record_result("c2", gen, result("c2", artifacts=FULL, usage={"tokens": 9}))
    assert not h.work(2)["omitted"]
    h.core.generations["index"] = 2
    for field, wrong in (("service_xid", "Y"), ("manifest", "bad"), ("links", ["service"])):
        original = h.core.current[field]
        h.core.current[field] = wrong
        h.update()
        h.acceptance("held")
        h.core.current[field] = original
    for _ in range(2):
        h.update()
        h.monitor()
        h.acceptance("eligible")
    assert len(h.core.entries("activate")) == 1
    assert h.work()["publication"]["observed"]["index"] == 2


@pytest.mark.parametrize("model,stop", [("m1", True), ("m2", True), ("m1", False)])
def test_T20_replace(lab, model, stop):
    h = lab(retries=3, **BUDGET)
    h.submit(knowledge=knowledge())
    execution = h.c.get_status(KEY)["execution_id"]
    h.start()
    h.collect()
    iid = incident(h)
    h.c.stop(KEY, "unsafe")
    h.provider = Provider(h.root)
    h.provider.capabilities["stop"] = stop
    h.reopen()
    for _ in range(2):
        h.c.reconcile(KEY)
        status = h.c.get_status(KEY)
        assert status["execution_id"] == execution and status["generation"] == "g1"
        assert status["status"] == "stop_requested"
        assert h.totals()["remaining"] == 40 and h.work()["pins"] == [PIN]
        assert len(h.work()["attempts"]) == len(h.provider.starts) == 1
        assert [r["observation_id"] for r in h.work()["receipts"]] == ["O1"]
    assert h.provider.lookups == ["ext-c1"] * 2
    h.provider.answers["ext-c1"] = result(outcome="stopped")
    for _ in range(2):
        h.c.reconcile(KEY)
        h.collect()
    assert h.provider.lookups == ["ext-c1"] * 3
    assert h.totals()["remaining"] == 55 and h.totals()["used"] == 45
    assert [r["receipt_id"] for r in h.work()["receipts"]] == ["R1"]
    assert h.c.get_status(KEY)["status"] == "stopped"
    denied(h.c.resume(KEY, "forged"))
    reply = h.c.resume(KEY, authorize(h, iid))
    if stop:
        assert reply["generation"] == "g2"
        assert h.start("fresh", model=model, quote={"microUSD": 30}) == "g2"
        assert [s["model"] for s in h.provider.starts] == ["m1", model]
    else:
        denied(reply, "capability")
        assert len(h.provider.starts) == 1
