from dataclasses import replace
from pathlib import Path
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

    def read(self, *args):
        if args[0] == "what-now":
            return dict(schema_version=1, advisory_only=True, projection="brief",
                        sample_truncated=False, sample_counts={"verify": 3, "check_new": 1},
                        items=[dict(task_id="A-NEW", action="check_new"), self.row])
        assert args == ("run", RUN, "--progress")
        return dict(self.run)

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
        self.assertEqual(second["task_id"], T)
        self.assertEqual(second["deferred"][0]["task_id"], "T-0")
        self.assertEqual(second["decision"]["action"], Action.VERIFY)
        self.assertEqual(p.pull_calls, 2)
        from unittest.mock import patch
        with patch.object(p, "bound_pr", side_effect=SourceMismatch()) as bound:
            with self.assertRaises(SourceMismatch):
                p.scan()
            bound.assert_called_once()

    def test_existing_beats_new_and_partial_is_reported(self):
        r = NativeReads().scan()
        self.assertEqual((r["task_id"], r["decision"]["action"]), (T, Action.VERIFY))
        self.assertTrue(r["partial_sample"])
        self.assertEqual(r["criteria"], {"live": "unknown"})
        self.assertFalse(r["dispatch_authorized"] or r["source_complete_for_effects"])

    def test_claimed_link_is_not_native_binding(self):
        p = NativeReads()
        p.run["external_id"] = "issue reference #12"
        self.assertEqual(p.scan()["decision"]["action"], Action.RECONCILE)
        self.assertEqual(p.pull_calls, 0)
        p.run["task_id"] = "OTHER-TASK"
        with self.assertRaises(ValueError):
            p.scan()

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
        r = capacity_window(ordered, catalog)
        self.assertEqual(r["scope_checks"], ["B-OLD"])
        self.assertFalse(r["reserved"])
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
        with self.assertRaises(ValueError):
            p.scan()
