from dataclasses import replace
from threading import Event
import unittest

from moneypenny.core import (
    Action, Coordinator, Decision, Fence, Grant, Invocation, InvocationState,
    ModelResult, Outcome, Receipt, Route, Snapshot, Wake, operation_id,
)
from moneypenny.service import serve


def ready(**changes):
    return replace(Snapshot(
        "TASK-EXAMPLE", "revision-1", "ready", dependencies_met=True,
        source_complete=True, routes=(Route("agent-a", "account-a", True, True, True),)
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
        self.active = Fence(task_id, revision, owner, "fence-1")
        return self.active

    def revalidate(self, fence):
        return fence == self.active

    def receipt(self, operation_id):
        return self.effects.get(operation_id)

    def apply(self, fence, operation_id, decision):
        assert self.revalidate(fence)
        self.calls.append("apply")
        result = Receipt(operation_id, Outcome.UNKNOWN if self.unknown else Outcome.CONFIRMED)
        self.effects[operation_id] = result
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
        key = operation_id(snapshot)
        if key not in self.grants:
            self.reserved += 1
            self.grants[key] = Grant(key, snapshot.task_id, snapshot.revision, "account-a",
                                     self.valid, True, 1000)
        return self.grants[key]

    def begin_invocation(self, grant, operation_id):
        assert self.grants[operation_id] == grant
        if operation_id in self.invocations:
            return self.invocations[operation_id]
        self.invocations[operation_id] = Invocation(InvocationState.UNCERTAIN)
        return Invocation(InvocationState.NEW)

    def settle(self, grant, *, outcome, result=None):
        self.settlements.append(outcome)
        if outcome is Outcome.CONFIRMED:
            self.invocations[grant.reservation_id] = Invocation(InvocationState.SETTLED, result)
        return True


class Model:
    def __init__(self, decision):
        self.decision = decision
        self.calls = 0

    def decide(self, snapshot, grant):
        self.calls += 1
        return ModelResult(self.decision, "provider-usage-receipt", 10)


class Tests(unittest.TestCase):
    def setUp(self):
        self.event = Wake("event-1", "TASK-EXAMPLE")

    def test_existing_merge_is_verification_not_new_dispatch(self):
        a = Authority(ready(merged=True))
        result = Coordinator(a, "dot").handle(self.event)
        self.assertEqual(result.decision.action, Action.VERIFY)
        self.assertEqual(a.calls, [])

    def test_lost_wake_duplicate_recovery(self):
        a = Authority(ready(merged=True))
        c = Coordinator(a, "penny", advisory_only=False)
        self.assertEqual(c.handle(self.event).receipt.outcome, Outcome.CONFIRMED)
        self.assertEqual(c.handle(Wake("replayed", self.event.task_id)).receipt.outcome, Outcome.CONFIRMED)
        self.assertEqual(a.calls.count("apply"), 1)

    def test_uncertain_delivery_does_not_redispatch_or_release(self):
        a = Authority(ready(merged=True))
        a.unknown = True
        c = Coordinator(a, "dot", advisory_only=False)
        self.assertEqual(c.handle(self.event).receipt.outcome, Outcome.UNKNOWN)
        self.assertIsNotNone(a.active)
        self.assertEqual(Coordinator(a, "penny", advisory_only=False).handle(self.event).decision.action, Action.WAIT)
        self.assertEqual(a.calls.count("apply"), 1)

    def test_advisory_cannot_claim_or_infer(self):
        a, b = Authority(ready()), Budget()
        m = Model(Decision(Action.DISPATCH, "eligible", "agent-a"))
        Coordinator(a, "dot", budget=b, model=m).handle(self.event)
        self.assertEqual((a.calls, b.reserved, m.calls), ([], 0, 0))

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
        a.acquire("TASK-EXAMPLE", "revision-1", "dot")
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
                a.snapshot = replace(snapshot, revision="revision-2")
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
        self.assertNotIn("apply", a.calls)

    def test_invocation_intent_survives_fence_loss_before_settlement(self):
        a, b = Authority(ready()), Budget()
        grant = b.reserve(a.snapshot)
        self.assertIs(b.begin_invocation(grant, operation_id(a.snapshot)).state, InvocationState.NEW)
        m = Model(Decision(Action.DISPATCH, "eligible", "agent-a"))
        r = Coordinator(a, "dot", budget=b, model=m, advisory_only=False).handle(self.event)
        self.assertEqual(r.decision.action, Action.WAIT)
        self.assertEqual(m.calls, 0)
        self.assertNotIn("apply", a.calls)
        self.assertIsNotNone(a.active)

    def test_settled_model_result_is_recovered_without_second_call(self):
        a, b = Authority(ready()), Budget()
        grant = b.reserve(a.snapshot)
        b.begin_invocation(grant, operation_id(a.snapshot))
        b.settle(grant, outcome=Outcome.CONFIRMED, result=ModelResult(
            Decision(Action.DISPATCH, "eligible", "agent-a"), "receipt", 10))
        m = Model(Decision(Action.DISPATCH, "alternative", "agent-a"))
        r = Coordinator(a, "dot", budget=b, model=m, advisory_only=False).handle(self.event)
        self.assertEqual(r.receipt.outcome, Outcome.CONFIRMED)
        self.assertEqual((m.calls, b.reserved, a.calls.count("apply")), (0, 1, 1))

    def test_bad_provider_usage_receipt_retains_fence(self):
        a, b = Authority(ready()), Budget()
        class Invalid(Model):
            def decide(self, snapshot, grant):
                return ModelResult(self.decision, "", 1001)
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
