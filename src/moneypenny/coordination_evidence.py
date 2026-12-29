"""Non-authorizing native claim expectation and route evidence.

Bureau owns the claim CAS; Grabowski owns its execution. These values prepare
an exact expectation for a future supported pickup contract. They cannot grant
a lease, infer cost exclusion, or submit the operation.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
from hashlib import sha256

from .bureau import Observation
from .core import Action, Decision
from .frontier import AdvisoryTask


@dataclass(frozen=True)
class ClaimExpectation:
    task_id: str
    task_spec_revision: int
    task_spec_sha256: str
    task_state: str
    attempt: int
    observation_sha256: str

    @property
    def decision_id(self) -> str:
        value = json.dumps([self.task_id, self.observation_sha256],
                           ensure_ascii=True, separators=(",", ":"))
        return sha256(value.encode()).hexdigest()

    def expected_claim(self) -> dict:
        """The four native CAS fields. Send task_id separately. Never downgrade."""
        return {
            "expected_task_revision": self.task_spec_revision,
            "expected_task_spec_sha256": self.task_spec_sha256,
            "expected_task_state": self.task_state,
            "attempt": self.attempt,
        }


def prepare_claim_expectation(observation: Observation, frontier: AdvisoryTask) -> ClaimExpectation | None:
    if (observation.status != "ok" or frontier.task_id != observation.task_id
            or frontier.state != "ready" or frontier.advisory_eligible is not True
            or observation.active_run_id is not None
            or observation.external_state is not None
            or observation.spec_revision is None
            or observation.spec_sha256 is None
            or observation.observation_sha256 is None
            or observation.next_claim_attempt is None
            or (observation.status_state or observation.declared_state) != "ready"):
        return None
    return ClaimExpectation(observation.task_id, observation.spec_revision,
                            observation.spec_sha256, frontier.state,
                            observation.next_claim_attempt, observation.observation_sha256)


@dataclass(frozen=True)
class RouteObservation:
    route_id: str
    provider: str
    authority_role: str
    runtime_status: str
    quota_pools: tuple[str, ...]
    zero_marginal_policy: bool
    catalog_current: bool
    effect_authorized: bool = False
    writer_candidate: bool = False


def _object(value: object) -> dict:
    if not isinstance(value, dict):
        raise ValueError("native catalog object required")
    return value


def _text(value: object) -> str:
    if not isinstance(value, str) or not value or len(value) > 160:
        raise ValueError("invalid native catalog identifier")
    return value


def _zero_policy(pool: dict) -> bool:
    # Configured price policy is not proof of actual provider billing or hard
    # grant. In particular, subscription overages must be verified separately.
    return (pool.get("cost_mode") == "subscription_included"
            and pool.get("credits_allowed") is False
            and pool.get("payg_fallback_allowed") is False
            and pool.get("automatic_overage") is False
            and type(pool.get("marginal_cost_usd")) in (int, float)
            and pool["marginal_cost_usd"] == 0)


def parse_native_catalog(document: dict) -> tuple[RouteObservation, ...]:
    """Project only bounded route metadata from the existing Grabowski catalog."""
    d = _object(document)
    if d.get("schema_version") != 2 or _object(d.get("validation")).get("valid") is not True:
        raise ValueError("unsupported or invalid native catalog")
    current = (d.get("catalog_fresh") is True and d.get("state_available") is True
               and d.get("state_status") == "current")
    pools = _object(d.get("quota_pools"))
    models = d.get("models")
    if len(pools) > 256 or not isinstance(models, list) or len(models) > 256:
        raise ValueError("unbounded native catalog")
    seen: set[str] = set()
    result = []
    for model in models:
        model = _object(model)
        provider = _text(model.get("provider_family"))
        routes = model.get("routes")
        if not isinstance(routes, list) or len(routes) > 256:
            raise ValueError("unbounded native catalog routes")
        for route in routes:
            route = _object(route)
            rid = _text(route.get("route"))
            if rid in seen:
                raise ValueError("duplicate native route")
            seen.add(rid)
            if len(seen) > 1024:
                raise ValueError("native route catalog exceeds bound")
            if type(route.get("enabled")) is not bool:
                raise ValueError("unknown enablement")
            if not route["enabled"]:
                continue
            pool_ids = route.get("quota_pools")
            if not isinstance(pool_ids, list) or not pool_ids or len(pool_ids) > 16:
                raise ValueError("unknown quota-pool binding")
            ids = tuple(_text(x) for x in pool_ids)
            if len(set(ids)) != len(ids) or any(x not in pools for x in ids):
                raise ValueError("invalid quota-pool binding")
            status = _text(_object(route.get("runtime_admission")).get("status"))
            if status not in {"available", "degraded", "unavailable", "not_applicable"}:
                raise ValueError("unknown route admission state")
            role = _text(route.get("authority_role"))
            result.append(RouteObservation(rid, provider, role, status, ids,
                                            all(_zero_policy(_object(pools[x])) for x in ids),
                                            current, writer_candidate=(
                                                route.get("scoped_writer_capable") is True
                                                and route.get("contrast_only") is False
                                                and route.get("review_only") is False)))
    return tuple(result)

@dataclass(frozen=True)
class ExistingPullRequest:
    """Bound read-only observation; the linkage must be checked by the reader."""
    task_id: str
    task_spec_revision: int
    task_spec_sha256: str
    repository: str
    number: int
    state: str
    head_sha: str
    merge_sha: str | None
    linkage_ref: str
    observed_at: int


def advise_existing_work(observation: Observation, pr: ExistingPullRequest, *,
                         now: int, max_age: int = 300) -> Decision:
    """Do not redispatch an explicitly bound existing PR, even without effect authority."""
    def commit(value):
        return isinstance(value, str) and len(value) == 40 and all(c in "0123456789abcdef" for c in value)

    if (observation.status != "ok" or pr.task_id != observation.task_id
            or pr.task_spec_revision != observation.spec_revision
            or pr.task_spec_sha256 != observation.spec_sha256
            or not isinstance(pr.repository, str) or pr.repository.count("/") != 1
            or type(pr.number) is not int or pr.number < 1
            or not commit(pr.head_sha) or not pr.linkage_ref
            or type(pr.observed_at) is not int or type(now) is not int
            or not 0 <= now - pr.observed_at <= max_age):
        return Decision(Action.WAIT, "existing work binding or freshness unproven")
    if observation.active_run_id is not None:
        return Decision(Action.RECONCILE, "existing native work is active")
    if pr.merge_sha is not None and not commit(pr.merge_sha):
        return Decision(Action.WAIT, "invalid merge identity")
    return existing_action(pr.state, pr.merge_sha)


def existing_action(state: str, merge_sha: str | None) -> Decision:
    """Disposition only. Callers must establish their own evidence boundary."""
    if state == "MERGED" and merge_sha:
        return Decision(Action.VERIFY, "existing merged PR; actual acceptance still requires evidence")
    if state == "OPEN" and merge_sha is None:
        return Decision(Action.REVIEW, "existing open PR; review rather than redispatch")
    return Decision(Action.WAIT, "existing PR disposition requires reconciliation")
