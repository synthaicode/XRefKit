"""Host-owned reservations in the persistent request ledger.

Use one connection per invocation (allow thread handoff for role starts).
The host supplies stable repository and resource identities across clones,
live permission and observation, and independently verified reconciliation
evidence. A clock reading is audit data, never authority to expire a claim.

Only the trusted host installs protection, with the tree quiescent. It must
control the marker, directory entries and ledger (including backups) and
supply trusted Service instances. Binding detects accidental substitution,
not a host able to remove markers or rewrite the database.
"""

import json
import os
import re
import sqlite3
import stat
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
from uuid import uuid4

from . import request_ledger as ledger


def _require(condition, reason):
    if not condition:
        raise PermissionError(reason)


def _digest(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-fA-F]{64}", value)


def _changes(values):
    _require(isinstance(values, (list, tuple)) and all(
        isinstance(c, ledger.Change) and isinstance(c.target, ledger.Resource)
        and c.effect != "unresolved" and c.target.key for c in values),
        "missing or unresolved changes")
    return [asdict(c) for c in values]


def _resources(items):
    return {ledger.Resource(**item) for item in items}


def _reads_observed(values):
    return isinstance(values, (list, tuple)) and all(
        isinstance(r, ledger.Resource) and isinstance(r.key, str) and r.key for r in values)


def database(db):
    return db.execute("PRAGMA database_list").fetchone()[2]


_MARKER = ".xrefkit-reservations"
_CONTROL = _MARKER + ".managed"
_TERMINAL = ("verified_completed", "retired_unsent")


def _markers(root, name=_MARKER):
    for directory in (root, *root.parents):
        marker = directory / name
        try:
            info = marker.lstat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise PermissionError("cannot inspect repository protection") from exc
        yield marker, info


def protected(root):
    """Even an unreadable or invalid marker fences legacy callers."""
    try:
        return any(next(_markers(Path(root).resolve(), name), None) is not None
                   for name in (_MARKER, _CONTROL))
    except OSError:
        return True


def _binding(root, service):
    _require(isinstance(service, Service), "reservation service required")
    return _canonical_binding(root, service.db, service.repo)


def _canonical_binding(root, db, repo):
    try:
        path = Path(database(db)).resolve(strict=True)
        identity = db.execute(
            "SELECT token FROM pm_reservation_identity WHERE singleton=1").fetchone()
    except (OSError, sqlite3.Error) as exc:
        raise PermissionError("cannot verify reservation database") from exc
    _require(identity and identity[0], "missing reservation database identity")
    # Compare canonical bytes so duplicate fields and partial writes fail closed.
    return json.dumps(dict(root=str(root), repo=repo, database=str(path),
                           identity=identity[0]), sort_keys=True).encode("ascii")


def require_service(root, service=None):
    """Validate every ancestor so a nested marker cannot mask a binding."""
    root = Path(root).resolve()
    for marker, info in _markers(root, _CONTROL):
        _require(stat.S_ISREG(info.st_mode) and isinstance(service, Service)
                 and service.managed is not None and service.managed.root == marker.parent,
                 "managed reservation service required")
    if isinstance(service, Service) and service.managed is not None:
        _require(root.is_relative_to(service.managed.root), "wrong managed root")
        service.managed.validate(service.db, service.repo)
    for marker, info in _markers(root):
        _require(stat.S_ISREG(info.st_mode), "invalid reservation marker")
        expected = _binding(marker.parent, service)
        try:
            with marker.open("rb") as stream:
                actual = stream.read(len(expected) + 1)
        except OSError as exc:
            raise PermissionError("unreadable reservation marker") from exc
        _require(actual == expected, "reservation binding mismatch")


def protect_repository(root, service):
    """Explicit host setup only. Never replace or repair an existing marker."""
    root = Path(root).resolve(strict=True)
    if protected(root) or (isinstance(service, Service) and service.managed is not None):
        require_service(root, service)
        return

    _install_marker(root, _binding(root, service))


def _install_marker(root, binding, *, pair=None):
    def inaccessible(error):
        raise PermissionError("cannot check nested protection") from error

    for _, directories, files in os.walk(root, onerror=inaccessible):
        _require(all(name not in directories and name not in files
                     for name in (_MARKER, _CONTROL)),
                 "nested repository protection")
    # Fence plain services first, including during interrupted enrollment.
    markers = [(_MARKER, binding)]
    if pair is not None:
        markers.insert(0, (_CONTROL, pair.encode("ascii")))
    try:
        for name, data in markers:
            with (root / name).open("xb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
    except FileExistsError as exc:
        raise PermissionError("repository protection already exists") from exc


def _decode(record):
    row = json.loads(record)
    binding = row["binding"]
    binding["request"] = tuple(binding["request"])
    return row


def _schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS pm_reservations(
        repo TEXT NOT NULL, dispatch TEXT NOT NULL,
        execution TEXT PRIMARY KEY, record TEXT NOT NULL,
        UNIQUE(repo, dispatch))""")
    db.execute("""CREATE TABLE IF NOT EXISTS pm_reservation_identity(
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), token TEXT NOT NULL)""")
    db.execute("INSERT OR IGNORE INTO pm_reservation_identity VALUES (1, ?)",
               (uuid4().hex,))
    db.execute("""CREATE TABLE IF NOT EXISTS pm_reservation_policy(
        repo TEXT PRIMARY KEY, mode TEXT NOT NULL CHECK(mode IN ('stopped','serial')))""")


class Service:
    def __init__(self, db, repo, live, clock, *, managed=None):
        _require(database(db) and isinstance(repo, str) and repo.strip(),
                 "persistent host database and repository required")
        self.db, self.repo, self.live, self.clock = db, repo, live, clock
        self.managed = managed
        if managed is not None:
            from .managed import Managed
            _require(isinstance(managed, Managed), "invalid managed control")
            managed.validate(db, repo)
        else:
            with self._write():
                _schema(db)

    @contextmanager
    def _write(self):
        _require(not self.db.in_transaction, "reservation requires its own commit")
        if self.managed is not None:
            with self.managed.write(self.db, self.repo) as transaction:
                yield transaction
        else:
            with ledger._transaction(self.db, write=True):
                _require(not self.db.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='pm_reservation_managed'"
                ).fetchone(), "managed reservation service required")
                yield None

    def _mode(self):
        policy = self.db.execute(
            "SELECT mode FROM pm_reservation_policy WHERE repo=?", (self.repo,)).fetchone()
        return policy[0] if policy else None

    def _set_mode(self, mode):
        self.db.execute("""INSERT INTO pm_reservation_policy(repo, mode) VALUES (?, ?)
                           ON CONFLICT(repo) DO UPDATE SET mode=excluded.mode""",
                        (self.repo, mode))

    def stop_new(self):
        """Fence admission and sending while retaining all claims and proof."""
        with self._write():
            self._set_mode("stopped")

    def retire_unsent(self, execution, *, receipt, reason, actor=None, authorization=None):
        """Release an unsent claim on explicit instruction from the trusted host."""
        with self._write() as transaction:
            _require(self._mode() == "stopped", "retirement requires stopped mode")
            row = self._get(execution)
            _require(row["state"] == "before_send", "reservation cannot be retired")
            self._check_receipt(row, receipt)
            now = self.clock()
            if self.managed is not None:
                _require(actor is None, "managed retirement requires authorization")
                receipt = deepcopy(receipt)
                actor = self.managed.authorize(transaction, self.repo, receipt, reason,
                                               authorization, now)
            else:
                _require(all(isinstance(v, str) and v.strip() for v in (actor, reason)),
                         "retirement actor and reason required")
            row.update(state="retired_unsent", reads=[], writes=[],
                       retirement=dict(receipt=receipt, actor=actor, reason=reason,
                                       timestamp=now))
            self._save(row)

    def enter_serial(self):
        with self._write():
            _require(all(row["state"] in _TERMINAL for row in self._rows()),
                     "unresolved reservations")
            self._set_mode("serial")

    def _rows(self):
        for (record,) in self.db.execute(
                "SELECT record FROM pm_reservations WHERE repo=? ORDER BY rowid", (self.repo,)):
            yield _decode(record)

    def inspect(self):
        if self.managed is not None:
            self.managed.validate(self.db, self.repo)
        for row in self._rows():
            row["scopes"] = tuple(sorted(_resources(row["reads"] + row["writes"])))
            yield row

    def _get(self, execution):
        result = self.db.execute(
            "SELECT record FROM pm_reservations WHERE repo=? AND execution=?",
            (self.repo, execution)).fetchone()
        _require(result, "unknown execution")
        return _decode(result[0])

    def _save(self, row):
        row["updated"] = self.clock()
        self.db.execute("UPDATE pm_reservations SET record=? WHERE repo=? AND execution=?",
                        (json.dumps(row), self.repo, row["executionID"]))

    def _current(self, binding):
        now = self.live(deepcopy(binding))
        _require(isinstance(now, dict) and now.get("permitted") is True and all(
            k in now and type(now[k]) is type(v) and now[k] == v
            for k, v in binding.items()), "permission or binding changed")
        ref = binding["request"]
        version = ledger._current(self.db, self.repo, ref)
        req = version.request
        _require(req.owner == binding["owner"] and not req.missing, "owner or scope changed")
        _changes(req.changes)
        return version, now

    def _evidence(self, binding, current, *, reconciling=False):
        ref = current.ref
        coverage = ledger._coverage(self.db, self.repo, current)
        delivered = ledger._delivered_peers(self.db, self.repo, current)
        _require(any(fresh and not notice for _, _, fresh, notice in coverage),
                 "missing admission evidence")
        evidence = []
        for other, item, fresh, notice in coverage:
            _require(not notice or other.request.id not in delivered, "stale admission evidence")
            if notice and reconciling:
                # A later contender cannot prevent release of an existing claim.
                continue
            if (notice and not item.missing and item.causes
                    and all(c.use == "write" for c in item.causes)
                    and ledger._independently_seeded(self.db, self.repo, other)):
                # Independently admitted writers still compete for the exclusive
                # resource below. An explicitly delivered hold stays binding.
                continue
            _require(item.draft != "hold", "held request")
            if item.order and notice:
                # A prior notification can let the prerequisite publish. It
                # cannot authorize isolated drafts or resolve the dependency.
                _require(fresh and binding["phase"] == "publish" and item.order[0] == ref,
                         "missing current dependency evidence")
            evidence.append(item)
        return evidence

    @contextmanager
    def _admission(self, dispatch, *, binding=None, execution=None):
        # Keep notifications outside the savepoint for permission and
        # reservation writes. Both stages share the same immediate write lock.
        with self._write():
            mode = self._mode()
            serial = mode == "serial"
            _require(mode is None or serial, "reservation starts stopped")
            row = None
            if binding is None:
                row = self._get(execution)
                _require(row["state"] == "before_send" and dispatch == row["dispatch_id"],
                         "invalid or consumed dispatch")
                binding = row["binding"]
            current, now = self._current(binding)
            if serial:
                _require(now.get("rechecked") is True, "serial admission requires live recheck")
            try:
                evidence = self._evidence(binding, current)
                scopes = self._admit(binding, current.request, now, evidence, execution, serial)
                with ledger._transaction(self.db, write=True):
                    yield scopes, row
            except (PermissionError, ValueError) as exc:
                denial = exc
            else:
                return
        raise denial

    def _admit(self, binding, req, now, evidence, execution, serial):
        ref = binding["request"]
        draft = binding["phase"] == "draft"
        rows = list(self._rows())
        completed = {r["binding"]["request"] for r in rows
                     if r["state"] == "verified_completed" and r["binding"]["phase"] == "publish"}
        concurrent = set()
        for item in evidence:
            if item.order:
                concurrent.update(item.order)
            if not draft and item.order and item.order[1] == ref:
                _require(item.order[0] in completed and now.get("rechecked") is True,
                         "publication dependency outstanding")

        reads = set(req.reads)
        writes = {change.target for change in req.changes}
        for row in rows:
            if row["executionID"] == execution or row["state"] in _TERMINAL:
                continue
            _require(not serial, "serial reservation outstanding")
            other = row["binding"]
            _require(any(other[k] != binding[k] for k in ("project", "plan_hash", "task")),
                     "task already reserved")
            held = _resources(row["writes"])
            _require(not writes & held, "reserved write")
            # A delivered dependency permits isolated drafting in either
            # direction, including a removal drafted while a reader runs.
            if (other["request"] != ref and other["request"] in concurrent
                    and (draft or other["phase"] == "draft")
                    and row["state"] != "recheck_required"):
                continue
            _require(not (writes & _resources(row["reads"]) or reads & held), "reserved resource")
        return dict(reads=list(map(asdict, sorted(reads))), writes=list(map(asdict, sorted(writes))))

    def reserve(self, binding, dispatch, check, **expected):
        binding = deepcopy(binding)
        ref = binding.get("request")
        _require(isinstance(ref, tuple) and len(ref) == 2 and type(ref[1]) is int
                 and binding.get("phase") in ("draft", "publish")
                 and type(binding.get("ledger_version")) is int and binding["ledger_version"] > 0
                 and binding.get("owner") and all(_digest(binding.get(k)) for k in
                     ("plan_hash", "evidence_digest", "input_hash", "baseline"))
                 and all(k in binding and binding[k] == v for k, v in expected.items()),
                 "invalid dispatch binding")
        with self._admission(dispatch, binding=binding) as (scopes, _):
            _require(not self.db.execute(
                "SELECT 1 FROM pm_reservations WHERE repo=? AND dispatch=?",
                (self.repo, dispatch)).fetchone(), "already reserved")
            permission = check()
            execution = str(uuid4())
            row = dict(reservationID=str(uuid4()), executionID=execution, dispatch_id=dispatch,
                       binding=binding, state="before_send", notifications=[], updated=self.clock(),
                       permission=permission, **scopes)
            self.db.execute("INSERT INTO pm_reservations VALUES (?,?,?,?)",
                            (self.repo, dispatch, execution, json.dumps(row)))
        return execution

    def _permission(self, row):
        if row["binding"]["ticket"] is not None:
            from .desktop_permissions import check_reserved_permission
            check_reserved_permission(self.db, row["binding"], row["permission"])

    def sending(self, execution, dispatch, check):
        """Commit uncertainty before crossing the irreversible runner boundary."""
        with self._admission(dispatch, execution=execution) as (scopes, row):
            _require(all(row[k] == v for k, v in scopes.items()), "scope changed")
            self._permission(row)
            check()
            row["state"] = "unknown"
            self._save(row)

    def _affected(self, req, extra):
        owners = {req.owner}
        targets = {c.target for c in extra} if extra is not None else None
        for (key,) in self.db.execute(
                "SELECT DISTINCT request_id FROM pm_request_versions WHERE repo=?", (self.repo,)):
            other = ledger._latest(self.db, self.repo, key).request
            if targets is None or targets.intersection(other.reads) or any(
                    c.target in targets for c in other.changes):
                owners.add(other.owner)
        return sorted(owners)

    @staticmethod
    def _extra(binding, req, actual):
        declared = req.changes if binding["phase"] == "publish" else ()
        return tuple(c for c in actual if c not in declared)

    def observe(self, execution):
        with self._write():
            row = self._get(execution)
            if row["state"] != "unknown":
                return
            binding = row["binding"]
            req = ledger.get(self.db, self.repo, binding["request"]).request
            try:
                now = self.live(deepcopy(binding))
                if "observed_reads" in now and not _reads_observed(now["observed_reads"]):
                    row.update(state="recheck_required", read_status="unverified")
                actual = now.get("changes")
                observed = _changes(actual)
                extra = self._extra(binding, req, actual)
            except (ValueError, OSError, TypeError, AttributeError, KeyError):
                observed = extra = None
            row["observed"] = observed
            if extra is None or extra:
                row.update(state="recheck_required", notifications=self._affected(req, extra))
                if extra:
                    writes = _resources(row["writes"]) | {c.target for c in extra}
                    row["writes"] = list(map(asdict, sorted(writes)))
            self._save(row)

    @staticmethod
    def _check_receipt(row, receipt):
        _require(isinstance(receipt, dict) and all(k in receipt and receipt[k] == row[k] for k in
                 ("reservationID", "executionID", "dispatch_id")), "receipt mismatch")

    def reconcile(self, execution, *, receipt, changes, baseline, amendments, notifications):
        with self._write():
            row = self._get(execution)
            binding = row["binding"]
            self._check_receipt(row, receipt)
            _require(_digest(baseline) and baseline.lower() != binding["baseline"].lower()
                     and isinstance(notifications, (list, tuple)), "missing reconciliation proof")
            proof = dict(receipt=receipt, changes=_changes(changes), baseline=baseline,
                         amendments=_changes(amendments), notifications=list(notifications))
            if row["state"] == "verified_completed":
                _require(row["proof"] == proof, "conflicting receipt")
                return
            _require(row["state"] in ("unknown", "recheck_required"), "dispatch not sent")
            current, now = self._current(binding)
            req = current.request
            self._evidence(binding, current, reconciling=True)
            self._permission(row)
            _require(now.get("rechecked") is True and _changes(now.get("changes")) == proof["changes"]
                     and row.get("observed") in (None, proof["changes"]), "unverified observation")
            if row.get("read_status") == "unverified" or "observed_reads" in now:
                _require(_reads_observed(now.get("observed_reads")), "unverified reads")
                row["read_status"] = "verified"
            extra = self._extra(binding, req, changes)
            owners = row["notifications"] or (self._affected(req, extra) if extra else [])
            _require(set(extra) == set(amendments) and set(owners) <= set(notifications),
                     "outstanding amendments or notifications")
            row.update(state="verified_completed", reads=[], writes=[], proof=proof,
                       notifications=owners)
            self._save(row)
