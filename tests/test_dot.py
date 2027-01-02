"""Only isolated assignments and transport doubles. No callback or live pickup."""
import json
import sys
import time
import unittest
from unittest.mock import Mock, patch

import test_interactive
from moneypenny import interactive as i


class Dot(unittest.TestCase):
    def setUp(self):
        fixture = test_interactive.Interaction()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.n, self.g, self.spec = fixture.n, fixture.g, fixture.spec
        self.raw = dict(fixture.raw, tasks=fixture.raw["tasks"][:1],
                        dot="consult", subscription="sub_"+"a"*32)
        self.scope = i.Scope.parse(json.dumps(self.raw))
        self.rid = "BUR-RUN-20260101T010000Z-"+"a"*10
        self.hint = dict(run_id=self.rid, attempt=10, envelope_sha256="b"*64)
        self.row = dict(id=self.raw["subscription"], expires=time.time()+1800)
        self.ing = Mock()
        self.ing._dot_locked.side_effect = lambda fn: fn(self.row)
        self.ing._dot_notify.return_value = "delivered"
        self.n.pickup.return_value = dict(kind="grabowski_bureau_pickup", status="claimed",
                                          task_id=self.g.task, run_id=self.rid)
        self.run = dict(self.hint, worker_id=i.DOT, task_id=self.g.task)
        self.n.reader.run.return_value = dict(self.run, state="assigned", external_system=None,
                                             external_id=None, plan_sha256="d"*64, task_sha256="e"*64)
        self.activity = Mock()
        self.patch(patch.dict(sys.modules, {"bureau.bound_activity": self.activity,
                                           "grabowski_transport_ingress": self.ing}))
        self.patch(patch.object(i, "_source", return_value="c"*40))
        self.intent = self.patch(patch.object(i, "_dot_intent", return_value=None))
        self.bound = self.patch(patch.object(i, "_binding", return_value=(
            {"coordination": {"run": self.run}}, self.spec, "here", "c"*40,
            i._digest(self.scope.source(self.g)))))
        self.lease = self.patch(patch.object(i, "_generation"))

    def patch(self, ctx):
        self.addCleanup(ctx.stop)
        return ctx.start()

    def test_explicit_single_included_route(self):
        for changed in [dict(dot="review"), dict(dot=""), dict(dot=None),
                        dict(subscription="bad"), dict(policy="review-before-effect"),
                        dict(tasks=self.raw["tasks"]+[["B-1", 1, "c"*64, 1]]),
                        dict(files=["d"*320+".md"])]:
            with self.assertRaises(ValueError):
                i.Scope.parse(json.dumps(dict(self.raw, **changed)))
        with self.assertRaises(ValueError):
            i.Scope.parse('{"dot":"work",'+json.dumps(self.raw)[1:])
        work = i.Scope.parse(json.dumps(dict(self.raw, dot="work")))
        self.assertNotEqual(work.source(self.g), self.scope.source(self.g))
        self.assertEqual(work.worker, i.DOT)

    def test_registered_external_origin_for_all_routes(self):
        from types import SimpleNamespace
        scope = i.Scope.parse(json.dumps(dict(self.raw, repo="magic", dot="work")))
        resource = SimpleNamespace(id="repo.magic", path=str(scope.root),
                                   grabowski_key="repo:" + str(scope.root),
                                   github_slug="alexdermohr/magic")
        self.n.reg.resources = {"repo.magic": resource}
        self.n.v2._git.return_value.stdout = "git@github.com:alexdermohr/magic.git"
        self.assertEqual(i._origin(self.n, scope), "git@github.com:alexdermohr/magic.git")
        for remote in ("https://github.com/alexdermohr/magic", "https://github.com/other/magic",
                       "git@github.com:alexdermohr/magic.git\ngit@github.com:other/magic.git"):
            self.n.v2._git.return_value.stdout = remote
            self.assertEqual(i._origin(self.n, scope), remote if remote == "https://github.com/alexdermohr/magic" else None)
        self.n.v2._git.return_value.stdout = "git@github.com:alexdermohr/magic.git"
        for key, value in (("id", "repo.other"), ("path", "/foreign/magic"),
                           ("grabowski_key", "repo:/foreign/magic"), ("github_slug", "evil.invalid/magic"),
                           ("github_slug", "../magic"), ("github_slug", None)):
            prior = getattr(resource, key)
            setattr(resource, key, value)
            self.assertIsNone(i._origin(self.n, scope))
            setattr(resource, key, prior)
        self.n.reg.resources = {}
        self.assertIsNone(i._origin(self.n, scope))
        normal = i.Scope.parse(json.dumps(dict(repo="magic", files=["docs/test.md"],
                        tasks=self.raw["tasks"])))
        self.assertIsNone(i._origin(self.n, normal))
        self.n.reg.resources = {"repo.magic": resource}
        self.assertEqual(i._origin(self.n, normal), "git@github.com:alexdermohr/magic.git")
        # A registered personal repository is not a special-case Magic alias.
        for alias in ("commonthing", "future-project"):
            ordinary = i.Scope.parse(json.dumps(dict(repo=alias, files=["docs/test.md"],
                        tasks=self.raw["tasks"])))
            r = SimpleNamespace(id="repo." + alias, path=str(ordinary.root),
                grabowski_key="repo:" + str(ordinary.root), github_slug="alexdermohr/" + alias)
            self.n.reg.resources = {r.id: r}
            self.n.v2._git.return_value.stdout = "https://github.com/" + r.github_slug
            self.assertEqual(i._origin(self.n, ordinary), self.n.v2._git.return_value.stdout)
            self.n.v2._git.return_value.stdout = "https://github.com/other/" + alias
            self.assertIsNone(i._origin(self.n, ordinary))

    def test_multiple_filename_suffixes_remain_relative(self):
        scope = i.Scope.parse(json.dumps(dict(self.raw, files=["src/overlayRuntime.test.ts"])))
        self.assertEqual(scope.files, ("src/overlayRuntime.test.ts",))
        for bad in ("../x.test.ts", "src/../x.test.ts", "/src/x.test.ts",
                    "src/x..test.ts", "src/.hidden.ts", "src/test.ts/", "src/test;cmd.ts"):
            with self.assertRaises(ValueError):
                i.Scope.parse(json.dumps(dict(self.raw, files=[bad])))

    def test_no_subscription_or_switched_recipient(self):
        for row in (None, dict(self.row, expires=time.time()+10), dict(self.row, id="other")):
            self.row = row
            self.assertEqual(i.cycle(self.n, self.scope)["action"], "WAIT")
        self.n.pickup.assert_not_called()
        self.ing._dot_notify.assert_not_called()

    def test_current_followup_materializes_before_context_and_notify(self):
        agent = sys.modules["grabowski_agent_competition"]
        self.n.current_followup_baseline.return_value = "c"*40
        result = self.n.pickup.return_value
        def pickup(request):
            agent._context.assert_not_called()
            self.ing._dot_notify.assert_not_called()
            return result
        self.n.pickup.side_effect = pickup
        with patch.object(i, "_origin", return_value="git@github.com:heimgewebe/example.git"):
            outcome = i.cycle(self.n, self.scope)
        self.assertEqual(outcome["transport"], "delivered")
        agent._context.assert_called_once_with("here", "c"*40,
                      list(self.scope.files), list(self.scope.files), [])
        self.ing._dot_notify.assert_called_once()

    def test_invalid_materialized_context_never_notifies(self):
        agent = sys.modules["grabowski_agent_competition"]
        self.n.current_followup_baseline.return_value = "c"*40
        agent._context.side_effect = ValueError("unexportable")
        with patch.object(i, "_origin", return_value="git@github.com:heimgewebe/example.git"):
            outcome = i.cycle(self.n, self.scope)
        self.assertEqual(outcome["action"], "RECONCILE")
        self.assertEqual(outcome["reason"], "claimed context unavailable before notification")
        self.n.pickup.assert_called_once()
        self.ing._dot_notify.assert_not_called()

    def test_exact_delivery_and_authenticated_read(self):
        with patch.object(i, "_admission") as models:
            result = i.cycle(self.n, self.scope)
            models.assert_not_called()
        self.assertEqual(result["action"], "WAIT")
        req, = self.n.pickup.call_args.args
        self.assertEqual(req["worker_id"], i.DOT)
        self.assertEqual(req["expected_claim"]["attempt"], 10)
        self.assertEqual(i._approval_pin(self.scope, self.g, req["approval_source"], "c"*40),
                         i._digest(self.scope.source(self.g)))
        self.ing._dot_notify.assert_called_once_with(self.row, self.rid, 10, "b"*64)
        self.n.v2._claim_bound_envelope.return_value = dict(
            claim_intent=dict(operator_approval=dict(source=req["approval_source"])))
        self.intent.return_value = dict(assignment=self.hint, kind="penny-dot-notify-intent-v1",
                                        event_id="penny-"+i._digest(self.hint))
        self.assertEqual(i.dot_assignment(self.n, **self.hint)["role"], "consult")
        for changed in [dict(attempt=True), dict(attempt=11), dict(envelope_sha256="c"*64),
                        dict(run_id="../other")]:
            with self.assertRaises(ValueError):
                i.dot_assignment(self.n, **dict(self.hint, **changed))
        self.run["envelope_sha256"] = "d"*64
        with self.assertRaises(i.ChangedEnvelope):
            i.dot_assignment(self.n, **self.hint)

    def test_partial_or_uncertain_pickup_is_not_a_wake(self):
        self.n.pickup.return_value["status"] = "busy"
        self.assertEqual(i.cycle(self.n, self.scope)["action"], "RECONCILE")
        self.ing._dot_notify.assert_not_called()

    def test_changed_lease_or_pin(self):
        self.n.reader.active_runs.return_value = [self.run]
        self.lease.side_effect = ValueError
        self.assertEqual(i.cycle(self.n, self.scope)["action"], "RECONCILE")
        self.lease.side_effect = None
        self.bound.return_value = (*self.bound.return_value[:-1], None)
        self.assertEqual(i.cycle(self.n, self.scope)["action"], "RECONCILE")
        self.n.pickup.assert_not_called()
        self.ing._dot_notify.assert_not_called()

    def test_lost_reply_is_observation_only(self):
        self.n.reader.active_runs.return_value = [self.run]
        self.ing._dot_notify.side_effect = TimeoutError
        self.assertEqual(i.cycle(self.n, self.scope)["action"], "RECONCILE")
        self.intent.return_value = dict(assignment=self.hint, kind="penny-dot-notify-intent-v1",
                                        event_id="penny-"+i._digest(self.hint))
        status = self.activity.bound_activity_status
        status.return_value = dict(status="missing")
        self.assertEqual(i.cycle(self.n, self.scope)["action"], "RECONCILE")
        activity = dict(activity_id="penny-"+i._digest(self.hint), run_id=self.rid,
                        task_id=self.g.task, worker_id=i.DOT, envelope_sha256="b"*64,
                        task_sha256="e"*64, plan_sha256="d"*64)
        activity["external_binding"] = dict(status="explicitly-unbound")
        status.return_value = dict(status="recorded", bound_activity=dict(activity=activity))
        self.assertEqual(i.cycle(self.n, self.scope)["action"], "WAIT")
        activity["plan_sha256"] = "e"*64
        self.assertEqual(i.cycle(self.n, self.scope)["action"], "RECONCILE")
        self.n.pickup.assert_not_called()
        self.ing._dot_notify.assert_called_once()

    def test_different_worker_blocks(self):
        self.n.reader.active_runs.return_value = [dict(self.run, worker_id=i.WORKER)]
        self.assertEqual(i.cycle(self.n, self.scope)["action"], "RECONCILE")
        self.n.pickup.assert_not_called()
        self.ing._dot_notify.assert_not_called()
