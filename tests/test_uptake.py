from pathlib import Path
import unittest
from unittest.mock import patch

from moneypenny import uptake as u


work = u.OpenAIWork("BUR-RUN-20261229T172952Z-1234567890", "TASK", "a" * 64, 42)
branch = "bureau/feature/1234567890"
base, head = "b" * 40, "c" * 40
pr = dict(number=7, user={"id": 42}, draft=False, state="open",
          head=dict(repo={"full_name": u._REPO}, ref=branch, sha=head),
          base=dict(repo={"full_name": u._REPO}, ref="main", sha=base))


def status():
    run = dict(run_id=work.run, task_id=work.task, envelope_sha256=work.envelope,
               worker_id="grabowski-primary", state="assigned", attempt=1,
               workspace_path=str(Path.home() / "repos/.bureau-worktrees" / work.run),
               workspace_branch=branch)
    row = dict(resource_key="repo:" + str(Path.home() / "repos/moneypenny"),
               owner_id="bureau-run:" + work.run, metadata_sha256="e" * 64,
               acquired_at_unix=1, updated_at_unix=1, expires_at_unix=4102444800)
    lease = dict(status="active-bound", binding={"lease_snapshots": [row]})
    return dict(run_id=work.run, coordination=dict(run=run, status="coordinated", blocking=False, lease=lease),
                execution_binding=dict(actively_bound=True, external_binding={"present": False}))


class TestUptake(unittest.TestCase):
    def test_clean_merge_cannot_hide_unintegrated_first_parent(self):
        first_tree = "base-tree"

        def fake_git(argv, **kwargs):
            self.assertEqual(argv[2], "--no-optional-locks")
            args = argv[5:]
            if args[0] == "symbolic-ref":
                value = "refs/heads/" + branch
            elif args[0] == "status":
                value = ""
            elif args[0] == "rev-parse":
                value = {"HEAD": "tip", "refs/remotes/origin/main": "main",
                         "tip^{tree}": "changed", "first^{tree}": first_tree}.get(args[1], "base-tree")
            elif args[0] == "rev-list":
                self.assertEqual(args[1:], ["--max-count=1", "first", "--not", "main"])
                value = hidden
            elif args[1:3] == ["-s", "--format=%P"]:
                value = "merge" if args[-1] == "tip" else "first main"
            else:
                value = "openai"
            return type("Response", (), {"stdout": value})()

        with patch.object(Path, "resolve", autospec=True, side_effect=lambda path, **kw: path), \
                patch.object(u.subprocess, "run", side_effect=fake_git):
            hidden = "not-in-main"
            repo = {"full_name": "heimgewebe/moneypenny"}
            row = dict(state="closed", merged_at="2026-12-30T11:28:43Z", merge_commit_sha="main",
                       base=dict(ref="main", repo=repo), head=dict(sha="first", repo=repo))
            with patch.object(u, "_api", return_value=[row]) as api:
                self.assertEqual(u._local(work, branch), ("tip", "main"))
                api.assert_called_once_with("repos/heimgewebe/moneypenny/commits/main/pulls")
                first_tree = "discarded-content"
                with self.assertRaises(u._LocalHold):
                    u._local(work, branch)
                self.assertEqual(api.call_count, 1)
                first_tree = "base-tree"
                for change in (dict(merged_at=None), dict(merge_commit_sha="foreign"),
                               dict(head=dict(sha="hidden", repo=repo)), dict(base=dict(ref="side", repo=repo))):
                    with patch.dict(row, change), self.assertRaises(u._LocalHold):
                        u._local(work, branch)
                api.side_effect = OSError("no proof")
                with self.assertRaises(u._LocalHold):
                    u._local(work, branch)
            hidden = ""
            self.assertEqual(u._local(work, branch), ("tip", "main"))

    def test_history_boundary_and_dirty_checkout(self):
        def fake_git(argv, **kwargs):
            self.assertEqual(argv[2], "--no-optional-locks")
            args = argv[5:]
            cmd = args[0]
            if cmd == "symbolic-ref":
                value = "refs/heads/" + branch
            elif cmd == "status":
                value = dirty
            elif cmd == "rev-parse":
                value = str(length) if args[1] == "HEAD" else "0" if args[1].startswith("refs/") else args[1]
            elif cmd == "show":
                value = str(int(args[-1]) - 1) if args[-2] == "--format=%P" else "openai"
            else:
                self.fail(args)
            return type("Response", (), {"stdout": value})()

        with patch.object(u, "_require_operator_release"), patch.object(u, "_status", return_value=status()), \
                patch.object(Path, "resolve", autospec=True, side_effect=lambda path, **kw: path), \
                patch.object(u.subprocess, "run", side_effect=fake_git), patch.object(u, "_api") as api:
            dirty = ""
            length = 32
            self.assertEqual(u._local(work, branch), ("32", "0"))
            length = 33
            self.assertIn("32 commits", u.uptake(work)["reason"])
            dirty = " M file"
            self.assertEqual(u.uptake(work)["action"], "reconcile")
            api.assert_not_called()

    def test_only_explicitly_nonblocking_assignments_reach_planning(self):
        for value in (True, None, 0, "false"):
            s = status()
            s["coordination"]["blocking"] = value
            self.assertIsNone(work.assignment(s))
        del s["coordination"]["blocking"]
        self.assertIsNone(work.assignment(s))
        self.assertEqual(work.assignment(status()), branch)

    def test_identity(self):
        for key, value in (("run_id", "other"), ("attempt", 2), ("worker_id", "other"),
                           ("task_id", "other"), ("envelope_sha256", "d" * 64),
                           ("workspace_path", "/tmp"), ("workspace_branch", "main")):
            s = status()
            s["coordination"]["run"][key] = value
            with self.assertRaises(ValueError):
                work.assignment(s)

    def test_stale(self):
        for field in ("actively_bound", "external_binding", "lease"):
            s = status()
            if field == "lease":
                s["coordination"]["lease"]["status"] = "expired"
            elif field == "external_binding":
                s["execution_binding"][field]["present"] = True
            else:
                s["execution_binding"][field] = False
            self.assertIsNone(work.assignment(s))

    @patch.object(u, "_require_operator_release")
    @patch.object(u, "_status")
    @patch.object(u, "coordinate")
    def test_null_generation_must_never_disable_coordination_guard(self, send, read, check):
        for rows in (None, [], [None], [{}], [{"epoch": 1}], [{}, {}]):
            s = status()
            s["coordination"]["lease"]["binding"]["lease_snapshots"] = rows
            read.return_value = s
            with self.assertRaises(ValueError):
                u.uptake(work)
        send.assert_not_called()

    @patch.object(u.time, "time", return_value=100)
    @patch.object(u.Revision, "checkout", return_value="verified")
    def test_handoff_rechecks_freshness_and_owner(self, checkout, clock):
        s = status()
        s["coordination"]["lease"]["binding"]["lease_snapshots"][0]["expires_at_unix"] = 251
        revision = work.select([pr], branch, head, base)
        guarded = u._delegated(work, revision, branch, work.generation(s))
        self.assertEqual(vars(guarded), vars(revision))
        self.assertEqual(guarded.checkout(s, pr), "verified")
        clock.return_value = 250
        self.assertEqual(guarded.checkout(s, pr), "verified")
        clock.return_value = 251
        with self.assertRaises(ValueError):
            guarded.checkout(s, pr)
        clock.return_value = 100
        with self.assertRaises(ValueError):
            guarded.checkout(s, dict(pr, user={"id": 43}))
        s["coordination"]["run"]["worker_id"] = "other"
        with self.assertRaises(ValueError):
            guarded.checkout(s, pr)
        self.assertEqual(checkout.call_count, 2)

    def test_account_id_is_not_a_flag(self):
        one = u.OpenAIWork(work.run, work.task, work.envelope, 1)
        self.assertTrue(one.owns(1))
        self.assertFalse(one.owns(True))
        self.assertFalse(one.owns(1.0))

    def test_pr(self):
        for rows in ([pr, pr], [dict(pr, user={"id": 17})],
                     [dict(pr, head=dict(pr["head"], repo={"full_name": "fork/penny"}))]):
            with self.assertRaises(ValueError):
                work.select(rows, branch, head, base)
        for rows in ([], [dict(pr, draft=True)], [dict(pr, head=dict(pr["head"], sha=base))]):
            self.assertIsNone(work.select(rows, branch, head, base))

    @patch.object(u, "_require_operator_release")
    @patch.object(u, "_local", return_value=(head, base))
    @patch.object(u, "_api")
    @patch.object(u, "_status")
    @patch.object(u, "coordinate")
    def test_pickup(self, send, read, api, local, check):
        before, after = status(), status()
        read.side_effect = [before, after]
        api.side_effect = [{"id": 42}, [pr]]
        u.uptake(work)
        send.assert_called_once()
        self.assertEqual(vars(send.call_args.args[0]), vars(work.select([pr], branch, head, base)))
        send.reset_mock()
        after["coordination"]["lease"]["binding"]["lease_snapshots"][0]["updated_at_unix"] = 2
        read.side_effect = [before, after]
        api.side_effect = [{"id": 42}, [pr]]
        self.assertEqual(u.uptake(work)["action"], "WAIT")
        send.assert_not_called()
        read.side_effect = [before, before]
        api.side_effect = [{"id": 42}, [pr]]
        send.side_effect = u.AssignmentChanged("expired while planning")
        self.assertEqual(u.uptake(work)["action"], "WAIT")
        send.reset_mock()
        read.side_effect = [before]
        api.side_effect = [{"id": 11}]
        with self.assertRaises(ValueError):
            u.uptake(work)
        send.assert_not_called()

    @patch.object(u, "_require_operator_release")
    @patch.object(u, "_local")
    @patch.object(u, "_status")
    def test_wait_is_inert(self, read, local, check):
        s = status()
        s["execution_binding"]["actively_bound"] = False
        read.return_value = s
        self.assertEqual(u.uptake(work)["action"], "WAIT")
        local.assert_not_called()

    @patch.object(u, "_require_operator_release")
    @patch.object(u, "_service_grant", return_value=None)
    @patch.object(u, "_status")
    def test_no_legacy_run_or_unit_grant_has_no_authority(self, read, grant, check):
        self.assertEqual(u.uptake(), {"action": "WAIT", "reason": "no operator delegation"})
        read.assert_not_called()
