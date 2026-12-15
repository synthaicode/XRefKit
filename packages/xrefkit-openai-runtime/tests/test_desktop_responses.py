from http.client import HTTPException

import pytest

from xrefkit_openai_runtime.desktop_admission import Request
from xrefkit_openai_runtime.desktop_dispatch import ProviderReceipt
from xrefkit_openai_runtime.desktop_responses import ResponsesTransport, host


def test_routes_use_original_identity_and_confirmed_usage(monkeypatch):
    calls = []
    receipts = iter([
        {"model": "effective-model", "id": "resp_original", "status": "queued", "background": True, "usage": None},
        {"model": "effective-model", "id": "resp_original", "status": "completed", "background": True,
         "usage": {"input_tokens": 19, "output_tokens": 13},
         "output": [{"type": "message", "role": "assistant",
                     "content": [{"type": "output_text", "text": "result"}]}]},
        {"model": "effective-model", "id": "resp_original", "status": "cancelled", "background": True, "usage": None},
    ])

    def wire(method, path, timeout, body, *, project):
        calls.append((method, path, timeout, body, project))
        return 200, next(receipts)

    monkeypatch.setattr(host, "_background_request", wire)
    transport = ResponsesTransport("fixture-project", lambda value: value["usage"]["output_tokens"], 3, expected_model="effective-model")
    assert transport.submit("execution", Request("new", "effective-model", "task")) == ProviderReceipt(
        "resp_original", "queued", None, background=True,
    )
    assert transport.retrieve("resp_original") == ProviderReceipt(
        "resp_original", "completed", 13, "result", True,
    )
    assert transport.cancel("resp_original") == ProviderReceipt(
        "resp_original", "cancelled", None, background=True,
    )
    assert calls == [
        ("POST", "/v1/responses", 3,
         {"model": "effective-model", "input": "task", "background": True, "store": True,
          "service_tier": "default"}, "fixture-project"),
        ("GET", "/v1/responses/resp_original", 3, None, "fixture-project"),
        ("POST", "/v1/responses/resp_original/cancel", 3, None, "fixture-project"),
    ]


@pytest.mark.parametrize("reply", [
    (200, {"model": "effective-model", "id": "resp_other", "status": "cancelled"}),
    (200, {"model": "effective-model", "id": "resp_original", "status": {"unexpected": True}}),
    (429, {"error": {"message": "fixture failure"}}),
    HTTPException("fixture connection interrupted"),
])
def test_retrieval_failure_holds_without_retry(monkeypatch, reply):
    calls = []

    def wire(*args, **kwargs):
        calls.append(args)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(host, "_background_request", wire)
    transport = ResponsesTransport("fixture-project", lambda _: None, 3, expected_model="effective-model")
    with pytest.raises(OSError):
        transport.retrieve("resp_original")
    assert len(calls) == 1
    with pytest.raises(OSError):
        transport.cancel("resp_other/../unexpected")
    assert len(calls) == 1


def test_unconfirmed_price_preserves_terminal_original_response(monkeypatch):
    monkeypatch.setattr(host, "_background_request", lambda *args, **kwargs: (
        200, {"model": "effective-model", "id": "resp_original", "status": "cancelled", "usage": {}},
    ))

    def unknown_price(_):
        raise ValueError("no matching tariff")

    assert ResponsesTransport("fixture-project", unknown_price, 3, expected_model="effective-model").retrieve("resp_original") == (
        ProviderReceipt("resp_original", "cancelled", None)
    )
