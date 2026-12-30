"""Operator-only assignment and execution of Gateway review receipts."""

from copy import deepcopy
import json
import math
import time

from tools import pm_gateway as gateway, pm_skill_dispatch


def _unexpired(value):
    return type(value) in (int, float) and time.time() < value < math.inf


def _live(ticket):
    # Native continuity tickets can be bounded by the live PM claim alone.
    return "expires_at" not in ticket or _unexpired(ticket["expires_at"])


def _active(home, ticket, response):
    from xrefkit_skills_project_management import desktop_continuity

    return (ticket.get("run") == response["run"]
            and all(isinstance(ticket.get(k), str) and ticket[k].strip()
                    for k in ("pm", "project", "dispatch"))
            and ticket.get("view", response["view"]) == response["view"]
            and ticket.get("skill", response["skill"]) == response["skill"]
            and _live(ticket)
            and desktop_continuity.active(home / "pm", deepcopy(ticket)).is_dir()
            and _live(ticket))


def issue(home, sid, turn, ticket):
    """Bind an existing live assignment to one waiting review."""
    if not isinstance(ticket, dict):
        return False
    try:
        key = sid, turn
        encoded = json.dumps(ticket, allow_nan=False)
        ticket = json.loads(encoded)
        with gateway._transaction(home) as db:
            response, status, _, receipt, _, _ = gateway._receipt(db, key)
            if status != "awaiting_authorization" or not _active(home, ticket, response):
                return False
            return db.execute("""UPDATE events SET status='assigned',ticket=?,assignment=?
                                 WHERE session=? AND turn=? AND status='awaiting_authorization'""",
                              (encoded, gateway._digest(receipt, encoded), *key)).rowcount == 1
    except Exception:
        return False


class _Queue:
    """Expose only the Gateway event and single-use claim needed by dispatch."""

    def __init__(self, home, key, *, policy=None, order=None):
        self.policy = policy
        self.order = deepcopy(order)
        self.lab = home
        self.path = home / ".pm_gateway.sqlite3"
        self.key = key
        with gateway._transaction(home) as db:
            (self.response, status, self.encoded, self.receipt,
             self.body, self.semantic) = gateway._receipt(db, key)
        if status != "assigned":
            raise ValueError("no assignment")
        self.ticket = json.loads(self.encoded)
        self.status = status

    def current(self, db):
        return gateway._receipt(db, self.key, self.status == "authorizing") == (
            self.response, self.status, self.encoded, self.receipt, self.body, self.semantic)

    def assigned(self, session, turn):
        if self.key != (session, turn) or self.status != "assigned":
            return None
        with gateway._transaction(self.lab) as db:
            if not self.current(db):
                return None
        if self.semantic and (not callable(self.policy) or self.order is None):
            return None
        return self.response.copy()

    def approved(self):
        """A dispatch callback alone cannot approve a parent-selected route."""
        with gateway._transaction(self.lab) as db:
            if not self.current(db):
                return False
        if not self.semantic:
            return True
        try:
            return (self.order is not None and callable(self.policy)
                    and self.policy(*self.key, self.body, self.response.copy()) is True)
        except Exception:
            return False

    def _move(self, target):
        with gateway._transaction(self.lab) as db:
            if not self.current(db):
                return False
            changed = db.execute("""UPDATE events SET status=?
                                    WHERE session=? AND turn=? AND run=? AND status=?""",
                                 (target, *self.key, self.response["run"], self.status))
            if changed.rowcount != 1:
                return False
        self.status = target
        return True

    def execute(self, session, turn, authorize, invoke):
        if (session, turn) != self.key or not self._move("authorizing"):
            return
        if not self.approved() or authorize(deepcopy(self.ticket)) is not True:
            self._move("assigned")
            return
        # Commit the claim before runner I/O. Uncertain outcomes cannot be retried.
        if self._move("running"):
            invoke(deepcopy(self.ticket))
            self._move("done")


def run(home, sid, turn, *, order, permission, state, workspace, options=None, transport=None,
        policy=None):
    """Use the same live authorization at claim, execution and publication."""
    try:
        frozen = deepcopy(order)
        if not _unexpired(frozen["expires_at"]):
            return None
        queue = _Queue(home, (sid, turn), policy=policy, order=frozen)
        response = queue.response
        route = response["skill"], response["view"]
        if not _active(home, queue.ticket, response):
            return None

        def permitted(ticket, skill, view):
            if (ticket != queue.ticket or (skill, view) != route or order != frozen
                    or not _unexpired(frozen["expires_at"]) or not _live(ticket)):
                return False
            if permission(sid, turn, deepcopy(ticket), skill, view, deepcopy(frozen)) is not True:
                return False
            if not _active(home, ticket, response):
                return False
            with gateway._transaction(home) as db:
                return (queue.current(db) and order == frozen and _live(ticket)
                        and _unexpired(frozen["expires_at"]))

        return pm_skill_dispatch.dispatch(
            queue, sid, turn, authorize=permitted, orders={route[1]: frozen},
            state=state, root=workspace, options=options, transport=transport)
    except Exception:
        # A failed publication or lost response must never release a running claim.
        return None
