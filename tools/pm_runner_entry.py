"""Submit a frozen order with execute(state, order, root, authorize=check).

Use a private persistent state directory separate from the staged source root.
check(order_copy) must return True before dispatch and again before publication.
For offline D/T01–T09 reviews pass invoke=fake_review. T10 takes no overrides.
A completed verdict is a review candidate only. Denial requires a new attempt ID.
"""

from contextlib import closing
from copy import deepcopy
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import stat
import time

from . import pm_coverage, pm_fixed_review as fixed, pm_formal_runner as formal, pm_isolation


def _nonblank(value):
    return isinstance(value, str) and value.strip()


def _validate(order, root, options, invoke):
    fields = "plan runner checklist_sha256 expires_at artifacts".split()
    if type(order) is dict and "isolation" in order:
        fields.append("isolation")
        if not pm_isolation.valid(order["isolation"]) or invoke is not None:
            raise ValueError("invalid live isolation order")
    fixed._exact(order, fields)
    expiry = order["expires_at"]
    if (order["runner"] != "pm_fixed_review" or type(expiry) not in (int, float)
            or not 0 < expiry < math.inf):
        raise ValueError("invalid runner or expiry")
    plan = order["plan"]
    fixed._exact(plan, "project revision attempt_id version view files".split())
    key = plan["attempt_id"]
    if (not isinstance(key, str) or not fixed._TOKEN.fullmatch(key) or key.endswith(".")
            or re.fullmatch(r"CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]", key.split(".")[0], re.I)):
        raise ValueError("unsafe attempt id")

    view, files = plan["view"], plan["files"]
    if view == "T10":
        fixed._exact(files, ())
        fixed._revision(plan["revision"])
        if ("isolation" in order or options is not None or invoke is not None or plan["version"] != "9.11"
                or not _nonblank(plan["project"])):
            raise ValueError("invalid collection plan")
        conditions = {"T10": "collection"}
        mode = "deterministic"
    else:
        try:
            fixed._inputs(plan, root)
        except OSError as exc:
            raise ValueError("invalid staged input") from exc
        conditions = fixed._DESIGN if view == "D" else pm_coverage.conditions(view)
        mode = "offline-injected" if invoke is not None else "live-podman"
    raw = json.dumps(conditions, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    if order["checklist_sha256"] != sha256(raw.encode()).hexdigest():
        raise ValueError("checklist mismatch")

    fixed._exact(order["artifacts"], files)
    ids = set()
    for role, file in files.items():
        item = order["artifacts"][role]
        fixed._exact(item, "id version sha256 path stage".split())
        stage = "submitted" if role in ("design", "tests") else "approved"
        if (not _nonblank(item["id"]) or item["id"] in ids or not _nonblank(item["version"])
                or item["stage"] != stage or item["path"] != file["path"]
                or item["sha256"] != file["sha256"]):
            raise ValueError(f"invalid artifact for {role}")
        ids.add(item["id"])
    return "isolated" if "isolation" in order else mode


def _database(state, root):
    state, source = fixed._plain(state), root.resolve()
    if state == source or source in state.parents or state in source.parents:
        raise ValueError("overlapping state and input")
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name != "nt" and state.stat().st_mode & 0o077:
        raise ValueError("expected private state directory")
    for suffix in ("", "-journal", "-wal", "-shm"):
        path = state / (".orders" + suffix)
        if os.path.lexists(path):
            info = fixed._plain(path).lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("unsafe order database")
    return sqlite3.connect(state / ".orders", isolation_level=None)


def _allowed(db, key, order, authorize):
    try:
        allowed = authorize(deepcopy(order)) is True and time.time() < order["expires_at"]
    except Exception:
        allowed = False
    if not allowed:
        db.execute("UPDATE orders SET denied=1 WHERE id=?", (key,))
        return False
    return db.execute("SELECT denied FROM orders WHERE id=?", (key,)).fetchone() == (0,)


def _bound(order, record, provenance):
    selected = record.get("selected")
    return (selected in pm_isolation.METHODS and provenance == "live-" + selected
            and all(record.get(k) == v for k, v in order["isolation"].items())
            and all(record.get(k) == order["plan"][k] for k in ("attempt_id", "revision", "version"))
            and record.get("method") in ("auto", selected)
            and (selected != "workspace" or (record["requires"] == ["workspace"]
                                             and record.get("warning") == pm_isolation.WARNING)))


def execute(state: Path, order: dict, root: Path, *, options=None, invoke=None, authorize,
            environment=None) -> dict:
    order = deepcopy(order)
    mode = _validate(order, root, options, invoke)
    key = order["plan"]["attempt_id"]
    frozen = json.dumps(order, sort_keys=True)
    hold = dict(status="hold", verdict=None)
    route = {}
    if mode == "isolated":
        route.update(policy=deepcopy(order["isolation"]), environment=deepcopy(environment))
        hold["isolation"] = pm_isolation.evidence(order["plan"], order["isolation"],
                                                  "dispatch not authorized")
    with closing(_database(state, root)) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS orders (
            id TEXT PRIMARY KEY, frozen TEXT, mode TEXT, denied INTEGER DEFAULT 0)""")
        # Commit the binding before calling either external function.
        db.execute("INSERT OR IGNORE INTO orders(id,frozen,mode) VALUES(?,?,?)",
                   (key, frozen, mode))
        saved, origin, denied = db.execute(
            "SELECT frozen,mode,denied FROM orders WHERE id=?", (key,)).fetchone()
        if saved != frozen or origin != mode:
            raise ValueError("attempt order or invocation mode changed")
        if route:
            db.execute("CREATE TABLE IF NOT EXISTS denials(id TEXT PRIMARY KEY, evidence TEXT)")
        if denied or not _allowed(db, key, order, authorize):
            if route:
                db.execute("INSERT OR IGNORE INTO denials VALUES(?,?)",
                           (key, json.dumps(hold["isolation"])))
                hold["isolation"] = json.loads(db.execute(
                    "SELECT evidence FROM denials WHERE id=?", (key,)).fetchone()[0])
            return hold
        result = formal.dispatch(state, deepcopy(order["plan"]), root,
                                 options=options, invoke=invoke, **route)
        if route and type(result) is dict and type(result.get("isolation")) is dict:
            hold["isolation"] = deepcopy(result["isolation"])
            hold["isolation"]["reasons"].append("publication withheld")
        if not _allowed(db, key, order, authorize):
            if route:
                db.execute("INSERT OR REPLACE INTO denials VALUES(?,?)",
                           (key, json.dumps(hold["isolation"])))
            return hold
        if type(result) is not dict:
            return hold
        if not route and result.get("provenance") != mode:
            return hold
        if any(k not in result or result[k] != order["plan"][k]
               for k in ("attempt_id", "project", "revision", "view")):
            return hold
        if result.get("status") not in ("completed", "hold"):
            return hold
        if route:
            record = result.get("isolation", {})
            selected = record.get("selected")
            if selected is None and result["status"] == "hold" and record.get("reasons"):
                return dict(status="hold", verdict=None, isolation=deepcopy(record))
            if not _bound(order, record, result.get("provenance")):
                return hold
            if not pm_isolation.permits(order["isolation"], route["environment"], selected):
                hold["isolation"]["reasons"].append("host settings exclude recorded method")
                return hold
        candidate = deepcopy(result)
        for field in ("accepted", "pm_accepted", "pm_acceptance", "independent", "independent_review"):
            candidate.pop(field, None)
        if candidate["status"] == "hold":
            candidate["verdict"] = None
        elif candidate.get("verdict") not in ("pass", "fail", "unknown"):
            return hold
        return candidate
