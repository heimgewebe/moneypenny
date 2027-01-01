from dataclasses import replace
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

from moneypenny import coordination as c


def change(path, status=b"M", mode=b"100644"):
    before = b":000000 " + b"100644 " + b"0"*40 if status == b"A" else b":100644 " + mode + b" " + b"a"*40
    return (before + b" " + b"b" * 40 + b" " + status
            + b"\0" + path + b"\0" + b"41\t0\t" + path + b"\0")


def target():
    return c.Revision("run", "task", "c" * 64, "heimgewebe/moneypenny", 9, "a" * 40, "b" * 40)


def fresh():
    return dict(status="not_applicable", attempt_count=0, attempts=[],
                skipped_prelaunch_stub_count=0, errors=[])


def settled():
    item = dict(unit="grabowski-job-123456abcdef", slot="claude", terminal=True, terminal_status="succeeded",
                review_role_verified=True, review_route_verified=True, diff_identity_deferred=False,
                review_role_receipt_sha256="b" * 64, classification="pass", verdict="PASS_THIS_REVISION",
                result_sha256="d"*64, independence_verified=True, review_provider_family="anthropic", material_findings=0)
    return dict(status="settled", skipped_prelaunch_stub_count=0, attempt_count=1, attempts=[item], errors=[])


def changes(*rows):
    parts = [row[:-1].split(b"\0") for row in rows]
    return b"\0".join([x for meta, name, stat in parts for x in (meta, name)]
                       + [stat for meta, name, stat in parts]) + b"\0"


class Coordination(unittest.TestCase):
    def setUp(self):
        # The installed operator supplies policy. Standalone CI has no operator.
        self.gate = Mock()
        self.gate.classify_complexity.return_value = dict(review_tier="standard", independent_review_required=False)
        module = patch.dict(sys.modules, pr_review_gate=self.gate)
        module.start()
        self.addCleanup(module.stop)

    def test_native_tier_avoids_redundant_planning(self):
        agent = Mock()
        agent._competition_dir.return_value.lstat.side_effect = FileNotFoundError
        with patch.dict(sys.modules, grabowski_agent_competition=agent), \
                patch.object(c, "_planner") as planner, patch.object(c.subprocess, "run") as git:
            for tier, name, status, expected in (
                    ("very_small", b"tests/test_more.py", b"A", "self_review_required"),
                    ("high_critical", b"tests/test_auth.py", b"A", "REVIEW"),
                    ("very_small", b"src/moneypenny/review.py", b"M", "REVIEW"),
                    ("important_repo", b"tests/test_more.py", b"A", "REVIEW"),
                    ("standard", b"src/moneypenny/interactive.py", b"M", "REVIEW"),
                    ("future", b"src/moneypenny/core.py", b"M", "operator_scope_required")):
                self.gate.classify_complexity.return_value["review_tier"] = tier
                git.return_value.stdout = change(name, status).replace(b"41\t", b"12\t")
                answer = c._plan(target(), Path.cwd(), Mock(return_value=1), [])
                self.assertEqual(answer["action"], expected)
                self.gate.classify_complexity.assert_called_with(
                    dict(changedFiles=1, additions=12, deletions=0, files=[dict(path=name.decode())]),
                    None, repo_name=target().repo)
            self.gate.classify_complexity.reset_mock()
            for row in (b"-\t-\ttests/x.py", b"1\t1\ttests/other.py", b""):
                git.return_value.stdout = change(b"tests/x.py").replace(b"41\t0\ttests/x.py", row)
                self.assertEqual(c._plan(target(), Path.cwd(), Mock(return_value=1), [])["action"],
                                 "operator_scope_required")
            self.gate.classify_complexity.assert_not_called()
            planner.assert_not_called()
            agent.grabowski_agent_competition_start.assert_not_called()

    def test_blocked_scan_keeps_only_bound_findings(self):
        s = settled()
        item = s["attempts"][0]
        item.update(classification="material_reject", verdict="REJECT_THIS_REVISION",
                    material_findings=2, result_sha256="d"*64)
        failed = dict(item, unit="grabowski-job-000000000000", terminal_status="failed",
                      classification="infrastructure_error", verdict=None, material_findings=None)
        s.update(status="blocked", attempt_count=2, attempts=[failed, item],
                 errors=["decision_review_infrastructure_not_superseded:claude:" + failed["unit"],
                         "decision_review_material_reject:claude:" + item["unit"],
                         "decision_review_named_provider_slot_without_independent_pass:claude"])
        self.assertEqual(c._review_state(s), "reconcile")
        refs = c._finding_refs(s)
        self.assertEqual(refs, [dict(unit=item["unit"], material_findings=2, result_sha256="d"*64,
                                     review_role_receipt_sha256="b"*64)])
        self.assertFalse(c._finding_refs(dict(s, errors=[])))
        self.assertFalse(c._finding_refs(dict(s, attempts=[failed], attempt_count=1)))
        for delta in (dict(independence_verified=False), dict(review_role_verified=False),
                      dict(review_role_receipt_sha256=None), dict(diff_identity_deferred=True),
                      dict(result_sha256="x"), dict(material_findings=True),
                      dict(classification="refuted_material_reject")):
            with patch.dict(item, delta):
                self.assertFalse(c._finding_refs(s))

    def test_verified_finding_survives_failed_job_and_custom_slot_without_deciding(self):
        s = settled()
        item = s["attempts"][0]
        item.update(classification="material_reject", verdict="REJECT_THIS_REVISION", material_findings=1)
        for slot, family, status in (("claude", "anthropic", "failed"),
                                     ("independent-codex-sol-release", "openai", "succeeded")):
            item.update(slot=slot, review_provider_family=family, terminal_status=status)
            s.update(status="blocked", errors=[f"decision_review_material_reject:{slot}:{item['unit']}",
                     f"decision_review_named_provider_slot_without_independent_pass:{slot}"])
            self.assertEqual(c._review_state(s), "reconcile")
            self.assertEqual(c._finding_refs(s)[0]["unit"], item["unit"])
            s["errors"].append("decision_review_external_role_receipt_changed")
            self.assertFalse(c._finding_refs(s))

    def test_stale_native_scan_never_allows_launch_or_acceptance(self):
        from moneypenny import review
        import hashlib
        import json
        native = Mock()
        digest = lambda v: hashlib.sha256(json.dumps(v, sort_keys=True).encode()).hexdigest()
        native.sha256_json.side_effect = digest
        r = target()
        diff = "4"*64
        binding = dict(schema_version=1, kind="grabowski_decision_bound_review",
                       repo=r.repo, pr=r.pr, head_sha=r.head, base_sha=r.base, diff_sha256=diff)
        with patch.dict(sys.modules, grabowski_decision_reviews=native), patch.object(review, "_require_operator_release"):
            for scan in (fresh(), settled()):
                scan.update(kind="grabowski_decision_review_reconciliation", schema_version=1,
                            binding=binding, binding_sha256=digest(binding), accepted_diff_sha256s=[diff],
                            accepted_diff_sha256s_sha256=digest([diff]), attempts_sha256=digest(scan["attempts"]))
                native.reconcile_for_captain.return_value = scan
                self.assertIs(review.observe(r, diff), scan)
                for other in (replace(r, head="5"*40), replace(r, base="6"*40), replace(r, pr=10)):
                    self.assertEqual(c._review_state(review.observe(other, diff)), "reconcile")
                self.assertEqual(c._review_state(review.observe(r, "9"*64)), "reconcile")
                for key in ("attempts_sha256", "binding_sha256", "accepted_diff_sha256s", "accepted_diff_sha256s_sha256"):
                    with patch.dict(scan, {key: None}):
                        self.assertEqual(c._review_state(review.observe(r, diff)), "reconcile")

    def test_mismatched_account_or_model_is_not_admitted(self):
        inv = dict(account_binding_sha256="a" * 64)
        live = dict(inv, models={"m": ["high"]}, remote_usage_authenticated=True, no_thread_request_sent=True)
        self.assertTrue(c._same_account(live, inv, "m"))
        self.assertFalse(c._same_account(live, inv, "other"))
        self.assertFalse(c._same_account(dict(live, account_binding_sha256="b" * 64), inv, "m"))
        self.assertFalse(c._same_account(dict(live, remote_usage_authenticated=False), inv, "m"))

    def test_priority_and_floor(self):
        pool = "openai-agentic"
        price = dict(cost_mode="subscription_included", marginal_cost_usd=0, automatic_overage=False,
                     credits_allowed=False, payg_fallback_allowed=False)
        usage = dict(status="available", active_sessions=0, max_concurrency=1, quota_status="measured",
                     remaining_ratio=0.4, reserve_floor=0.15)
        models = ["gpt-6.2-sol", "gpt-6.10-astra"]
        inv = dict(status="observed", models={name: ["high"] for name in models},
                   remote_usage_authenticated=True, account_binding_sha256="e" * 64)
        route = dict(harness="codex", enabled=True, contrast_capable=True, quota_pools=[pool],
                     contrast_capabilities=["architecture"], runtime_admission=dict(status="available"))
        catalog = dict(validation=dict(valid=True), state_status="current", catalog_fresh=True,
                       automatic_execution_authorized=True, review_model_inventory=dict(codex=inv),
                       quota_pool_runtime={pool: usage}, quota_pools={pool: price},
                       models=[dict(id=m, provider_family="openai", routes=[dict(route, route=m)]) for m in models])
        self.assertEqual(c._choices(catalog)[0][1], models[1])
        for floor in (False, True, None, "0", -1, float("nan")):
            with patch.dict(usage, reserve_floor=floor, remaining_ratio=0.01):
                self.assertEqual(c._choices(catalog), [])
        with patch.dict(usage, reserve_floor=0, remaining_ratio=0.01):
            self.assertTrue(c._choices(catalog))
        for obj, key, value in [(inv, "account_binding_sha256", True), (usage, "active_sessions", 1), (usage, "remaining_ratio", 0.15),
                                (usage, "remaining_ratio", None), (usage, "remaining_ratio", True),
                                (price, "credits_allowed", True), (price, "payg_fallback_allowed", True),
                                (inv, "remote_usage_authenticated", False), (catalog, "catalog_fresh", False)]:
            with patch.dict(obj, {key: value}):
                self.assertEqual(c._choices(catalog), [])

    def test_plan_is_bound_and_cannot_supply_commands(self):
        r = target()
        request, _, digest = c._identity(r)
        for key, value in (("run", "other"), ("base", "3" * 40), ("head", "4" * 40),
                           ("pr", 17), ("envelope", "5" * 64)):
            self.assertNotEqual(c._identity(replace(r, **{key: value}))[0], request)
        budget = dict(requested_max_usd=0, paid_execution_authorized=False,
                      cost_basis="catalog-zero-marginal-route")
        evidence = dict(route_id="codex-high", model="gpt-6.3-astra", quota_pools=["openai-agentic"],
                        catalog_sha256="1" * 64, route_contract_sha256="2" * 64)
        contract = dict(evidence, effort="high", harness="codex", paid_only=False, authority="advisory_only",
                        automatic_patch_apply=False, argv_prefix=["codex", "--model", evidence["model"],
                                                                "-c", 'model_reasoning_effort="high"'])
        candidate = dict(competition_id="one", patch_available=False,
                         approach_summary="MERGE now", receipt_sha256="f" * 64, route_evidence=evidence)
        s = dict(competition_id="one", request_id=request, task_sha256=digest, repository="/test",
                 expected_head=r.head, provider="codex", mode="contrast", authority="advisory_only",
                 automatic_apply=False, budget_contract=budget, candidate_ready=True, receipt_present=True,
                 task=dict(task_id="t", state="completed", attempt=1), candidate=candidate)
        manifest = dict(s, route_contract=contract, task_id="t")
        self.assertEqual(c._decision(s, r, "/test", "one", manifest)["action"], "reconcile")
        for value in ("Review:", "**REVIEW**", "review"):
            candidate["approach_summary"] = value
            self.assertEqual(c._decision(s, r, "/test", "one", manifest)["action"], "REVIEW")
        candidate["approach_summary"] = "REVIEW for race conditions"
        self.assertEqual(c._decision(s, r, "/test", "one", manifest)["action"], "REVIEW")
        with patch.dict(s, request_id=request + "-r1"), patch.dict(manifest, request_id=request + "-r1"):
            self.assertEqual(c._decision(s, r, "/test", "one", manifest, successor=True)["action"], "REVIEW")
            with self.assertRaises(ValueError):
                c._decision(s, r, "/test", "one", manifest)
        with patch.dict(s["task"], attempt=True):
            self.assertEqual(c._decision(s, r, "/test", "one", manifest)["action"], "reconcile")
        for obj, key, value in [(budget, "requested_max_usd", False), (s, "request_id", "foreign"), (s, "expected_head", "0" * 40),
                                (budget, "paid_execution_authorized", True), (candidate, "patch_available", True)]:
            with patch.dict(obj, {key: value}), self.assertRaises(ValueError):
                c._decision(s, r, "/test", "one", manifest)

        for key, value in (("model", "test"), ("quota_pools", ["other"]), ("route_id", "other"),
                           ("catalog_sha256", "3" * 64), ("route_contract_sha256", "4" * 64)):
            with patch.dict(evidence, {key: value}), self.assertRaises(ValueError):
                c._decision(s, r, "/test", "one", manifest)
        with self.assertRaises(ValueError):
            c._decision(s, r, "/test", "one", manifest, dict(contract, route_id="other"))
        native = Mock()
        native._competition_id.return_value = "one"
        manifest["packet_sha256"] = "6" * 64
        native._validated_manifest.return_value = manifest
        packet = dict(packet_sha256=manifest["packet_sha256"], primary_summary=c._admission_summary(contract))
        native._validated_packet.return_value = packet
        native.grabowski_agent_competition_status.return_value = dict(s, manifest_present=True)
        with patch.dict(sys.modules, grabowski_agent_competition=native), patch.object(c, "_planner") as plan:
            self.assertEqual(c._plan(r, Path("/test"), Mock(), [])["action"], "REVIEW")
            with patch.dict(packet, primary_summary=c._planner_summary(contract, r)):
                self.assertEqual(c._plan(r, Path("/test"), Mock(), [])["action"], "REVIEW")
            other = c._planner_summary(contract, replace(r, base="d"*40))
            with patch.dict(packet, primary_summary=other):
                self.assertEqual(c._plan(r, Path("/test"), Mock(), [])["action"], "reconcile")
            # A different admission, missing evidence or a swapped packet
            # must never become actionable on a later wake.
            for field, value in (("primary_summary", c._admission_summary(dict(contract, route_id="other"))),
                                 ("primary_summary", ""), ("packet_sha256", "9" * 64)):
                with patch.dict(packet, {field: value}):
                    for _ in range(2):
                        self.assertEqual(c._plan(r, Path("/test"), Mock(), [])["action"], "reconcile")
            with patch.dict(contract, paid_only=True):
                self.assertEqual(c._plan(r, Path("/test"), Mock(), [])["action"], "reconcile")
            plan.assert_not_called()
            native.grabowski_agent_competition_start.assert_not_called()

    def test_changed_main_is_a_distinct_native_lookup_even_with_the_same_head(self):
        first = target()
        moved = replace(first, base="d"*40)
        native = Mock()
        native._competition_id.side_effect = lambda provider, mode, digest, request: digest + request
        native.grabowski_agent_competition_status.side_effect = TimeoutError
        with patch.dict(sys.modules, grabowski_agent_competition=native), patch.object(c, "_planner") as plan:
            for revision in (first, moved, first):
                self.assertEqual(c._plan(revision, Path("/test"), Mock(), [])["action"], "reconcile")
        calls = native.grabowski_agent_competition_status.call_args_list
        self.assertEqual(len(calls), 3)
        self.assertNotEqual(calls[0], calls[1])
        self.assertEqual(calls[0], calls[2])
        for revision, lookup in zip((first, moved), calls):
            request, _, digest = c._identity(revision)
            self.assertEqual(lookup.args, (digest + request,))
        plan.assert_not_called()
        native.grabowski_agent_competition_start.assert_not_called()

    def test_uncertain_native_start_has_no_fallback(self):
        native = Mock()
        native._competition_dir.return_value.lstat.side_effect = [FileNotFoundError(), None]
        native._competition_id.return_value = "one"
        from contextlib import nullcontext
        native._competition_task_resource_keys.return_value = ["a", "b"]
        guard = native.tasks.resources.require_bureau_competition_lease
        guard.return_value = nullcontext()
        native.grabowski_agent_competition_start.side_effect = TimeoutError
        native.grabowski_agent_competition_status.return_value = {"manifest_present": False}
        with patch.dict(sys.modules, grabowski_agent_competition=native), \
                patch.object(c, "_planner", return_value={"route_id": "codex"}) as plan, patch.object(c.subprocess, "run") as git:
            git.return_value.stdout = change(b"tests/test_coordination.py")
            for _ in range(2):
                self.assertEqual(c._plan(target(), Path.cwd(), Mock(return_value=1), [{"expires_at_unix": 4102444800}])["action"], "reconcile")
            plan.assert_called_once()
            native.grabowski_agent_competition_start.assert_called_once()
            self.assertEqual(native.grabowski_agent_competition_start.call_args.kwargs["primary_summary"],
                             c._planner_summary(plan.return_value, target()))
            args = native.grabowski_agent_competition_start.call_args.kwargs
            request, prompt, _ = c._identity(target())
            self.assertEqual((args["request_id"], args["task"]), (request, prompt))
            for value in (request.removeprefix("penny-"), target().head, target().base,
                          target().repo + "#9"):
                self.assertIn(value, args["primary_summary"])
            guard.assert_called_once_with({"expires_at_unix": 4102444800}, repo=target().repo,
                                          workspace=Path.cwd(), runtime_seconds=780, keys=["a", "b"])

    def test_only_proven_refusal_can_use_one_guarded_successor(self):
        from contextlib import nullcontext
        native = Mock()
        original = c._identity(target())[0]
        retry = original + "-r1"
        native._competition_id.side_effect = lambda provider, mode, digest, req: "id-" + req
        refused = dict(schema_version=2, phase="start_reconciliation", manifest_present=False,
                       lifecycle_state="task_start_reservation_refused", request_id=original,
                       competition_id="id-" + original, cancel_state="not_attempted",
                       task=None, receipt_present=False, candidate=None, candidate_ready=False,
                       retry_blocked=True, start_reconciliation=dict(state="no_match", matching_task_ids=[]))
        for key in refused:
            self.assertFalse(c._refused({k: v for k, v in refused.items() if k != key}, "id-" + original, original))
        seen = {"id-" + original: refused}
        native.grabowski_agent_competition_status.side_effect = seen.__getitem__

        def directory(identifier):
            entry = Mock()
            if identifier not in seen:
                entry.lstat.side_effect = FileNotFoundError
            return entry

        def lost(**kwargs):
            self.assertEqual(kwargs["request_id"], retry)
            self.assertIs(kwargs["paid_execution_authorized"], False)
            seen["id-" + retry] = dict(refused, competition_id="id-" + retry, request_id=retry)
            raise TimeoutError

        native._competition_dir.side_effect = directory
        native.grabowski_agent_competition_start.side_effect = lost
        guard = native.tasks.resources.require_bureau_competition_lease
        guard.return_value = nullcontext()
        validate = Mock(return_value=1)
        generation = [{"expires_at_unix": 4102444800}]
        with patch.dict(sys.modules, grabowski_agent_competition=native), \
                patch.object(c, "_planner", return_value={"route_id": "codex"}) as plan, \
                patch.object(c.subprocess, "run") as git:
            git.return_value.stdout = change(b"tests/test_coordination.py")
            for bad in (dict(lifecycle_state="task_start_outcome_unknown"), dict(task={"task_id": "x"}),
                        dict(request_id="other"), dict(competition_id="other"), dict(receipt_present=True),
                        dict(start_reconciliation=dict(state="no_match", matching_task_ids=["x"]))):
                with patch.dict(refused, bad):
                    self.assertEqual(c._plan(target(), Path.cwd(), validate, generation)["action"], "reconcile")
            plan.assert_not_called()
            self.assertEqual(c._plan(target(), Path.cwd(), validate, [{"expires_at_unix": 1}])["action"], "WAIT")
            guard.assert_not_called()
            for _ in range(3):
                self.assertEqual(c._plan(target(), Path.cwd(), validate, generation)["action"], "reconcile")
            guard.assert_called_once()
            self.assertEqual(guard.call_args.args[0], generation[0])
            native.grabowski_agent_competition_start.assert_called_once()
            self.assertEqual(plan.call_count, 2)
            # If this wake sees the refusal itself, wait for a fresh wake.
            seen.clear()

            def reject(**kwargs):
                seen["id-" + original] = refused
                raise PermissionError("generation changed")

            native.grabowski_agent_competition_start.side_effect = reject
            self.assertEqual(c._plan(target(), Path.cwd(), validate, generation)["action"], "WAIT")
            self.assertEqual(native.grabowski_agent_competition_start.call_count, 2)

    def test_planner_refuses_unguarded_operator(self):
        native = Mock()
        native._competition_dir.return_value.lstat.side_effect = FileNotFoundError
        native.tasks.resources.require_bureau_competition_lease = None
        with patch.dict(sys.modules, grabowski_agent_competition=native), \
                patch.object(c, "_planner", return_value={"route_id": "codex"}), \
                patch.object(c.subprocess, "run") as git:
            git.return_value.stdout = change(b"tests/test_coordination.py")
            result = c._plan(target(), Path.cwd(), Mock(return_value=1), [{"expires_at_unix": 4102444800}])
            self.assertEqual(result["action"], "WAIT")
            native.grabowski_agent_competition_start.assert_not_called()

    def test_short_lease_only_allows_readback(self):
        native = Mock()
        native._competition_dir.return_value.lstat.side_effect = [FileNotFoundError(), None]
        native.grabowski_agent_competition_status.return_value = {"manifest_present": False}
        with patch.dict(sys.modules, grabowski_agent_competition=native), \
                patch.object(c, "_planner", return_value="codex"), patch.object(c.subprocess, "run") as git:
            git.return_value.stdout = change(b"tests/test_coordination.py")
            for action in ("WAIT", "reconcile"):
                result = c._plan(target(), Path.cwd(), Mock(return_value=1), [{"expires_at_unix": 1}])
                self.assertEqual(result["action"], action)
            native.grabowski_agent_competition_start.assert_not_called()
            native.grabowski_agent_competition_status.assert_called_once()

    def test_malformed_existing_plan_never_resubmitted(self):
        native = Mock()
        native._competition_id.return_value = "same-plan"
        native.grabowski_agent_competition_status.return_value = dict(
            manifest_present=True, candidate_ready=True, task={"state": "completed"},
            candidate={"patch_available": True})
        with patch.dict(sys.modules, grabowski_agent_competition=native):
            result = c._plan(target(), Path.cwd(), Mock(), [])
        self.assertEqual(result["action"], "reconcile")
        native.grabowski_agent_competition_start.assert_not_called()

    def test_unsupported_and_deleted_files_need_operator_scope(self):
        native = Mock()
        native._competition_dir.return_value.lstat.side_effect = FileNotFoundError
        with patch.dict(sys.modules, grabowski_agent_competition=native), \
                patch.object(c, "_planner", return_value="codex"), patch.object(c.subprocess, "run") as git:
            rename = changes(change(b"docs/a.md", b"D", b"000000"), change(b"tests/x.py", b"A"))
            for names, count in [(change(b"docs/a.md"), 1), (b"", 1), (change(b"tests/x.py"), 2),
                                 (rename, 1), (rename, 2),
                                 (changes(*(change(f"tests/f{i}.py".encode()) for i in range(20))), 20), (change(b"tests/x.py", mode=b"120000"), 1)]:
                git.return_value.stdout = names
                result = c._plan(target(), Path.cwd(), Mock(return_value=count), [])
                self.assertEqual(result["action"], "operator_scope_required")
            native.grabowski_agent_competition_start.assert_not_called()

    def test_readback_before_every_invocation(self):
        r = target()
        role = Mock()
        role.current_binding.return_value = (r.head, "c" * 64, False)
        workspace = (Path.cwd(), ["lease"], 2)
        with patch.dict(sys.modules, grabowski_agent_role=role), \
                patch.object(c, "_require_operator_release"), patch.object(c, "_workspace", return_value=workspace) as ws, \
                patch.object(c, "_patch", return_value="d" * 64), \
                patch.object(c, "observe") as scan, patch.object(c, "_plan") as plan, \
                patch.object(c, "first_review", return_value={"action": "reconcile"}) as review:
            plan.return_value = {"action": "REVIEW"}
            scan.side_effect = [fresh(), fresh(), settled(), settled(), fresh(), settled()]
            for _ in range(3):
                self.assertEqual(c.coordinate(r)["action"], "operator_acceptance_required")
            scan.assert_called_with(r, "d" * 64)
            review.assert_called_once_with(r, author="openai", wait=True,
                                           expected_workspace=workspace, expected_diff="c" * 64)
            self.assertEqual(plan.call_count, 2)
            scan.side_effect = [fresh()]
            ws.side_effect = [workspace, (workspace[0], ["another"], 2)]
            with self.assertRaises(ValueError):
                c.coordinate(r)
            self.assertEqual(review.call_count, 1)
            ws.side_effect = None
            scan.side_effect = [fresh(), fresh(), fresh(), fresh(), fresh(), settled()]
            review.side_effect = c.ReviewUnavailable("capacity")
            self.assertEqual(c.coordinate(r)["action"], "WAIT")
            self.assertEqual(c.coordinate(r)["action"], "operator_acceptance_required")
            changed = (workspace[0], ["replacement"], 2)
            for scans, reads in [([fresh(), fresh()], [workspace, workspace, changed]),
                                 ([settled()], [workspace, changed])]:
                scan.side_effect = scans
                ws.side_effect = reads
                with self.assertRaises(ValueError):
                    c.coordinate(r)
            self.assertEqual(review.call_count, 3)

    def test_concurrent_review_precedes_every_planner_outcome(self):
        r = target()
        role = Mock()
        role.current_binding.return_value = (r.head, "c" * 64, False)
        with patch.dict(sys.modules, grabowski_agent_role=role), \
                patch.object(c, "_require_operator_release"), \
                patch.object(c, "_workspace", return_value=(Path.cwd(), ["lease"], 2)), \
                patch.object(c, "_patch", return_value="d" * 64), \
                patch.object(c, "observe") as scan, patch.object(c, "_plan") as plan, \
                patch.object(c, "first_review") as review:
            for action in ("WAIT", "REWORK", "reconcile", "REVIEW"):
                plan.return_value = {"action": action}
                scan.side_effect = [fresh(), settled()]
                self.assertEqual(c.coordinate(r)["action"], "operator_acceptance_required")
                scan.side_effect = [fresh(), dict(fresh(), errors=["busy"])]
                self.assertEqual(c.coordinate(r)["action"], "reconcile")
                if action != "REVIEW":
                    scan.side_effect = [fresh(), fresh()]
                    self.assertEqual(c.coordinate(r)["action"], action)
            review.assert_not_called()

    def test_review_entry_cannot_rebind_the_original_generation(self):
        from moneypenny import review
        with patch.object(review, "_workspace", return_value=(Path.cwd(), ["other"], 2)):
            with self.assertRaisesRegex(ValueError, "since wake"):
                review._bound_workspace(target(), (Path.cwd(), ["original"], 2))

    def test_missing_ledger_is_not_a_clean_slate(self):
        for key in fresh():
            state = fresh()
            del state[key]
            self.assertEqual(c._review_state(state), "reconcile")
        for key in ("errors", "attempts", "attempt_count", "skipped_prelaunch_stub_count"):
            for value in (None, False, "", 0.0):
                self.assertEqual(c._review_state(dict(fresh(), **{key: value})), "reconcile")

    def test_ambiguous_prior_review_never_starts_another(self):
        for state in (dict(fresh(), errors=["missing"]), dict(fresh(), skipped_prelaunch_stub_count=1),
                      dict(fresh(), status="blocked"), dict(settled(), attempt_count=2)):
            self.assertEqual(c._review_state(state), "reconcile")
        state = settled()
        item = state["attempts"][0]
        for key in list(item):
            with patch.dict(item):
                del item[key]
                self.assertEqual(c._review_state(state), "reconcile")
        for key, value in [("classification", "unknown"), ("review_provider_family", None),
                           ("material_findings", False), ("review_role_verified", False)]:
            with patch.dict(item, {key: value}):
                self.assertEqual(c._review_state(state), "reconcile")
        state["attempts"][0]["classification"] = "material_reject"
        self.assertEqual(c._review_state(state), "reconcile")

    def test_only_verified_rejection_is_actionable(self):
        state = settled()
        item = state["attempts"][0]
        errors = [f"decision_review_material_reject:claude:{item['unit']}",
                  "decision_review_named_provider_slot_without_independent_pass:claude"]
        state.update(status="blocked", errors=errors)
        item.update(classification="material_reject", verdict="REJECT_THIS_REVISION", material_findings=2)
        self.assertEqual(c._review_state(state), "rework")
        self.assertEqual(c._review_state(dict(settled(), skipped_prelaunch_stub_count=1)),
                         "operator_acceptance_required")
        self.assertEqual(c._review_state(dict(state, skipped_prelaunch_stub_count=1)), "rework")
        for extra in (dict(errors=[]), dict(errors=errors + ["unreadable"]), dict(status="settled"),
                      dict(skipped_prelaunch_stub_count=-1), dict(attempts=[item, item], attempt_count=2)):
            self.assertEqual(c._review_state(dict(state, **extra)), "reconcile")
        for key in item:
            with patch.dict(item, {key: ["invalid"]}):
                self.assertEqual(c._review_state(state), "reconcile")
        for key, value in (("material_findings", True), ("material_findings", 0), ("terminal", False),
                           ("independence_verified", False), ("verdict", "PASS_THIS_REVISION")):
            with patch.dict(item, {key: value}):
                self.assertEqual(c._review_state(state), "reconcile")
