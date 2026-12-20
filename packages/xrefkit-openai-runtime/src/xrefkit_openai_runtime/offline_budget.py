"""Synthetic, process-local authorization and budget accounting for #203."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Set
from dataclasses import astuple, dataclass, replace
from threading import Lock
from typing import Literal

from .offline_responses import AdapterResult, AttemptDiagnostics, UsageObservation


@dataclass(frozen=True)
class Action:
    run_id: str
    work_item_id: str
    attempt_id: str
    reservation_id: str
    authorization_ref: str
    binding_revision: int
    policy_revision: str
    rate_revision: str | None
    model: str
    command: str
    canonical_arguments: bytes
    effect_class: str
    destination: str
    deadline_tick: int
    input_bound: int
    output_bound: int

    @property
    def work(self) -> tuple[str, str]:
        return self.run_id, self.work_item_id

    @property
    def attempt(self) -> tuple[str, str, str]:
        return (*self.work, self.attempt_id)


@dataclass(frozen=True)
class Grant:
    action: Action
    expires_tick: int
    status: Literal["allowed", "denied", "revoked"] = "allowed"


@dataclass(frozen=True)
class Rate:
    revision: str
    model: str
    input_units: int
    output_units: int


@dataclass(frozen=True)
class AdapterScope:
    run_id: str | None
    work_item_id: str | None
    binding_sha256: str | None
    attempt_id: str | None
    reservation_ref: str | None

    @classmethod
    def from_diagnostics(cls, diagnostics: AttemptDiagnostics) -> AdapterScope:
        return cls(diagnostics.run_id, diagnostics.work_item_id, diagnostics.binding_sha256,
                   diagnostics.attempt_id, diagnostics.reservation_ref)


@dataclass(frozen=True)
class AdapterLink:
    """A trusted, pre-observation link from one #202 admission to one local action."""

    action: Action
    scope: AdapterScope
    fallback_id: str


@dataclass(frozen=True)
class Authority:
    now_tick: int
    binding_revision: int
    policy_revision: str
    grants: tuple[Grant, ...]
    registry: frozenset[str]
    available_commands: frozenset[str]
    policy_commands: frozenset[str]
    user_commands: frozenset[str]
    confirmed_destination: str
    rate: Rate | None
    work_cap: int | None
    parent_cap: int | None
    cancelled: bool = False
    ledger_available: bool = True
    headroom_proved: bool = True
    adapter_links: tuple[AdapterLink, ...] = ()


@dataclass(frozen=True)
class ReceiptRef:
    attempt_id: str | None
    reservation_id: str | None
    request_id: str | None
    response_id: str | None
    revision: int
    fallback_id: str | None = None

    def identity_keys(self) -> tuple[tuple[str, str], ...]:
        return tuple((kind, value) for kind, value in (
            ("transport_request", self.request_id), ("response", self.response_id),
            ("verified_fallback", self.fallback_id),
        ) if value)


@dataclass(frozen=True)
class Observation:
    receipt: ReceiptRef
    submission: Literal["confirmed", "no_submit", "possible", "unknown"]
    usage: UsageObservation = UsageObservation()
    rate_revision: str | None = None


@dataclass(frozen=True)
class VerifiedReceipt:
    """The synthetic host's independent correlation of an exact observation."""

    action: Action
    observation: Observation


@dataclass(frozen=True)
class Decision:
    disposition: Literal["reserved", "executed", "deny", "hold", "stop", "settled", "released", "duplicate"]
    reason: str
    units: int | None = None


@dataclass(frozen=True)
class Reservation:
    action: Action
    rate: Rate
    original_units: int
    reserved_tick: int
    adapter_link: AdapterLink | None = None
    fake_effect_consumed: bool = False
    state: Literal["reserved", "settled", "released"] = "reserved"
    observations: tuple[Observation, ...] = ()
    observation_ticks: tuple[int, ...] = ()
    synthetic_debit: int | None = None
    actual_bill: None = None
    exposure_uncertain: bool = False


@dataclass(frozen=True)
class ScopeTotals:
    cap: int | None
    reserved: int
    debit: int
    headroom: int | None


@dataclass(frozen=True)
class LedgerSnapshot:
    work: ScopeTotals
    parent: ScopeTotals
    reservations: tuple[Reservation, ...]
    attempts_consumed: int
    fake_effects: int


SettlementCheckpoint = Callable[[Decision, LedgerSnapshot, LedgerSnapshot], bool]


def _quantity(value: object) -> bool:
    return type(value) is int and value >= 0


def _contradicts_known_usage(previous: UsageObservation, current: UsageObservation) -> bool:
    return any(known is not None and reported is not None and known != reported
               for known, reported in zip(astuple(previous), astuple(current)))


def _check_action(authority: Authority, action: Action) -> Decision | None:
    if authority.cancelled or authority.now_tick >= action.deadline_tick:
        return Decision("stop", "cancelled" if authority.cancelled else "deadline_elapsed")
    if (
        action.command not in authority.registry
        or action.command not in authority.available_commands
        or action.command not in authority.policy_commands
        or action.command not in authority.user_commands
        or action.effect_class != "read_only"
    ):
        return Decision("deny", "action_not_allowed")
    grants = tuple(grant for grant in authority.grants
                   if grant.action.authorization_ref == action.authorization_ref)
    if not grants or all(grant.status == "denied" for grant in grants):
        return Decision("deny", "grant_missing_or_denied")
    if len(grants) != 1:
        return Decision("hold", "grant_ambiguous")
    grant = grants[0]
    if (
        grant.action != action
        or grant.status != "allowed"
        or authority.now_tick >= grant.expires_tick
        or authority.binding_revision != action.binding_revision
        or authority.policy_revision != action.policy_revision
    ):
        return Decision("hold", "grant_or_binding_no_longer_current")
    if authority.confirmed_destination != action.destination:
        return Decision("hold", "destination_unconfirmed")
    return None


def _totals(authority: Authority, entries: tuple[Reservation, ...], cap: int | None) -> ScopeTotals:
    reserved = sum(entry.original_units for entry in entries if entry.state == "reserved")
    debit = sum(entry.synthetic_debit for entry in entries if entry.synthetic_debit is not None)
    known = (authority.ledger_available and authority.headroom_proved
             and _quantity(cap) and not any(entry.exposure_uncertain for entry in entries))
    return ScopeTotals(cap, reserved, debit, cap - reserved - debit if known else None)


def _scopes(authority: Authority, action: Action, entries: tuple[Reservation, ...]) -> tuple[ScopeTotals, ScopeTotals]:
    work_entries = tuple(entry for entry in entries if entry.action.work == action.work)
    return (_totals(authority, work_entries, authority.work_cap),
            _totals(authority, entries, authority.parent_cap))


def evaluate_reservation(
    action: Action, authority: Authority, entries: Mapping[str, Reservation],
    attempts: Set[tuple[str, str, str]], adapter_owners: Mapping[AdapterScope, str],
) -> Decision | Reservation:
    """Return an obstruction or a proposed reservation without changing the supplied state."""
    obstruction = _check_action(authority, action)
    if obstruction:
        return obstruction
    if action.reservation_id in entries or action.attempt in attempts:
        return Decision("deny", "reservation_or_attempt_reused")
    rate = authority.rate
    if (rate is None or rate.revision != action.rate_revision or rate.model != action.model
            or not all(_quantity(value) for value in (
                rate.input_units, rate.output_units, action.input_bound, action.output_bound))):
        return Decision("hold", "rate_or_bounds_unproved")
    units = action.input_bound * rate.input_units + action.output_bound * rate.output_units
    work, parent = _scopes(authority, action, tuple(entries.values()))
    if work.headroom is None or parent.headroom is None:
        return Decision("hold", "headroom_unproved")
    if units > min(work.headroom, parent.headroom):
        return Decision("stop", "cap_exhausted")
    links = tuple(link for link in authority.adapter_links if link.action == action)
    if len(links) > 1 or any(not link.fallback_id or not all((
        link.scope.run_id, link.scope.work_item_id, link.scope.binding_sha256,
        link.scope.attempt_id, link.scope.reservation_ref,
    )) for link in links):
        return Decision("hold", "adapter_link_unproved")
    link = links[0] if links else None
    if link and link.scope in adapter_owners:
        return Decision("hold", "adapter_admission_owned_by_other_reservation")
    return Reservation(
        action, rate, units, authority.now_tick, link,
    )


class OfflineBudget:
    """One shared lock covers host updates, reservation, and the fake effect itself."""

    def __init__(self, authority: Authority) -> None:
        self._authority = authority
        self._lock = Lock()
        self._entries: dict[str, Reservation] = {}
        self._attempts: set[tuple[str, str, str]] = set()
        self._adapter_owners: dict[AdapterScope, str] = {}
        self._receipt_owners: dict[tuple[str, str], str] = {}
        self._fake_effects = 0

    def update_authority(self, authority: Authority) -> None:
        with self._lock:
            self._authority = authority

    def _snapshot(self, action: Action, entries: tuple[Reservation, ...]) -> LedgerSnapshot:
        work, parent = _scopes(self._authority, action, entries)
        return LedgerSnapshot(work, parent, entries, len(self._attempts), self._fake_effects)

    def snapshot(self, action: Action) -> LedgerSnapshot:
        with self._lock:
            return self._snapshot(action, tuple(self._entries.values()))

    def fork_fixture(self) -> OfflineBudget:
        """Copy only the in-process accounting state for an isolated decision recomputation."""
        with self._lock:
            branch = OfflineBudget(self._authority)
            branch._entries = self._entries.copy()
            branch._attempts = self._attempts.copy()
            branch._receipt_owners = self._receipt_owners.copy()
            branch._adapter_owners = self._adapter_owners.copy()
            branch._fake_effects = self._fake_effects
            return branch

    def reserve(self, action: Action) -> Decision:
        with self._lock:
            proposal = evaluate_reservation(
                action, self._authority, self._entries, self._attempts, self._adapter_owners,
            )
            if isinstance(proposal, Decision):
                return proposal
            self._entries[action.reservation_id] = proposal
            link = proposal.adapter_link
            if link:
                self._adapter_owners[link.scope] = action.reservation_id
            self._attempts.add(action.attempt)
            return Decision("reserved", "reservation_created", proposal.original_units)

    def dispatch_fake(self, action: Action) -> Decision:
        with self._lock:
            obstruction = _check_action(self._authority, action)
            if obstruction:
                return obstruction
            entry = self._entries.get(action.reservation_id)
            if entry is None or entry.action != action:
                return Decision("hold", "reservation_not_matched")
            if entry.fake_effect_consumed or entry.state != "reserved" or entry.observations:
                return Decision("deny", "permit_consumed")
            if self._authority.rate != entry.rate:
                return Decision("hold", "rate_changed")
            work, parent = _scopes(self._authority, action, tuple(self._entries.values()))
            if work.headroom is None or parent.headroom is None:
                return Decision("hold", "headroom_unproved")
            if min(work.headroom, parent.headroom) < 0:
                return Decision("stop", "cap_exhausted")
            self._entries[action.reservation_id] = replace(entry, fake_effect_consumed=True)
            self._fake_effects += 1
            return Decision("executed", "fake_effect_counted")

    def settle(
        self, action: Action, observation: Observation, verified: VerifiedReceipt | None, *,
        before_commit: SettlementCheckpoint | None = None,
        observation_tick: int | None = None,
    ) -> Decision:
        """Reconcile under the ledger lock. The optional writer uses the supplied snapshots without re-entry."""
        with self._lock:
            entry = self._entries.get(action.reservation_id)
            if (
                entry is None or entry.action != action or entry.adapter_link is not None or verified is None
                or verified.action != action or verified.observation != observation
            ):
                return Decision("hold", "correlation_unproved")
            return self._settle_verified(entry, observation, before_commit=before_commit,
                                         observation_tick=observation_tick)

    def settle_adapter(
        self, action: Action, result: AdapterResult, *, revision: int, settlement_rate: str | None,
        submission_unproved: bool = False,
    ) -> Decision:
        """Consume an authentic synthetic adapter result through its pinned link."""
        with self._lock:
            entry = self._entries.get(action.reservation_id)
            diagnostics = result.diagnostics
            if (
                entry is None or entry.action != action or entry.adapter_link is None
                or AdapterScope.from_diagnostics(diagnostics) != entry.adapter_link.scope
            ):
                return Decision("hold", "adapter_correlation_unproved")
            reference = ReceiptRef(action.attempt_id, action.reservation_id,
                                   diagnostics.transport_request_id, diagnostics.response_id,
                                   revision, entry.adapter_link.fallback_id)
            if submission_unproved:
                submission = "unknown"
            elif result.disposition == "no_submit":
                submission = "no_submit"
            elif (result.disposition in {"completed", "refusal", "incomplete", "provider_failed"}
                  and diagnostics.observed_model in (None, entry.action.model)):
                submission = "confirmed"
            else:
                submission = "possible"
            return self._settle_verified(entry, Observation(reference, submission, result.usage, settlement_rate))

    def _commit_settlement(
        self, updated: Reservation, decision: Decision, before_commit: SettlementCheckpoint | None, *,
        receipt_keys: tuple[tuple[str, str], ...] = (),
    ) -> Decision:
        action = updated.action
        reservation = action.reservation_id
        if before_commit is not None:
            before = self._snapshot(action, tuple(self._entries.values()))
            after = self._snapshot(action, tuple(
                updated if key == reservation else entry for key, entry in self._entries.items()
            ))
            if not before_commit(decision, before, after):
                return Decision("hold", "settlement_checkpoint_unavailable")
        entries = self._entries | {reservation: updated}
        owners = self._receipt_owners | dict.fromkeys(receipt_keys, reservation)
        try:
            self._publish_settlement(entries, owners)
        except OSError:
            return Decision("hold", "settlement_publication_unavailable")
        return decision

    def _publish_settlement(
        self, entries: dict[str, Reservation], receipt_owners: dict[tuple[str, str], str],
    ) -> None:
        """Publish the complete local ledger projection under the settlement lock."""
        self._entries, self._receipt_owners = entries, receipt_owners

    def _settle_verified(
        self, entry: Reservation, observation: Observation, *,
        before_commit: SettlementCheckpoint | None = None,
        observation_tick: int | None = None,
    ) -> Decision:
        if not self._authority.ledger_available:
            return Decision("hold", "ledger_unavailable")
        action = entry.action
        reference = observation.receipt
        if (
            reference.attempt_id != action.attempt_id or reference.reservation_id != action.reservation_id
            or not _quantity(reference.revision) or not reference.revision
            or not (reference.fallback_id or (reference.request_id and reference.response_id))
        ):
            return Decision("hold", "correlation_unproved")
        if observation_tick is not None and (
            not _quantity(observation_tick) or not entry.reserved_tick <= observation_tick <= self._authority.now_tick
        ):
            return Decision("hold", "observation_tick_unproved")
        keys = reference.identity_keys()
        if any(self._receipt_owners.get(key, action.reservation_id) != action.reservation_id for key in keys):
            return Decision("hold", "receipt_owned_by_other_reservation")
        if observation in entry.observations:
            return Decision("duplicate", "identical_observation")
        if entry.state != "reserved" or any(
            earlier.receipt.revision >= reference.revision
            or (earlier.receipt.request_id is not None and reference.request_id != earlier.receipt.request_id)
            or (earlier.receipt.response_id is not None and reference.response_id != earlier.receipt.response_id)
            or (earlier.receipt.fallback_id is not None and reference.fallback_id != earlier.receipt.fallback_id)
            for earlier in entry.observations
        ):
            return self._commit_settlement(replace(entry, exposure_uncertain=True),
                                           Decision("hold", "conflicting_observation"), before_commit)
        if any(_contradicts_known_usage(earlier.usage, observation.usage) for earlier in entry.observations):
            return self._commit_settlement(replace(entry, exposure_uncertain=True),
                                           Decision("hold", "usage_conflicts_with_prior_observation"), before_commit)
        if observation.submission == "no_submit" and any(
            earlier.usage != UsageObservation() for earlier in entry.observations
        ):
            return self._commit_settlement(replace(entry, exposure_uncertain=True),
                                           Decision("hold", "conflicting_no_submit"), before_commit)

        tick = self._authority.now_tick if observation_tick is None else observation_tick
        updated = replace(entry, observations=(*entry.observations, observation),
                          observation_ticks=(*entry.observation_ticks, tick))
        decision, updated = self._apply_observation(updated, observation)
        return self._commit_settlement(updated, decision, before_commit, receipt_keys=keys)

    def _apply_observation(
        self, entry: Reservation, observation: Observation,
    ) -> tuple[Decision, Reservation]:
        usage = observation.usage
        if observation.submission == "no_submit":
            if (entry.fake_effect_consumed or usage != UsageObservation()
                    or observation.receipt.response_id is not None
                    or any(earlier.submission == "confirmed" for earlier in entry.observations[:-1])):
                return Decision("hold", "conflicting_no_submit"), entry
            return (Decision("released", "verified_no_submit", entry.original_units),
                    replace(entry, state="released"))
        if observation.submission != "confirmed":
            return Decision("hold", "submission_unresolved"), entry
        if observation.rate_revision != entry.rate.revision:
            return Decision("hold", "settlement_rate_unproved"), entry

        input_tokens = usage.input_tokens
        output_tokens = usage.output_tokens
        total_tokens = usage.total_tokens
        if input_tokens is None or output_tokens is None or total_tokens is None:
            return Decision("hold", "usage_incomplete"), entry
        if (not all(_quantity(value) for value in (input_tokens, output_tokens, total_tokens))
                or input_tokens + output_tokens != total_tokens):
            return Decision("hold", "usage_inconsistent"), entry
        debit = input_tokens * entry.rate.input_units + output_tokens * entry.rate.output_units
        if debit > entry.original_units:
            return (Decision("hold", "reported_debit_over_reservation"),
                    replace(entry, exposure_uncertain=True))
        return (Decision("settled", "confirmed_usage", debit),
                replace(entry, state="settled", synthetic_debit=debit, exposure_uncertain=False))
