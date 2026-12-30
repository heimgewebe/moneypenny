"""Non-authorizing native claim expectation and route evidence.

Bureau owns the claim CAS; Grabowski owns its execution. These values prepare
an exact expectation for a future supported pickup contract. They cannot grant
a lease, infer cost exclusion, or submit the operation.
"""
from __future__ import annotations

from dataclasses import dataclass

from .bureau import Observation
from .core import Action, ClaimExpectation, Decision
from .frontier import AdvisoryTask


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


def parse_native_catalog(document: dict, *, available_only: bool = False,
                         invalid_routes: list[str] | None = None) -> tuple[RouteObservation, ...]:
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
        provider = model.get("provider_family")
        if not available_only:
            _text(provider)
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
            if isinstance(route.get("quota_pools"), list) and len(route["quota_pools"]) > 16:
                raise ValueError("unbounded native route pools")
            # Keep global identity and size checks strict even for excluded
            # routes. Only the advisory projection can omit incomplete data.
            try:
                item = _route_observation(route, rid, provider, pools, current)
            except ValueError:
                if available_only:
                    if invalid_routes is not None:
                        invalid_routes.append(rid)
                    continue
                raise
            if item is not None and (not available_only or item.runtime_status == "available"):
                result.append(item)
    return tuple(result)


def _route_observation(route: dict, rid: str, provider: object, pools: dict,
                       current: bool) -> RouteObservation | None:
    if type(route.get("enabled")) is not bool:
        raise ValueError("unknown enablement")
    if not route["enabled"]:
        return None
    status = _text(_object(route.get("runtime_admission")).get("status"))
    if status not in {"available", "degraded", "unavailable", "not_applicable"}:
        raise ValueError("unknown route admission state")
    pool_ids = route.get("quota_pools")
    if not isinstance(pool_ids, list) or not pool_ids or len(pool_ids) > 16:
        raise ValueError("unknown quota-pool binding")
    ids = tuple(_text(x) for x in pool_ids)
    if len(set(ids)) != len(ids) or any(x not in pools for x in ids):
        raise ValueError("invalid quota-pool binding")
    role = _text(route.get("authority_role"))
    writer = (route.get("scoped_writer_capable") is True
              and route.get("contrast_only") is False
              and route.get("review_only") is False)
    return RouteObservation(rid, _text(provider), role, status, ids,
                            all(_zero_policy(_object(pools[x])) for x in ids),
                            current, writer_candidate=writer)


def existing_action(state: str, merge_sha: str | None) -> Decision:
    """Disposition only. Callers must establish their own evidence boundary."""
    if state == "MERGED" and merge_sha:
        return Decision(Action.VERIFY, "existing merged PR; actual acceptance still requires evidence")
    if state == "OPEN" and merge_sha is None:
        return Decision(Action.REVIEW, "existing open PR; review rather than redispatch")
    return Decision(Action.WAIT, "existing PR disposition requires reconciliation")
