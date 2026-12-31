import concurrent.futures
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from moneypenny.review import Revision, _automatic, _reserved_review, _require_operator_release, _reviewer, _submit

try:
    import grabowski_job_origin as origin
except ImportError:
    origin = None


def allocate(root, binding, lost=False):
    """Use Grabowski's real cross-process allocation in isolated directories."""
    def start(**request):
        native = request["decision_review_binding"].copy()
        guard = native.pop("first_attempt_only")
        now = time.time_ns()
        scope = {"decision_bound_review": native, "started_at_unix_ns": now}
        origin._allocate_decision_review_order(
            scope, now // 10**9, order_root=root / "order", jobs_root=root / "jobs",
            first_review_only=guard)
        if lost:
            raise TimeoutError
        return {"unit": "grabowski-job-123456789abc", "dispatch_outcome": "started"}
    return _submit(start, [], root, binding)


def reservation(owner, keys, *, ttl_seconds, purpose):
    expiry = int(time.time()) + ttl_seconds
    return dict(owner_id=owner, expires_at_unix=expiry, leases=[
        dict(resource_key=key, owner_id=owner, acquired_at_unix=1, updated_at_unix=1,
             expires_at_unix=expiry, metadata_sha256="b" * 64) for key in keys])


def pool_resources():
    resources = Mock()
    resources.acquire_resources.side_effect = reservation
    resources._normalize_mutation_lease_snapshots.side_effect = lambda rows, **kw: rows
    return resources


class ReviewTest(unittest.TestCase):
    def test_checkout_cleanliness_must_be_boolean(self):
        from moneypenny.review import _same_checkout
        self.assertTrue(_same_checkout(("head", "digest", False), "head", "digest"))
        for dirty in (0, 0.0, True, None, "", "false"):
            self.assertFalse(_same_checkout(("head", "digest", dirty), "head", "digest"))

    def setUp(self):
        self.target = Revision("run", "task", "a" * 64, "heimgewebe/example", 7, "1" * 40, "2" * 40)
        self.binding = dict(kind="grabowski_decision_bound_review", schema_version=1,
                            repo=self.target.repo, pr=7, head_sha=self.target.head,
                            base_sha=self.target.base, diff_sha256="b" * 64, slot="claude")

    def test_stale_assignment_and_foreign_branch(self):
        t = self.target
        with tempfile.TemporaryDirectory() as d, patch.object(Path, "home", return_value=Path(d)):
            root = Path(d) / "repos"
            path = root / ".bureau-worktrees/run"
            path.mkdir(parents=True)
            run = dict(run_id=t.run, task_id=t.task, workspace_path=str(path), workspace_branch="b",
                       envelope_sha256=t.envelope, worker_id="grabowski-primary", state="assigned")
            execution = dict(actively_bound=True, run_id=t.run, external_binding={"present": False})
            lease = dict(status="active-bound", binding=dict(owner_id="bureau-run:run",
                         task_id=t.task, resource_keys=["repo:" + str(root / "example")]))
            status = dict(journal_available=True, run_id=t.run, execution_binding=execution,
                          coordination=dict(status="coordinated", blocking=False, run=run, lease=lease))
            pull = dict(number=7, state="open", draft=False,
                        head=dict(repo={"full_name": t.repo}, ref="b", sha=t.head),
                        base=dict(repo={"full_name": t.repo}, ref="main", sha=t.base))
            self.assertEqual(t.checkout(status, pull), path)
            for value in (True, None, 0, "false"):
                with patch.dict(status["coordination"], blocking=value), self.assertRaises(ValueError):
                    t.checkout(status, pull)
            with patch.dict(status["coordination"]), self.assertRaises(ValueError):
                del status["coordination"]["blocking"]
                t.checkout(status, pull)
            for obj, key, value in [(execution, "actively_bound", False),
                                    (execution["external_binding"], "present", True),
                                    (lease, "status", "active-binding-drift"),
                                    (run, "envelope_sha256", "0" * 64),
                                    (pull["head"], "ref", "other"),
                                    (pull["base"], "sha", t.head), (pull, "draft", True)]:
                with patch.dict(obj, {key: value}), self.assertRaises(ValueError):
                    t.checkout(status, pull)

    def test_mutable_profile_cannot_issue_or_verify_review(self):
        release = Path("/nix/store/example-grabowski-operator")
        with patch.object(Path, "resolve", return_value=release), \
                patch("moneypenny.review.sys") as system:
            system.flags.isolated = 1
            system.executable = "/nix/var/nix/profiles/grabowski-operator/bin/python3"
            with self.assertRaises(ValueError):
                _require_operator_release()
            system.executable = str(release / "bin/python3")
            _require_operator_release()
            system.flags.isolated = 0
            with self.assertRaises(ValueError):
                _require_operator_release()

    def test_no_retry_under_uncertainty(self):
        calls = []

        def lost(**request):
            calls.append(request["decision_review_binding"])
            raise TimeoutError

        result = _submit(lost, [], Path.cwd(), self.binding)
        self.assertEqual(result["action"], "reconcile")
        self.assertEqual(calls, [{**self.binding, "first_attempt_only": True}])
        self.assertNotIn("first_attempt_only", self.binding)
        for reply in [None, {}, {"unit": "unknown"}, {"unit": "grabowski-job-123456789abc"}]:
            self.assertEqual(_submit(lambda **kw: reply, [], ".", self.binding)["action"], "reconcile")

    def test_native_fallback_only_before_registration(self):
        def candidate(harness, provider):
            flags = (["--effort", "high", "--permission-mode", "plan"] if harness == "claude"
                     else ["-c", 'model_reasoning_effort="high"', "--sandbox", "read-only",
                           "--ask-for-approval", "never"])
            return dict(route=harness + "-review", harness=harness, model="latest",
                        effort="high", quota_pools=[harness], argv_prefix=[harness, "--model", "latest", *flags],
                        provider_family=provider, paid_only=False, review_only=True,
                        execution_eligible_if_separately_authorized=True)
        a, b = candidate("claude", "anthropic"), candidate("codex", "openai")
        plan = dict(reviewers=[a], review_fallbacks=[b], review_task_class="independent-review",
                    catalog_sha256="b" * 64, automatic_execution_authorized=True,
                    external_review_selection_allowed=True, review_status="recommended")
        pools = {key: dict(status="available", active_sessions=0, max_concurrency=1)
                 for key in ("claude", "codex")}
        prices = {key: dict(cost_mode="subscription_included", marginal_cost_usd=0, automatic_overage=False,
                            credits_allowed=False, payg_fallback_allowed=False) for key in pools}
        catalog = dict(validation=dict(valid=True, catalog_sha256=plan["catalog_sha256"]),
                       state_status="current", catalog_fresh=True, state_available=True,
                       automatic_execution_authorized=True, quota_pool_runtime=pools, quota_pools=prices)

        def resolve(route):
            item = next(x for x in (a, b) if x["route"] == route)
            return dict(item, route_id=route, authority="advisory_only", automatic_patch_apply=False,
                        catalog_sha256=plan["catalog_sha256"])

        from moneypenny.review import ReviewUnavailable
        with self.assertRaises(ReviewUnavailable):
            _automatic(catalog, dict(plan, reviewers=[]), "xai", resolve)
        self.assertEqual(_automatic(catalog, plan, "xai", resolve)[0], a["route"])
        self.assertEqual(_automatic(catalog, plan, "anthropic", resolve)[0], b["route"])
        with patch.dict(plan, external_review_selection_allowed=False), self.assertRaises(ValueError):
            _automatic(catalog, plan, "xai", resolve)
        with self.assertRaises(ValueError):
            _automatic(catalog, plan, "xai", lambda x: dict(resolve(x), paid_only=True))
        with patch.dict(a, argv_prefix=a["argv_prefix"] + ["--dangerously-skip-permissions"]), self.assertRaises(ValueError):
            _automatic(catalog, plan, "xai", resolve)
        with patch.dict(b, argv_prefix=b["argv_prefix"][:-4]), self.assertRaises(ValueError):
            _automatic(catalog, plan, "anthropic", resolve)
        with patch.dict(catalog, quota_pool_runtime={"codex": pools["codex"]}):
            self.assertEqual(_automatic(catalog, plan, "xai", resolve)[0], b["route"])
        pools["claude"]["active_sessions"] = 1
        self.assertEqual(_automatic(catalog, plan, "xai", resolve)[0], b["route"])
        pools["codex"]["status"] = "unknown"
        with self.assertRaises(ValueError):
            _automatic(catalog, plan, "xai", resolve)

    def test_account_and_cost_checks_precede_registration(self):
        from moneypenny import review
        router, cli, decision, role = Mock(), Mock(), Mock(), Mock()
        path = Path("/review")
        role.current_binding.return_value = (self.target.head, "b" * 64, False)
        decision.REVIEW_ROLE_LAUNCHER_PREFIX = ["reviewer"]
        decision.review_role_provenance.return_value = dict(review_route=dict(route_id="route"))
        prefix = ["claude", "--model", "exact", "--effort", "high", "--permission-mode", "plan"]
        selection = ("route", prefix, "account", ("claude-pro",))

        def reserve(pools, run, preflight, submit, wait):
            preflight()
            return submit()

        modules = dict(grabowski_agent_role=role, grabowski_coding_agent_router=router,
                       grabowski_coding_agent_router_cli=cli, grabowski_decision_reviews=decision)
        with patch.dict("sys.modules", modules), patch.object(review, "_require_operator_release"), \
                patch.object(review, "_workspace", return_value=(path, [{"expires_at_unix": 4102444800}], 5)), \
                patch.object(review, "_select", return_value=selection), \
                patch.object(review, "_reserved_review", reserve), patch.object(review, "_submit") as send:
            for defect, account in [("overage", "account"), (None, "other")]:
                router.claude_review_cost_defect.return_value = defect
                cli.claude_account_binding.return_value = account
                with self.assertRaisesRegex(review.ReviewUnavailable, "Claude subscription changed"):
                    review.first_review(self.target, author="openai")
                send.assert_not_called()
            router.coding_agent_pre_dispatch_admission.assert_not_called()
            cli.claude_account_binding.return_value = "account"
            router.coding_agent_pre_dispatch_admission.return_value = {"admitted": False}
            with self.assertRaisesRegex(ValueError, "native review admission denied"):
                review.first_review(self.target, author="openai")
            args, kwargs = router.coding_agent_pre_dispatch_admission.call_args
            self.assertEqual(args[0][0], "reviewer")
            self.assertEqual(args[0][args[0].index("--") + 1:-1], prefix)
            self.assertIs(kwargs["decision_review_binding"], decision.resolve_registration_binding.return_value)
            send.assert_not_called()

    def test_local_claude_review_with_expired_or_missing_measurement(self):
        from moneypenny.review import _free
        key = "claude-pro"
        pool = dict(status="unknown", reason="quota_window_expired", active_sessions=0, max_concurrency=1)
        price = dict(cost_mode="subscription_included", marginal_cost_usd=0, credits_allowed=False,
                     payg_fallback_allowed=False, automatic_overage=False)
        doc = dict(quota_pool_runtime={key: pool}, quota_pools={key: price})
        self.assertTrue(_free(doc, key, review_harness="claude"))
        pool["reason"] = "no_current_provider_event"
        self.assertTrue(_free(doc, key, review_harness="claude"))
        for reason in ("provider_event_not_positive", "relay_not_independently_verified", None):
            with patch.dict(pool, reason=reason):
                self.assertFalse(_free(doc, key, review_harness="claude"))
        self.assertFalse(_free(doc, key))
        self.assertFalse(_free(doc, key, review_harness="codex"))
        for change in (dict(status="exhausted"), dict(reason="wrong_account"), dict(active_sessions=1),
                       dict(cooldown_until="later"), dict(status="blocked")):
            with patch.dict(pool, change):
                self.assertFalse(_free(doc, key, review_harness="claude"))
        for flag in ("credits_allowed", "automatic_overage", "payg_fallback_allowed"):
            with patch.dict(price, {flag: True}):
                self.assertFalse(_free(doc, key, review_harness="claude"))

    @unittest.skipUnless(origin, "installed operator integration")
    def test_invalid_review_reservations_cannot_submit(self):
        import grabowski_resources as real

        submit = Mock()
        resources = pool_resources()
        resources._normalize_mutation_lease_snapshots = real._normalize_mutation_lease_snapshots
        with patch.dict("sys.modules", grabowski_resources=resources, grabowski_operator_core=Mock()), \
                patch("moneypenny.review._require_operator_release"):
            for defect in ("empty", "missing", "duplicate", "foreign", "bad-time", "nan", "wrong-minimum"):
                def acquire(*args, **kwargs):
                    reply = reservation(*args, **kwargs)
                    rows = reply["leases"]
                    if defect == "empty":
                        rows.clear()
                    elif defect == "missing":
                        rows.pop()
                    elif defect == "duplicate":
                        rows[1] = rows[0]
                    elif defect == "foreign":
                        rows[1]["owner_id"] = "other"
                    elif defect == "bad-time":
                        rows[0]["expires_at_unix"] = float("inf")
                    elif defect == "nan":
                        reply["expires_at_unix"] = float("nan")
                    else:
                        reply["expires_at_unix"] += 1
                    return reply
                resources.acquire_resources.side_effect = acquire
                with self.subTest(defect=defect), self.assertRaises((ValueError, PermissionError)):
                    _reserved_review(("a", "b"), "run", Mock(), submit, wait=False)
            submit.assert_not_called()
            self.assertEqual(resources.release_resources.call_count, 2)
            resources.acquire_resources.side_effect = reservation
            submit.return_value = {"action": "observe", "unit": "u"}
            self.assertEqual(_reserved_review(("b", "a"), "run", Mock(), submit, wait=False)["action"], "observe")
            submit.assert_called_once()

    @patch("moneypenny.review._require_operator_release")
    def test_native_reservation_lifetime(self, check):
        resources = pool_resources()
        core = Mock()
        core.grabowski_job_status.return_value = dict(unit="u", finalization_receipt=dict(valid=True),
                                                     final_status="succeeded")
        submit = Mock(return_value=dict(action="observe", unit="u"))
        with patch.dict("sys.modules", grabowski_resources=resources, grabowski_operator_core=core):
            with self.assertRaises(ValueError):
                _reserved_review(("pool",), "run", Mock(side_effect=ValueError), submit, wait=True)
            submit.assert_not_called()
            self.assertEqual(resources.release_resources.call_count, 1)
            self.assertEqual(_reserved_review(("pool",), "run", Mock(), submit, wait=True)["action"], "observe")
            owner, keys = resources.acquire_resources.call_args.args
            self.assertEqual(keys, ["service:coding-agent-pool:pool"])
            resources.release_resources.assert_called_with(owner, keys, expected_leases=resources._normalize_mutation_lease_snapshots.call_args.args[0])
            self.assertEqual(resources.release_resources.call_count, 2)
            core.grabowski_job_status.side_effect = TimeoutError
            self.assertEqual(_reserved_review(("pool",), "run", Mock(), submit, wait=True)["action"], "reconcile")
            submit.return_value = dict(action="reconcile")
            _reserved_review(("pool",), "run", Mock(), submit, wait=True)
            self.assertEqual(resources.release_resources.call_count, 2)

            submit.return_value = dict(action="observe", unit="u")
            self.assertEqual(_reserved_review(("pool",), "run", Mock(), submit, wait=False)["action"], "observe")
            self.assertEqual(resources.release_resources.call_count, 2)
            core.grabowski_job_status.side_effect = None
            resources.release_resources.side_effect = OSError
            result = _reserved_review(("pool",), "run", Mock(), submit, wait=True)
            self.assertEqual(result, dict(action="reconcile", unit="u", release_error="OSError"))
            with self.assertRaises(ValueError), patch("sys.stderr"):
                _reserved_review(("pool",), "run", Mock(side_effect=ValueError), submit, wait=True)
            with patch("moneypenny.review.time.time", side_effect=[0, 400]):
                resources.acquire_resources.side_effect = lambda owner, keys, **kw: dict(
                    owner_id=owner, leases=[dict(expires_at_unix=1200)], expires_at_unix=1200)
                result = _reserved_review(("pool",), "run", Mock(), submit, wait=True)
                self.assertEqual(result["action"], "reconcile")
                self.assertEqual(result["unit"], "u")

    def test_definite_pre_registration_failure_releases_only_own_pool(self):
        resources = pool_resources()
        start = Mock(return_value={"dispatch_outcome": "not_started", "unit": None})
        with patch.dict("sys.modules", grabowski_resources=resources, grabowski_operator_core=Mock()), \
                patch("moneypenny.review._require_operator_release"):
            result = _reserved_review(("pool",), "run", Mock(),
                                      lambda: _submit(start, [], ".", self.binding), wait=True)
        self.assertEqual(result["action"], "reconcile")
        owner, keys = resources.acquire_resources.call_args.args
        resources.release_resources.assert_called_once_with(owner, keys, expected_leases=resources._normalize_mutation_lease_snapshots.call_args.args[0])
        start.assert_called_once()

    def test_missing_unit_does_not_release_pool(self):
        resources = pool_resources()
        start = Mock(return_value={"dispatch_outcome": "not_started"})
        with patch.dict("sys.modules", grabowski_resources=resources, grabowski_operator_core=Mock()), \
                patch("moneypenny.review._require_operator_release"):
            result = _reserved_review(("pool",), "run", Mock(),
                                      lambda: _submit(start, [], ".", self.binding), wait=True)
        self.assertEqual(result["action"], "reconcile")
        resources.release_resources.assert_not_called()
        start.assert_called_once()

    def test_registration_child_rechecks_assignment(self):
        import io
        import json
        import sys
        from moneypenny.review import _bounded_start, _REVIEW_SECONDS, _launch_window

        with patch("time.time", return_value=100):
            self.assertEqual(_REVIEW_SECONDS, 120 + 900 + 90)
            for expiry in (251, 1210, True, None):
                self.assertFalse(_launch_window([{"expires_at_unix": expiry}], _REVIEW_SECONDS))
            self.assertTrue(_launch_window([{"expires_at_unix": 1211}], _REVIEW_SECONDS))

        # Execute the actual child program with a controlled operator.
        pickup, core = Mock(), Mock()
        expected = dict(run_id="run", worker_id="grabowski-primary", task_id="task", attempt=1,
                        envelope_sha256="b" * 64, workspace_path="/test", workspace_branch="feature")
        generation = [{"resource_key": "repo:/test", "generation": 1}]
        lease = dict(status="active-bound", binding=dict(
            task_id="task", resource_keys=["repo:/test"], lease_snapshots=generation,
            owner_id="bureau-run:run", min_expires_at_unix=1211))
        status = dict(run_id="run", journal_available=True,
                      coordination=dict(status="coordinated", blocking=False, lease=lease,
                                        run=dict(expected, state="assigned")),
                      execution_binding=dict(run_id="run", worker_id="grabowski-primary",
                                             actively_bound=True, external_binding=dict(present=False)))
        pickup.grabowski_bureau_pickup_status.return_value = status
        core.grabowski_job_start.return_value = dict(dispatch_outcome="started", unit="job")
        with patch("moneypenny.review.subprocess.run", side_effect=TimeoutError) as proc:
            with self.assertRaises(TimeoutError):
                _bounded_start(cwd="/test", decision_review_binding={"first_attempt_only": True},
                               _assignment=(expected, generation, _REVIEW_SECONDS))
        code = proc.call_args.args[0][-1]
        release = Path(sys.executable).parent.parent

        resources = Mock()

        def invoke():
            output = io.StringIO()
            with patch.dict(sys.modules, grabowski_bureau_pickup=pickup, grabowski_operator_core=core,
                            grabowski_resources=resources), \
                    patch("sys.stdin", io.StringIO(proc.call_args.kwargs["input"])), \
                    patch("sys.stdout", output), patch("time.time", return_value=100), \
                    patch("pathlib.Path.resolve", return_value=release), \
                    patch("sys.executable", str(release / "bin/python3")):
                try:
                    exec(code, {})
                except SystemExit as exc:
                    self.assertEqual(exc.code, 0)
            return json.loads(output.getvalue())

        live = status["coordination"]["run"]
        for field in expected:
            with patch.dict(live):
                del live[field]
                self.assertEqual(invoke()["dispatch_outcome"], "not_started")
            with patch.dict(live, {field: True if field == "attempt" else "other"}):
                self.assertEqual(invoke()["dispatch_outcome"], "not_started")
        for obj, change in [(status, dict(journal_available=False)),
                            (status["execution_binding"], dict(run_id="another")),
                            (status["execution_binding"], dict(worker_id="another")),
                            (lease["binding"], dict(task_id="another")),
                            (lease["binding"], dict(min_expires_at_unix=1210)),
                            (lease["binding"], dict(lease_snapshots=[{"generation": 2}])),
                            (status["execution_binding"], dict(actively_bound=False))]:
            with patch.dict(obj, change):
                self.assertEqual(invoke(), {"dispatch_outcome": "not_started", "unit": None})
        with patch.object(resources, "hold_bureau_review_lease", None):
            self.assertEqual(invoke(), {"dispatch_outcome": "not_started", "unit": None})
        core.grabowski_job_start.assert_not_called()
        self.assertEqual(invoke(), {"dispatch_outcome": "started", "unit": "job"})
        core.grabowski_job_start.assert_called_once_with(
            cwd="/test", decision_review_binding={"first_attempt_only": True, "expected_bureau_lease": generation[0]})
        core.grabowski_job_start.return_value = {"dispatch_outcome": "not_started"}
        self.assertEqual(invoke(), {"dispatch_outcome": "not_started"})
        core.JobNotStarted = type("JobNotStarted", (RuntimeError,), {})
        resources.BureauLeaseChanged = type("BureauLeaseChanged", (PermissionError,), {})
        for refusal in (core.JobNotStarted, resources.BureauLeaseChanged):
            core.grabowski_job_start.side_effect = refusal("refused")
            self.assertEqual(invoke(), {"dispatch_outcome": "not_started", "unit": None})
        for unknown in (RuntimeError, PermissionError, TimeoutError):
            core.grabowski_job_start.side_effect = unknown("refused")
            with self.assertRaises(unknown):
                invoke()

    def test_registration_timeout_never_retries(self):
        from moneypenny.review import _bounded_start
        with patch("moneypenny.review.subprocess.run", side_effect=TimeoutError) as call:
            result = _submit(_bounded_start, [], ".", self.binding)
            self.assertEqual(result["action"], "reconcile")
            call.assert_called_once()
            self.assertEqual(call.call_args.kwargs["timeout"], 120)

    def test_subscription_and_picker(self):
        price = dict(cost_mode="subscription_included", marginal_cost_usd=0, automatic_overage=False,
                     credits_allowed=False, payg_fallback_allowed=False)
        pool = dict(status="available", active_sessions=0, max_concurrency=1)
        route = dict(route="review", harness="claude", review_only=True, enabled=True,
                     permission_mode="plan", quota_pools=["claude-pro"],
                     review_capabilities=["independent-review"], runtime_admission={"status": "available"})
        picker = dict(status="observed", aliases={"opus": "opus-7-0"}, models={"opus-7-0": ["high"]},
                      account_binding_sha256="c" * 64, qualification_required=[])
        catalog = dict(validation={"valid": True}, state_status="current", catalog_fresh=True,
                       state_available=True, automatic_execution_authorized=True,
                       quota_pools={"claude-pro": price}, quota_pool_runtime={"claude-pro": pool},
                       review_model_inventory={"claude": picker},
                       models=[dict(id="opus-7.0", provider_family="anthropic", routes=[route])])
        self.assertEqual(_reviewer(catalog, "openai", None)[1], "opus-7-0")
        for obj, key, value in [(pool, "active_sessions", 1), (price, "credits_allowed", True),
                                (pool, "status", "unknown"), (route, "review_only", False),
                                (price, "payg_fallback_allowed", True), (catalog, "catalog_fresh", False)]:
            with patch.dict(obj, {key: value}), self.assertRaises(ValueError):
                _reviewer(catalog, "openai", None)
        with self.assertRaises(ValueError):
            _reviewer(catalog, "anthropic", None)
        route["runtime_admission"]["status"] = "degraded"
        picker["qualification_required"] = ["opus-7-0"]
        pool["status"] = "unknown"
        with self.assertRaises(ValueError):
            _reviewer(catalog, "openai", None)
        for reason in (None, "wrong_account", "authentication_failed"):
            with patch.dict(pool, reason=reason), self.assertRaises(ValueError):
                _reviewer(catalog, "openai", "opus")
        for reason in ("quota_window_expired", "no_current_provider_event"):
            with patch.dict(pool, reason=reason):
                self.assertEqual(_reviewer(catalog, "openai", "opus")[0], "review")
                for status in ("available", "unknown"):
                    with patch.dict(pool, status=status, cooldown_until="later"), self.assertRaises(ValueError):
                        _reviewer(catalog, "openai", "opus")

    @unittest.skipUnless(origin, "installed operator integration")
    def test_concurrent_processes_restart_and_lost_response(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "jobs").mkdir(mode=0o700)
            with concurrent.futures.ProcessPoolExecutor(2) as workers:
                futures = [workers.submit(allocate, root, dict(self.binding, slot=slot))
                           for slot in ("claude", "codex")]
                results = [f.result()["action"] for f in futures]
            self.assertCountEqual(results, ["observe", "reconcile"])
            self.assertEqual(allocate(root, self.binding)["action"], "reconcile")
            other = dict(self.binding, head_sha="3" * 40)
            self.assertEqual(allocate(root, other, True)["error"], "TimeoutError")
            self.assertEqual(allocate(root, other)["error"], "ValueError")
            # Deliberate follow-ups remain a separate native operation.
            now = time.time_ns()
            scope = {"decision_bound_review": other, "started_at_unix_ns": now}
            origin._allocate_decision_review_order(scope, now // 10**9,
                order_root=root / "order", jobs_root=root / "jobs", first_review_only=False)
