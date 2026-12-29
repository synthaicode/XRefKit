"""Opt-in execution control for PM dispatches and individual worker calls."""
from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from pathlib import Path

from .schedule import _bytes, _hash


_binding = ContextVar("pm_dispatch", default=None)
_prompt_scope = ContextVar("pm_prompt_scope", default=())
_CLAIM = ("plan_hash", "detail_plan", "task", "as_of", "confirmation_inputs", "routed_items", "retry")


@contextmanager
def prompt_scope(*parts):
    """Distinguish authorized repeats without changing the managed stage."""
    token = _prompt_scope.set(tuple(part for part in parts if part is not None))
    try:
        yield
    finally:
        _prompt_scope.reset(token)


def managed_prompt(stage, invoke):
    """Run a local prompt once, using the worker's scoped authorization if bound."""
    binding = _binding.get()
    if binding is None:
        return invoke()
    bridge, key, started_calls = binding
    return bridge._prompt(key, stage, invoke, started_calls)


def _identifier(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("expected a nonempty runtime identifier")
    return value


class PMBridge:
    """Adapt PM's durable claims to a controller without owning PM history.

    For Control, settings must supply rules_rev, objective, criteria, route,
    required and knowledge. plan_rev and input_rev default to PM's hashes.
    Use a persistent case_id across project moves and work_id_for(detail_plan,
    task) to preserve identity across renames. Reuse configuration on recovery.

    Supply call_factory(key, stage) for paid calls. It provides the explicit
    quote, model, external_id, scope, expected outputs, hypothesis and delta
    required by the adapter. No price or usage is assumed by the bridge.

    By default the controller owns dispatch. For synchronous dispatch, provide
    dispatch(request, started) returning a PM receipt or an adapter result
    with pm_result and optional usage (units to amounts), receipt_id,
    evidence_refs and verified (criterion IDs to evidence hashes). Local
    dispatch and bound prompts require an authorization-only executor.
    Leave dispatch unset when the controller launches work itself.
    """

    def __init__(self, control, root, *, settings=None, case_id=None, work_id_for=None,
                 call_factory=None, dispatch=None):
        self.control = control
        self.root = Path(root).resolve()
        self.settings = deepcopy(dict(settings or {}))
        configured = self.settings.pop("case_id", None)
        if configured is not None and case_id is not None and configured != case_id:
            raise ValueError("conflicting PM case identifiers")
        if case_id is None:
            case_id = configured
        self.case_id = _identifier(case_id if case_id is not None else _hash(_bytes(str(self.root))))
        self._explicit_case = case_id is not None
        self.work_id_for = work_id_for
        self.call_factory = call_factory
        self.dispatch = dispatch

    def _submission(self, request):
        # The journal contains this same projection after a lost registration.
        # Omit prompts, worker startup material and mutable recovery annotations.
        claim = {name: request[name] for name in _CLAIM if name in request}
        detail, task = claim["detail_plan"], claim["task"]
        # These are logical PM IDs. Revisions belong only in the submission.
        work = (self.work_id_for(detail, task) if self.work_id_for is not None
                else _hash(_bytes([self.case_id, detail, task])))
        submission = dict(self.settings, case_id=self.case_id, work_id=_identifier(work),
                          dispatch_id=request["dispatch_id"], plan_hash=claim["plan_hash"],
                          input_hash=_hash(_bytes(claim)))
        submission.setdefault("plan_rev", submission["plan_hash"])
        submission.setdefault("input_rev", submission["input_hash"])
        return submission

    def _start(self, key, stage, *, started_calls=None):
        self._require_local()
        attempt = _hash(_bytes(key))
        scope = _prompt_scope.get() if started_calls is not None else ()
        call = {"attempt_id": attempt, "call_id": _hash(_bytes([attempt, stage, *scope]))}
        if self.call_factory is not None:
            call.update(self.call_factory(list(key), stage))
        call["stage"] = stage
        cid = _identifier(call["call_id"])
        if started_calls is not None and cid in started_calls:
            raise OSError("PM prompt already started")
        permit = self.control.reserve(list(key), call)
        if permit.get("status") != "allowed" or permit.get("generation") is None:
            raise OSError("PM reservation unavailable")
        generation = permit["generation"]
        if started_calls is not None:
            started_calls.add(cid)
        started = self.control.start(cid, generation)
        if (started.get("status") != "running" or not started.get("external_id")
                or started.get("generation", generation) != generation
                or started.get("replayed") or started.get("duplicate")
                or started.get("result") is not None or started.get("authorization_only") is False):
            raise OSError("PM call start unconfirmed")
        return cid, generation, started

    def _record(self, cid, generation, started, result):
        """Forward trusted measurements only. Unknown usage stays unsettled."""
        usage = result.get("usage", started.get("usage"))
        verified = result.get("verified")
        if not isinstance(verified, Mapping) or not all(
            isinstance(key, str) and key.strip() and isinstance(value, str) and value.strip()
            for key, value in verified.items()
        ):
            verified = {}
        receipt = {
            "outcome": "success",
            "usage": dict(usage) if isinstance(usage, Mapping) and usage else None,
            "receipt_id": result.get("receipt_id", started.get("receipt_id", cid)),
            "external_id": started["external_id"],
            "evidence_refs": result.get("evidence_refs", []),
            "verified": dict(verified),
            "pm_result": result["pm_result"],
        }
        return self.control.record_result(cid, generation, receipt)

    def _require_local(self):
        """Refuse a second launch when Control owns the executor."""
        ports = getattr(self.control, "ports", None)
        if isinstance(ports, Mapping) and "executor" in ports:
            local = getattr(ports["executor"], "authorization_only", False)
        else:
            executor = getattr(self.control, "executor", None)
            local = getattr(self.control, "authorization_only", True)
            if executor is not None:
                local = getattr(executor, "authorization_only", False)
        if local is not True:
            raise OSError("local execution requires an authorization-only executor")

    @contextmanager
    def bind(self, key):
        """Authorize local prompts in this context only.

        A bound controller must only authorize at start. A controller exposing
        an executor must declare authorization_only=True on that executor.
        For a facade without executor access the caller owns this guarantee.
        """
        case, dispatch = key
        if self._explicit_case and case != self.case_id:
            raise OSError("PM case does not match the configured case")
        self._require_local()
        token = _binding.set((self, (_identifier(case), _identifier(dispatch)), set()))
        try:
            yield
        finally:
            _binding.reset(token)

    def _prompt(self, key, stage, invoke, started_calls):
        cid, generation, started = self._start(key, stage, started_calls=started_calls)
        # A lost response must leave the started call open for reconciliation.
        reply = invoke()
        # Worker JSON may contain confidential source text and cannot attest
        # to usage or verification. Keep only a digest in the controller.
        recorded = self._record(cid, generation, started, {
            "pm_result": None, "evidence_refs": ["sha256:" + _hash(_bytes(reply))],
        })
        if recorded.get("status") != "succeeded":
            raise OSError("PM prompt result unconfirmed")
        return reply

    def _submit(self, key, request):
        state = self.control.submit(self._submission(request))
        if state["status"] != "pending" or self.dispatch is None:
            return state
        cid, generation, started = self._start(key, request.get("stage", "task"))
        result = self.dispatch(request, dict(started))
        if "pm_result" not in result:
            result = {"pm_result": result}
        if result.get("outcome", "success") != "success":
            raise OSError("PM adapter outcome requires reconciliation")
        pm = result["pm_result"]
        if (not isinstance(pm, dict) or pm.get("dispatch_id") != key[1]
                or pm.get("status") not in ("done", "blocked")):
            raise OSError("invalid PM adapter result")
        result = {"evidence_refs": pm["evidence_refs"], **result}
        self._record(cid, generation, started, result)
        return self.control.get_status(key)

    def _accepted(self, key, state):
        status = state["status"]
        if status not in ("succeeded", "blocked"):
            return None
        result = state.get("result")
        if not isinstance(result, dict):
            return None
        if "pm_result" in result:
            if result.get("outcome") != "success":
                return None
            result = result["pm_result"]
        if not isinstance(result, dict) or result.get("dispatch_id") != key[1]:
            return None
        if result.get("status") not in ("done", "blocked"):
            return None
        if status == "blocked" and result["status"] != "blocked":
            return None
        if self.control.check_acceptance(key).get("status") != "eligible":
            return None
        return result

    def _check_claim(self, request):
        """Admit only the live PM claim and its still-valid product ancestry."""
        from . import process, process_blocks

        master = process.current(self.root)
        dispatch = request["dispatch_id"]
        claim = master["executions"].get(dispatch)
        fields = {name: request[name] for name in _CLAIM if name in request}
        if (not claim or claim["status"] != "running" or request["plan_hash"] != master["plan_hash"]
                or _hash(_bytes(fields)) != dispatch):
            raise OSError("PM dispatch is not current")
        if master["plan"]["schema_version"] != 2:
            return
        tasks = process_blocks._tasks(master["plan"])
        producers = {product: key for key, row in master["executions"].items()
                     for product in row.get("products", {})}
        # A carried receipt retains its original dispatch ID. Inspect only
        # consumed products, including indirect inputs, without new reservations.
        pending, seen = [dispatch], set()
        while pending:
            key = pending.pop()
            row = master["executions"][key]
            for product in tasks[row["detail_plan"], row["task"]]["inputs"]:
                source = producers.get(product)
                if source is None or source in seen:
                    continue
                seen.add(source)
                state = self.control.get_status([self.case_id, source])
                if "invalidated" in (state.get("reasons") or []):
                    raise OSError("PM input Knowledge requires revalidation")
                pending.append(source)

    def runner(self, request):
        """Return only a confirmed PM receipt, leaving uncertainty to process.advance."""
        key = [self.case_id, _identifier(request["dispatch_id"])]
        self._check_claim(request)
        state = self.control.get_status(key)
        if state["status"] == "absent":
            state = self._submit(key, request)
        receipt = self._accepted(key, state)
        if receipt is None:
            raise OSError("PM dispatch requires reconciliation")
        self._check_claim(request)
        return receipt

    def recover(self, dispatch_id):
        """Perform one lookup or reconciliation and let PM validate saved evidence."""
        from . import process

        master = process.current(self.root)
        claim = master["executions"].get(dispatch_id)
        if not claim or claim["status"] != "running":
            return None
        key = [self.case_id, dispatch_id]
        state = self.control.get_status(key)
        request = {name: claim[name] for name in _CLAIM if name in claim}
        request["dispatch_id"] = dispatch_id
        if state["status"] == "absent":
            self._check_claim(request)
            if self.dispatch is not None:
                self._restore_worker(request, master)
            state = self._submit(key, request)
        elif state["status"] in ("pending", "unknown"):
            self.control.reconcile(key)
            state = self.control.get_status(key)
        receipt = self._accepted(key, state)
        if receipt is not None:
            self._check_claim(request)
            return process.reconcile(self.root, receipt)
        return None

    def _restore_worker(self, request, master):
        """Rebuild a missing registration from the approved schedule and products."""
        from . import process, process_blocks

        plan = master["plan"]
        detail, task = request["detail_plan"], request["task"]
        work = process_blocks._tasks(plan)[detail, task]
        schedules = {}
        process._check_details(self.root, plan, schedules=schedules)
        source = next(row for row in schedules[detail]["tasks"] if row["id"] == task)
        request.update(work=work, schedule_task=source)
        if plan["schema_version"] != 2:
            request["rules_ref"] = plan["rules_ref"]
            return
        if "public_skill_lock" in work:
            raise OSError("public Skill startup requires reconciliation before dispatch")
        available = {k: v for item in master["executions"].values()
                     for k, v in item.get("products", {}).items()}
        inputs = {name: available[name] for name in work["inputs"]}
        process_blocks._verify_files(self.root, inputs)
        dispatch = request["dispatch_id"]
        request.update(stage="skill_run", progress_log=process_blocks.progress_log(dispatch),
                       work_item_id=dispatch, execution_mode="subagent_required", inputs=inputs,
                       requirement_context=process_blocks._requirement_context(plan, work))
