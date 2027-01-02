from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import subprocess
from threading import Event
import unittest

from moneypenny.bureau import BureauEventSource, Cursor, Page, BureauEvent
from moneypenny.core import Action, Coordinator
from moneypenny.portfolio import Portfolio, Pins
from moneypenny.service import serve

RUN = "BUR-RUN-20260101T123456Z-0123456789"
T = "BOUND-TASK"
SHA = "a" * 40


class NativeReads(Portfolio):
    def __init__(self):
        self.row = dict(task_id=T, action="verify", last_state="verifying", last_run=RUN)
        self.run = dict(task_id=T, run_id=RUN, state="verifying", external_system="github-pr",
                        external_id="github-pr:example/repo#12@" + SHA,
                        acceptance_progress={"criteria": {"live": {"current": {"state": "unknown"}}}})
        self.pr = dict(url="https://github.com/example/repo/pull/12", number=12, state="MERGED",
                       isDraft=False, headRefOid=SHA, mergeCommit={"oid": "b" * 40})
        self.pins = Pins("a" * 64, SHA, "b" * 64, Path("/state"))
        self.pull_calls = 0
        self._squash_proofs = {}
        self.client = Mock()
        self.client.snapshot.return_value = SimpleNamespace(active_run_id=RUN, successor_event_id=None)

    def read(self, *args):
        if args[0] == "what-now":
            return dict(schema_version=1, advisory_only=True, projection="brief",
                        sample_truncated=False, sample_counts={"verify": 1, "check_new": 1},
                        items=[dict(task_id="A-NEW", action="check_new"), self.row])
        assert args == ("run", RUN, "--progress")
        return dict(self.run)

    def commit(self, repo, oid):
        assert repo == "example/repo"
        return {"sha": oid, "parents": [{"sha": SHA}]}

    def pull(self, repo, number):
        assert (repo, number) == ("example/repo", 12)
        self.pull_calls += 1
        return self.pr


class TestPortfolio(unittest.TestCase):
    def test_bad_optional_capacity_never_hides_existing_work(self):
        report = NativeReads().scan(catalog={"schema_version": 1})
        self.assertEqual(report["capacity"]["scope_checks"], [])
        self.assertEqual(report["capacity"]["status"], "unavailable")
        self.assertEqual(report["decision"]["action"], Action.VERIFY)

    def test_bounded_rotation_and_source_drift(self):
        from moneypenny.portfolio import SourceMismatch

        class Blocked(NativeReads):
            def read(self, *args):
                data = super().read(*args)
                if args[0] == "what-now":
                    data["items"][:0] = [dict(self.row, task_id=f"T-{n}") for n in range(3)]
                    data["sample_counts"]["verify"] = 4
                return data

        p = Blocked()
        first = p.scan()
        self.assertEqual(len(first["deferred"]), 3)
        second = p.scan()
        self.assertEqual(second["task_id"], "T-0")
        self.assertEqual(second["deferred"][0]["task_id"], "T-0")
        self.assertEqual(second["decision"]["action"], Action.RECONCILE)
        self.assertEqual(second["alternatives"][0]["task_id"], T)
        self.assertEqual(second["alternatives"][0]["decision"]["action"], Action.VERIFY)
        self.assertEqual(p.pull_calls, 2)
        from unittest.mock import patch
        with patch.object(p, "bound_pr", side_effect=SourceMismatch()) as bound:
            with self.assertRaises(SourceMismatch):
                p.scan()
            bound.assert_called_once()

    def test_existing_beats_new_and_partial_is_reported(self):
        r = NativeReads().scan()
        self.assertEqual((r["task_id"], r["decision"]["action"]), (T, Action.VERIFY))
        self.assertFalse(r["partial_sample"])

        class Partial(NativeReads):
            def read(self, *args):
                data = super().read(*args)
                data["sample_counts"]["verify"] = 3
                return data
        incomplete = Partial()
        hold = incomplete.scan()
        self.assertTrue(hold["partial_sample"])
        self.assertEqual(hold["decision"]["action"], Action.RECONCILE)
        self.assertNotIn("task_id", hold)
        self.assertEqual(incomplete.pull_calls, 0)
        self.assertEqual(r["criteria"], {"live": "unknown"})
        self.assertFalse(r["dispatch_authorized"] or r["source_complete_for_effects"])

    def test_claimed_link_is_not_native_binding(self):
        p = NativeReads()
        p.run["external_id"] = "issue reference #12"
        self.assertEqual(p.scan()["decision"]["action"], Action.RECONCILE)
        self.assertEqual(p.pull_calls, 0)
        p.run["task_id"] = "OTHER-TASK"
        self.assertEqual(p.scan()["decision"]["action"], Action.RECONCILE)

    def test_changed_head_or_location(self):
        for change in (dict(headRefOid="b" * 40), dict(url="https://github.com/x/y/pull/12")):
            p = NativeReads()
            p.pr.update(change)
            self.assertEqual(p.scan()["decision"]["action"], Action.RECONCILE)

    def test_bound_open_review_draft_wait(self):
        p = NativeReads()
        p.pr.update(state="OPEN", mergeCommit=None)
        self.assertEqual(p.scan()["decision"]["action"], Action.REVIEW)
        p.pr["isDraft"] = True
        self.assertEqual(p.scan()["decision"]["action"], Action.WAIT)

    def test_run_changed_during_pull(self):
        class Race(NativeReads):
            def pull(self, *args):
                self.run["state"] = "closed"
                return super().pull(*args)
        self.assertEqual(Race().scan()["decision"]["action"], Action.RECONCILE)

    def test_follow_release_only_at_scan_boundary(self):
        from tempfile import TemporaryDirectory
        from hashlib import sha256
        from moneypenny.bureau import SourceMismatch
        with TemporaryDirectory() as root:
            manifest = Path(root) / "manifest"
            launcher = Path(root) / "bureau"
            def release(commit):
                import json
                raw = json.dumps(dict(kind="bureau_runtime_deployment", schema_version=1,
                                      source_commit=commit, package_tree_sha256="b" * 64,
                                      launcher_path=str(launcher))).encode()
                manifest.write_bytes(raw)
                return dict(kind="bureau_runtime_identity", module=dict(source_kind="immutable-release"),
                            state=dict(available=True, path="/state", integrity="ok", schema_version=7),
                            manifest=dict(valid=True, path=str(manifest), sha256=sha256(raw).hexdigest(),
                                          source_commit=commit, package_tree_sha256="b" * 64,
                                          observed_package_tree_sha256="b" * 64))
            initial = release(SHA)
            a = Pins("a" * 64, "", "", Path("/state"), manifest).for_scan(launcher)
            a.verify(initial)
            changed = release("e" * 40)
            with self.assertRaises(SourceMismatch):
                a.verify(initial)
            b = a.for_scan(launcher)
            b.verify(changed)
            with self.assertRaises(SourceMismatch):
                b.verify(initial)
            changed["manifest"]["observed_package_tree_sha256"] = "0" * 64
            with self.assertRaises(ValueError):
                b.verify(changed)
            with self.assertRaises(SourceMismatch):
                b.for_scan(Path("/wrong"))

    def test_changed_gh_rejected_before_first_pull(self):
        from tempfile import TemporaryDirectory
        from hashlib import sha256
        from moneypenny.bureau import SourceMismatch
        with TemporaryDirectory() as root:
            gh = Path(root) / "gh"
            gh.write_bytes(b"first")
            with self.assertRaises(SourceMismatch):
                Portfolio(gh, gh, NativeReads().pins)
            p = Portfolio(gh, gh, NativeReads().pins, gh_sha256=sha256(b"first").hexdigest())
            gh.write_bytes(b"second")
            with self.assertRaises(SourceMismatch):
                p.pull("example/repo", 1)

    def test_bounded_error_does_not_log_command(self):
        from moneypenny.service import diagnostic
        message = diagnostic(subprocess.CalledProcessError(7, ["gh", "private-argument"]))
        self.assertIn("7", message)
        self.assertNotIn("private-argument", message)

    def test_runtime_pins(self):
        pins = NativeReads().pins
        identity = dict(kind="bureau_runtime_identity", module=dict(source_kind="immutable-release"),
                        state=dict(available=True, path="/state", integrity="ok", schema_version=7),
                        manifest=dict(valid=True, source_commit=SHA, package_tree_sha256="b" * 64,
                                      observed_package_tree_sha256="b" * 64))
        pins.verify(identity)
        for change in (dict(state=Path("/foreign")), dict(package="c" * 64), dict(commit="0" * 40)):
            with self.assertRaises(ValueError):
                replace(pins, **change).verify(identity)
        identity["manifest"]["observed_package_tree_sha256"] = "0" * 64
        with self.assertRaises(ValueError):
            pins.verify(identity)

    def test_foreign_and_duplicate_events_bound(self):
        class Client:
            def events(self, cursor):
                return Page("ok", None, 4, 4, 4, "a" * 64, False, False, (
                    BureauEvent(1, None, None), BureauEvent(2, "task-spec-revision-set", "FOREIGN-TASK"),
                    BureauEvent(3, "run-created", T), BureauEvent(4, "run-completed", T)))
        source = BureauEventSource(Client(), ("repo.example",), Event())
        source.known, source.cursor = {T}, Cursor()
        source.advance()
        self.assertEqual(source.cursor.after, 4)
        self.assertEqual([w.event_id for w in source.pending], ["bureau:4"])

    def test_advisory_read_failure_backs_off(self):
        class Broken:
            def reconcile(self):
                raise subprocess.TimeoutExpired("bureau", 1)
        class Stop(Event):
            def wait(self, seconds):
                self.delay = seconds
                self.set()
        stop = Stop()
        with self.assertLogs(level="WARNING"):
            serve(Coordinator(None, "advisory"), Broken(), stop, lambda *_: self.fail())
        self.assertGreaterEqual(stop.delay, 5)

    def test_page_budget_survives_next_calls(self):
        class Stop(Event):
            def wait(self, seconds):
                self.delay = seconds
                self.set()
        class Client:
            def events(self, cursor):
                n = cursor.after + 1
                return Page("ok", None, n, n, n, "a" * 64, True, False,
                            (BureauEvent(n, "run-created", T),))
        stop = Stop()
        source = BureauEventSource(Client(), ("repo.example",), stop)
        source.known, source.cursor = {T}, Cursor()
        for _ in range(4):
            self.assertEqual(source.next(60).task_id, T)
        self.assertIsNone(source.next(60))
        self.assertGreaterEqual(stop.delay, 1)
        self.assertEqual(source.cursor.after, 4)

    def test_resource_mode_never_ignores_pins(self):
        import contextlib
        import io
        from unittest.mock import patch
        from moneypenny.__main__ import main
        with patch("sys.argv", ["moneypenny", "watch", "--bureau", "/does/not/exist",
                               "--resource", "repo.example", "--bureau-sha256", "a" * 64]), \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
            main()
        self.assertEqual(exc.exception.code, 2)

    def test_partial_routes_and_overlapping_pools(self):
        from moneypenny.portfolio import capacity_window
        from moneypenny.coordination_evidence import parse_native_catalog
        pool = dict(max_concurrency=1, cost_mode="subscription_included",
                    marginal_cost_usd=0, automatic_overage=False,
                    payg_fallback_allowed=False, credits_allowed=False)
        usage = dict(max_concurrency=1, active_sessions=0)
        def writer(name, *keys):
            return dict(route=name, quota_pools=list(keys), enabled=True,
                        authority_role="scoped_writer", scoped_writer_capable=True,
                        contrast_only=False, review_only=False,
                        runtime_admission={"status": "available"})
        routes = [writer("good", "a"), writer("other", "b")]
        pools = {k: dict(pool) for k in "abpqrstu"}
        runtime = {k: dict(usage) for k in pools}
        catalog = dict(schema_version=2, validation=dict(valid=True, catalog_sha256="b" * 64),
                       catalog_fresh=True, state_available=True, state_status="current",
                       quota_pools=pools, quota_pool_runtime=runtime,
                       models=[dict(provider_family="test", routes=routes)])
        order = [("check_existing", "FIRST", {}), ("check_new", "SECOND", {})]
        def checks():
            report = capacity_window(order, catalog)
            self.assertFalse(report["reserved"])
            return report["scope_checks"]
        self.assertEqual(checks(), ["FIRST", "SECOND"])
        del routes[1]["quota_pools"]
        for status in ("degraded", "unavailable", "available"):
            with self.subTest(status=status):
                routes[1]["runtime_admission"]["status"] = status
                self.assertEqual(checks(), ["FIRST"])
                self.assertEqual(capacity_window(order, catalog)["status"], "partial")
                with self.assertRaises(ValueError):
                    parse_native_catalog(catalog)
        routes[1] = writer("other", "b")
        for bad in (None, dict(usage, active_sessions=1), dict(usage, max_concurrency=2)):
            with self.subTest(bad=bad):
                runtime["b"] = bad
                self.assertEqual(checks(), ["FIRST"])
        runtime["b"] = dict(usage)
        for parent in ("missing", "b"):
            with self.subTest(parent=parent):
                pools["b"]["parent_pool"] = parent
                report = capacity_window(order, catalog)
                self.assertEqual(report["scope_checks"], ["FIRST"])
                self.assertNotIn("b", report["observed_free"])
                self.assertEqual(report["status"], "partial")
                self.assertEqual(report["excluded_routes"], 1)
        pools["a"]["parent_pool"] = pools["b"]["parent_pool"] = "p"
        self.assertEqual(checks(), ["FIRST"])
        pools["p"]["credits_allowed"] = True
        self.assertEqual(checks(), [])
        pools["p"] = dict(pool)
        routes[:] = [writer("cross", "p", "q"), writer("left", "p", "r", "s"),
                     writer("right", "q", "t", "u")]
        for _ in range(2):
            self.assertEqual(checks(), ["FIRST", "SECOND"])
            routes.reverse()
        routes.append(writer("left", "t"))
        with self.assertRaises(ValueError):
            checks()

    def test_one_slot_for_two_tasks_and_two_models(self):
        from moneypenny.portfolio import capacity_window
        pool = dict(max_concurrency=1, cost_mode="subscription_included",
                    marginal_cost_usd=0, automatic_overage=False,
                    payg_fallback_allowed=False, credits_allowed=False)
        usage = dict(max_concurrency=1, active_sessions=0)
        route = dict(enabled=True, quota_pools=["shared"], authority_role="scoped_writer",
                     contrast_only=False, review_only=False, scoped_writer_capable=True,
                     runtime_admission={"status": "available"})
        catalog = dict(schema_version=2, validation=dict(valid=True, catalog_sha256="b" * 64),
                       catalog_fresh=True, state_available=True, state_status="current",
                       quota_pools={"shared": pool}, quota_pool_runtime={"shared": usage},
                       models=[dict(provider_family="test", routes=[
                           dict(route, route="one"), dict(route, route="two")])])
        ordered = [("check_existing", "B-OLD", {}), ("check_new", "A-NEW", {})]
        class Partial(NativeReads):
            def read(self, *args):
                data = super().read(*args)
                if args[0] == "what-now":
                    data["sample_counts"]["check_existing"] = 1
                return data
        incomplete = Partial().scan(catalog=catalog)
        self.assertEqual(incomplete["task_id"], T)
        self.assertTrue(incomplete["partial_sample"])
        self.assertEqual(incomplete["capacity"]["scope_checks"], [])
        self.assertEqual(NativeReads().scan(catalog=catalog)["capacity"]["scope_checks"], ["A-NEW"])
        r = capacity_window(ordered, catalog)
        self.assertEqual(r["scope_checks"], ["B-OLD"])
        self.assertFalse(r["reserved"])
        from moneypenny.coordination_evidence import parse_native_catalog
        offline = dict(route, route="offline", quota_pools=[],
                       runtime_admission={"status": "unavailable"})
        catalog["models"].append(dict(provider_family="other", routes=[offline]))
        self.assertEqual(capacity_window(ordered, catalog), dict(r, status="partial", excluded_routes=1))
        with self.assertRaises(ValueError):
            parse_native_catalog(catalog)
        offline["runtime_admission"]["status"] = "available"
        with self.assertRaises(ValueError):
            parse_native_catalog(catalog)
        self.assertEqual(capacity_window(ordered, catalog), dict(r, status="partial", excluded_routes=1))
        offline.update(quota_pools=["shared"], runtime_admission={"status": "unavailable"})
        self.assertEqual(capacity_window(ordered, catalog), r)
        offline.update(route="one", runtime_admission={"status": "unavailable"})
        with self.assertRaises(ValueError):
            capacity_window(ordered, catalog)
        catalog["models"].pop()
        a, b = catalog["models"][0]["routes"]
        a["contrast_only"] = b["review_only"] = True
        self.assertEqual(capacity_window(ordered, catalog)["scope_checks"], [])
        a["contrast_only"] = b["review_only"] = False
        usage["active_sessions"] = 1
        self.assertEqual(capacity_window(ordered, catalog)["scope_checks"], [])
        usage["active_sessions"] = 0
        pool["parent_pool"] = "parent"
        catalog["quota_pools"]["parent"] = {k: v for k, v in pool.items() if k != "parent_pool"}
        catalog["quota_pool_runtime"]["parent"] = dict(usage, active_sessions=1)
        self.assertEqual(capacity_window(ordered, catalog)["scope_checks"], [])
        catalog["quota_pools"]["parent"]["parent_pool"] = "shared"
        with self.assertRaises(ValueError):
            capacity_window(ordered, catalog)

    def test_bad_snapshot_cannot_starve_later_tasks_or_events(self):
        from moneypenny.core import Snapshot, Wake
        class Source:
            def reconcile(self):
                return [Wake("scan", "TASK-BAD"), Wake("scan", "TASK-GOOD")]
            def next(self, timeout):
                return Wake("event", "TASK-GOOD")
        class Reads:
            def read(self, task):
                if task == "TASK-BAD":
                    raise ValueError("unreadable")
                return Snapshot(task, SHA, "ready")
        stop, received = Event(), []
        def report(wake, result):
            received.append(wake.event_id)
            if len(received) == 2:
                stop.set()
        with self.assertLogs(level="WARNING"):
            serve(Coordinator(Reads(), "advisory"), Source(), stop, report)
        self.assertEqual(received, ["scan", "event"])

    def test_pull_changed_during_second_run_read(self):
        for drift in (dict(url="https://github.com/x/y/pull/12"), dict(number=13),
                      dict(state="OPEN"), dict(isDraft=True), dict(headRefOid="c" * 40),
                      dict(mergeCommit={"oid": "c" * 40})):
            class Race(NativeReads):
                def pull(self, *args):
                    current = super().pull(*args)
                    return current if self.pull_calls == 1 else dict(current, **drift)
            p = Race()
            report = p.scan()
            self.assertEqual(p.pull_calls, 2)
            self.assertIs(report["decision"]["action"], Action.RECONCILE)
            self.assertNotIn("pr", report)

    def test_invalid_merge_never_verifies(self):
        p = NativeReads()
        p.pr.update(mergeCommit={"oid": "not-a-commit"})
        result = p.scan()
        self.assertEqual(result["decision"]["action"], Action.RECONCILE)
        self.assertIn("invalid native response", result["decision"]["reason"])

    def test_existing_successor_is_never_an_effect_permit(self):
        p = NativeReads()
        p.pr["headRefOid"] = "c" * 40
        p.client.snapshot.return_value = SimpleNamespace(active_run_id=RUN, successor_event_id=7)
        for event in (BureauEvent(7, "pr-head-successor-bound", T, RUN),
                      BureauEvent(7, "pr-head-successor-bound", T, "wrong"),
                      BureauEvent(7, "verification-successor-bound", T, RUN)):
            p.client.events.return_value = SimpleNamespace(status="ok", events=(event,))
            result = p.scan()
            self.assertIs(result["decision"]["action"], Action.RECONCILE)
            self.assertEqual("successor_event_id" in result,
                             event.event_type == "pr-head-successor-bound" and event.run_id == RUN)
            self.assertFalse(result["dispatch_authorized"])
            self.assertNotIn("verification", result)
        p.pr["url"] = "https://github.com/other/repo/pull/12"
        p.client.snapshot.reset_mock()
        self.assertIn("identity", p.scan()["decision"]["reason"])
        p.client.snapshot.assert_not_called()

    def test_effective_head_and_check_observations(self):
        p = NativeReads()
        p.run["pr_head_successor_sha"] = p.pr["headRefOid"] = "c" * 40
        p.commit = Mock(return_value={"sha": "b" * 40, "parents": [{"sha": "c" * 40}]})
        p.pr["statusCheckRollup"] = [{"state": "SUCCESS"}, {"conclusion": "FAILURE"},
                                    {"status": "QUEUED"}, {}]
        result = p.scan()
        self.assertIs(result["decision"]["action"], Action.VERIFY)
        self.assertEqual(result["pr"]["head"], "c" * 40)
        self.assertEqual(result["verification"]["head_checks"],
                         {"SUCCESS": 1, "FAILURE": 1, "QUEUED": 1, "UNKNOWN": 1})
        self.assertFalse(result["verification"]["acceptance_written"])
        self.assertEqual(result["criteria"], {"live": "unknown"})
        p.pr.update(state="OPEN", mergeCommit=None)
        open_pr = p.scan()
        self.assertIs(open_pr["decision"]["action"], Action.REVIEW)
        self.assertEqual(open_pr["bound_head"], SHA)
        self.assertEqual(open_pr["effective_head"], "c" * 40)
        p.commit.assert_called_once()
        p.run["pr_head_successor_sha"] = "bad"
        self.assertIs(p.scan()["decision"]["action"], Action.RECONCILE)

    def test_successor_changes_between_reads(self):
        class Race(NativeReads):
            def pull(self, *args):
                self.run["pr_head_successor_sha"] = "e" * 40
                return super().pull(*args)
        result = Race().scan()
        self.assertIs(result["decision"]["action"], Action.RECONCILE)
        self.assertNotIn("verification", result)

    def test_wait_counts_do_not_imply_absent_fleet_capability(self):
        class Waits(NativeReads):
            def read(self, *args):
                if args[0] != "what-now":
                    return super().read(*args)
                return dict(schema_version=1, advisory_only=True, projection="brief",
                            sample_truncated=False, sample_counts={"wait": 3},
                            items=[dict(task_id=f"T-{i}", action="wait", reason=reason)
                                   for i, reason in enumerate(("invalid acceptance contract: x",
                                                              "missing capabilities: git", "later"))])
        self.assertEqual(Waits().scan()["wait_first_reasons"],
                         {"invalid_acceptance": 1, "capabilities_unchecked": 1, "other": 1})

    def test_exact_run_read_never_substitutes_another_item(self):
        p = NativeReads()
        with self.assertRaises(ValueError):
            p.scan(verify_run=RUN[:-1] + "a")
        self.assertEqual(p.pull_calls, 0)
        report = p.scan(verify_run=RUN)
        self.assertEqual(report["run_id"], RUN)
        self.assertIs(report["decision"]["action"], Action.VERIFY)
        self.assertFalse(report["dispatch_authorized"])

    def test_exact_run_requires_complete_sample_even_if_leader_is_missing(self):
        class Partial(NativeReads):
            truncated = False

            def read(self, *args):
                result = super().read(*args)
                if args[0] == "what-now":
                    result["sample_truncated"] = self.truncated
                    if not self.truncated:
                        result["sample_counts"]["verify"] += 1
                return result

        for truncated in (True, False):
            p = Partial()
            p.truncated = truncated
            self.assertIs(p.scan()["decision"]["action"], Action.RECONCILE)
            for run in (RUN, "invalid"):
                with self.assertRaises(ValueError):
                    p.scan(verify_run=run)
            self.assertEqual(p.pull_calls, 0)

    def test_effective_head_drift_does_not_reuse_prior_event(self):
        p = NativeReads()
        p.run["pr_head_successor_sha"] = "d" * 40
        result = p.scan(verify_run=RUN)
        p.client.snapshot.assert_not_called()
        self.assertIs(result["decision"]["action"], Action.RECONCILE)
        self.assertNotIn("successor_event_id", result)

    def test_review_rollup_is_only_an_observation(self):
        p = NativeReads()
        states = ("STARTUP_FAILURE", "ACTION_REQUIRED", "STALE", "EXPECTED", "WAITING", "REQUESTED")
        p.pr.update(state="OPEN", mergeCommit=None, statusCheckRollup=[{"state": s} for s in states])
        result = p.scan(verify_run=RUN)
        self.assertIs(result["decision"]["action"], Action.REVIEW)
        self.assertEqual(result["verification"]["head_checks"], dict.fromkeys(states, 1))
        self.assertTrue(result["verification"]["checks_may_be_partial"])
        self.assertFalse(result["verification"]["acceptance_written"])

    def test_exact_run_uses_full_cohort_counts_before_narrowing(self):
        class Many(NativeReads):
            def read(self, *args):
                result = super().read(*args)
                if args[0] == "what-now":
                    result["items"].insert(0, dict(self.row, task_id="T-SECOND", last_run=RUN[:-1] + "a"))
                    result["sample_counts"]["verify"] += 1
                return result

        p = Many()
        result = p.scan(verify_run=RUN)
        self.assertEqual(result["run_id"], RUN)
        self.assertIs(result["decision"]["action"], Action.VERIFY)
        self.assertEqual(p.pull_calls, 2)

    def test_merge_requires_exact_commit_or_direct_parent(self):
        for successor in (None, SHA, "c" * 40):
            p = NativeReads()
            if successor is not None:
                p.run["pr_head_successor_sha"] = successor
                p.pr["headRefOid"] = successor
            head = p.pr["headRefOid"]
            merge = "b" * 40
            for obj in ({"sha": merge, "parents": [{"sha": "d" * 40}]},
                        {"sha": "e" * 40, "parents": [{"sha": head}]},
                        {"sha": merge, "parents": None}, {"sha": merge, "parents": []}):
                p.commit = Mock(return_value=obj)
                r = p.scan()
                self.assertIs(r["decision"]["action"], Action.RECONCILE)
                self.assertNotIn("verification", r)
            p.commit = Mock(return_value={"sha": merge, "parents": [{"sha": SHA}, {"sha": head}]})
            r = p.scan()
            self.assertIs(r["decision"]["action"], Action.VERIFY)
            self.assertEqual(r["pr"]["merge_relation"], "direct_parent")
            self.assertEqual((r["bound_head"], r["pr"]["head"]), (SHA, head))
            p.pr["mergeCommit"] = {"oid": head}
            self.assertEqual(p.scan()["pr"]["merge_relation"], "identical")
            p.pr["mergeCommit"] = None
            self.assertIs(p.scan()["decision"]["action"], Action.RECONCILE)
            p.commit.assert_called_once()

    def test_squash_requires_exact_tree_and_single_parent(self):
        for changes in (
            {}, {"sha": "e" * 40}, {"parents": [{"sha": "e" * 40}]},
            {"parents": [{"sha": "d" * 40}, {"sha": "e" * 40}]},
            {"tree": {"sha": "e" * 40}}, {"tree": None},
        ):
            p = NativeReads()
            merge, head, base, tree = "b" * 40, SHA, "d" * 40, "c" * 40
            merge_obj = {"sha": merge, "parents": [{"sha": base}], "tree": {"sha": tree}}
            source = {"sha": head, "parents": [{"sha": base}], "tree": {"sha": tree}, **changes}
            p.commit = Mock(side_effect=lambda repo, oid: merge_obj if oid == merge else source)
            report = p.scan()
            self.assertIs(report["decision"]["action"], Action.RECONCILE if changes else Action.VERIFY)
            if changes:
                self.assertNotIn("verification", report)
            else:
                self.assertEqual(report["pr"]["merge_relation"], "same_tree_same_parent")
                self.assertFalse(report["verification"]["acceptance_written"])
            self.assertEqual(p.commit.call_count, 2)
            if not changes:
                repeated = p.scan()
                self.assertIs(repeated["decision"]["action"], Action.VERIFY)
                self.assertEqual(p.commit.call_count, 2)
                self.assertEqual(p.pull_calls, 4)
                self.assertEqual(repeated["pr"]["equivalence"], {"parent": base, "tree": tree})
                p.pr["headRefOid"] = "e" * 40
                self.assertIs(p.scan()["decision"]["action"], Action.RECONCILE)
                self.assertEqual(p.commit.call_count, 2)

    def test_later_push_and_old_merge_never_verify(self):
        p = NativeReads()
        p.run["pr_head_successor_sha"] = p.pr["headRefOid"] = "c" * 40
        self.assertIs(p.scan()["decision"]["action"], Action.RECONCILE)
        p.run["pr_head_successor_sha"] = p.pr["mergeCommit"]["oid"]
        self.assertIs(p.scan()["decision"]["action"], Action.RECONCILE)

    def test_head_hint_through_pinned_native_page_parser(self):
        import json
        from moneypenny.bureau import parse_events
        p = NativeReads()
        p.pr["headRefOid"] = "c" * 40
        p.client.snapshot.return_value = SimpleNamespace(active_run_id=RUN, successor_event_id=7)
        page = dict(schema_version=1, kind="bureau.coordination_events", status="ok",
                    source=dict(system="bureau", package_version="0.2.1", state_schema_version=7),
                    read_only=True, dispatch_authorized=False, does_not_establish=["acceptance_completion"],
                    after_event_id=6, limit=1, through_event_id=7, high_water_event_id=22,
                    next_after_event_id=7, next_anchor_sha256="b" * 64, anchor_verified=False,
                    filtered_count=0, has_more=False,
                    events=[dict(event_id=7, event_type="pr-head-successor-bound", task_id=T, run_id=RUN)])
        def read(cursor):
            self.assertEqual(cursor, Cursor(after=6, through=7, limit=1))
            return parse_events(json.dumps(dict(schema_version=1, result=page)), cursor, 0)
        p.client.events.side_effect = read
        self.assertEqual(p.scan()["successor_event_id"], 7)
        for bad in (dict(anchor_verified=True), dict(through_event_id=8, has_more=True)):
            original = page.copy()
            page.update(bad)
            result = p.scan()
            self.assertNotIn("successor_event_id", result)
            self.assertIs(result["decision"]["action"], Action.RECONCILE)
            page = original

    def test_targeted_review_exit_is_distinct_from_hold(self):
        from unittest.mock import patch
        from moneypenny.__main__ import main
        p = NativeReads()
        p.pr.update(state="OPEN", mergeCommit=None)
        with patch("sys.argv", ["moneypenny", "watch", "--bureau", "/bin/bureau", "--state", "/state",
                                "--bureau-sha256", "a" * 64, "--bureau-commit", SHA,
                                "--package-sha256", "b" * 64, "--gh", "/bin/gh", "--portfolio",
                                "--once", "--verify-run", RUN]), patch("builtins.print"), \
                patch("moneypenny.__main__.Portfolio", return_value=p):
            self.assertEqual(main(), 3)
            p.pr["isDraft"] = True
            self.assertEqual(main(), 1)
            p.pr.update(isDraft=False, state="MERGED", mergeCommit={"oid": SHA})
            self.assertEqual(main(), 0)
            p.row["last_run"] = "not-ours"
            self.assertEqual(main(), 2)
