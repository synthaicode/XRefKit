"""Direct Sol client. Cache only explicitly shared, stable input."""
import datetime
import hashlib
import http.client
import json
import os
from pathlib import Path

MODEL = "gpt-6.2-sol"


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def build_request(prompt, *, shared_context=None):
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("Expected nonempty prompt")
    body = dict(model=MODEL, store=False, reasoning={"effort": "medium"},
                input=[{"role": "user", "content": [{"type": "input_text", "text": prompt}]}],
                max_output_tokens=8000, prompt_cache_options={"mode": "explicit"})
    if shared_context is not None:
        if not isinstance(shared_context, str) or not shared_context.strip():
            raise ValueError("Expected nonempty shared context")
        body["prompt_cache_key"] = "xrefkit-v1-" + digest(shared_context)[:40]
        body["input"] = [{"role": "user", "content": [
            {"type": "input_text", "text": shared_context,
             "prompt_cache_breakpoint": {"mode": "explicit", "ttl": "30m"}},
            {"type": "input_text", "text": prompt},
        ]}]
    return body


def respond(prompt, dest, *, shared_context=None):
    body = build_request(prompt, shared_context=shared_context)
    key = os.environ["OPENAI_API_KEY"].strip()
    full = (shared_context or "") + prompt
    if not key or key in full:
        raise ValueError("Missing key or key present in input")
    conn = http.client.HTTPSConnection("api.openai.com", timeout=180)
    try:
        conn.request("POST", "/v1/responses", json.dumps(body).encode(),
                     {"Authorization": "Bearer " + key, "Content-Type": "application/json"})
        response = conn.getresponse()
        data = json.loads(response.read())
        usage = data.get("usage") or {}
        record = dict(time=datetime.datetime.now().astimezone().isoformat(),
                      http_status=response.status, request_id=response.getheader("x-request-id"),
                      model=data.get("model"), status=data.get("status"),
                      service_tier=data.get("service_tier"), usage=usage,
                      error_code=(data.get("error") or {}).get("code"),
                      input_sha256=digest(full),
                      cache_policy="shared-30m" if shared_context else "single-use",
                      shared_sha256=digest(shared_context) if shared_context else None)
        Path(dest).with_suffix(".usage.json").write_text(json.dumps(record, indent=2), encoding="utf8")
        if (response.status, data.get("status"), data.get("model")) != (200, "completed", MODEL):
            raise ValueError("Responses request failed or incomplete. Check usage record.")
        text = "".join(y["text"] for x in data["output"] for y in x.get("content", [])
                       if y["type"] == "output_text")
        if not text.strip() or key in text:
            raise ValueError("Invalid model output")
        return text
    finally:
        conn.close()
