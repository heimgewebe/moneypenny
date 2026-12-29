from dataclasses import replace
import unittest

from moneypenny.bureau import Observation
from moneypenny.coordination_evidence import prepare_claim_expectation, parse_native_catalog
from moneypenny.core import Snapshot, operation_id
from moneypenny.frontier import AdvisoryTask

T = "PENNY-T001"
D = "a" * 64
S = "b" * 64

class Tests(unittest.TestCase):
    def setUp(self):
        self.obs = Observation(T, "ok", D, 1, S, "ready", None, None, None, 2)
        self.frontier = AdvisoryTask(T, "task", "ready", True, ())

    def test_exact_attempt_is_in_prepared_expectation(self):
        c = prepare_claim_expectation(self.obs, self.frontier)
        self.assertEqual(c.expected_claim(), {
            "expected_task_revision": 1, "expected_task_spec_sha256": S,
            "expected_task_state": "ready", "attempt": 2,
        })
        import hashlib
        import json
        encoded = json.dumps([T, c.expected_claim()], ensure_ascii=False, sort_keys=True,
                             separators=(",", ":")).encode()
        self.assertEqual(hashlib.sha256(encoded).hexdigest(),
                         operation_id(Snapshot(T, D, "ready", claim=c)))

    def test_no_claim_preparation_when_source_is_partial_or_active(self):
        for obs in (replace(self.obs, status="task_spec_missing"),
                    replace(self.obs, active_run_id="RUN"),
                    replace(self.obs, external_state="unknown"),
                    replace(self.obs, next_claim_attempt=None),
                    replace(self.obs, status_state="blocked")):
            self.assertIsNone(prepare_claim_expectation(obs, self.frontier))
        self.assertIsNone(prepare_claim_expectation(self.obs, replace(self.frontier, advisory_eligible=False)))

    def test_catalogue_is_not_a_billing_or_effect_grant(self):
        safe = {"cost_mode": "subscription_included", "credits_allowed": False,
                "payg_fallback_allowed": False, "automatic_overage": False, "marginal_cost_usd": 0}
        paid = dict(safe, cost_mode="metered-api")
        route = {"route": "native", "enabled": True, "authority_role": "scoped_writer",
                 "quota_pools": ["safe"], "runtime_admission": {"status": "available"}}
        catalog = {"schema_version": 2, "validation": {"valid": True},
                   "catalog_fresh": True, "state_available": True, "state_status": "current",
                   "models": [{"provider_family": "openai", "routes": [
                       route, dict(route, route="paid", quota_pools=["paid"])]}],
                   "quota_pools": {"safe": safe, "paid": paid}}
        native, metered = parse_native_catalog(catalog)
        self.assertTrue(native.zero_marginal_policy)
        self.assertFalse(metered.zero_marginal_policy)
        self.assertFalse(native.effect_authorized)
        self.assertFalse(metered.effect_authorized)
        catalog["catalog_fresh"] = False
        self.assertFalse(parse_native_catalog(catalog)[0].catalog_current)
        catalog["models"][0]["routes"].append(route)
        with self.assertRaises(ValueError):
            parse_native_catalog(catalog)
