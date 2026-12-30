from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock, patch

from moneypenny.bureau import Observation
from moneypenny.first import first, LocalApproval, WORKER, SYSTEM
from moneypenny.native import Native


approval = LocalApproval("TASK", 2, "f" * 64, 1)
obs = Observation("TASK", "ok", "a" * 64, 2, approval.digest, "ready", None, None, None, 1)
rid = "BUR-RUN-20261230T010000Z-1234567890"
key = rid + ":dispatch-1"


class FirstPickup(TestCase):
    def setUp(self):
        n = self.n = Mock()
        n.observe.return_value = obs
        self.cfg = dict(mode=SYSTEM, policy="autonomous", preferred_host="heim-pc",
                        argv=["/nix/store/example/bin/tool"], runtime_seconds=180,
                        cwd="/work", resume_policy="never")
        n.spec.return_value = {"execution": self.cfg}
        n.contract.return_value = ("b" * 64, ["service:one"], ["grabowski"], False)
        n.pickup.return_value = dict(kind="grabowski_bureau_pickup", status="claimed",
                                     task_id="TASK", run_id=rid)
        identity = dict(run_id=rid, task_id="TASK", envelope_sha256="e" * 64,
                        task_sha256="b" * 64, plan_sha256="c" * 64)
        self.run = dict(identity, worker_id=WORKER, attempt=1, workspace_path=None,
                        state="assigned", external_state=None, external_id=None, error=None,
                        external_system=None, dispatch_request_id=key)
        self.handoff = dict(identity, **self.cfg, request_id=key, origin_ref="bureau:" + rid,
                            host="heim-pc", resource_keys=["service:one"])
        n.readback.return_value = self.run, self.handoff
        n.adapter.dispatch.return_value = n.adapter.recover.return_value = "native-id"
        n.store.run.return_value = dict(self.run, external_system=SYSTEM, external_id="native-id")

    def test_exact_claim_and_receipt(self):
        self.assertEqual(first(self.n, approval)["executor"], "native-id")
        request = self.n.pickup.call_args.args[0]
        self.assertEqual(request["expected_claim"], dict(expected_task_revision=2,
                         expected_task_state="ready", expected_task_spec_sha256="f" * 64, attempt=1))
        self.assertNotIn("registry_root", request)
        self.assertEqual(request["task_id"], "TASK")
        self.n.store.prepare_dispatch.assert_called_once_with(rid, SYSTEM, handoff=self.handoff)
        self.n.adapter.dispatch.assert_called_once_with(self.handoff)
        self.n.check_receipt.assert_called_once_with("native-id", self.handoff)
        self.n.store.bind.assert_called_once_with(rid, SYSTEM, "native-id", request_id=key)

    def test_worker_is_scoped(self):
        self.assertNotEqual(WORKER, "grabowski-primary")
        with self.assertRaises(ValueError):
            approval.request(obs, ["unavailable"], False)

    def test_survey_never_claims(self):
        first(self.n, None)
        self.n.survey.assert_called_once()
        self.n.pickup.assert_not_called()

    def test_stale_spec_or_attempt(self):
        for changed in [dict(spec_revision=3), dict(spec_sha256="b" * 64), dict(next_claim_attempt=2)]:
            self.n.observe.return_value = replace(obs, **changed)
            self.assertEqual(first(self.n, approval)["action"], "WAIT")
        self.n.pickup.assert_not_called()

    def test_unsupported_before_claim(self):
        for key_, value in [("mode", "interactive-agent"), ("preferred_host", "remote"),
                            ("policy", "review-before-effect"), ("runtime_seconds", True),
                            ("resume_policy", "verify-then-retry"), ("argv", ["sh"])]:
            with patch.dict(self.cfg, {key_: value}):
                self.assertEqual(first(self.n, approval)["action"], "WAIT")
        self.n.pickup.assert_not_called()

    def test_missing_or_unexpected_workspace(self):
        self.n.contract.return_value = ("b" * 64, ["service:one"], ["grabowski"], True)
        with self.assertRaises(ValueError):
            first(self.n, approval)
        self.n.contract.return_value = ("b" * 64, ["service:one"], ["grabowski"], False)
        self.run["workspace_path"] = "/work"
        with self.assertRaises(ValueError):
            first(self.n, approval)
        self.n.store.prepare_dispatch.assert_not_called()
        self.n.adapter.dispatch.assert_not_called()

    def test_preflight_failure_does_not_consume_send_right(self):
        self.n.ready.side_effect = [ValueError, None]
        with self.assertRaises(ValueError):
            first(self.n, approval)
        self.n.store.prepare_dispatch.assert_not_called()
        self.n.adapter.dispatch.assert_not_called()
        self.n.observe.return_value = replace(obs, active_run_id=rid)
        self.assertEqual(first(self.n, approval)["action"], "BOUND")
        self.n.pickup.assert_called_once()
        self.n.store.prepare_dispatch.assert_called_once()
        self.n.adapter.dispatch.assert_called_once()

    def test_existing_unprepared_requires_same_identity(self):
        self.n.observe.return_value = replace(obs, active_run_id=rid)
        for obj, change in [(self.run, {"attempt": 2}), (self.run, {"worker_id": "other"}),
                            (self.handoff, {"request_id": "another"}),
                            (self.handoff, {"argv": ["other"]}),
                            (self.handoff, {"resource_keys": []})]:
            with patch.dict(obj, change), self.assertRaises(ValueError):
                first(self.n, approval)
        self.n.pickup.assert_not_called()
        self.n.adapter.dispatch.assert_not_called()

    def test_concurrent_loser_and_lease_drift(self):
        self.n.ready.side_effect = ValueError
        with self.assertRaises(ValueError):
            first(self.n, approval)
        self.n.store.prepare_dispatch.assert_not_called()
        self.n.ready.side_effect = None
        self.n.store.prepare_dispatch.side_effect = RuntimeError
        with self.assertRaises(RuntimeError):
            first(self.n, approval)
        self.n.adapter.dispatch.assert_not_called()

    def test_lost_reply_and_recovery(self):
        self.n.adapter.dispatch.side_effect = TimeoutError
        self.assertEqual(first(self.n, approval)["action"], "RECONCILE")
        self.n.store.mark_dispatch_uncertain.assert_called_once_with(rid, "TimeoutError")
        self.n.observe.return_value = replace(obs, active_run_id=rid)
        self.run.update(external_state="dispatch-uncertain", external_system=SYSTEM)
        self.n.adapter.recover.return_value = None
        self.assertEqual(first(self.n, approval)["action"], "RECONCILE")
        self.n.store.bind.assert_not_called()
        self.n.adapter.recover.return_value = "native-id"
        self.assertEqual(first(self.n, approval)["action"], "BOUND")
        self.n.adapter.dispatch.assert_called_once()
        self.n.pickup.assert_called_once()

    def test_foreign_executor(self):
        self.n.adapter.recover.return_value = "other"
        self.assertEqual(first(self.n, approval)["action"], "RECONCILE")
        self.n.store.bind.assert_not_called()

    def test_restart_after_prepare(self):
        self.n.observe.return_value = replace(obs, active_run_id=rid)
        self.run.update(external_state="dispatching", external_system=SYSTEM)
        self.n.adapter.recover.return_value = None
        self.assertEqual(first(self.n, approval)["action"], "RECONCILE")
        self.n.adapter.dispatch.assert_not_called()
        self.n.pickup.assert_not_called()

    def test_bad_observation_without_run(self):
        self.n.observe.return_value = replace(obs, status="failed")
        self.assertEqual(first(self.n, approval)["reason"], "observation unavailable")
        self.n.pickup.assert_not_called()

    def test_recover_original_after_spec_change(self):
        self.n.observe.return_value = replace(obs, active_run_id=rid, spec_revision=3,
                                              spec_sha256="e" * 64, status="failed")
        self.run.update(external_state="dispatching", external_system=SYSTEM)
        self.assertEqual(first(self.n, approval)["action"], "BOUND")
        self.n.spec.assert_called_once_with(approval, historical=True)
        self.n.pickup.assert_not_called()
        self.n.adapter.dispatch.assert_not_called()

    def test_survey_isolates_bad_rows(self):
        native = Native.__new__(Native)
        native.client, native.reader = Mock(), Mock()
        native.client.full.return_value = dict(result=[
            dict(task_id=t, effective_state="ready") for t in "ABCDE"])
        native.reader.task_spec.side_effect = [
            {}, dict(spec=None), ValueError(), dict(spec=dict(execution=None)),
            dict(spec=dict(execution=self.cfg))]
        self.assertEqual(native.survey(), dict(action="WAIT", ready=5, supported=1,
                         invalid=4, reason="operator approval required"))

    def test_explicit_host_required(self):
        del self.cfg["preferred_host"]
        self.assertEqual(first(self.n, approval)["action"], "WAIT")
        self.n.pickup.assert_not_called()

    def test_native_bound_worktree_preflight(self):
        import subprocess
        import sys
        import tempfile
        from pathlib import Path
        try:
            import grabowski_tasks
            import grabowski_bureau_pickup
        except ModuleNotFoundError as exc:
            if exc.name not in ("grabowski_tasks", "grabowski_bureau_pickup"):
                raise
            self.skipTest("installed Grabowski operator required")

        native = Native.__new__(Native)
        native.tasks = grabowski_tasks
        native.p = grabowski_bureau_pickup
        with tempfile.TemporaryDirectory() as root:
            repo = Path(root).resolve() / "repo"
            tree = repo.parent / "tree"

            def git(*args):
                subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=True)

            repo.mkdir()
            git("init", "-q")
            git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                "commit", "--allow-empty", "-qm", "base")
            cfg = dict(argv=[sys.executable, "-I", "-B", "--version"], runtime_seconds=180)
            native.preflight(cfg, True)
            git("worktree", "add", "--detach", str(tree), "HEAD")
            handoff = dict(cfg, cwd=str(tree))
            native.preflight(handoff, False)
            with self.assertRaises(ValueError):
                native.preflight(cfg, False)
            git("worktree", "remove", str(tree))
            with self.assertRaises((ValueError, FileNotFoundError)):
                native.preflight(handoff, False)

    def test_short_lease(self):
        native = Native.__new__(Native)
        native.p = Mock()
        native.preflight = Mock()
        native.verify = Mock()
        native.workspace = Mock()
        snapshots = [{"owner": "original"}]
        binding = dict(lease_snapshots=snapshots, owner_id="bureau-run:" + rid,
                       task_id="TASK", resource_keys=["service:one"], min_expires_at_unix=0)
        native.p.grabowski_bureau_pickup_status.return_value = dict(
            execution_binding={"actively_bound": True},
            coordination=dict(run=dict(self.run, reservations=[1]), status="coordinated", blocking=False, stored_lease_binding=binding,
                              lease=dict(status="active-bound", binding=binding)))
        with self.assertRaises(ValueError):
            native.ready(dict(self.run, reservations=[1]), self.handoff)
        with patch("moneypenny.native.time.time", return_value=100):
            binding["min_expires_at_unix"] = 580
            with self.assertRaises(ValueError):
                native.ready(self.run, self.handoff)
            binding["min_expires_at_unix"] += 1
            native.ready(self.run, self.handoff)