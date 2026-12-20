"""Real Desktop admission, submission and billing with offline provider I/O."""
from contextlib import closing
import sqlite3
from uuid import UUID

import pytest

from xrefkit_openai_runtime.desktop_admission import Request
from xrefkit_openai_runtime.desktop_dispatch import (
    BudgetQuote, DesktopDispatch, GenerationNotSent, ProviderReceipt,
)
from xrefkit_openai_runtime.desktop_reconcile import reconcile_usage
from xrefkit_openai_runtime.runtime_bridge import DesktopBridge


ORIGIN = ("thread", "turn", "owner")
T = 1797724800


class Host:
    """Trusted lookup, clock and original-turn probes. No provider credentials."""
    def __init__(self, root):
        self.path = root / "desktop.sqlite"
        self.now = T
        self.origin = ORIGIN
        self.sent = []
        self.claims = []
        self.reads = []
        self.cancelled = []
        self.capabilities = dict(tokens="strict", stop=True, tools=True, artifacts=True, writes=True)
        self.cap = 100
        self.price = 60
        self.mode = "complete"
        self.receipt = None

    def clock(self):
        return self.now

    def original_turn(self):
        return self.origin

    def retrieve(self, response_id):
        self.reads.append(response_id)
        if self.receipt is None:
            raise OSError("unknown")
        return self.receipt

    def cancel(self, response_id):
        self.cancelled.append(response_id)
        return ProviderReceipt(response_id, "in_progress", None)

    def submit(self, execution, request):
        if self.mode == "unsent":
            raise GenerationNotSent
        with closing(sqlite3.connect(self.path)) as db:
            claim, = db.execute(
                "SELECT attempt_id FROM desktop_attempt_v1 WHERE execution=? AND not_sent=0",
                (execution,)).fetchall()
            self.claims.append((execution, claim[0]))
        self.sent.append((execution, request))
        if self.mode == "lost":
            raise OSError("reply lost")
        if self.mode == "pending":
            return ProviderReceipt("resp_1", "in_progress", None)
        return ProviderReceipt("resp_" + str(len(self.sent)), "completed", 45, "report")

    def dispatch(self):
        return DesktopDispatch(lambda _: BudgetQuote("analysis", self.cap, self.price), self.submit)

    def bridge(self):
        return DesktopBridge(self.dispatch(), self.path, self)

    def assignment(self, n=1, model="m1", independent=False):
        request = Request(str(UUID(int=n)), model, "private prompt 883a")
        execution, _ = request.acquire(self.path, *ORIGIN[:2], owner=ORIGIN[2])
        call = dict(call_id=f"c{n}", attempt_id=f"a{n}", stage="create", model=model,
                    request_id=request.request_id, text=request.text, external_id=execution,
                    quote={"microUSD": self.price}, scope=["A"], hypothesis="verify", delta="new", expected=[])
        permit = dict(status="allowed", generation="g1", call_id=call["call_id"], expires_at=T + 30,
                      thread=ORIGIN[0], turn=ORIGIN[1], owner=ORIGIN[2],
                      independent=independent, required=["stop"])
        return call, permit

    def usage(self, call):
        return reconcile_usage(self.path, call["external_id"], *ORIGIN, self.retrieve)


@pytest.fixture
def host(tmp_path):
    return Host(tmp_path)


@pytest.mark.parametrize("mode", ["lost", "complete"])
def test_T01_durable_claim(host, mode):
    host.mode = mode
    call, permit = host.assignment()
    first = host.bridge().start(call, permit)
    replay = host.bridge().start(call, permit)
    execution = call["external_id"]
    assert first["external_id"] == replay["external_id"] == execution
    assert first["physical_attempt_id"] == replay["physical_attempt_id"]
    assert first["physical_attempt_id"]
    assert host.claims == [(execution, first["physical_attempt_id"])]
    assert len(host.sent) == 1 and host.sent[0][0] == execution
    assert host.sent[0][1] == Request(call["request_id"], "m1", call["text"])
    assert call["text"] not in str(replay)
    if mode == "lost":
        assert first["status"] == replay["status"] == "unknown"
        assert host.usage(call)["status"] == "hold_reconciliation"
        assert host.bridge().start(*host.assignment(2))["status"] == "held"
    else:
        assert replay["usage"] == {"microUSD": 45}
        assert host.usage(call)["cost_microusd"] == 45
    assert len(host.sent) == 1


@pytest.mark.parametrize("fault", ["purpose", "unsent"])
def test_T03_proved_unsent(host, fault):
    if fault == "purpose":
        host.cap = 59
    else:
        host.mode = "unsent"
    reply = host.bridge().start(*host.assignment())
    assert reply["status"] == "held" and reply["settlement"] == "unsent"
    assert ("budget_exceeded" if fault == "purpose" else "generation_preflight_failed") in reply["reasons"]
    assert not host.sent
    host.mode, host.cap, host.price = "complete", 100, 100
    fresh = host.bridge().start(*host.assignment(2))
    assert fresh["usage"] == {"microUSD": 45}
    assert len(host.sent) == 1


def test_T03_settle_once(host):
    host.mode = "pending"
    call, permit = host.assignment()
    bridge = host.bridge()
    first = bridge.start(call, permit)
    assert first["usage"] is None
    assert bridge.start(*host.assignment(2))["status"] == "held"
    host.receipt = ProviderReceipt("resp_1", "completed", 45, "report", verified_model="m1")
    for _ in range(2):
        assert host.usage(call)["cost_microusd"] == 45
        reply = bridge.lookup(first["external_id"])
        assert reply["usage"] == {"microUSD": 45}
        assert reply["receipt_id"] == "resp_1"
    host.mode = "complete"
    host.price = 56
    assert bridge.start(*host.assignment(3))["status"] == "held"
    host.price = 55
    assert bridge.start(*host.assignment(4))["usage"] == {"microUSD": 45}
    assert len(host.sent) == 2


@pytest.mark.parametrize("origin", [None, ("thread", "other", "owner")])
def test_T08_original_turn(host, origin):
    dependent = host.assignment()
    independent = host.assignment(2, independent=True)
    host.origin = origin
    assert host.bridge().start(*dependent)["status"] == "held"
    assert not host.sent
    assert host.bridge().start(*independent)["usage"] == {"microUSD": 45}
    assert [execution for execution, _ in host.sent] == [independent[0]["external_id"]]


@pytest.mark.parametrize("elapsed", [29, 30])
def test_T08_expiry(host, elapsed):
    call, permit = host.assignment(independent=True)
    host.now += elapsed
    reply = host.bridge().start(call, permit)
    if elapsed == 29:
        assert reply["usage"] == {"microUSD": 45} and len(host.sent) == 1
    else:
        assert reply["status"] == "held" and "expired" in reply["reasons"]
        assert not host.sent


def test_T08_cancel_is_not_stop_proof(host):
    host.mode = "pending"
    call, permit = host.assignment()
    bridge = host.bridge()
    external = bridge.start(call, permit)["external_id"]
    assert bridge.cancel(external)["status"] == "stop_requested"
    assert host.cancelled == ["resp_1"]
    assert host.usage(call)["status"] == "hold_reconciliation"
    host.receipt = ProviderReceipt("resp_1", "completed", 7, "late")
    for _ in range(2):
        reply = bridge.lookup(external)
        assert reply["usage"] == {"microUSD": 7}
        assert reply["receipt_id"] == "resp_1"
    assert len(host.sent) == 1 and host.usage(call)["cost_microusd"] == 7


@pytest.mark.parametrize("probe", ["unmetered", "exit", "unknown", "strict"])
def test_T09_enforcement(host, probe):
    call, permit = host.assignment()
    permit["required"] = sorted(host.capabilities)
    call["quote"]["tokens"] = None if probe == "unknown" else 20
    if probe != "unknown":
        host.capabilities["tokens"] = probe
    reply = host.bridge().start(call, permit)
    if probe == "strict":
        assert reply["usage"]["microUSD"] == 45 and len(host.sent) == 1
    else:
        assert reply["status"] in ("denied", "held")
        assert ("quote" if probe == "unknown" else "capability") in reply["reasons"]
        assert not host.sent
        host.capabilities["tokens"] = "strict"
        host.price = 100
        assert host.bridge().start(*host.assignment(2))["usage"] == {"microUSD": 45}


@pytest.mark.parametrize("model,stop", [("m1", True), ("m2", True), ("m1", False)])
def test_T20_new_adapter(host, model, stop):
    host.mode = "pending"
    call, permit = host.assignment()
    original = host.bridge().start(call, permit)
    external = original["external_id"]
    replacement = host.bridge()
    for _ in range(2):
        assert replacement.lookup(external)["status"] == "unknown"
    assert host.reads == ["resp_1", "resp_1"] and len(host.sent) == 1
    host.receipt = ProviderReceipt("resp_1", "completed", 45, "report", verified_model="m1")
    saved = replacement.lookup(external)
    assert saved["physical_attempt_id"] == original["physical_attempt_id"]
    assert saved["usage"] == {"microUSD": 45}
    assert host.usage(call)["cost_microusd"] == 45
    host.mode, host.price = "complete", 55
    host.capabilities["stop"] = stop
    fresh, authorization = host.assignment(2, model=model)
    authorization["generation"] = "g2"
    reply = replacement.start(fresh, authorization)
    if stop:
        assert reply["usage"] == {"microUSD": 45}
        assert [req.model for _, req in host.sent] == ["m1", model]
    else:
        assert reply["status"] in ("held", "denied") and len(host.sent) == 1
