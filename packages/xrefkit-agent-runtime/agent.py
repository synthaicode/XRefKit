"""Responses runtime with read-only catalog access and optional host workspace calls."""

import argparse
import base64
import copy
import hashlib
import json
import os
import re
import sqlite3
import struct
import sys
from contextlib import closing
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from threading import Lock

if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import providers
import workspace_protocol
from xrefkit.mcp.catalog import XRefCatalog


PROVIDER = "azure-openai"
SKILL = "work_progress_coordination"
DEFINITION = "A4D902C7E651"
PACKAGE = "xrefkit.skills.project_management"
SOURCE = "installed_skill_package"
XID = "62A9D4E7B103"
TITLE = "Persistence and receiving-route handoff"
# SHA-256 of the reviewed, Core-normalized D4E8A1C63B57 body.
STARTUP_HASH = "997a171481fed8e726440616dacb7b261e1136fe690012931d0d752e554edd64"
LIMIT = 20_000_000
SOL_ENDPOINT_SHA256 = "2e09b96520a1f3178d32bf4b8975b8ad46b10d56acf67a218d9ea8e5aca3349c"


def azure_managed(profile, now):
    """P8-V07-04 applies only to the opted-in resource during the approved JST window."""
    if "budgetPeriod" not in profile:
        return False
    require(profile["budgetPeriod"] == "sol-20261220"
            and profile.get("provider") == "azure-openai"
            and profile.get("deployment") == "gpt-6.2-sol-1"
            and isinstance(profile.get("endpoint"), str)
            and digest(profile["endpoint"]) == SOL_ENDPOINT_SHA256
            and profile.get("reserveMicrousd") == 1_250_000, "invalid_budget")
    instant = datetime.fromisoformat(now.replace("Z", "+00:00"))
    require(datetime(2026, 12, 13, 13, tzinfo=timezone.utc) <= instant
            < datetime(2026, 12, 20, 15, tzinfo=timezone.utc), "budget_period_inactive")
    return True



READS = (("get_skill", "skill_id", SKILL), ("get_document_by_xid", "xid", XID))
TOOLS = [
    dict(name=name, description="Read public catalog content", parameters=dict(
        type="object", properties={key: dict(type="string", enum=[value])},
        required=[key], additionalProperties=False))
    for name, key, value in READS
]
_catalog_lock = Lock()
_event_lock = Lock()


class Hold(Exception):
    """Only fixed local reason codes may be exposed to the caller."""


def require(condition, reason):
    if not condition:
        raise Hold(reason)


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def timestamp():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def identifier(value):
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", value):
        key = os.environ.get("AZURE_OPENAI_API_KEY")
        if not key or key not in value:
            return value
    return None


def dimensions(data, media):
    if media == "image/png" and data.startswith(b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR"):
        if len(data) >= 45 and data.endswith(b"\0\0\0\0IEND\xaeB\x60\x82"):
            return struct.unpack_from(">II", data, 16)
    if media == "image/jpeg" and data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9"):
        pos = 2
        while pos + 3 < len(data) and data[pos] == 255:
            pos += 1
            marker = data[pos]
            if marker == 255:
                continue
            pos += 1
            size = int.from_bytes(data[pos:pos + 2], "big")
            if size < 2 or pos + size > len(data) or marker == 0xDA:
                break
            if marker in (0xC0, 0xC1, 0xC2) and size >= 8:
                return struct.unpack_from(">HH", data, pos + 3)
            pos += size
    raise Hold("invalid_image")


def image_hashes(images):
    require(isinstance(images, list) and len(images) <= 3, "invalid_images")
    hashes = []
    remaining = 48 * 1024
    for item in images:
        require(set(item) == {"mediaType", "data"}, "invalid_image")
        data = item["data"]
        require(isinstance(data, str) and len(data) <= 65536, "invalid_image")
        binary = base64.b64decode(data, validate=True)
        remaining -= len(binary)
        require(remaining >= 0 and base64.b64encode(binary).decode() == data, "invalid_image")
        require(all(0 < n <= 1024 for n in dimensions(binary, item["mediaType"])), "invalid_image")
        hashes.append(hashlib.sha256(binary).hexdigest())
    return hashes


def bound_microusd(body):
    """Trial allowance, recomputed over all replayed input at each dispatch."""
    if body["max_output_tokens"] != 2048:
        raise ValueError("unknown_output_bound")
    units = len(encode(body).encode("utf-8")) + 2048
    for item in body["input"]:
        if item.get("role") != "user":
            continue
        for part in item["content"]:
            if part["type"] == "input_image":
                match = re.fullmatch(r"data:image/(?:png|jpeg);base64,([a-zA-Z0-9+/=]+)",
                                     part["image_url"])
                if not match:
                    raise ValueError("unknown_image_bound")
                units += 8192 - len(match[1])
    return 8 * units + 24 * 2048


def reserve(profile, body, request_id, step):
    amount = profile["reserveMicrousd"]
    bound = bound_microusd(body)
    require(type(bound) is int and 0 < bound <= amount, "insufficient_coverage")
    # Keep every reservation, including interrupted and indeterminate dispatches.
    with closing(sqlite3.connect(profile["ledger"])) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS reservations (
            request_id TEXT NOT NULL, step INTEGER NOT NULL, timestamp TEXT NOT NULL,
            prior INTEGER NOT NULL, amount INTEGER NOT NULL CHECK(amount > 0))""")
        prior, used = db.execute(
            "SELECT coalesce(max(prior),0), coalesce(sum(amount),0) FROM reservations"
        ).fetchone()
        prior = max(prior, profile["priorMicrousd"])
        now = timestamp()
        if not azure_managed(profile, now):
            require(prior + used + amount <= LIMIT, "budget_exceeded")
        db.execute("INSERT INTO reservations VALUES (?,?,?,?,?)",
                   (request_id, step, now, prior, amount))
    return bound


@lru_cache(maxsize=4)
def build_catalog(root, builder):
    return builder(root, discover_packages=True)


def public_skill(entry):
    zone = entry["zone_metadata"]
    require(entry["skill_id"] == SKILL and entry["definition_xid"] == DEFINITION
            and entry["package_id"] == PACKAGE and zone["source"] == SOURCE
            and zone["package_id"] == PACKAGE and not zone.get("identity_conflict"),
            "unapproved_skill")
    return {k: entry[k] for k in ("skill_id", "definition_xid", "package_id",
                                  "title", "summary", "maturity")}


def context(root, progress):
    # Serialize cache misses, including simultaneous first calls for the same root.
    with _catalog_lock:
        catalog = build_catalog(root.resolve(), XRefCatalog.build)
    startup = catalog.get_startup_context()["startup_contract_pack"]["body"]
    require(digest(startup) == STARTUP_HASH, "unapproved_startup")
    progress("get_startup_context", source="D4E8A1C63B57", sha256=STARTUP_HASH)
    selected, = [s for s in catalog.list_skills() if s["skill_id"] == SKILL]
    metadata = encode(public_skill(selected))
    progress("list_skills", source=SKILL, sha256=digest(metadata))
    return catalog, startup + "\n" + metadata


def lookup(catalog, name):
    if name == "get_skill":
        entry = catalog.get_skill(SKILL)
        metadata = public_skill(entry)
        content = entry["skill_content"]
        require(re.search(r"\]\([^)\r\n]*#xid-" + XID + r"\)", content), "missing_link")
        require(digest(content) == entry["definition_content_hash"], "changed_definition")
        return encode(metadata) + "\n" + content, content
    doc = catalog.get_document_by_xid(XID)
    # Core omits paths from public XRefDocument responses.
    require(doc["xid"] == XID and doc["title"] == TITLE
            and not {"path", "source", "package_id", "zone_metadata", "error"}.intersection(doc)
            and doc["content"].strip() and digest(doc["content"]) == doc["content_hash"],
            "unapproved_document")
    return f"{XID} {TITLE}\n" + doc["content"], doc["content"]


def response_fields(raw):
    """Capture safe wire evidence even when the provider parser rejects output."""
    error = raw.get("error") or {}
    details = raw.get("incomplete_details") or {}
    usage = raw.get("usage") or {}
    return dict(responseId=identifier(raw.get("id")),
                providerStatus=identifier(raw.get("status")) or "unknown",
                errorCode=identifier(error.get("code")) if isinstance(error, dict) else None,
                incompleteReason=identifier(details.get("reason")) if isinstance(details, dict) else None,
                usage={k: usage[k] for k in ("input_tokens", "output_tokens", "total_tokens")
                       if isinstance(usage, dict) and type(usage.get(k)) is int})


def fixture(profile, body):
    step = sum(item.get("type") == "function_call_output" for item in body["input"])
    workspace = any(tool["name"] == workspace_protocol.LIST for tool in body["tools"])
    reads = ((workspace_protocol.LIST, "path", "."),) if workspace else READS
    if step < len(reads):
        name, key, value = reads[step]
        item = dict(type="function_call", id=f"fc_{step}", call_id=f"call_{step}",
                    name=name, arguments=encode({key: value}), status="completed")
    else:
        if workspace:
            count = len(json.loads(body["input"][-1]["output"])["entries"])
            text = f"[fixture] Workspace entries: {count}."
        else:
            text = f"[fixture] Simulated reads of {SKILL} and {XID}."
        item = dict(type="message", id="msg_fixture", role="assistant", status="completed",
                    content=[dict(type="output_text", annotations=[], text=text)])
    return dict(id=f"resp_fixture_{step}", status="completed", error=None, output=[item],
                usage=dict(input_tokens=0, output_tokens=0, total_tokens=0))


def _validate_profile(profile, reason):
    root = Path(profile["root"])
    rounds = profile["maxRounds"]
    require(root.is_absolute() and root.is_dir() and profile["provider"] == PROVIDER
            and profile["skills"] == [SKILL] and type(rounds) is int and rounds > 0
            and re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", profile["deployment"]), reason)
    return root, rounds


def run(profile, request, *, transport, emit, workspace=None, comparison=False):
    offline = transport is fixture
    rid = identifier(request.get("requestId")) if isinstance(request, dict) else None
    base = dict(requestId=rid, actor="runtime", provider=PROVIDER, fixture=offline)
    path = None

    def record(row):
        with _event_lock, path.open("a", encoding="utf-8") as log:
            log.write(encode(row) + "\n")

    def progress(stage, **fields):
        event = dict(base, type="progress", stage=stage, timestamp=timestamp(),
                     status="progress", **fields)
        record(event)
        emit(event)

    reason = "invalid_profile"
    try:
        ledger = Path(profile["ledger"])
        require(ledger.is_absolute() and not ledger.is_dir(), "invalid_ledger")
        path = Path(str(ledger) + (".offline" if offline else "") + ".events.jsonl")
        root, rounds = _validate_profile(profile, reason)
        if not offline:
            require(profile["enableLive"] is True and os.getenv("AZURE_OPENAI_API_KEY", "").strip(),
                    "live_disabled")
            prior, amount = profile.get("priorMicrousd"), profile.get("reserveMicrousd")
            require(type(prior) is int and prior >= 0 and type(amount) is int and amount > 0,
                    "invalid_budget")
            if not azure_managed(profile, timestamp()):
                require(prior + amount <= LIMIT, "budget_exceeded")

        reason = "invalid_request"
        require(rid and request["model"] == PROVIDER and isinstance(request["prompt"], str)
                and request["prompt"].strip(), reason)
        images = request["images"]
        selected = callable(workspace) and "workspace" in request
        if selected and offline:
            require(not {"commands", "inspect", "pm"}.intersection(request["workspace"]), "invalid_request")
        tools = workspace_protocol.tools(request["workspace"]) if selected else TOOLS
        progress("request" if comparison else "catalog_load", role="user", promptSha256=digest(request["prompt"]),
                 imageSha256=image_hashes(images))
        reason = "catalog_unavailable"
        messages = [dict(role="user", text=request["prompt"], images=images)]
        if comparison:
            require(not offline and not selected and "workspace" not in request, "invalid_request")
            tools = []
        else:
            catalog, startup = context(root, progress)
            messages.insert(0, dict(role="user", text=startup, images=[]))
        seen = set()
        inspections = workspace_protocol.InspectionCounts()
        command_feedback_count = 0
        pm_sequence = [workspace_protocol.PM, workspace_protocol.DOC]
        for step in range(1, rounds + 1):
            reason = "invalid_provider_request"
            # Advertise only the next permitted lookup. Past calls stay in history.
            available = tools if selected or comparison else tools[len(seen):len(seen)+1]
            _, body = providers.build_request(profile, messages, available)
            if not offline:
                reason = "reservation_unavailable"
                bound = reserve(profile, body, rid, step)
                progress("reserved", step=step, boundMicrousd=bound,
                         reserveMicrousd=profile["reserveMicrousd"])
            reason = "provider_outcome_unknown"
            progress("dispatch", step=step, sha256=digest(encode(body)))
            if not offline and "budgetPeriod" in profile:
                azure_managed(profile, timestamp())
            raw = transport(profile, body)
            reason = "invalid_provider_response"
            progress("response", step=step, role="assistant", **response_fields(raw))
            parsed = providers.parse_response(PROVIDER, raw, workspace=selected)
            calls, text = parsed["calls"], parsed["text"]
            require(not (comparison and calls), "unauthorized_call")
            if not calls:
                # A reply is not evidence of a lookup or a workspace operation.
                require(text.strip(), "incomplete_reads")
                terminal = dict(base, type="result", status="completed", timestamp=timestamp())
                counts = inspections.summary()
                if counts:
                    terminal["inspectionCounts"] = counts
                record(dict(terminal, sha256=digest(text)))
                return dict(terminal, text=text)

            # Reject entire batches before any host operation can take effect.
            require(len(calls) == 1 and (selected or len(seen) < len(READS)), "unexpected_calls")
            call = calls[0]
            cid = identifier(call["id"])
            require(cid and cid not in seen, "unauthorized_call")
            name, args = call["name"], call["arguments"]
            if selected:
                reason = "unauthorized_call"
                try:
                    workspace_protocol.validate_arguments(name, args, tools)
                except workspace_protocol.CommandArgumentRejection as rejection:
                    require(command_feedback_count < 2, "unauthorized_call")
                    command_feedback_count += 1
                    output = rejection.output
                else:
                    if name in (workspace_protocol.PM, workspace_protocol.DOC):
                        require(pm_sequence and pm_sequence.pop(0) == name, "unauthorized_call")
                    progress(name, role="tool", step=step)
                    try:
                        result = workspace(name, copy.deepcopy(args), cid)
                        output = workspace_protocol.output(name, result, args)
                        if name == workspace_protocol.INSPECT:
                            inspections.observe(json.loads(output))
                        if name in (workspace_protocol.PM, workspace_protocol.DOC):
                            progress("mcp_verified", role="tool", callId=cid, source=name,
                                     sha256=digest(result["text"]), outputSha256=digest(output))
                    except Exception:
                        raise Hold("workspace_failed") from None
            else:
                expected, key, value = READS[len(seen)]
                require(name == expected and args == {key: value}, "unauthorized_call")
                reason = "lookup_failed"
                output, content = lookup(catalog, name)
                progress(name, role="tool", callId=cid, source=value, sha256=digest(content),
                         outputSha256=digest(output), definitionXid=DEFINITION)
            seen.add(cid)
            messages.extend([dict(role="assistant", text=text, calls=calls),
                             dict(role="tool", id=cid, output=output)])
        reason = "round_limit"
    except Hold as exc:
        reason = str(exc)
    except KeyboardInterrupt:
        reason = "interrupted"
    except Exception:
        # Never forward exception text, provider messages or catalog paths.
        pass
    terminal = dict(base, type="held", status="held", timestamp=timestamp(), reason=reason)
    if path is not None:
        try:
            record(terminal)
        except (OSError, ValueError):
            terminal["reason"] = "evidence_unavailable"
    return terminal


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--comparison", action="store_true")
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--workspace", action="store_true")
    parser.add_argument("--profile-sha256")
    args = parser.parse_args()
    if args.offline:
        os.environ.pop("AZURE_OPENAI_API_KEY", None)

    def emit(event):
        sys.stdout.buffer.write((encode(event) + "\n").encode("utf-8"))
        sys.stdout.buffer.flush()

    request = {}
    try:
        request = json.loads(sys.stdin.buffer.readline().decode("utf-8"))
        require(args.config.is_absolute(), "invalid_config")
        if (args.workspace or args.comparison) and args.profile_sha256 is not None:
            profile_bytes = args.config.read_bytes()
            require(hashlib.sha256(profile_bytes).hexdigest() == args.profile_sha256, "invalid_config")
            profile = json.loads(profile_bytes.decode("utf-8"))
        else:
            profile = json.loads(args.config.read_text(encoding="utf-8"))
    except Exception:
        emit(dict(type="held", actor="runtime", reason="invalid_input", timestamp=timestamp(),
                  requestId=identifier(request.get("requestId")) if isinstance(request, dict) else None,
                  fixture=args.offline))
        return
    workspace = None
    if args.workspace and isinstance(request, dict) and "workspace" in request:
        workspace = workspace_protocol.stdio(request.get("requestId"), emit, sys.stdin.buffer)
    emit(run(profile, request, transport=fixture if args.offline else providers.send,
             emit=emit, workspace=workspace, comparison=args.comparison))


if __name__ == "__main__":
    main()
