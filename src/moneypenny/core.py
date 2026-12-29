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
from time import time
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
            self.route_id and self.account_binding and self.available is True
            and self.cost_excluded is True and self.owner_enabled is True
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
    # Separate provider entitlement for inference, never the executor account.
    planner_account: str = ""
    planner_model: str = ""
    planner_policy: str = ""


@dataclass(frozen=True)
class Fence:
    task_id: str
    revision: str
    owner: str
    token: str
    generation: str
    expires_at_unix: int

    def current(self) -> bool:
        return bool(self.token and self.generation and type(self.expires_at_unix) is int
                    and self.expires_at_unix > time())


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
    operation_id: str
    planning_id: str
    model: str
    policy: str

    def bound(self, snapshot: Snapshot) -> bool:
        return bool(isinstance(self.reservation_id, str) and self.reservation_id
                    and self.account_binding == snapshot.planner_account
                    and self.model == snapshot.planner_model
                    and self.policy == snapshot.planner_policy
                    and self.operation_id == operation_id(snapshot)
                    and self.planning_id == planning_id(snapshot)
                    and self.task_id == snapshot.task_id and self.revision == snapshot.revision)

    def authorizes(self, snapshot: Snapshot) -> bool:
        return bool(
            self.bound(snapshot) and self.account_binding and self.model and self.policy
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


@dataclass(frozen=True)
class ModelResult:
    decision: Decision
    usage_receipt: str
    used_tokens: int
    reservation_id: str
    planning_id: str
    account_binding: str
    model: str

    def verified_for(self, grant: Grant) -> bool:
        return bool(
            isinstance(self.decision, Decision)
            and isinstance(self.decision.action, Action)
            and self.reservation_id == grant.reservation_id
            and self.planning_id == grant.planning_id
            and self.account_binding == grant.account_binding and self.model == grant.model
            and isinstance(self.usage_receipt, str) and self.usage_receipt
            and type(self.used_tokens) is int
            and 0 <= self.used_tokens <= grant.token_ceiling
        )


class InvocationState(str, Enum):
    NEW = "new"
    SETTLED = "settled"
    UNCERTAIN = "uncertain"


@dataclass(frozen=True)
class Invocation:
    state: InvocationState
    planning_id: str
    reservation_id: str
    result: ModelResult | None = None


class Budget(Protocol):
    """Native grant owner; no process-local invocation or result cache."""
    # Resolve a reservation by planning_id across takeover. Atomically block
    # every plan for an effect with unresolved billing or invocation intent.
    # The gateway must verify the provider's usage record before settlement.
    def reserve(self, snapshot: Snapshot) -> Grant | None: ...
    def begin_invocation(self, grant: Grant, planning_id: str) -> Invocation: ...
    # NEW is returned exactly once, after atomically recording invocation
    # intent. SETTLED returns the durable, verified result of that intent.
    # An ambiguous or in-flight intent returns UNCERTAIN, never NEW.
    def settle(
        self, grant: Grant, *, outcome: Outcome, result: ModelResult | None = None
    ) -> bool: ...


class Model(Protocol):
    """The native gateway must consume the exact admitted invocation only once.

    Enforce the grant ceiling and current account binding at the provider edge;
    never treat an already-started or settled invocation as a new request.
    """
    def decide(self, snapshot: Snapshot, grant: Grant) -> ModelResult: ...


def operation_id(snapshot: Snapshot) -> str:
    # One decision slot per canonical task-state revision, even across routes.
    # Revision must include relevant operational state, not just TaskSpec edits.
    canonical = json.dumps(
        [snapshot.task_id, snapshot.revision],
        ensure_ascii=True, separators=(",", ":"),
    )
    return sha256(canonical.encode()).hexdigest()


def planning_id(snapshot: Snapshot) -> str:
    """Only material opportunities invalidate a settled WAIT. Never use wall time."""
    choices = sorted((r.route_id, r.account_binding) for r in snapshot.routes if r.admissible)
    material = [operation_id(snapshot), snapshot.planner_account, snapshot.planner_model,
                snapshot.planner_policy, choices]
    return sha256(json.dumps(material, separators=(",", ":")).encode()).hexdigest()


def classify(snapshot: Snapshot) -> Decision | None:
    """Structure-known cases need no inference. None means judgment is useful."""
    if snapshot.source_complete is not True or not snapshot.revision:
        return Decision(Action.WAIT, "canonical source or revision incomplete")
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
    if len(set(r.route_id for r in snapshot.routes)) != len(snapshot.routes):
        return Decision(Action.WAIT, "ambiguous execution route")
    if not any(route.admissible for route in snapshot.routes):
        return Decision(Action.WAIT, "no verified available cost-safe route")
    return None


def allowed(snapshot: Snapshot, decision: Decision) -> bool:
    if not isinstance(decision.action, Action):
        return False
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
            not isinstance(fence, Fence) or not fence.current() or fence.owner != self.owner
            or fence.task_id != snapshot.task_id or fence.revision != snapshot.revision
        ):
            return Result(Decision(Action.WAIT, "coordination fence unavailable"))
        retain_fence = False
        try:
            current = self.authority.read(wake.task_id)
            if (
                current != snapshot or not fence.current() or self.authority.revalidate(fence) is not True
            ):
                return Result(Decision(Action.WAIT, "source/fence changed; re-read on next wake"))
            key = operation_id(current)
            try:
                prior = self.authority.receipt(key)
            except Exception:
                retain_fence = True
                return Result(Decision(Action.RECONCILE, "prior receipt unavailable"))
            if prior is not None:
                if not isinstance(prior, Receipt) or prior.operation_id != key or not isinstance(prior.outcome, Outcome):
                    retain_fence = True
                    return Result(Decision(Action.RECONCILE, "receipt identity mismatch"))
                retain_fence = prior.outcome not in (Outcome.CONFIRMED, Outcome.NOT_STARTED)
                return Result(Decision(Action.RECONCILE, "recorded decision; do not redispatch"), prior)

            decision = fixed
            if decision is None:
                if self.budget is None or self.model is None:
                    return Result(Decision(Action.WAIT, "model adapter unavailable"))
                if not all(isinstance(v, str) and v for v in
                           (current.planner_account, current.planner_model, current.planner_policy)):
                    return Result(Decision(Action.WAIT, "missing planner entitlement"))
                plan = planning_id(current)
                retain_fence = True
                try:
                    grant = self.budget.reserve(current)
                except Exception:
                    return Result(Decision(Action.WAIT, "budget reservation uncertain"))
                if grant is None:
                    retain_fence = False
                    return Result(Decision(Action.WAIT, "no native grant-only reservation"))
                if not isinstance(grant, Grant) or not grant.bound(current):
                    return Result(Decision(Action.RECONCILE, "foreign reservation, do not settle"))
                if not grant.authorizes(current):
                    try:
                        retain_fence = self.budget.settle(
                            grant, outcome=Outcome.NOT_STARTED
                        ) is not True
                    except Exception:
                        pass
                    return Result(Decision(Action.WAIT, "grant not bound or cost not excluded"))
                try:
                    if not fence.current() or self.authority.revalidate(fence) is not True:
                        return Result(Decision(Action.RECONCILE, "reservation requires recovery"))
                    invocation = self.budget.begin_invocation(grant, plan)
                except Exception:
                    return Result(Decision(Action.WAIT, "model invocation admission uncertain"))
                if (not isinstance(invocation, Invocation) or invocation.planning_id != plan
                        or invocation.reservation_id != grant.reservation_id):
                    return Result(Decision(Action.WAIT, "invalid model invocation admission"))
                if invocation.state is InvocationState.SETTLED:
                    model_result = invocation.result
                    if not isinstance(model_result, ModelResult) or not model_result.verified_for(grant):
                        return Result(Decision(Action.WAIT, "settled model result missing or invalid"))
                elif invocation.state is InvocationState.NEW and invocation.result is None:
                    try:
                        if not fence.current() or self.authority.revalidate(fence) is not True:
                            return Result(Decision(Action.RECONCILE, "invocation intent requires recovery"))
                        model_result = self.model.decide(current, grant)
                    except Exception:
                        try:
                            self.budget.settle(grant, outcome=Outcome.UNKNOWN)
                        except Exception:
                            pass
                        return Result(Decision(Action.WAIT, "model result uncertain"))
                    if not isinstance(model_result, ModelResult) or not model_result.verified_for(grant):
                        try:
                            self.budget.settle(grant, outcome=Outcome.UNKNOWN)
                        except Exception:
                            pass
                        return Result(Decision(Action.WAIT, "provider usage receipt missing or invalid"))
                    try:
                        settled = self.budget.settle(
                            grant, outcome=Outcome.CONFIRMED, result=model_result
                        )
                    except Exception:
                        settled = False
                    if settled is not True:
                        return Result(Decision(Action.WAIT, "budget settlement uncertain"))
                else:
                    return Result(Decision(Action.WAIT, "prior model invocation requires recovery"))
                retain_fence = False
                decision = model_result.decision
            if not isinstance(decision, Decision) or not allowed(current, decision):
                return Result(Decision(Action.WAIT, "decision outside current authority"))
            if decision.action is Action.WAIT:
                return Result(decision)

            # Re-read again after possible model latency, and ask authority to
            # validate the exact fence atomically inside apply as well.
            if self.authority.read(wake.task_id) != current or not fence.current() or self.authority.revalidate(fence) is not True:
                return Result(Decision(Action.WAIT, "source/fence changed before effect"))
            # The authority must record intent, validate its CAS/fence and own
            # the effect atomically/idempotently. A transport exception is not
            # proof that the action never started.
            try:
                receipt = self.authority.apply(fence, key, decision)
            except Exception:
                receipt = Receipt(key, Outcome.UNKNOWN)
            if (not isinstance(receipt, Receipt) or receipt.operation_id != key
                    or not isinstance(receipt.outcome, Outcome)):
                receipt = Receipt(key, Outcome.UNKNOWN)
            retain_fence = receipt.outcome not in (Outcome.CONFIRMED, Outcome.NOT_STARTED)
            return Result(decision, receipt)
        finally:
            # Unknown or acknowledged-in-flight work is recovered by the
            # authoritative owner, not blanket release/redispatch.
            if not retain_fence and fence.current():
                # Release must CAS the generation. Failure cannot erase an
                # already observed receipt or authorize a second invocation.
                try:
                    self.authority.release(fence)
                except (TimeoutError, OSError):
                    import logging
                    logging.warning("lease release uncertain; verify native generation before takeover")
