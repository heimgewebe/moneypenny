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
        n.audit_argv.return_value = ["/nix/store/example/bin/tool"]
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
        n.dispatch_run.return_value = "native-id"
        n.store.run.return_value = dict(self.run, external_system=SYSTEM, external_id="native-id")

    def test_service_grant_enters_exact_cycle_without_ambient_claim(self):
        import os
        from pathlib import Path
        from moneypenny import uptake as service
        work = Mock(task="INTERACTIVE")
        unit = "moneypenny-uptake.service"
        directory = "/run/user/" + str(os.getuid()) + "/credentials/" + unit
        info = Mock(st_uid=os.getuid(), st_mode=0o100400, st_size=73)
        good = "TASK 2 " + approval.digest + " 1"
        with patch.object(service, "_require_operator_release"), patch("moneypenny.native.Native", return_value=self.n), \
                patch.dict(os.environ, CREDENTIALS_DIRECTORY=directory), \
                patch.object(Path, "resolve", return_value=Path(directory)), \
                patch.object(Path, "lstat", return_value=info), patch.object(Path, "read_text") as read:
            group = "0::/user.slice/app.slice/" + unit
            read.side_effect = ["0::/foreign.service"]
            with self.assertRaises(ValueError):
                service.uptake(work)
            for value in (good + " extra", good.replace(" 2 ", " 0 "), good.replace("TASK", work.task)):
                read.side_effect = [group, value]
                with self.assertRaises(ValueError):
                    service.uptake(work)
            self.n.pickup.assert_not_called()
            read.side_effect = [group, good, group, good]
            self.assertEqual(service.uptake(work)["action"], "BOUND")
            self.n.observe.return_value = replace(obs, active_run_id=rid)
            self.run.update(external_state="dispatching", external_system=SYSTEM)
            self.assertEqual(service.uptake(work)["action"], "BOUND")
            self.n.pickup.assert_called_once()

    def test_partial_dispatch_interface_never_consumes_claim(self):
        def missing_validation(self, rid, *, worker_id, expected_envelope_sha256,
                               approval, verify_receipt, recover_unstarted, **kwargs):
            raise AssertionError("dispatch during admission")

        def missing_receipt(self, rid, *, worker_id, expected_envelope_sha256,
                            approval, validate_prepared, recover_unstarted):
            raise AssertionError("dispatch during admission")

        def complete(self, rid, *, worker_id, expected_envelope_sha256, approval,
                     validate_prepared, verify_receipt, recover_unstarted):
            raise AssertionError("dispatch during admission")

        native = Native.__new__(Native)
        native._effect, native.v2, native.adapter_module = Mock(), Mock(), Mock()
        self.n.contract.side_effect = native.contract
        for dispatch, window in ((missing_validation, lambda self, handoff: None),
                                 (missing_receipt, lambda self, handoff: None),
                                 (complete, lambda self: None)):
            native.v2.Dispatcher.dispatch_run = dispatch
            native.adapter_module.GrabowskiTaskAdapter.registration_window = window
            with self.subTest(dispatch=dispatch), self.assertRaisesRegex(ValueError, "guarded dispatch"):
                first(self.n, approval)
        self.n.pickup.assert_not_called()
        self.n.dispatch_run.assert_not_called()
        native.v2.Registry.load.assert_not_called()

    def test_exact_claim_and_receipt(self):
        self.assertEqual(first(self.n, approval)["executor"], "native-id")
        request = self.n.pickup.call_args.args[0]
        self.assertEqual(request["expected_claim"], dict(expected_task_revision=2,
                         expected_task_state="ready", expected_task_spec_sha256="f" * 64, attempt=1))
        self.assertNotIn("registry_root", request)
        self.assertEqual(request["task_id"], "TASK")
        self.n.dispatch_run.assert_called_once_with(self.run, self.handoff, approval,
                                                    initial_expiry=self.n.ready.return_value)
        self.n.store.prepare_dispatch.assert_not_called()
        self.n.adapter.dispatch.assert_not_called()
        self.n.store.bind.assert_not_called()

    def test_unapproved_execution_fields_are_not_forwarded(self):
        for key in ("env", "budget", "provider", "cpu_weight", "network", "shell"):
            with patch.dict(self.cfg, {key: "extra"}):
                self.assertEqual(first(self.n, approval)["action"], "WAIT")
        self.n.pickup.assert_not_called()

    def test_other_store_commands_denied_before_claim(self):
        for argv in (["/nix/store/example/bin/sh", "-c", "true"],
                     [*self.cfg["argv"], "--extra"], ["/nix/store/example/bin/codex"]):
            with patch.dict(self.cfg, argv=argv):
                self.assertEqual(first(self.n, approval)["action"], "WAIT")
        self.n.pickup.assert_not_called()
        self.n.contract.assert_not_called()

    def test_worker_is_scoped(self):
        self.assertNotEqual(WORKER, "grabowski-primary")
        with self.assertRaises(ValueError):
            approval.request(obs, ["unavailable"], False)

    def test_operational_frontier_uses_read_only_bureau_with_live_pr_checks(self):
        n = Native.__new__(Native)
        n.verify, n._runtime, n.client, n.v2 = Mock(), Mock(), Mock(), Mock()
        n.registry, n.reader, n.db = Mock(), Mock(), Mock()
        rows = n.operational_frontier("example", ("git", "python"))
        identity = n._runtime.bureau_runtime_identity.return_value
        n.client.pins.verify.assert_called_once_with(identity)
        n.v2.Dispatcher.assert_called_once_with(n.v2.Registry.load.return_value, n.reader,
            enforce_runtime_gate=True, runtime_identity=identity)
        frontier = n.v2.Dispatcher.return_value.frontier
        frontier.assert_called_once_with({"git", "python"}, "repo.example",
                                         advisory=False, operational_only=True)
        self.assertIs(rows, frontier.return_value)
        self.assertEqual(n.verify.call_count, 2)
        n.verify.side_effect = [None, ValueError("release changed")]
        with self.assertRaisesRegex(ValueError, "release changed"):
            n.operational_frontier("example", ("git",))

    def test_survey_never_claims(self):
        first(self.n, None)
        self.n.survey.assert_called_once()
        self.n.pickup.assert_not_called()

    def test_stale_spec_or_attempt(self):
        for changed in [dict(spec_revision=3), dict(spec_sha256="b" * 64), dict(next_claim_attempt=2), dict(next_claim_attempt=True)]:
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
        self.n.dispatch_run.assert_called_once()
        self.n.adapter.dispatch.assert_not_called()

    def test_existing_unprepared_requires_same_identity(self):
        self.n.observe.return_value = replace(obs, active_run_id=rid)
        for obj, change in [(self.run, {"attempt": 2}), (self.run, {"attempt": True}), (self.run, {"worker_id": "other"}),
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
        self.n.dispatch_run.side_effect = RuntimeError
        self.assertEqual(first(self.n, approval)["action"], "RECONCILE")
        self.n.adapter.dispatch.assert_not_called()

    def test_lost_reply_and_recovery(self):
        self.n.dispatch_run.side_effect = [TimeoutError, RuntimeError, "native-id"]
        self.assertEqual(first(self.n, approval)["action"], "RECONCILE")
        self.n.observe.return_value = replace(obs, active_run_id=rid)
        self.run.update(external_state="dispatch-uncertain", external_system=SYSTEM)
        self.assertEqual(first(self.n, approval)["action"], "RECONCILE")
        self.assertEqual(first(self.n, approval)["action"], "BOUND")
        self.n.store.bind.assert_not_called()
        self.n.adapter.dispatch.assert_not_called()
        self.n.pickup.assert_called_once()

    def test_foreign_executor(self):
        self.n.dispatch_run.return_value = "other"
        self.assertEqual(first(self.n, approval)["action"], "RECONCILE")
        self.n.store.bind.assert_not_called()

    def test_restart_after_prepare(self):
        self.n.observe.return_value = replace(obs, active_run_id=rid)
        self.run.update(external_state="dispatching", external_system=SYSTEM)
        self.n.dispatch_run.side_effect = [RuntimeError, "native-id"]
        self.assertEqual(first(self.n, approval)["action"], "RECONCILE")
        self.assertEqual(first(self.n, approval)["action"], "BOUND")
        self.n.adapter.dispatch.assert_not_called()
        self.n.pickup.assert_not_called()

    def test_initial_validation_sees_committed_preparation_snapshot(self):
        import sqlite3
        import tempfile
        from pathlib import Path

        native = Native.__new__(Native)
        native.audit_argv = Mock(return_value=self.cfg["argv"])
        native.client, native.reg, native.v2, native._runtime = Mock(), Mock(), Mock(), Mock()
        native._store, native.p, native.adapter, native.adapter_module = Mock(), Mock(), Mock(), Mock()
        native.registry, native.db, native.reader, native._effect = Mock(), Mock(), Mock(), Mock()
        native.v2.grabowski_handoff.return_value = self.handoff
        send = native.v2.Dispatcher.return_value.dispatch_run
        send.return_value = {"dispatch": {"external_id": "native-id"}}
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "wal.db"
            writer, reader = sqlite3.connect(db), sqlite3.connect(db)
            try:
                writer.execute("PRAGMA journal_mode=WAL")
                writer.execute("CREATE TABLE state (external_state TEXT)")
                writer.execute("INSERT INTO state VALUES (NULL)")
                writer.commit()
                native.reader.run.side_effect = lambda _: dict(
                    self.run, external_state=reader.execute("SELECT * FROM state").fetchone()[0])
                native.dispatch_run(self.run, self.handoff, approval, initial_expiry=581)
                validate = send.call_args.kwargs["validate_prepared"]
                writer.execute("BEGIN IMMEDIATE")
                writer.execute("UPDATE state SET external_state='dispatching'")
                with patch("moneypenny.native.time.time", return_value=100):
                    validate()
                native.p.prepared_task_leases.assert_not_called()
                writer.commit()
                with self.assertRaisesRegex(ValueError, "assignment or frozen handoff"):
                    validate()
            finally:
                reader.close()
                writer.close()

    def test_guarded_dispatch_binds_receipt_and_revalidates_prepared_lease(self):
        native = Native.__new__(Native)
        native.audit_argv = Mock(return_value=self.cfg["argv"])
        native.client = Mock()
        native.reg, native.v2, native._runtime = Mock(), Mock(), Mock()
        native._store, native.p, native.adapter, native.adapter_module = Mock(), Mock(), Mock(), Mock()
        native.registry, native.db, native.reader = Mock(), Mock(), Mock()
        native.verify, native._effect, native.workspace, native.check_receipt = Mock(), Mock(), Mock(), Mock()
        native.preflight = Mock()
        native.reader.run.return_value = self.run
        self.run.update(external_state="dispatching", external_system=SYSTEM)
        self.handoff.update(cpu_weight=100, io_weight=100, memory_max_bytes=None)
        native.v2.grabowski_handoff.return_value = self.handoff
        send = native.v2.Dispatcher.return_value.dispatch_run
        send.return_value = {"dispatch": {"external_id": "native-id"}}
        native.dispatch_run(self.run, self.handoff, approval)
        native.preflight.assert_called_once_with(self.handoff, False)
        native.workspace.assert_called_once_with(self.run)
        native.workspace.side_effect = AssertionError("Git inside validation")
        native.verify.side_effect = AssertionError("registry probe inside validation")
        kwargs = send.call_args.kwargs
        self.assertIs(kwargs["recover_unstarted"], True)
        self.assertEqual(kwargs["expected_envelope_sha256"], self.run["envelope_sha256"])
        with patch("moneypenny.native.time.time", return_value=100):
            for expiry in (580, 581):
                native.p.prepared_task_leases.return_value = [{"expires_at_unix": expiry}]
                if expiry == 580:
                    with self.assertRaises(ValueError):
                        kwargs["validate_prepared"]()
                else:
                    kwargs["validate_prepared"]()
        native.audit_argv.return_value = ["other"]
        with self.assertRaisesRegex(ValueError, "audit program changed"):
            kwargs["validate_prepared"]()
        native.verify.side_effect = None
        native.adapter.recover.return_value = "other"
        with self.assertRaises(ValueError):
            kwargs["verify_receipt"]("native-id", self.handoff)
        native.check_receipt.assert_not_called()
        native.adapter.recover.return_value = "native-id"
        kwargs["verify_receipt"]("native-id", self.handoff)
        native.check_receipt.assert_called_once_with("native-id", self.handoff)

        native.preflight.side_effect = PermissionError("durable_job revoked")
        native.check_receipt.reset_mock()

        def recovered(*args, **kw):
            kw["verify_receipt"]("native-id", self.handoff)
            return {"dispatch": {"external_id": "native-id"}}

        send.side_effect = recovered
        self.assertEqual(native.dispatch_run(self.run, self.handoff, approval), "native-id")
        native.check_receipt.assert_called_once_with("native-id", self.handoff)
        send.side_effect = lambda *a, **kw: kw["validate_prepared"]()
        with self.assertRaisesRegex(ValueError, "no longer admitted") as denied:
            native.dispatch_run(self.run, self.handoff, approval)
        self.assertIsInstance(denied.exception.__cause__, PermissionError)
        native.adapter.dispatch.assert_not_called()
        native.preflight.side_effect = None

        # A concurrent preparation can roll back. Never turn a local
        # validation failure into an uncertain send or another claim.
        self.run.update(external_state=None, external_system=None)
        native.audit_argv.return_value = self.cfg["argv"]
        native.workspace.reset_mock()
        def prepare(*args, **kw):
            kw["validate_prepared"]()
            raise ValueError("prepare aborted")
        send.side_effect = prepare
        # At time 100 a lease expiring at 581 is still admissible. A
        # one-second delay before registration consumes that last second.
        with patch("moneypenny.native.time.time", return_value=100) as clock:
            with self.assertRaisesRegex(ValueError, "prepare aborted"):
                native.dispatch_run(self.run, self.handoff, approval, initial_expiry=581)
            clock.return_value = 101
            for expiry in (581, None, True, 582.0):
                with self.subTest(expiry=expiry), self.assertRaisesRegex(ValueError, "remaining executor lease"):
                    native.dispatch_run(self.run, self.handoff, approval, initial_expiry=expiry)
        native.workspace.assert_not_called()
        native._store.mark_dispatch_uncertain.assert_not_called()
        native.adapter.dispatch.assert_not_called()

    def test_observed_external_id_forbids_relaunch_even_while_dispatching(self):
        native = Native.__new__(Native)
        native.reg, native.v2, native._runtime = Mock(), Mock(), Mock()
        native._store, native.adapter, native._effect = Mock(), Mock(), Mock()
        native.registry, native.db, native.preflight = Mock(), Mock(), Mock()
        send = native.v2.Dispatcher.return_value.dispatch_run
        for state in ("dispatching", "dispatch-uncertain", "running"):
            self.run.update(external_state=state, external_system=SYSTEM, external_id="original")
            send.side_effect = [RuntimeError("receipt unavailable"), {"dispatch": {"external_id": "original"}}]
            with self.assertRaises(RuntimeError):
                native.dispatch_run(self.run, self.handoff, approval)
            self.assertEqual(native.dispatch_run(self.run, self.handoff, approval), "original")
        for call in send.call_args_list:
            self.assertIs(call.kwargs["recover_unstarted"], False)
        native.preflight.assert_not_called()
        native.adapter.dispatch.assert_not_called()

    def test_uncertain_send_is_receipt_only(self):
        native = Native.__new__(Native)
        native.reg, native.v2, native._runtime = Mock(), Mock(), Mock()
        native._store, native.adapter, native._effect = Mock(), Mock(), Mock()
        native.registry, native.db, native.preflight = Mock(), Mock(), Mock()
        send = native.v2.Dispatcher.return_value.dispatch_run
        send.side_effect = [RuntimeError("missing receipt"), {"dispatch": {"external_id": "original"}}]
        self.run.update(external_state="dispatch-uncertain", external_system=SYSTEM)
        with self.assertRaises(RuntimeError):
            native.dispatch_run(self.run, self.handoff, approval)
        self.assertEqual(native.dispatch_run(self.run, self.handoff, approval), "original")
        for call in send.call_args_list:
            self.assertIs(call.kwargs["recover_unstarted"], False)
        native.preflight.assert_not_called()

    def test_bad_observation_without_run(self):
        self.n.observe.return_value = replace(obs, status="failed")
        self.assertEqual(first(self.n, approval)["reason"], "observation unavailable")
        self.n.pickup.assert_not_called()

    def test_historical_spec_uses_approved_revision_even_if_digest_recurs(self):
        n = Native.__new__(Native)
        n.reader, n.v2 = Mock(), Mock()
        original = dict(id=approval.task)
        revision = n.v2.task_specs.get_revision
        revision.return_value = dict(revision=2, spec_sha256=approval.digest, spec=original)
        n.reader.task_spec.return_value = dict(revision=4, spec_sha256=approval.digest, spec=original)
        self.assertEqual(n.spec(approval, historical=True), original)
        revision.assert_called_once_with(n.reader.connect.return_value, approval.task, 2)
        n.reader.connect.return_value.close.assert_called_once()
        n.reader.task_spec_by_digest.assert_not_called()
        with self.assertRaises(ValueError):
            n.spec(approval, historical=False)
        for update in (dict(revision=4), dict(spec_sha256="b"*64), dict(spec=dict(id="OTHER"))):
            with patch.dict(revision.return_value, update), self.assertRaises(ValueError):
                n.spec(approval, historical=True)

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
        native.audit_argv = Mock(return_value=self.cfg["argv"])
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
            cfg = dict(argv=native.audit_argv(), runtime_seconds=180)
            with self.assertRaises(ValueError):
                native.preflight(dict(cfg, argv=[sys.executable, "-I", "-B", "--version"]), True)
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
            for expiry in (580, True, None, "581", 581.0, float("nan"), float("inf")):
                binding["min_expires_at_unix"] = expiry
                with self.subTest(expiry=expiry), self.assertRaises(ValueError):
                    native.ready(self.run, self.handoff)
            binding["min_expires_at_unix"] = 581
            self.assertEqual(native.ready(self.run, self.handoff), 581)