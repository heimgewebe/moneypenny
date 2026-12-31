import sys
import time
import unittest
from unittest.mock import Mock, patch

from moneypenny import review as r
from moneypenny.coordination import _review_state
from test_coordination import settled


class GrokReview(unittest.TestCase):
    def test_isolated_review_contract(self):
        prefix = ["grok", "--model", "grok-4.7", "-p"]
        route = "grok-4.7-review-high"
        pools = ("grok-com",)
        self.assertTrue(r._read_only(prefix))
        self.assertFalse(r._read_only(prefix + ["--tools"]))
        self.assertFalse(r._read_only(["grok", "--model", "latest", "-p"]))
        item = dict(pool_id="grok-com", allowed=True, execution_eligible=True)
        a = dict(admitted=True, matched_route_ids=["grok-4.7-high", route], quota_pools=[item])
        self.assertTrue(r._admitted(a, route, prefix, pools))
        for ids in (["grok-4.7-high"], ["other", route], [route, "unrelated"]):
            self.assertFalse(r._admitted(dict(a, matched_route_ids=ids), route, prefix, pools))
        for key in ("allowed", "execution_eligible"):
            self.assertFalse(r._admitted(dict(a, quota_pools=[dict(item, **{key: False})]),
                                         route, prefix, pools))

    def test_opaque_only_with_subscription_and_no_spending(self):
        pool = dict(plan="SuperGrok", overage_action="block_and_surface",
                    included_surfaces=["grok-build"], cost_mode="subscription_included",
                    marginal_cost_usd=0, automatic_overage=False, payg_fallback_allowed=False,
                    credits_allowed=False)
        runtime = dict(active_sessions=0, max_concurrency=1, status="unknown", quota_status="unknown")
        catalog = dict(quota_pools={"grok-com": pool}, quota_pool_runtime={"grok-com": runtime})
        self.assertTrue(r._free(catalog, "grok-com", review_harness="grok"))
        self.assertFalse(r._free(catalog, "grok-com"))
        for key in ("automatic_overage", "credits_allowed", "payg_fallback_allowed"):
            with patch.dict(pool, {key: True}):
                self.assertFalse(r._free(catalog, "grok-com", review_harness="grok"))
        for extra in (dict(active_sessions=1), dict(remaining_ratio=0), dict(cooldown_until=44)):
            with patch.dict(runtime, extra):
                self.assertFalse(r._free(catalog, "grok-com", review_harness="grok"))

    def test_entitlement_expiry_and_drift(self):
        router = Mock()
        router._state_catalog_fresh.return_value = True
        provider = dict(account_binding_sha256="b"*64, logged_in=True, auth_status="valid",
                        entitlement_verified=True, subscription_tier="SuperGrok", models=["grok-4.7"],
                        entitlement_expires_at_unix=int(time.time())+2000)
        router._load_state.return_value = dict(catalog_sha256="a"*64, catalog=dict(providers=dict(grok=provider)))
        catalog = dict(validation=dict(catalog_sha256="a"*64))
        with patch.dict(sys.modules, grabowski_coding_agent_router=router):
            self.assertEqual(r._grok_account(catalog, "grok-4.7"), "b"*64)
            for extra in (dict(entitlement_verified=False), dict(entitlement_expires_at_unix=0),
                          dict(account_binding_sha256=None), dict(subscription_tier="Free"), dict(models=[])):
                with patch.dict(provider, extra), self.assertRaises(r.ReviewUnavailable):
                    r._grok_account(catalog, "grok-4.7")

    def test_only_exact_independent_slot(self):
        scan = settled()
        item = scan["attempts"][0]
        item.update(slot="grok", review_provider_family="xai")
        self.assertEqual(_review_state(scan), "operator_acceptance_required")
        for extra in (dict(review_provider_family="openai"), dict(independence_verified=False),
                      dict(terminal_status="timed_out"), dict(slot="claude")):
            with patch.dict(item, extra):
                self.assertEqual(_review_state(scan), "reconcile")
        item.update(classification="material_reject", verdict="REJECT_THIS_REVISION", material_findings=1)
        scan.update(status="blocked", errors=["decision_review_material_reject:grok:" + item["unit"],
                                              "decision_review_named_provider_slot_without_independent_pass:grok"])
        self.assertEqual(_review_state(scan), "rework")
