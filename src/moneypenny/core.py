"""Pure coordination core and explicitly authority-bound ports.

No persistent task state, local leases, credentials or provider clients live here.
All effectful decisions require an external authority implementation that owns
the canonical task revision, fencing and operation receipts.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from hashlib import sha256
import json
from typing import Protocol


class Action(str, Enum):
    WAIT = "wait"
    RECONCILE = "reconcile"
    DISPATCH = "dispatch"
    REVIEW = "review"
    VERIFY = "verify"
    REPORT_BLOCKER = "report_blocker"


class Outcome(str, Enum):
    NONE = "none"
    HELD = "held"
    CONFIRMED = "confirmed"
    NOT_STARTED = "not_started"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Wake:
    event_id: str
    task_id: str

    def __post_init__(self) -> None:
        if not self.event_id or not self.task_id:
            raise ValueError("wake must identify event and task")


@dataclass(frozen=True)
class Route:
    route_id: str
    account_binding: str
    available: bool
    cost_excluded: bool
    owner_enabled: bool

    @property
    def admissible(self) -> bool:
        return bool(
            self.route_id and self.account_binding and self.available
            and self.cost_excluded and self.owner_enabled
        )


@dataclass(frozen=True)
class Snapshot:
    task_id: str
    revision: str
    state: str
    terminal: bool = False
    active_writer: bool = False
    uncertain_delivery: bool = False
    open_review: bool = False
    merged: bool = False
    pr_open: bool = False
    acceptance_complete: bool = False
    approval_required: bool = False
    dependencies_met: bool = False
    source_complete: bool = False
    routes: tuple[Route, ...] = ()


@dataclass(frozen=True)
class Fence:
    task_id: str
    revision: str
    owner: str
    token: str


@dataclass(frozen=True)
class Decision:
    action: Action
    reason: str
    route_id: str | None = None


@dataclass(frozen=True)
class Receipt:
    operation_id: str
    outcome: Outcome
    reference: str | None = None


@dataclass(frozen=True)
class Grant:
    """Trusted native budget attestation, not a local estimate or model claim."""
    reservation_id: str
    task_id: str
    revision: str
    account_binding: str
    grant_only: bool
    paid_fallback_disabled: bool
    token_ceiling: int

    def authorizes(self, snapshot: Snapshot) -> bool:
        return bool(
            self.reservation_id and self.account_binding
            and self.task_id == snapshot.task_id
            and self.revision == snapshot.revision
            and self.grant_only is True
            and self.paid_fallback_disabled is True
            and type(self.token_ceiling) is int and self.token_ceiling > 0
        )


class Authority(Protocol):
    """Implement using Bureau/Grabowski; no local substitute with write authority."""
    def read(self, task_id: str) -> Snapshot: ...
    def acquire(self, task_id: str, revision: str, owner: str) -> Fence | None: ...
    def revalidate(self, fence: Fence) -> bool: ...
    def receipt(self, operation_id: str) -> Receipt | None: ...
    def apply(self, fence: Fence, operation_id: str, decision: Decision) -> Receipt: ...
    def release(self, fence: Fence) -> None: ...


class Budget(Protocol):
    def reserve(self, snapshot: Snapshot) -> Grant | None: ...
    def settle(self, grant: Grant, *, outcome: Outcome) -> None: ...


class Model(Protocol):
    """The implementation must enforce the grant ceiling at the native gateway."""
    def decide(self, snapshot: Snapshot, grant: Grant) -> Decision: ...


def operation_id(snapshot: Snapshot, decision: Decision) -> str:
    # A new wake or model instance does not change the intent identity.
    canonical = json.dumps(
        [snapshot.task_id, snapshot.revision, decision.action.value, decision.route_id],
        ensure_ascii=True, separators=(",", ":"),
    )
    return sha256(canonical.encode()).hexdigest()


def classify(snapshot: Snapshot) -> Decision | None:
    """Structure-known cases need no inference. None means judgment is useful."""
    if not snapshot.source_complete or not snapshot.revision:
        return Decision(Action.WAIT, "canonical source or revision unavailable")
    if snapshot.terminal:
        return Decision(Action.WAIT, "canonical task is terminal")
    if snapshot.uncertain_delivery or snapshot.active_writer:
        return Decision(Action.RECONCILE, "recover/read existing work before any dispatch")
    if not snapshot.dependencies_met:
        return Decision(Action.WAIT, "dependencies unresolved")
    if snapshot.approval_required:
        return Decision(Action.REPORT_BLOCKER, "native approval missing")
    if snapshot.merged:
        return Decision(Action.VERIFY, "existing merged work; verify acceptance, do not redispatch")
    if snapshot.pr_open:
        if snapshot.open_review:
            return Decision(Action.RECONCILE, "review already active")
        return Decision(Action.REVIEW, "existing PR requires review, not implementation")
    if snapshot.open_review:
        return Decision(Action.RECONCILE, "review already active")
    if snapshot.state != "ready":
        return Decision(Action.WAIT, "task not ready")
    if not any(route.admissible for route in snapshot.routes):
        return Decision(Action.WAIT, "no verified available cost-safe route")
    return None


def allowed(snapshot: Snapshot, decision: Decision) -> bool:
    fixed = classify(snapshot)
    if fixed is not None:
        return decision.action == fixed.action and decision.route_id is None
    if decision.action in (Action.WAIT, Action.REPORT_BLOCKER):
        return decision.route_id is None
    if decision.action is not Action.DISPATCH:
        return False
    return any(
        route.route_id == decision.route_id and route.admissible
        for route in snapshot.routes
    )


@dataclass(frozen=True)
class Result:
    decision: Decision
    receipt: Receipt | None = None


class Coordinator:
    """Stateless process-local logic. External authority owns every durable effect."""

    def __init__(
        self, authority: Authority, owner: str, *,
        budget: Budget | None = None, model: Model | None = None,
        advisory_only: bool = True,
    ) -> None:
        if not owner:
            raise ValueError("owner required")
        self.authority = authority
        self.owner = owner
        self.budget = budget
        self.model = model
        self.advisory_only = advisory_only

    def handle(self, wake: Wake) -> Result:
        snapshot = self.authority.read(wake.task_id)
        if snapshot.task_id != wake.task_id:
            return Result(Decision(Action.WAIT, "authority returned wrong task"))
        fixed = classify(snapshot)

        # Advisory mode never claims, reserves budget, invokes inference or writes.
        if self.advisory_only:
            return Result(fixed or Decision(Action.WAIT, "model judgment required"))

        if fixed is not None and fixed.action is Action.WAIT:
            return Result(fixed)
        fence = self.authority.acquire(snapshot.task_id, snapshot.revision, self.owner)
        if (
            fence is None or not fence.token or fence.owner != self.owner
            or fence.task_id != snapshot.task_id or fence.revision != snapshot.revision
        ):
            return Result(Decision(Action.WAIT, "coordination fence unavailable"))
        retain_fence = False
        try:
            current = self.authority.read(wake.task_id)
            if (
                current != snapshot or not self.authority.revalidate(fence)
            ):
                return Result(Decision(Action.WAIT, "source/fence changed; re-read on next wake"))
            decision = fixed
            if decision is None:
                if self.budget is None or self.model is None:
                    return Result(Decision(Action.WAIT, "model adapter unavailable"))
                grant = self.budget.reserve(current)
                if grant is None:
                    return Result(Decision(Action.WAIT, "no native grant-only reservation"))
                if not grant.authorizes(current):
                    self.budget.settle(grant, outcome=Outcome.NOT_STARTED)
                    return Result(Decision(Action.WAIT, "grant not bound or cost not excluded"))
                try:
                    decision = self.model.decide(current, grant)
                except Exception:
                    # An interrupted provider call may have spent its reservation.
                    self.budget.settle(grant, outcome=Outcome.UNKNOWN)
                    return Result(Decision(Action.WAIT, "model result uncertain"))
                self.budget.settle(grant, outcome=Outcome.CONFIRMED)
            if not isinstance(decision, Decision) or not allowed(current, decision):
                return Result(Decision(Action.WAIT, "decision outside current authority"))
            if decision.action is Action.WAIT:
                return Result(decision)

            # Re-read again after possible model latency, and ask authority to
            # validate the exact fence atomically inside apply as well.
            if self.authority.read(wake.task_id) != current or not self.authority.revalidate(fence):
                return Result(Decision(Action.WAIT, "source/fence changed before effect"))
            key = operation_id(current, decision)
            prior = self.authority.receipt(key)
            if prior is not None:
                if prior.operation_id != key:
                    retain_fence = True
                    return Result(Decision(Action.RECONCILE, "receipt identity mismatch"))
                # Unknown is a real state; never resubmit just because of a new wake.
                retain_fence = prior.outcome in (Outcome.UNKNOWN, Outcome.HELD)
                return Result(decision, prior)

            # The authority must record intent, validate its CAS/fence and own
            # the effect atomically/idempotently. A transport exception is not
            # proof that the action never started.
            try:
                receipt = self.authority.apply(fence, key, decision)
            except Exception:
                receipt = Receipt(key, Outcome.UNKNOWN)
            if receipt.operation_id != key:
                receipt = Receipt(key, Outcome.UNKNOWN)
            retain_fence = receipt.outcome in (Outcome.UNKNOWN, Outcome.HELD)
            return Result(decision, receipt)
        finally:
            # Unknown or acknowledged-in-flight work is recovered by the
            # authoritative owner, not blanket release/redispatch.
            if not retain_fence:
                self.authority.release(fence)
