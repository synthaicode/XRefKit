"""Recover an original Responses receipt from the extension's local Runtime journal."""

from contextlib import closing, contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
from subprocess import SubprocessError
from time import monotonic, sleep
from uuid import UUID, uuid4

from xrefkit_openai_runtime.desktop_handoff import handoff_result
from xrefkit_openai_runtime.desktop_host import authenticated_owner
from xrefkit_openai_runtime.desktop_reconcile import reconcile_usage

from response_stop import request_stopped


_BINDING_FIELDS = ("runLog", "bindingRequest", "runSha256", "requestSha256")
_WORKSPACE_FIELDS = ("root", "target", "beforeSha256", "checkerSha256")
_IN_PROGRESS = {"queued", "in_progress"}
_PROVIDER_STATUSES = _IN_PROGRESS | {"completed", "incomplete", "failed", "cancelled"}


def _absolute(value):
    if not isinstance(value, str) or "\0" in value or not Path(value).is_absolute():
        raise ValueError("runtime_recovery_origin_unverified")
    return str(Path(value).resolve())


def _profile(config):
    # Include the scope of the actual host work along with admission and billing.
    identity = [_absolute(config[k]) if k in ("runLog", "bindingRequest") else config[k]
                for k in (*_BINDING_FIELDS, "scope", "project", "purpose")]
    identity.append(workspace_origin(config))
    return sha256(json.dumps(identity, ensure_ascii=True, sort_keys=True).encode("ascii")).hexdigest()


def workspace_origin(config):
    origin = config.get("workspaceOrigin")
    if not isinstance(origin, dict) or set(origin) != set(_WORKSPACE_FIELDS):
        raise ValueError("runtime_recovery_origin_unverified")
    root, target = (Path(_absolute(origin[key])) for key in ("root", "target"))
    if not root.is_dir() or not target.is_file() or not target.is_relative_to(root):
        raise ValueError("runtime_recovery_origin_unverified")
    if any(not isinstance(origin[key], str) or not re.fullmatch(r"[a-f0-9]{64}", origin[key])
           for key in ("beforeSha256", "checkerSha256")):
        raise ValueError("runtime_recovery_origin_unverified")
    return {**origin, "root": os.path.normcase(str(root)), "target": os.path.normcase(str(target))}


def _binding_fields(settings):
    return {
        key: _absolute(settings[key]) if key in ("runLog", "bindingRequest") else settings[key]
        for key in _BINDING_FIELDS
    }


def _identifier(value):
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,196}", value):
        return value
    return None


def _uuid(value):
    if isinstance(value, str):
        try:
            return str(UUID(value)) == value
        except ValueError:
            pass
    return False


def _response_id(value):
    return isinstance(value, str) and re.fullmatch(r"resp_[A-Za-z0-9_-]{1,195}", value) is not None


def record(config, request, execution, round_index, binding_settings, outcome, *, recoverable=True):
    """Link host metadata before sending and add received HTTP correlation when available."""
    owner = authenticated_owner()
    if not owner or not _uuid(request["sessionId"]) or not _uuid(request["requestId"]):
        raise ValueError("runtime_recovery_origin_unverified")
    if not isinstance(execution, str) or not re.fullmatch(r"[a-f0-9]{32}", execution):
        raise ValueError("runtime_recovery_origin_unverified")
    binding = _binding_fields(binding_settings)
    if any(not isinstance(binding[key], str) or not re.fullmatch(r"[a-f0-9]{64}", binding[key])
           for key in ("runSha256", "requestSha256")):
        raise ValueError("runtime_recovery_origin_unverified")
    profile = _profile(config)
    outcome = outcome or {}
    http = outcome.get("httpStatus")
    metadata = (
        _identifier(outcome.get("xRequestId")),
        _identifier(outcome.get("clientRequestId")),
        http if type(http) is int and 100 <= http <= 599 else None,
    )
    eligible = bool(recoverable and round_index > 0)
    uri = Path(config["journal"]).resolve().as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        origin = db.execute("""
            SELECT q.thread, q.turn, o.owner FROM desktop_request_v1 q
            JOIN desktop_owner_v1 o USING (execution) WHERE q.execution = ?
        """, (execution,)).fetchone()
        if origin != (request["sessionId"], request["requestId"], owner):
            raise ValueError("runtime_recovery_origin_unverified")
        db.execute("""
            CREATE TABLE IF NOT EXISTS vscode_response_recovery_v1 (
                sequence INTEGER PRIMARY KEY, execution TEXT NOT NULL UNIQUE,
                profile TEXT NOT NULL, owner TEXT NOT NULL, model TEXT NOT NULL,
                binding TEXT NOT NULL, deliverable INTEGER NOT NULL,
                x_request_id TEXT, client_request_id TEXT, http_status INTEGER
            )
        """)
        identity = (profile, owner, request["model"], json.dumps(binding, sort_keys=True), eligible)
        db.execute("""
            INSERT INTO vscode_response_recovery_v1
                (execution, profile, owner, model, binding, deliverable, x_request_id, client_request_id, http_status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(execution) DO UPDATE SET
                x_request_id=coalesce(x_request_id, excluded.x_request_id),
                client_request_id=coalesce(client_request_id, excluded.client_request_id),
                http_status=coalesce(excluded.http_status, http_status)
            WHERE profile=excluded.profile AND owner=excluded.owner AND model=excluded.model
                AND binding=excluded.binding AND deliverable=excluded.deliverable
        """, (execution, *identity, *metadata))
        actual = db.execute("""
            SELECT profile, owner, model, binding, deliverable FROM vscode_response_recovery_v1
            WHERE execution = ?
        """, (execution,)).fetchone()
        if actual != identity:
            raise ValueError("runtime_recovery_origin_unverified")


def _active_create(db, execution, profile, owner, thread, turn, model, purpose):
    return db.execute("""
        SELECT r.profile, r.owner, r.binding, r.client_request_id, r.x_request_id,
               a.attempt_id
        FROM vscode_response_recovery_v1 r
        JOIN desktop_request_v1 q USING (execution)
        JOIN desktop_owner_v1 o USING (execution)
        JOIN desktop_submission_v1 s USING (execution)
        JOIN desktop_attempt_v1 a USING (execution)
        WHERE r.execution=? AND r.profile=? AND r.owner=? AND o.owner=?
          AND q.thread=? AND q.turn=? AND r.model=? AND s.purpose=?
          AND s.response_id IS NULL AND s.provider_status IS NULL AND s.cost IS NULL
          AND s.reservation>0 AND a.purpose=s.purpose AND a.reservation=s.reservation
          AND a.not_sent=0 AND a.sequence=(
              SELECT max(sequence) FROM desktop_attempt_v1 WHERE execution=r.execution
          )
    """, (execution, profile, owner, owner, thread, turn, model, purpose)).fetchone()


def record_create_send(config, request, execution, client_request_id):
    """Retain the client correlation for the Runtime's current create attempt before sending."""
    owner = authenticated_owner()
    if not owner or not _uuid(client_request_id):
        return False
    profile = _profile(config)
    uri = Path(config["journal"]).resolve().as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE")
        claim = _active_create(db, execution, profile, owner, request["sessionId"],
                               request["requestId"], request["model"], config["purpose"])
        if claim is None:
            return False
        db.execute("""
            CREATE TABLE IF NOT EXISTS vscode_response_create_v1 (
                attempt_id TEXT PRIMARY KEY, execution TEXT NOT NULL,
                client_request_id TEXT NOT NULL UNIQUE,
                provider_request_id TEXT UNIQUE, response_id TEXT UNIQUE,
                provider_status TEXT, conflicted INTEGER NOT NULL DEFAULT 0
            )
        """)
        db.execute("""
            INSERT INTO vscode_response_create_v1 (attempt_id, execution, client_request_id)
            VALUES (?, ?, ?) ON CONFLICT DO NOTHING
        """, (claim["attempt_id"], execution, client_request_id))
        row = db.execute("""
            SELECT execution, client_request_id FROM vscode_response_create_v1 WHERE attempt_id=?
        """, (claim["attempt_id"],)).fetchone()
        return row is not None and tuple(row) == (execution, client_request_id)


def _context_json(context):
    def matches(pattern, value):
        return isinstance(value, str) and re.fullmatch(pattern, value) is not None

    keys = {"callId", "skill", "skillXid", "skillHash", "documents", "bodySha256"}
    if (not isinstance(context, dict) or set(context) != keys
            or not matches(r"call_[A-Za-z0-9_-]{1,195}", context["callId"])
            or not matches(r"[a-z0-9_.-]{1,100}", context["skill"])
            or not matches(r"[A-F0-9]{12}", context["skillXid"])
            or any(not matches(r"[a-f0-9]{64}", context[key]) for key in ("skillHash", "bodySha256"))):
        raise ValueError("runtime_context_evidence_invalid")
    documents = context["documents"]
    if (not isinstance(documents, list) or len(documents) > 3
            or any(not isinstance(doc, dict) or set(doc) != {"xid", "sha256"}
                   or not matches(r"[A-F0-9]{12}", doc["xid"])
                   or not matches(r"[a-f0-9]{64}", doc["sha256"]) for doc in documents)
            or len({doc["xid"] for doc in documents}) != len(documents)):
        raise ValueError("runtime_context_evidence_invalid")
    return json.dumps(context, sort_keys=True, separators=(",", ":"))


def record_create_receipt(config, request, execution, response_id, model, client_request_id,
                          provider_request_id, provider_status, *, context=None):
    """Retain a matched original HTTPS create receipt before Runtime receipt processing."""
    owner = authenticated_owner()
    if (not owner or model != request["model"] or not _uuid(client_request_id)
            or not (_identifier(provider_request_id) or context is not None and provider_request_id is None)
            or not _response_id(response_id)
            or provider_status not in _PROVIDER_STATUSES):
        return False
    context_json = _context_json(context) if context is not None else None
    profile = _profile(config)
    uri = Path(config["journal"]).resolve().as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE")
        claim = _active_create(db, execution, profile, owner, request["sessionId"],
                               request["requestId"], model, config["purpose"])
        if claim is None or not _has_table(db, "vscode_response_create_v1"):
            return False
        row = db.execute("""
            SELECT provider_request_id, response_id, provider_status, conflicted
            FROM vscode_response_create_v1 WHERE attempt_id=? AND execution=? AND client_request_id=?
        """, (claim["attempt_id"], execution, client_request_id)).fetchone()
        if row is None or row["conflicted"]:
            return False
        receipt = (provider_request_id, response_id, provider_status)
        if row["response_id"] is not None and tuple(row)[:3] != receipt:
            db.execute("UPDATE vscode_response_create_v1 SET conflicted=1 WHERE attempt_id=?",
                       (claim["attempt_id"],))
            return False
        if row["response_id"] is None:
            try:
                db.execute("""
                    UPDATE vscode_response_create_v1
                    SET provider_request_id=?, response_id=?, provider_status=? WHERE attempt_id=?
                """, (*receipt, claim["attempt_id"]))
            except sqlite3.IntegrityError:
                return False
        if context_json is not None:
            db.execute("""
                CREATE TABLE IF NOT EXISTS vscode_context_acceptance_v1 (
                    attempt_id TEXT PRIMARY KEY,
                    context_json TEXT NOT NULL
                )
            """)
            db.execute("""
                INSERT INTO vscode_context_acceptance_v1 (attempt_id, context_json)
                VALUES (?, ?) ON CONFLICT(attempt_id) DO NOTHING
            """, (claim["attempt_id"], context_json))
            stored = db.execute("""
                SELECT context_json FROM vscode_context_acceptance_v1 WHERE attempt_id=?
            """, (claim["attempt_id"],)).fetchone()
            if stored["context_json"] != context_json:
                raise ValueError("runtime_context_evidence_invalid")
        return True


def _has_table(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


@contextmanager
def original_create(journal, execution):
    """Hold a separate per-execution lock until the original Runtime write finishes."""
    if not isinstance(execution, str) or not re.fullmatch(r"[a-f0-9]{32}", execution):
        raise ValueError("runtime_recovery_origin_unverified")
    journal = journal.resolve()
    # A separate SQLite file keeps the OS-released lock independent of Runtime
    # ledger writes, including Stop. Keep the empty lock path stable on disk.
    lock = journal.with_name(f"{journal.name}.{execution}.create-lock")
    with closing(sqlite3.connect(lock, timeout=0)) as db:
        db.execute("BEGIN IMMEDIATE")
        yield


def _create_proof(db, row, profile, owner, purpose):
    if (not _has_table(db, "vscode_response_create_v1")
            or not _has_table(db, "desktop_attempt_v1") or row["stopped"]):
        return None
    claim = _active_create(db, row["execution"], profile, owner, row["thread"], row["turn"],
                           row["model"], purpose)
    if claim is None or claim["binding"] != row["binding"]:
        return None
    not_stopped = ("AND NOT EXISTS (SELECT 1 FROM desktop_stop_v1 WHERE execution=?)"
                   if _has_table(db, "desktop_stop_v1") else "")
    stop_parameters = (row["execution"],) if not_stopped else ()
    proof = db.execute(f"""
            SELECT c.client_request_id, c.provider_request_id, c.response_id, c.provider_status
            FROM vscode_response_create_v1 c
            WHERE c.attempt_id=? AND c.execution=? AND c.conflicted=0
              AND c.response_id IS NOT NULL AND c.provider_request_id IS NOT NULL
              AND NOT EXISTS (SELECT 1 FROM desktop_submission_v1 s
                              WHERE s.response_id=c.response_id AND s.execution<>c.execution)
              {not_stopped}
              AND NOT EXISTS (SELECT 1 FROM vscode_response_recovery_v1
                              WHERE profile=? AND owner=? AND sequence>?)
        """, (claim["attempt_id"], row["execution"], *stop_parameters, profile, owner, row["sequence"])).fetchone()
    if (proof is None or not _uuid(proof["client_request_id"]) or not _response_id(proof["response_id"])
            or not _identifier(proof["provider_request_id"]) or proof["provider_status"] not in _PROVIDER_STATUSES
            or (claim["client_request_id"] == proof["client_request_id"] and claim["x_request_id"]
                and claim["x_request_id"] != proof["provider_request_id"])):
        return None
    return proof


def _attach_create_receipt(journal, row, profile, owner, purpose):
    # Seed only ID/status from the saved original send. Runtime still owns reconciliation.
    with closing(sqlite3.connect(journal.resolve().as_uri() + "?mode=rw", uri=True)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE")
        if request_stopped(journal, owner, row["thread"], row["turn"]):
            return False
        proof = _create_proof(db, row, profile, owner, purpose)
        if proof is None:
            return False
        try:
            db.execute("""
                UPDATE desktop_submission_v1 SET response_id=?, provider_status=? WHERE execution=?
            """, (proof["response_id"], proof["provider_status"], row["execution"]))
        except sqlite3.IntegrityError:
            return False
        db.execute("""
            UPDATE vscode_response_recovery_v1 SET client_request_id=?, x_request_id=?, http_status=200
            WHERE execution=?
        """, (proof["client_request_id"], proof["provider_request_id"], row["execution"]))
        return True


def _latest(journal, profile, owner):
    if not journal.is_file():
        return None
    with closing(sqlite3.connect(journal.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        base = {"desktop_owner_v1", "desktop_request_v1", "vscode_response_recovery_v1"}
        if not base <= tables:
            return None
        submitted = "desktop_submission_v1" in tables
        submission_columns = ("s.response_id, s.provider_status, s.reservation, s.cost"
                              if submitted else
                              "NULL AS response_id, NULL AS provider_status, NULL AS reservation, NULL AS cost")
        submission_join = "LEFT JOIN desktop_submission_v1 s USING (execution)" if submitted else ""
        stopped = ("EXISTS (SELECT 1 FROM desktop_stop_v1 t WHERE t.execution=r.execution)"
                   if "desktop_stop_v1" in tables else "0")
        handoff = ("(SELECT h.completed FROM desktop_handoff_v1 h WHERE h.execution=r.execution)"
                   if "desktop_handoff_v1" in tables else "NULL")
        return db.execute(f"""
            SELECT r.*, q.thread, q.turn, {submission_columns},
                {stopped} AS stopped, {handoff} AS handoff
            FROM vscode_response_recovery_v1 r
            JOIN desktop_request_v1 q USING (execution)
            JOIN desktop_owner_v1 o USING (execution)
            {submission_join}
            WHERE r.profile=? AND r.owner=? AND o.owner=?
            ORDER BY r.sequence DESC LIMIT 1
        """, (profile, owner, owner)).fetchone()


def _hold(reason, **details):
    return {"status": "hold", "reason": reason, **details}


def _details(row):
    details = {"requestId": row["turn"], "sessionId": row["thread"], "executionId": row["execution"]}
    if _response_id(row["response_id"]):
        details["responseId"] = row["response_id"]
    if row["provider_status"]:
        details["providerStatus"] = row["provider_status"]
    if row["reservation"] is not None:
        details["reservationMicrousd"] = row["reservation"]
    if row["cost"] is not None and not (row["provider_status"] == "cancelled" and row["cost"] == 0):
        details["costMicrousd"] = row["cost"]
    for column, key in (("x_request_id", "xRequestId"), ("client_request_id", "clientRequestId"),
                        ("http_status", "httpStatus")):
        if row[column] is not None:
            details[key] = row[column]
    return details


def _context_acceptance(journal, row, profile, owner):
    """Return known acceptance for the verified turn, independent of its final outcome."""
    with closing(sqlite3.connect(journal.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if not _has_table(db, "vscode_context_acceptance_v1"):
            return None
        rows = db.execute("""
            SELECT c.context_json, p.response_id, p.provider_status, r.execution
            FROM vscode_context_acceptance_v1 c
            JOIN vscode_response_create_v1 p USING (attempt_id)
            JOIN desktop_attempt_v1 a ON a.attempt_id=c.attempt_id AND a.execution=p.execution
            JOIN vscode_response_recovery_v1 r ON r.execution=p.execution
            JOIN desktop_request_v1 q ON q.execution=r.execution
            JOIN desktop_owner_v1 o ON o.execution=r.execution
            WHERE r.profile=? AND r.owner=? AND o.owner=? AND r.binding=?
              AND q.thread=? AND q.turn=? AND r.deliverable=1 AND r.model=?
              AND a.not_sent=0 AND p.conflicted=0
            LIMIT 2
        """, (profile, owner, owner, row["binding"], row["thread"], row["turn"], row["model"])).fetchall()
    if len(rows) != 1:
        return None
    raw, response_id, status, execution = rows[0]
    if not _response_id(response_id) or status not in _PROVIDER_STATUSES:
        return None
    try:
        context = json.loads(raw)
        if _context_json(context) != raw:
            return None
    except (TypeError, ValueError):
        return None
    return {**context, "requestId": row["turn"], "sessionId": row["thread"],
            "responseId": response_id, "executionId": execution, "providerStatus": status}


def _deliverable_text(payload):
    # Recovery retrieves only final text. A pending function call remains in the
    # original workflow, where the extension owns its input and side effects.
    if not isinstance(payload, dict) or not isinstance(payload.get("output"), list):
        return None
    text = []
    for item in payload["output"]:
        if not isinstance(item, dict):
            return None
        if item.get("type") == "reasoning":
            continue
        if (item.get("type") != "message" or item.get("role") != "assistant"
                or item.get("status") not in (None, "completed")
                or not isinstance(item.get("content"), list)):
            return None
        for part in item["content"]:
            if (not isinstance(part, dict) or part.get("type") != "output_text"
                    or not isinstance(part.get("text"), str)):
                return None
            text.append(part["text"])
    result = "".join(text)
    return result if result.strip() and len(result) <= 100000 else None


def _bound_candidate(config, check_binding, gate):
    owner = authenticated_owner()
    if not owner or not gate():
        return None
    journal = Path(config["journal"])
    try:
        profile = _profile(config)
    except (ValueError, OSError):
        return None
    row = _latest(journal, profile, owner)
    if row is None or row["model"] not in config["prices"]:
        return None
    try:
        pinned = json.loads(row["binding"])
        if _binding_fields(pinned) != pinned:
            return None
        settings = {**config, **pinned}
        if check_binding(settings) is False:
            return None
    except (KeyError, TypeError, ValueError, OSError, SubprocessError):
        return None
    if not gate():
        return None
    return owner, journal, profile, row, settings


def _stopped(journal, owner, row):
    return row["stopped"] or request_stopped(journal, owner, row["thread"], row["turn"])


def probe(config, check_binding, gate):
    """Check for an eligible local record without writes, API requests or reconciliation."""
    candidate = _bound_candidate(config, check_binding, gate)
    if candidate is None:
        return {"eligible": False}
    owner, journal, profile, row, _ = candidate
    latest = _latest(journal, profile, owner)
    if (latest is None or (latest["execution"], latest["binding"]) != (row["execution"], row["binding"])
            or not latest["deliverable"] or latest["handoff"] is not None or _stopped(journal, owner, latest)):
        return {"eligible": False}
    status, response_id = latest["provider_status"], latest["response_id"]
    if response_id is None and status is None and latest["reservation"]:
        with closing(sqlite3.connect(journal.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            proof = _create_proof(db, latest, profile, owner, config["purpose"])
            if proof is not None:
                status, response_id = proof["provider_status"], proof["response_id"]
    if gate() and _response_id(response_id) and status in _IN_PROGRESS | {"completed"}:
        return {"eligible": True, "responseId": response_id}
    return {"eligible": False}


def recover(config, transport_factory, cost, parse, check_binding, gate, deadline, *, deliver=None):
    """Read a known provider ID, settle its original claim, and hand off eligible text once."""
    candidate = _bound_candidate(config, check_binding, gate)
    if candidate is None:
        return _hold("owner_or_binding_unverified")
    owner, journal, profile, row, settings = candidate

    def current():
        try:
            if _profile(config) != profile:
                return None
        except (ValueError, OSError):
            return None
        newest = _latest(journal, profile, owner)
        if newest is not None and (newest["execution"], newest["binding"]) == (row["execution"], row["binding"]):
            return newest
        return None

    def stopped(candidate):
        return _stopped(journal, owner, candidate)

    details = _details(row)
    if (row["response_id"] is None and row["provider_status"] is None and row["reservation"]
            and not stopped(row) and gate() and monotonic() < deadline):
        try:
            with original_create(journal, row["execution"]):
                _attach_create_receipt(journal, row, profile, owner, config["purpose"])
        except sqlite3.OperationalError as error:
            if error.sqlite_errorcode not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise
        candidate = current()
        if candidate is None:
            return _hold("origin_unconfirmed", **details)
        row = candidate
        details = _details(row)
    context_acceptance = _context_acceptance(journal, row, profile, owner)
    if context_acceptance is not None:
        details["contextAcceptance"] = context_acceptance
    original_id = row["response_id"]
    initially_stopped = stopped(row)
    if initially_stopped and (not original_id or "costMicrousd" in details):
        return _hold("origin_stopped", **details)
    if row["handoff"] is not None and "costMicrousd" in details:
        return ({"status": "already_delivered", **details} if row["handoff"] else
                _hold("handoff_unconfirmed", **details))
    if not original_id:
        reason = "proved_not_submitted" if row["provider_status"] == "not_submitted" else "response_unconfirmed"
        return _hold(reason, **details)
    if "responseId" not in details:
        return _hold("response_unconfirmed", **details)

    transport = transport_factory(config, None, lambda payload: cost(payload, row["model"]), parse)
    transport.deadline = deadline
    capture_id = uuid4().hex
    sequence = 0

    def capture(method, status, body):
        nonlocal sequence
        sequence += 1
        file = f"{row['turn']}-recovery-{capture_id}-wire-{sequence}-{method.lower()}-http-{status}.json"
        with (journal.parent / file).open("xb") as stream:
            stream.write(body)

    transport.capture_response = capture

    transport.gate = lambda: gate() and current() is not None

    def authorized(latest):
        if not gate() or monotonic() >= deadline or latest is None:
            return False
        try:
            return check_binding(settings) is not False
        except (ValueError, OSError, SubprocessError):
            return False

    def active():
        latest = current()
        return authorized(latest) and not stopped(latest)

    def get_known(requested):
        if requested != original_id or not authorized(current()):
            raise OSError("recovery request no longer active")
        return transport.retrieve(requested)

    outcome = {}
    while gate() and monotonic() < deadline and current() is not None:
        outcome = reconcile_usage(journal, row["execution"], row["thread"], row["turn"], owner, get_known)
        latest = current()
        if (outcome.get("reason") or outcome.get("provider_status") not in _IN_PROGRESS
                or latest is None or stopped(latest)):
            break
        sleep(min(0.25, max(0, deadline - monotonic())))
    if outcome.get("provider_status") is not None:
        details["providerStatus"] = outcome["provider_status"]
    if outcome.get("cost_microusd") is not None:
        details["costMicrousd"] = outcome["cost_microusd"]
    latest = current()
    if latest is None:
        return _hold("origin_unconfirmed", **details)
    if stopped(latest):
        return _hold("origin_stopped", **details)
    if outcome.get("provider_status") != "completed" or outcome.get("reason"):
        return _hold(outcome.get("reason") or "response_not_completed", **details)
    if latest["handoff"] is not None:
        return ({"status": "already_delivered", **details} if latest["handoff"] else
                _hold("handoff_unconfirmed", **details))
    if not row["deliverable"] or not active():
        return _hold("origin_unconfirmed", **details)
    if getattr(transport, "payload", None) is None:
        # A previous reconciliation may have settled before this invocation. Use
        # the original provider ID to verify the type of the saved Runtime text.
        try:
            get_known(original_id)
        except (OSError, ValueError):
            return _hold("retrieval_unconfirmed", **details)
    payload = transport.payload
    if (not isinstance(payload, dict) or payload.get("id") != original_id
            or payload.get("status") != "completed"):
        return _hold("response_unconfirmed", **details)
    text = _deliverable_text(payload)
    if not text:
        return _hold("workspace_continuation_required", **details)

    accepted = None

    def accept(thread, turn, saved_text):
        nonlocal accepted
        if (thread, turn, saved_text) != (row["thread"], row["turn"], text) or not active():
            return False
        result = {"status": "recovered", "text": text, **details}
        if deliver is not None and not deliver(result):
            return False
        accepted = result
        return True

    outcome = handoff_result(journal, row["execution"], row["thread"], row["turn"], active, accept)
    if outcome == "handed_off":
        return accepted or {"status": "already_delivered", **details}
    return _hold(outcome, **details)
