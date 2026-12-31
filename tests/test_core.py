from dataclasses import replace
from threading import Event
import unittest
import subprocess
import sys

from moneypenny.core import (
    Action, ClaimExpectation, Coordinator, Decision, Fence, Grant, Invocation, InvocationState,
    ModelResult, Outcome, Receipt, Route, Snapshot, Wake, operation_id, planning_id,
)
from moneypenny.service import serve


def ready(**changes):
    return replace(Snapshot(
        "TASK-EXAMPLE", "a" * 64, "ready", dependencies_met=True,
        claim=ClaimExpectation("TASK-EXAMPLE", 1, "b" * 64, "ready", 1, "a" * 64),
        source_complete=True, planner_account="penny-openai", planner_model="planner",
        planner_policy="included-v1", routes=(Route("agent-a", "account-a", True, True, True),)
    ), **changes)


class Authority:
    def __init__(self, snapshot):
        self.snapshot = snapshot
        self.active = None
        self.effects = {}
        self.calls = []
        self.unknown = False

    def read(self, task_id):
        return self.snapshot

    def acquire(self, task_id, revision, owner):
        self.calls.append("acquire")
        if self.active is not None:
            return None
        self.active = Fence(task_id, revision, owner, "fence-1", "generation-1", 4102444800)
        return self.active

    def revalidate(self, fence):
        return fence == self.active

    def receipt(self, operation_id):
        return self.effects.get(operation_id)

    def prepare_dispatch(self, fence, claim, decision):
        assert self.revalidate(fence) and claim == self.snapshot.claim
        key = operation_id(self.snapshot)
        assert key not in self.effects
        intent = Receipt(key, Outcome.HELD, "BUR-RUN-20260101T123456Z-0123456789:dispatch-1")
        self.effects[key] = intent
        return intent

    def apply(self, fence, intent, decision):
        assert self.revalidate(fence) and self.effects[intent.operation_id] == intent
        self.calls.append("apply")
        result = replace(intent, outcome=Outcome.UNKNOWN if self.unknown else Outcome.CONFIRMED)
        self.effects[intent.operation_id] = result
        return result

    def release(self, fence):
        assert self.revalidate(fence)
        self.active = None


class Budget:
    def __init__(self, valid=True):
        self.valid = valid
        self.reserved = 0
        self.settlements = []
        self.grants = {}
        self.invocations = {}

    def reserve(self, snapshot):
        key = planning_id(snapshot)
        for previous in self.grants.values():
            old = self.invocations.get(previous.planning_id)
            if (previous.operation_id == operation_id(snapshot) and previous.planning_id != key
                    and (old is None or old.state is not InvocationState.SETTLED)):
                return None
        if key not in self.grants:
            self.reserved += 1
            self.grants[key] = Grant("reservation-" + str(self.reserved), snapshot.task_id,
                                     snapshot.revision, snapshot.planner_account, self.valid, True,
                                     1000, operation_id(snapshot), key, snapshot.planner_model,
                                     snapshot.planner_policy)
        return self.grants[key]

    def begin_invocation(self, grant, plan):
        assert self.grants[plan] == grant
        if plan in self.invocations:
            return self.invocations[plan]
        self.invocations[plan] = Invocation(InvocationState.UNCERTAIN, plan, grant.reservation_id)
        return Invocation(InvocationState.NEW, plan, grant.reservation_id)

    def settle(self, grant, *, outcome, result=None):
        self.settlements.append(outcome)
        if outcome is Outcome.CONFIRMED:
            self.invocations[grant.planning_id] = Invocation(
                InvocationState.SETTLED, grant.planning_id, grant.reservation_id, result)
        return True


class Model:
    def __init__(self, decision):
        self.decision = decision
        self.calls = 0

    def decide(self, snapshot, grant):
        self.calls += 1
        return ModelResult(self.decision, "provider-usage-receipt", 10, grant.reservation_id,
                           grant.planning_id, grant.account_binding, grant.model)


class Tests(unittest.TestCase):
    def setUp(self):
        self.event = Wake("event-1", "TASK-EXAMPLE")

    def test_planner_account_never_supplies_worker_authority(self):
        s = ready()
        own = replace(s.routes[0], account_binding=s.planner_account)
        a = Authority(ready(routes=(own,)))
        c = self.active(a)
        self.assertEqual(c.handle(self.event).decision.action, Action.WAIT)
        self.assertEqual((c.model.calls, a.calls), (0, []))
        other = replace(s.routes[0], route_id="agent-b")
        a.snapshot = ready(routes=(own, other))
        self.assertEqual(planning_id(a.snapshot), planning_id(ready(routes=(other,))))
        self.assertEqual(c.handle(self.event).decision.action, Action.WAIT)
        self.assertNotIn("apply", a.calls)
        self.assertEqual(a.effects, {})

        self.assertEqual(c.model.calls, 1)
        a.snapshot = ready(routes=(other,))
        good = self.active(a)
        good.model.decision = Decision(Action.DISPATCH, "eligible", "agent-b")
        self.assertIs(good.handle(self.event).receipt.outcome, Outcome.CONFIRMED)

    def test_claim_type_drift_cannot_prepare(self):
        class Drift(Authority):
            def read(self, task_id):
                s = super().read(task_id)
                return replace(s, claim=replace(s.claim, attempt=True)) if self.active else s
        a = Drift(ready())
        c = self.active(a)
        self.assertEqual(c.handle(self.event).decision.action, Action.WAIT)
        self.assertEqual((c.model.calls, a.effects), (0, {}))

    def test_equal_but_invalid_slot_on_reread_prevents_intent(self):
        for changed_at in (2, 3):
            with self.subTest(read=changed_at):
                class Drift(Authority):
                    reads = 0

                    def read(self, task_id):
                        self.reads += 1
                        s = super().read(task_id)
                        if self.reads == changed_at:
                            return replace(s, routes=(replace(s.routes[0], available_slots=True),))
                        return s
                a = Drift(ready())
                c = self.active(a)
                self.assertEqual(c.handle(self.event).decision.action, Action.WAIT)
                self.assertEqual(c.model.calls, int(changed_at == 3))
                self.assertEqual(a.effects, {})

    def test_existing_merge_is_verification_not_new_dispatch(self):
        a = Authority(ready(merged=True))
        result = Coordinator(a, "dot").handle(self.event)
        self.assertEqual(result.decision.action, Action.VERIFY)
        self.assertEqual(a.calls, [])

    def active(self, authority, owner="dot"):
        return Coordinator(authority, owner, advisory_only=False, budget=Budget(),
                           model=Model(Decision(Action.DISPATCH, "eligible", "agent-a")))

    def test_lost_wake_duplicate_recovery(self):
        a = Authority(ready())
        c = self.active(a, "penny")
        self.assertEqual(c.handle(self.event).receipt.outcome, Outcome.CONFIRMED)
        self.assertEqual(c.handle(Wake("replayed", self.event.task_id)).receipt.outcome, Outcome.CONFIRMED)
        self.assertEqual(a.calls.count("apply"), 1)

    def test_uncertain_delivery_does_not_redispatch_or_release(self):
        a = Authority(ready())
        a.unknown = True
        c = self.active(a)
        self.assertEqual(c.handle(self.event).receipt.outcome, Outcome.UNKNOWN)
        self.assertIsNotNone(a.active)
        again = Coordinator(a, "penny", advisory_only=False).handle(self.event)
        self.assertEqual(again.decision.action, Action.RECONCILE)
        self.assertIs(again.receipt.outcome, Outcome.UNKNOWN)
        self.assertIsNotNone(a.active)
        self.assertEqual(a.calls.count("apply"), 1)

    def test_advisory_cannot_claim_or_infer(self):
        a, b = Authority(ready()), Budget()
        m = Model(Decision(Action.DISPATCH, "eligible", "agent-a"))
        Coordinator(a, "dot", budget=b, model=m).handle(self.event)
        self.assertEqual((a.calls, b.reserved, m.calls), ([], 0, 0))

    def test_noncanonical_route_never_dispatches(self):
        for offered, chosen in (([], []), ({}, {}), (1, True), (True, 1), ("agent-a", True), ("", ""),
                                (" x", " x"), ("x ", "x "), ("a\nb", "a\nb")):
            with self.subTest(offered=offered, chosen=chosen):
                r = Route(offered, "account-a", True, True, True)
                a = Authority(ready(routes=(r,)))
                m = Model(Decision(Action.DISPATCH, "eligible", chosen))
                Coordinator(a, "dot", advisory_only=False, budget=Budget(), model=m).handle(self.event)
                self.assertNotIn("apply", a.calls)
                self.assertEqual(a.effects, {})

    def test_effects_require_explicit_boolean_false(self):
        for flag in (None, 0, 0.0, "", [], {}, "false", True):
            with self.subTest(flag=flag):
                a, b = Authority(ready()), Budget()
                m = Model(Decision(Action.DISPATCH, "eligible", "agent-a"))
                result = Coordinator(a, "dot", budget=b, model=m, advisory_only=flag).handle(self.event)
                self.assertIsNone(result.receipt)
                self.assertEqual((a.calls, b.reserved, m.calls, a.effects), ([], 0, 0, {}))

    def test_unproven_budget_prevents_inference_and_effect(self):
        a, b = Authority(ready()), Budget(valid=False)
        m = Model(Decision(Action.DISPATCH, "eligible", "agent-a"))
        r = Coordinator(a, "penny", budget=b, model=m, advisory_only=False).handle(self.event)
        self.assertEqual(r.decision.action, Action.WAIT)
        self.assertEqual(m.calls, 0)
        self.assertEqual(b.settlements, [Outcome.NOT_STARTED])
        self.assertNotIn("apply", a.calls)

    def test_native_fence_excludes_second_coordinator(self):
        a = Authority(ready())
        a.acquire("TASK-EXAMPLE", "a" * 64, "dot")
        b, m = Budget(), Model(Decision(Action.DISPATCH, "eligible", "agent-a"))
        r = Coordinator(a, "penny", budget=b, model=m, advisory_only=False).handle(self.event)
        self.assertEqual(r.decision.action, Action.WAIT)
        self.assertEqual(m.calls, 0)

    def test_model_cannot_grant_unlisted_route(self):
        a, b = Authority(ready()), Budget()
        m = Model(Decision(Action.DISPATCH, "not authorized", "paid-api"))
        r = Coordinator(a, "penny", budget=b, model=m, advisory_only=False).handle(self.event)
        self.assertEqual(r.decision.action, Action.WAIT)
        self.assertNotIn("apply", a.calls)

    def test_fresh_revision_after_model_decision_is_checked(self):
        a, b = Authority(ready()), Budget()
        class ChangingModel(Model):
            def decide(self, snapshot, grant):
                a.snapshot = replace(snapshot, revision="d" * 64)
                return super().decide(snapshot, grant)
        m = ChangingModel(Decision(Action.DISPATCH, "eligible", "agent-a"))
        self.assertEqual(Coordinator(a, "penny", budget=b, model=m, advisory_only=False).handle(self.event).decision.action, Action.WAIT)
        self.assertNotIn("apply", a.calls)

    def test_active_writer_means_reconcile_not_duplicate(self):
        a = Authority(ready(active_writer=True))
        self.assertEqual(Coordinator(a, "penny").handle(self.event).decision.action, Action.RECONCILE)

    def test_terminal_no_effect(self):
        a = Authority(ready(terminal=True))
        self.assertEqual(Coordinator(a, "penny", advisory_only=False).handle(self.event).decision.action, Action.WAIT)
        self.assertEqual(a.calls, [])

    def test_source_restart_reconciles_before_next_event(self):
        stop, report = Event(), []
        class Source:
            def reconcile(self):
                return [Wake("recovery", "TASK-EXAMPLE")]
            def next(self, timeout):
                stop.set()
                return None
        a = Authority(ready(merged=True))
        serve(Coordinator(a, "penny"), Source(), stop, lambda e, r: report.append((e, r)))
        self.assertEqual(len(report), 1)
        self.assertEqual(report[0][1].decision.action, Action.VERIFY)

    def test_allowed_model_decision_can_use_native_effect_adapter(self):
        a, b = Authority(ready()), Budget()
        m = Model(Decision(Action.DISPATCH, "eligible", "agent-a"))
        r = Coordinator(a, "penny", budget=b, model=m, advisory_only=False).handle(self.event)
        self.assertEqual(r.receipt.outcome, Outcome.CONFIRMED)
        self.assertEqual(a.calls.count("apply"), 1)
        self.assertEqual(b.settlements, [Outcome.CONFIRMED])

    def test_second_wake_does_not_infer_again_or_change_route(self):
        a, b = Authority(ready(routes=(
            Route("agent-a", "account-a", True, True, True),
            Route("agent-b", "account-b", True, True, True),
        ))), Budget()
        m1 = Model(Decision(Action.DISPATCH, "eligible", "agent-a"))
        m2 = Model(Decision(Action.DISPATCH, "alternative", "agent-b"))
        self.assertEqual(Coordinator(a, "penny", budget=b, model=m1, advisory_only=False).handle(self.event).receipt.outcome, Outcome.CONFIRMED)
        r = Coordinator(a, "dot", budget=b, model=m2, advisory_only=False).handle(Wake("new-event", self.event.task_id))
        self.assertEqual(r.receipt.outcome, Outcome.CONFIRMED)
        self.assertEqual(m2.calls, 0)
        self.assertEqual(b.reserved, 1)
        self.assertEqual(a.calls.count("apply"), 1)

    def test_model_wait_is_not_reinvoked_after_restart_or_takeover(self):
        a, b = Authority(ready()), Budget()
        m = Model(Decision(Action.WAIT, "no good route now"))
        for owner in ("penny", "dot", "penny"):
            self.assertEqual(Coordinator(a, owner, budget=b, model=m, advisory_only=False)
                             .handle(self.event).decision.action, Action.WAIT)
        self.assertEqual((m.calls, b.reserved, b.settlements), (1, 1, [Outcome.CONFIRMED]))
        cached = b.invocations[planning_id(a.snapshot)]
        self.assertIs(cached.state, InvocationState.SETTLED)
        self.assertIs(cached.result.decision.action, Action.WAIT)
        self.assertNotEqual(cached.reservation_id, operation_id(a.snapshot))
        self.assertNotIn("apply", a.calls)

    def test_invocation_intent_survives_fence_loss_before_settlement(self):
        a, b = Authority(ready()), Budget()
        grant = b.reserve(a.snapshot)
        self.assertIs(b.begin_invocation(grant, planning_id(a.snapshot)).state, InvocationState.NEW)
        m = Model(Decision(Action.DISPATCH, "eligible", "agent-a"))
        r = Coordinator(a, "dot", budget=b, model=m, advisory_only=False).handle(self.event)
        self.assertEqual(r.decision.action, Action.RECONCILE)
        self.assertIsNone(a.active)
        successor = Coordinator(a, "penny", budget=b, model=m, advisory_only=False)
        self.assertEqual(successor.handle(self.event).decision.action, Action.RECONCILE)
        self.assertIsNone(a.active)
        self.assertEqual((m.calls, b.reserved, b.settlements), (0, 1, []))
        self.assertNotIn("apply", a.calls)
        b.settle(grant, outcome=Outcome.CONFIRMED, result=ModelResult(
            Decision(Action.DISPATCH, "eligible", "agent-a"), "receipt", 10,
            grant.reservation_id, grant.planning_id, grant.account_binding, grant.model))
        self.assertIs(successor.handle(self.event).receipt.outcome, Outcome.CONFIRMED)
        successor.handle(self.event)
        self.assertEqual((m.calls, b.reserved, a.calls.count("apply")), (0, 1, 1))
        self.assertIsNone(a.active)

    def test_settled_model_result_is_recovered_without_second_call(self):
        a, b = Authority(ready()), Budget()
        grant = b.reserve(a.snapshot)
        b.begin_invocation(grant, planning_id(a.snapshot))
        b.settle(grant, outcome=Outcome.CONFIRMED, result=ModelResult(
            Decision(Action.DISPATCH, "eligible", "agent-a"), "receipt", 10,
            grant.reservation_id, grant.planning_id, grant.account_binding, grant.model))
        m = Model(Decision(Action.DISPATCH, "alternative", "agent-a"))
        r = Coordinator(a, "dot", budget=b, model=m, advisory_only=False).handle(self.event)
        self.assertEqual(r.receipt.outcome, Outcome.CONFIRMED)
        self.assertEqual((m.calls, b.reserved, a.calls.count("apply")), (0, 1, 1))

    def test_bad_provider_usage_receipt_retains_fence(self):
        a, b = Authority(ready()), Budget()
        class Invalid(Model):
            def decide(self, snapshot, grant):
                return replace(super().decide(snapshot, grant), usage_receipt="", used_tokens=1001)
        m = Invalid(Decision(Action.DISPATCH, "eligible", "agent-a"))
        r = Coordinator(a, "penny", budget=b, model=m, advisory_only=False).handle(self.event)
        self.assertEqual(r.decision.action, Action.WAIT)
        self.assertEqual(b.settlements, [Outcome.UNKNOWN])
        self.assertIsNotNone(a.active)
        self.assertNotIn("apply", a.calls)

    def test_budget_settlement_failure_retains_fence(self):
        a = Authority(ready())
        class Unsettled(Budget):
            def settle(self, grant, *, outcome, result=None):
                return False
        m = Model(Decision(Action.DISPATCH, "eligible", "agent-a"))
        r = Coordinator(a, "penny", budget=Unsettled(), model=m, advisory_only=False).handle(self.event)
        self.assertEqual(r.decision.action, Action.WAIT)
        self.assertIsNotNone(a.active)
        self.assertNotIn("apply", a.calls)

    def test_stable_malformed_authority_flags_never_dispatch(self):
        for field in ("terminal", "active_writer", "uncertain_delivery", "open_review",
                      "merged", "pr_open", "acceptance_complete", "approval_required",
                      "dependencies_met", "source_complete"):
            for value in (0, 1, None, "unknown"):
                with self.subTest(field=field, value=value):
                    a, b = Authority(ready(**{field: value})), Budget()
                    m = Model(Decision(Action.DISPATCH, "eligible", "agent-a"))
                    result = Coordinator(a, "dot", budget=b, model=m, advisory_only=False).handle(self.event)
                    self.assertIs(result.decision.action, Action.WAIT)
                    self.assertEqual((m.calls, b.reserved, a.calls, a.effects), (0, 0, [], {}))

    def test_malformed_truthy_cost_flag_not_admissible(self):
        a = Authority(ready(routes=(Route("agent-a", "account-a", True, "unknown", True),)))
        r = Coordinator(a, "penny").handle(self.event)
        self.assertEqual(r.decision.action, Action.WAIT)

    def test_continuous_wakes_do_not_starve_reconciliation(self):
        stop, report = Event(), []
        class Clock:
            now = 0.0
            def __call__(self):
                return self.now
        clock = Clock()
        class Source:
            scans = 0
            def reconcile(self):
                self.scans += 1
                if self.scans == 2:
                    stop.set()
                return []
            def next(self, timeout):
                clock.now += 1
                return Wake("ordinary", "TASK-EXAMPLE")
        source = Source()
        serve(Coordinator(Authority(ready()), "penny"), source, stop,
              lambda e, r: report.append(r), reconciliation_seconds=2, clock=clock)
        self.assertEqual(source.scans, 2)
        self.assertEqual(len(report), 2)

    def test_wait_reconsidered_on_new_route_same_claim(self):
        a, b = Authority(ready()), Budget()
        old = operation_id(a.snapshot)
        m = Model(Decision(Action.WAIT, "no route right now"))
        c = Coordinator(a, "penny", budget=b, model=m, advisory_only=False)
        c.handle(self.event)
        a.snapshot = replace(a.snapshot, routes=a.snapshot.routes + (
            Route("agent-b", "b", False, True, True),))
        c.handle(self.event)
        self.assertEqual(m.calls, 1)
        a.snapshot = replace(a.snapshot, routes=(a.snapshot.routes[0], replace(
            a.snapshot.routes[1], available=True)))
        self.assertEqual(operation_id(a.snapshot), old)
        m.decision = Decision(Action.DISPATCH, "available", "agent-b")
        self.assertEqual(c.handle(self.event).receipt.outcome, Outcome.CONFIRMED)
        self.assertEqual((m.calls, b.reserved, a.calls.count("apply")), (2, 2, 1))
        a.snapshot = replace(a.snapshot, planner_policy="changed")
        c.handle(self.event)
        self.assertEqual(m.calls, 2)

    def test_order_does_not_change_plan_or_repeat_wait(self):
        s = ready()
        s = replace(s, routes=s.routes + (Route("agent-b", "b", True, True, True),))
        self.assertEqual(planning_id(s), planning_id(replace(s, routes=s.routes[::-1])))
        self.assertNotEqual(planning_id(s), planning_id(replace(s, planner_policy="different")))
        self.assertNotEqual(planning_id(s), planning_id(replace(s, routes=(
            s.routes[0], replace(s.routes[1], cost_excluded=False)))))

    def test_uncertain_invocation_blocks_new_plan_after_takeover(self):
        a, b = Authority(ready()), Budget()
        grant = b.reserve(a.snapshot)
        b.begin_invocation(grant, grant.planning_id)
        a.snapshot = replace(a.snapshot, planner_policy="different")
        m = Model(Decision(Action.DISPATCH, "eligible", "agent-a"))
        Coordinator(a, "dot", budget=b, model=m, advisory_only=False).handle(self.event)
        self.assertEqual((b.reserved, m.calls, a.effects), (1, 0, {}))

    def test_foreign_grant_never_cancelled(self):
        class Foreign(Budget):
            def reserve(self, snapshot):
                return replace(super().reserve(snapshot), account_binding="executor-claude")
        a, b = Authority(ready()), Foreign()
        m = Model(Decision(Action.DISPATCH, "eligible", "agent-a"))
        Coordinator(a, "penny", budget=b, model=m, advisory_only=False).handle(self.event)
        self.assertEqual((m.calls, b.settlements, a.effects), (0, [], {}))

    def test_invocation_substitution(self):
        class Foreign(Budget):
            def begin_invocation(self, grant, plan):
                return replace(super().begin_invocation(grant, plan), reservation_id="other")
        a, b = Authority(ready()), Foreign()
        m = Model(Decision(Action.DISPATCH, "eligible", "agent-a"))
        Coordinator(a, "penny", budget=b, model=m, advisory_only=False).handle(self.event)
        self.assertEqual((m.calls, b.settlements, a.effects), (0, [], {}))

    def test_foreign_usage_after_invocation(self):
        class Foreign(Model):
            def decide(self, snapshot, grant):
                return replace(super().decide(snapshot, grant), planning_id="other")
        a, b = Authority(ready()), Budget()
        m = Foreign(Decision(Action.DISPATCH, "eligible", "agent-a"))
        Coordinator(a, "penny", budget=b, model=m, advisory_only=False).handle(self.event)
        self.assertEqual((m.calls, b.settlements, a.effects), (1, [Outcome.UNKNOWN], {}))

    def test_no_fence_and_expired_fence_never_release(self):
        class Missing(Authority):
            def release(self, fence):
                raise AssertionError("not ours")
            def acquire(self, task_id, revision, owner):
                return self.response
        a = Missing(ready())
        for a.response in (None, Fence("TASK-EXAMPLE", "a" * 64, "dot", "t", "g", 1)):
            self.assertEqual(Coordinator(a, "dot", advisory_only=False).handle(
                self.event).decision.action, Action.WAIT)
        self.assertFalse(a.effects)

    def test_release_timeout_preserves_receipt(self):
        class Lost(Authority):
            def release(self, fence):
                raise TimeoutError
        a = Lost(ready())
        with self.assertLogs(level="WARNING"):
            result = self.active(a).handle(self.event)
        self.assertEqual(result.receipt.outcome, Outcome.CONFIRMED)
        self.assertEqual(a.calls.count("apply"), 1)

    def test_wire_string_wait_is_never_an_effect(self):
        a, b = Authority(ready()), Budget()
        m = Model(Decision("wait", "unvalidated JSON"))
        c = Coordinator(a, "dot", budget=b, model=m, advisory_only=False)
        self.assertEqual(c.handle(self.event).decision.action, Action.WAIT)
        self.assertEqual(b.settlements, [Outcome.UNKNOWN])
        self.assertNotIn("apply", a.calls)

    def test_observations_do_not_claim_dispatch_or_invoke(self):
        for flag, action in (("merged", Action.VERIFY), ("active_writer", Action.RECONCILE),
                             ("uncertain_delivery", Action.RECONCILE), ("pr_open", Action.REVIEW),
                             ("approval_required", Action.REPORT_BLOCKER)):
            a = Authority(ready(**{flag: True}))
            c = self.active(a)
            initial = a.snapshot
            self.assertEqual(c.handle(self.event).decision.action, action)
            self.assertEqual((a.calls, c.model.calls, a.effects), ([], 0, {}))
            a.snapshot = ready()
            self.assertNotEqual(planning_id(a.snapshot), planning_id(initial))
            self.assertEqual(operation_id(a.snapshot), operation_id(initial))
            self.assertIs(c.handle(self.event).receipt.outcome, Outcome.CONFIRMED)
            a.snapshot = initial
            self.assertEqual(c.handle(self.event).decision.action, action)
            self.assertEqual(a.calls.count("apply"), 1)

    def test_attempt_fingerprint_stable_across_observations(self):
        s = ready()
        n = replace(s, revision="c" * 64, claim=replace(s.claim, observation_sha256="c" * 64))
        free = replace(s, routes=(replace(s.routes[0], available_slots=2),))
        for changed in (n, free):
            self.assertEqual(operation_id(s), operation_id(changed))
            self.assertNotEqual(planning_id(s), planning_id(changed))
        self.assertNotEqual(operation_id(s), operation_id(replace(s, claim=replace(s.claim, attempt=2))))
        self.assertIs(self.active(Authority(ready(claim=None))).handle(self.event).decision.action, Action.WAIT)

    def test_durable_prepare_required_before_apply(self):
        class Missing(Authority):
            def prepare_dispatch(self, *args):
                return Receipt(operation_id(self.snapshot), Outcome.HELD, "BUR-RUN-20260101T123456Z-0123456789:dispatch-1")
        a = Missing(ready())
        self.assertIs(self.active(a).handle(self.event).decision.action, Action.RECONCILE)
        self.assertNotIn("apply", a.calls)

    def test_lost_response_and_lease_takeover_never_replay(self):
        class Lost(Authority):
            def apply(self, fence, intent, decision):
                self.calls.append("apply")
                raise subprocess.TimeoutExpired("dispatch", 1)
        a = Lost(ready())
        r = self.active(a).handle(self.event)
        self.assertEqual((r.decision.action, r.receipt.outcome), (Action.RECONCILE, Outcome.UNKNOWN))
        retained = a.active
        self.assertIsNotNone(retained)
        for owner in ("penny", "dot"):
            again = self.active(a, owner).handle(self.event)
            self.assertEqual(again.decision.action, Action.RECONCILE)
            self.assertEqual(again.receipt, a.effects[operation_id(a.snapshot)])
            self.assertIs(again.receipt.outcome, Outcome.HELD)
            self.assertIs(a.active, retained)
        self.assertEqual(a.calls.count("acquire"), 1)
        for owner in ("penny", "dot"):
            a.active = None
            a.snapshot = replace(a.snapshot, planner_policy=owner)
            next_owner = self.active(a, owner)
            self.assertIs(next_owner.handle(self.event).decision.action, Action.RECONCILE)
            self.assertEqual(next_owner.model.calls, 0)
        self.assertEqual(a.calls.count("apply"), 1)

    def test_lost_response_after_native_commit(self):
        class Lost(Authority):
            def apply(self, *args):
                super().apply(*args)
                raise subprocess.CalledProcessError(1, ["dispatch"])
        a = Lost(ready())
        self.assertIs(self.active(a).handle(self.event).receipt.outcome, Outcome.CONFIRMED)
        self.assertIs(self.active(a, "penny").handle(self.event).receipt.outcome, Outcome.CONFIRMED)
        self.assertEqual(a.calls.count("apply"), 1)

    def test_subprocess_release_loss_preserves_commit_but_bugs_surface(self):
        for code, timeout in (("import time; time.sleep(2)", 0.1), ("raise SystemExit(4)", 5)):
            class Lost(Authority):
                def release(self, fence):
                    subprocess.run([sys.executable, "-c", code], check=True, timeout=timeout)
            a = Lost(ready())
            with self.assertLogs(level="WARNING"):
                r = self.active(a).handle(self.event)
            self.assertIs(r.receipt.outcome, Outcome.CONFIRMED)
            a.active = None
            a.release = Authority.release.__get__(a)
            self.assertEqual(self.active(a, "penny").handle(self.event).receipt, r.receipt)
            self.assertEqual(a.calls.count("apply"), 1)

        class Bug(Authority):
            def release(self, fence):
                raise TypeError("bug")
        a = Bug(ready())
        with self.assertRaises(TypeError):
            self.active(a).handle(self.event)
        self.assertIs(a.receipt(operation_id(a.snapshot)).outcome, Outcome.CONFIRMED)

    def test_string_held_and_unbound_confirmation_never_authorize(self):
        class Wire(Authority):
            def receipt(self, key):
                r = super().receipt(key)
                return replace(r, outcome="held") if r else None
        a = Wire(ready())
        self.assertIs(self.active(a).handle(self.event).decision.action, Action.RECONCILE)
        self.assertNotIn("apply", a.calls)
        a = Authority(ready())
        key = operation_id(a.snapshot)
        a.effects[key] = Receipt(key, Outcome.CONFIRMED)
        self.assertIsNone(self.active(a).handle(self.event).receipt)
        self.assertNotIn("apply", a.calls)

    def test_malformed_reply_only_reads_back_the_original_request(self):
        import json
        class BadReply(Authority):
            def apply(self, *args):
                super().apply(*args)
                return json.loads(self.raw)
        for raw in ("null", "truncated"):
            a = BadReply(ready())
            a.raw = raw
            self.assertIs(self.active(a).handle(self.event).receipt.outcome, Outcome.CONFIRMED)
            self.assertEqual(a.calls.count("apply"), 1)

    def test_extended_attempt_cannot_invoke_model(self):
        for field in ("attempt", "task_spec_revision"):
            a = Authority(ready(claim=replace(ready().claim, **{field: 2**63})))
            c = self.active(a)
            self.assertIs(c.handle(self.event).decision.action, Action.WAIT)
            self.assertEqual(c.model.calls, 0)
