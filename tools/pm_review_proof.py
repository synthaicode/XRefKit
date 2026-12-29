"""Deterministic PM checks and a single-batch stdio MCP server."""

import hashlib
import json
import os
import sys


_TYPES = {
    "exact_equal": (str, str),
    "set_equal": (list, list),
    "compare_number": (int, int),
    "verify_count": (list, int),
    "verify_quote": (str, str),
    "verify_reference": (str, list),
}


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _name(value):
    return type(value) is str and bool(value.strip())


def _object(value, *keys):
    _require(type(value) is dict and value.keys() == set(keys), "Invalid object fields")


def _mapping(value):
    _require(type(value) is dict and all(map(_name, value)), "Invalid named mapping")


def _json_types(value):
    # json.dumps silently coerces tuples and non-string object keys.
    if type(value) is dict:
        for key, item in value.items():
            _require(type(key) is str, "Invalid JSON key")
            _json_types(item)
    elif type(value) is list:
        for item in value:
            _json_types(item)
    else:
        _require(value is None or type(value) in (str, int, float, bool), "Invalid JSON")


def _encode(value):
    try:
        _json_types(value)
        return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except RecursionError as exc:
        raise ValueError("Excessive JSON nesting") from exc


def _digest(value):
    return hashlib.sha256(_encode(value).encode("ascii")).hexdigest()


def _keys(keys, checks):
    _require(type(keys) is list and all(_name(k) and k in checks for k in keys),
             "Invalid check list")
    _require(len(keys) == len(set(keys)), "Repeated check key")


def _validate(method, a, b):
    _require(_name(method) and _TYPES.get(method) == (type(a), type(b)),
             "Invalid method or operand types")
    if method == "verify_count":
        _require(b >= 0, "Negative count")
    if method in ("set_equal", "verify_reference"):
        for items in (a, b) if method == "set_equal" else (b,):
            _require(all(type(v) is str for v in items), "Expected strings")
            if method == "set_equal":
                _require(len(items) == len(set(items)), "Duplicate set member")


def _evaluate(method, a, b):
    if method == "exact_equal":
        return a == b
    if method == "set_equal":
        return set(a) == set(b)
    if method == "compare_number":
        return (a > b) - (a < b)
    if method == "verify_count":
        return len(a) == b
    if method == "verify_quote":
        return bool(a) and a in b
    if method == "verify_reference":
        return a in b
    raise ValueError("Unknown method")


def _prepare(plan):
    _object(plan, "scope", "documents", "checks", "required")
    docs, checks, required = plan["documents"], plan["checks"], plan["required"]
    _require(_name(plan["scope"]) and required, "Missing scope or requirements")
    hashes = {}
    for mapping in (docs, checks, required):
        _mapping(mapping)
    for name, doc in docs.items():
        _mapping(doc)
        hashes[name] = _digest(doc)
    for keys in required.values():
        _keys(keys, checks)
        _require(keys, "Empty requirement")

    prepared = {}
    for key, spec in checks.items():
        _object(spec, "method", "left", "right")
        metadata = dict(scope=plan["scope"], method=spec["method"], method_version=1)
        operands = []
        for side in ("left", "right"):
            loc = spec[side]
            _require(type(loc) is list and len(loc) == 2 and all(map(_name, loc)),
                     "Invalid location")
            doc, field = loc
            _require(doc in docs and field in docs[doc], "Unknown location")
            metadata[side] = dict(location=loc.copy(), document_sha256=hashes[doc])
            operands.append(docs[doc][field])
        _validate(spec["method"], *operands)
        prepared[key] = (_digest(metadata), metadata, operands)
    return prepared


def execute(plan, requests):
    """Validate every check, then run only requested identities in stable order."""
    prepared = _prepare(plan)
    _require(type(requests) is list, "Expected requests list")
    batches = {}
    for request in requests:
        _object(request, "id", "checks")
        finding = request["id"]
        _require(_name(finding) and finding in plan["required"] and finding not in batches,
                 "Unknown or repeated finding")
        _keys(request["checks"], prepared)
        batches[finding] = request["checks"]

    rows, links = {}, []
    for finding in sorted(batches):
        for key in sorted(batches[finding]):
            cid, metadata, operands = prepared[key]
            if cid not in rows:
                result = _evaluate(metadata["method"], *operands)
                rows[cid] = dict(metadata, check_id=cid, result=result)
            links.append(dict(id=finding, key=key, check_id=cid))
    return dict(plan_sha256=_digest(plan), executions=list(rows.values()), links=links)


def gate(plan, ledger, submission):
    """Rebuild complete evidence from PM requirements before judging observations."""
    try:
        _require(type(plan) is dict and type(plan.get("required")) is dict, "Invalid plan")
        required = plan["required"]
        expected = execute(plan, [dict(id=f, checks=ks) for f, ks in required.items()])
        _require(_encode(ledger) == _encode(expected), "Ledger differs from required proof")
        results = {row["check_id"]: row["result"] for row in expected["executions"]}
        truth = {(e["id"], e["key"]): results[e["check_id"]] for e in expected["links"]}

        _object(submission, "status", "findings")
        _require(_name(submission["status"]) and submission["status"] in ("pass", "blocked"),
                 "Invalid submission status")
        _require(type(submission["findings"]) is list, "Expected findings list")
        seen, errors = set(), []
        for item in submission["findings"]:
            _object(item, "id", "results")
            finding, observed = item["id"], item["results"]
            _require(_name(finding) and finding in required and finding not in seen,
                     "Unknown or repeated finding")
            seen.add(finding)
            _mapping(observed)
            _require(observed.keys() == set(required[finding]), "Incorrect result coverage")
            for key, value in observed.items():
                want = truth[finding, key]
                _require(type(value) is type(want), "Incorrect result type")
                if value != want:
                    errors.append(f"Incorrect observation for {finding!r}, {key!r}")
        _require(seen == required.keys(), "Missing finding")
    except ValueError as exc:
        return dict(status="hold", reasons=[str(exc)])
    if errors:
        return dict(status="contradicted", reasons=errors)
    return dict(status="verified", reasons=[], submission_status=submission["status"])


_TOOL = {
    "name": "check",
    "description": "Run all requested PM checks in one batch.",
    "inputSchema": {
        "type": "object", "required": ["requests"], "additionalProperties": False,
        "properties": {"requests": {"type": "array", "items": {
            "type": "object", "required": ["id", "checks"], "additionalProperties": False,
            "properties": {"id": {"type": "string"}, "checks": {
                "type": "array", "items": {"type": "string"}, "uniqueItems": True,
            }},
        }}},
    },
}


def _unique(pairs):
    obj = dict(pairs)
    _require(len(obj) == len(pairs), "Duplicate JSON key")
    return obj


def _call(params):
    if type(params) is dict and "_meta" in params:
        _require(type(params["_meta"]) is dict, "Invalid _meta")
        params = params.copy()
        del params["_meta"]
    _object(params, "name", "arguments")
    _require(params["name"] == "check", "Unknown tool")
    args = params["arguments"]
    _object(args, "requests")
    with open("/sources/assignment.json", encoding="utf-8") as source:
        assignment = json.load(source, object_pairs_hook=_unique)
    _require(type(assignment) is dict, "Invalid assignment")
    return _encode(execute(assignment.get("proof_plan"), args["requests"]))


def main():
    used = False
    for line in sys.stdin:
        reply = {"jsonrpc": "2.0", "id": None}
        try:
            msg = json.loads(line, object_pairs_hook=_unique)
            _require(type(msg) is dict and msg.get("jsonrpc") == "2.0"
                     and _name(msg.get("method")), "Invalid RPC")
            if "id" not in msg:
                continue
            _require(type(msg["id"]) in (int, str), "Invalid RPC id")
            reply["id"] = msg["id"]
            method, params = msg["method"], msg.get("params", {})
            _require(type(params) is dict, "Invalid params")
            if method == "initialize":
                version = params.get("protocolVersion")
                supported = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")
                reply["result"] = dict(
                    protocolVersion=version if version in supported else supported[-1],
                    capabilities={"tools": {}}, serverInfo=dict(name="pm-review-proof", version="1"),
                )
            elif method == "ping":
                reply["result"] = {}
            elif method == "tools/list":
                reply["result"] = {"tools": [_TOOL]}
            elif method == "tools/call":
                _require(not used, "Batch already sealed")
                data = _call(params)
                with open("/home/j5/proof.json", "x", encoding="utf-8") as output:
                    used = True
                    if output.write(data) != len(data):
                        raise OSError("Incomplete ledger")
                    output.flush()
                    os.fsync(output.fileno())
                reply["result"] = {"content": [dict(type="text", text=data)]}
            else:
                reply["error"] = dict(code=-32601, message="Method not found")
        except (ValueError, RecursionError):
            reply["error"] = dict(code=-32602, message="Invalid request or unavailable batch")
        except OSError:
            reply["error"] = dict(code=-32603, message="Proof storage unavailable")
        print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    main()
