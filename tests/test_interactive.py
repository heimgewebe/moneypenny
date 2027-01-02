import json
from hashlib import sha256
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, MagicMock, patch
from contextlib import nullcontext

from moneypenny import interactive as i
from moneypenny.bureau import Observation


class Interaction(unittest.TestCase):
    def setUp(self):
        self.choice = (dict(route_id="approved", model="codex", quota_pools=["openai-agentic"]), "account")
        self.pin = i._route_pin(self.choice)
        self.agent = Mock()
        self.agent.operator._redact.side_effect = lambda value: value
        provider = patch.dict(sys.modules, grabowski_agent_competition=self.agent)
        provider.start()
        self.addCleanup(provider.stop)
        self.raw = dict(repo="example", files=["docs/intro.md"],
                        tasks=[["A-1", 3, "a"*64, 10], ["B-1", 2, "b"*64, 1]])
        self.scope = i.Scope.parse(json.dumps(self.raw))
        self.g, self.second = self.scope.grants
        self.n = n = MagicMock()
        n.current_followup_baseline.return_value = None
        from types import SimpleNamespace
        n.reg.resources = {"repo.example": SimpleNamespace(
            id="repo.example", path=str(self.scope.root),
            grabowski_key="repo:" + str(self.scope.root), github_slug="heimgewebe/example")}
        n.reader.active_runs.return_value = []
        self.rows = [dict(task_id=g.task, eligible=True, effective_state="ready",
                          claim_reasons=[], claim_resources=["repo.example"])
                     for g in (self.g, self.second)]
        n.operational_frontier.return_value = self.rows
        self.spec = dict(title="Read the contract", goal="Fix the example", acceptance=[dict(assertion="works")],
                         claims=[dict(resource="repo.example", mode="write", isolation="worktree")],
                         execution=dict(mode="interactive-agent", policy="autonomous",
                                        working_repository=str(self.scope.root),
                                        grabowski_resources=["repo:"+str(self.scope.root)]),
                         required_capabilities=["git"])
        n.spec.return_value = self.spec
        n.contract.return_value = ("h", ["repo:"+str(self.scope.root)], ["git"], True)
        self.obs = Observation("A-1", "ok", "f"*64, 3, "a"*64, "ready", None, None, None, 10)
        n.observe.return_value = self.obs

    def test_current_followup_uses_native_plan_not_stale_local_main(self):
        self.n.current_followup_baseline.return_value = "b"*40
        with patch.object(i, "_origin", return_value="git@github.com:heimgewebe/example.git"), \
                patch.object(i, "_source", side_effect=AssertionError("legacy read must not run")):
            self.assertEqual(i._source_for_task(self.n, self.scope, self.spec), ("b"*40, True))
        with patch.object(i, "_origin", return_value=None), \
                patch.object(i, "_source", side_effect=AssertionError("must fail closed")):
            self.assertEqual(i._source_for_task(self.n, self.scope, self.spec), (None, False))

    def test_native_current_followup_plan_is_read_only_and_exact(self):
        from moneypenny.native import Native
        from types import SimpleNamespace
        n = MagicMock()
        task = SimpleNamespace(id="A-1", execution={"working_repository": "/home/alex/repos/example"})
        n.v2._task_from_authoritative_spec.return_value = task
        n.v2._initial_task_source.return_value = "operator-intake-authorized-proposal"
        n.v2._uses_current_followup_baseline.return_value = True
        plan = {"allowed": True, "source": {"remote": "origin", "ref": "refs/heads/main",
                    "commit_sha": "b"*40}, "repo": {"path": task.execution["working_repository"]}}
        n.v2._current_followup_baseline_plan.return_value = plan
        self.assertEqual(Native.current_followup_baseline(n, self.spec), "b"*40)
        n.v2._current_followup_baseline_plan.assert_called_once_with(
            n.reg, n.reader, task, runtime_identity=n._runtime.bureau_runtime_identity.return_value)
        n.pickup.assert_not_called()
        n._effect.assert_not_called()
        with patch.dict(plan["repo"], {"path": "/foreign"}), self.assertRaises(ValueError):
            Native.current_followup_baseline(n, self.spec)
        n.v2._uses_current_followup_baseline.return_value = False
        n.v2._current_followup_baseline_plan.reset_mock()
        self.assertIsNone(Native.current_followup_baseline(n, self.spec))
        n.v2._current_followup_baseline_plan.assert_not_called()

    def test_exact_snapshot_and_foreign_work(self):
        self.assertEqual(i._select(self.n, self.scope), (self.g, None))
        self.n.operational_frontier.assert_called_once_with("example", i.CAPS)
        req = i._request(self.scope, self.g, self.obs, "b"*40, self.choice)
        self.assertEqual(req["expected_claim"], dict(expected_task_revision=3, attempt=10,
                         expected_task_state="ready", expected_task_spec_sha256="a"*64))
        self.assertEqual(req["kind"], "interactive-agent")
        self.assertTrue(req["create_workspace"])
        for extra in (dict(eligible=False), dict(claim_reasons=["dependency"]),
                      dict(claim_resources=["repo.unrelated"])):
            with patch.dict(self.rows[0], extra):
                self.assertEqual(i._select(self.n, self.scope), (None, None))
        for extra in (dict(spec_revision=4), dict(spec_sha256="c"*64), dict(active_run_id="other"),
                      dict(status_state="verified"), dict(next_claim_attempt=11)):
            self.n.observe.return_value = Observation(**dict(vars(self.obs), **extra))
            self.assertEqual(i._select(self.n, self.scope), (None, None))
        self.n.pickup.assert_not_called()

    def test_no_pickup_with_partial_bureau_upgrade_or_foreign_resource(self):
        with patch.dict(sys.modules, grabowski_agent_competition=self.agent), \
                patch.object(i.c, "_planner_contract", create=True), \
                patch.object(i.review, "_grok_account", create=True), \
                patch.object(i, "_admission") as admission:
            self.n.contract.side_effect = [ValueError("old dispatcher"),
                ("h", ["repo:foreign"], ["git"], True),
                ("h", ["repo:"+str(self.scope.root)], ["foreign"], True),
                ("h", ["repo:"+str(self.scope.root)], ["git"], False)]
            for _ in range(4):
                self.assertEqual(i.cycle(self.n,self.scope)["action"], "RECONCILE")
            admission.assert_not_called()
            self.n.pickup.assert_not_called()

    def test_operator_scope(self):
        for extra in (dict(files=["../README.md"]), dict(repo="../repo"), dict(tasks=self.raw["tasks"]*2),
                      dict(tasks=[]), dict(provider="model")):
            with self.assertRaises(ValueError):
                i.Scope.parse(json.dumps(dict(self.raw, **extra)))
        for extra in (dict(policy="review-before-effect"), dict(argv=["true"]),
                      dict(mode="manual"), dict(grabowski_resources=["host:heim-pc"])):
            with patch.dict(self.spec["execution"], extra):
                self.assertFalse(self.scope.permits(self.spec))

    def test_recover_before_new_work(self):
        row = dict(task_id="A-1", worker_id=i.WORKER, attempt=10, run_id="run")
        self.n.reader.active_runs.return_value = [row]
        with patch.object(i, "_binding", return_value="bound"), patch.object(i, "_stage") as stage:
            i.cycle(self.n, self.scope)
            stage.assert_called_once_with(self.n, self.scope, self.g, "bound")
        self.n.operational_frontier.assert_not_called()
        self.n.pickup.assert_not_called()
        self.n.reader.active_runs.return_value = [row, row]
        with self.assertRaises(ValueError):
            i._select(self.n, self.scope)

    def test_unexportable_prompt_skipped_before_pickup(self):
        prefix = i._prompt(dict(self.spec, goal=""), False)
        limit = 16_000 - len(prefix.encode())
        self.spec["goal"] = "a" * limit
        self.assertTrue(i._exportable(self.spec))
        self.spec["goal"] = "ö" + "a" * (limit - 1)
        self.assertEqual(len(i._prompt(self.spec, False)), 16_000)
        self.assertEqual(i.cycle(self.n, self.scope)["action"], "WAIT")
        self.spec["goal"] = "private"
        self.agent.operator._redact.side_effect = lambda raw: raw.replace("private", "removed")
        self.assertEqual(i.cycle(self.n, self.scope)["action"], "WAIT")
        self.n.pickup.assert_not_called()
        self.agent.grabowski_agent_competition_start.assert_not_called()

        def observation(task):
            grant = self.g if task == self.g.task else self.second
            return Observation(**dict(vars(self.obs), task_id=task, spec_revision=grant.revision,
                                      spec_sha256=grant.digest, next_claim_attempt=grant.attempt))

        self.n.observe.side_effect = observation
        self.n.spec.side_effect = lambda grant, historical: (
            self.spec if grant == self.g else dict(self.spec, goal="safe"))
        self.assertEqual(i._select(self.n, self.scope), (self.second, None))

    def test_contrast_account_change_before_submit(self):
        bound = (dict(run_id="rid", coordination=dict(run=dict(envelope_sha256="c"*64))),
                 self.spec, Path("/repo"), "d"*40, self.pin)
        contract = {"route_id":"approved", "quota_pools":["grok-com"]}
        self.agent._competition_dir.return_value.lstat.side_effect = FileNotFoundError
        with patch.object(i, "_generation"), patch.object(i, "_admission", side_effect=[(contract,"old"), (contract,"new")]), \
                patch.object(i.review, "_reserved_review", side_effect=lambda p,r,f,s,wait: (f(),s())):
            with self.assertRaisesRegex(ValueError, "provider admission changed"):
                i._stage(self.n, self.scope, self.g, bound, dict(receipt="a"*64, proposal="diff"))
        self.agent.grabowski_agent_competition_start.assert_not_called()

    def test_out_of_namespace_or_stale_main_never_consumes_claim(self):
        for origin, current in (("git@github.com:alexdermohr/example.git", "b"*40),
                                ("git@github.com:heimgewebe/example.git", "c"*40)):
            self.n.v2._git.side_effect = lambda repo, *argv: Mock(
                stdout=origin if argv[0] == "remote" else "b"*40)
            with self.subTest(origin=origin), patch("subprocess.run", return_value=Mock(
                    stdout=current+"\\trefs/heads/main\\n",returncode=0)):
                with patch.dict(sys.modules, grabowski_agent_competition=self.agent), \
                        patch.object(i.c, "_planner_contract", create=True), \
                        patch.object(i.review, "_grok_account", create=True), \
                        patch.object(i, "_admission", return_value=self.choice), \
                        patch.object(i, "_binding"), patch.object(i, "_stage", return_value={"action":"RECONCILE"}):
                    result = i.cycle(self.n, self.scope)
                    self.assertEqual(result, dict(action="WAIT", reason="unsupported origin or stale local main"))
                    self.n.pickup.assert_not_called()

    def test_lost_pickup_response_reopens_original(self):
        def lost(request):
            self.n.reader.active_runs.return_value = [dict(task_id="A-1", worker_id=i.WORKER,
                                                          attempt=10, run_id="original")]
            raise TimeoutError
        confirm = patch.object(i.c, "_confirm_codex", return_value=True)
        proof = confirm.start()
        self.addCleanup(confirm.stop)
        self.n.pickup.side_effect = lost
        self.n.v2._git.side_effect = lambda repo, *argv: Mock(
            stdout="git@github.com:heimgewebe/example.git" if argv[0] == "remote" else "b"*40)
        lookup = patch("subprocess.run", return_value=Mock(stdout="b"*40+" refs/heads/main"))
        lookup.start()
        self.addCleanup(lookup.stop)
        with patch.dict(sys.modules, grabowski_agent_competition=self.agent), \
                patch.object(i.c, "_planner_contract", create=True), \
                patch.object(i.review, "_grok_account", create=True), \
                patch.object(i, "_admission", return_value=self.choice), \
                patch.object(i, "_binding"), patch.object(i, "_stage", return_value={"action":"RECONCILE"}):
            self.assertEqual(i.cycle(self.n, self.scope)["error"], "TimeoutError")
            self.assertEqual(i.cycle(self.n, self.scope)["action"], "RECONCILE")
            self.n.pickup.assert_called_once()
            proof.assert_called_once_with(self.choice)

    def test_wait_reports_only_delegated_rejection_categories(self):
        self.rows[0].update(eligible=False, claim_reasons=["private reason"])
        self.n.observe.return_value = Observation(**dict(vars(self.obs), task_id="B-1",
            spec_revision=2, spec_sha256="b"*64, next_claim_attempt=2))
        wait = i.cycle(self.n, self.scope)
        self.assertEqual(wait["action"], "WAIT")
        self.assertEqual(wait["blocked"], {"bureau_ineligible": 1, "attempt_changed": 1})
        self.assertNotIn("private reason", json.dumps(wait))
        self.n.pickup.assert_not_called()

    def test_review_orphan_only_immediate_exact_predecessor(self):
        scope = i.Scope.parse(json.dumps(dict(self.raw, policy="review-before-effect")))
        self.rows[0]["claim_eligible_with_approval"] = True
        rid = "BUR-RUN-20261231T121212Z-abcdef1234"
        cursor = self.n.reader.connect.return_value.__enter__.return_value.execute.return_value
        cursor.fetchall.return_value = [(rid,)]
        for change in (dict(next_claim_attempt=12), dict(next_claim_attempt=11, spec_revision=5),
                       dict(next_claim_attempt=11, spec_sha256="f"*64), dict(next_claim_attempt=True)):
            self.n.observe.return_value = Observation(**dict(vars(self.obs), **change))
            self.assertEqual(i._select(self.n, scope), (None, None))
        self.n.observe.return_value = Observation(**dict(vars(self.obs), next_claim_attempt=11))
        for rows in ([], [(rid,), (rid,)], [("",)]):
            cursor.fetchall.return_value = rows
            self.assertEqual(i._select(self.n, scope), (None, None))
        cursor.fetchall.return_value = [(rid,)]
        self.assertEqual(i._select(self.n, scope), (self.g, rid))
        self.n.pickup.assert_not_called()

    def test_historical_review_never_starts_missing_provider(self):
        bound = (dict(run_id="r", coordination=dict(run=dict(envelope_sha256="e"))),
                 self.spec, Path("/repo"), "b"*40, self.pin)
        self.agent._competition_dir.return_value.lstat.side_effect = FileNotFoundError
        with patch.object(i, "_admission") as admission:
            for prior in (None, dict(receipt="r", proposal="text")):
                result = i._stage(self.n, self.scope, self.g, bound, prior, observe_only=True)
                self.assertEqual(result["action"], "RECONCILE")
            admission.assert_not_called()
        self.agent.grabowski_agent_competition_start.assert_not_called()

    def test_orphan_recovery_loads_registry_before_origin(self):
        scope = i.Scope.parse(json.dumps(dict(self.raw, policy="review-before-effect")))
        self.spec["execution"].update(policy="review-before-effect",
            approval=dict(action_class="repository_mutation", required_level="operator"))
        rid = "BUR-RUN-20261231T121212Z-abcdef1234"
        path = Path("/repo")
        run = dict(run_id=rid, state="orphaned", task_id=self.g.task, task_sha256="h",
                   worker_id=i.WORKER, attempt=10, reservations=[], workspace_path=str(path))
        st = dict(run_id=rid, coordination=dict(run=run, status="coordinated",
                    lease=dict(status="terminal-released-or-expired")),
                  execution_binding=dict(external_binding=dict(present=False)))
        bound = (st, self.spec, path, "b"*40, self.pin)
        registered = self.n.reg
        del self.n.reg  # A fresh Native has no registry until contract().
        def contract(spec, *, observe_only=False):
            self.n.reg = registered
            return ("h", ["repo:"+str(scope.root)], ["git"], True)
        self.n.contract.side_effect = contract
        self.n.v2._git.return_value.stdout = "git@github.com:heimgewebe/example.git"
        with (patch.object(i, "_binding", return_value=bound),
              patch.object(i, "_stage", return_value=dict(action="RECONCILE")) as stage):
            self.assertEqual(i._recover_review(self.n, scope, self.g, rid)["action"], "RECONCILE")
            stage.assert_called_once_with(self.n, scope, self.g, bound, observe_only=True)
            self.n.v2._git.assert_called_once_with(scope.root, "remote", "get-url", "--all", "origin")
            self.n.v2._git.return_value.stdout = "git@github.com:foreign/example.git"
            with self.assertRaisesRegex(ValueError, "unverified orphan"):
                i._recover_review(self.n, scope, self.g, rid)
            stage.assert_called_once()
        self.n.p.resume_interactive_orphan.assert_not_called()
        self.n.pickup.assert_not_called()

    def test_lost_orphan_response_never_reissues_claim_or_model(self):
        scope = i.Scope.parse(json.dumps(dict(self.raw, policy="review-before-effect")))
        self.rows[0]["claim_eligible_with_approval"] = True
        self.n.observe.return_value = Observation(**dict(vars(self.obs), next_claim_attempt=11))
        rid = "BUR-RUN-20261231T121212Z-abcdef1234"
        cursor = self.n.reader.connect.return_value.__enter__.return_value.execute.return_value
        cursor.fetchall.return_value = [(rid,)]
        path = Path("/repo")
        run = dict(run_id=rid, state="orphaned", task_id=self.g.task, task_sha256="h",
                   worker_id=i.WORKER, attempt=10, reservations=[], workspace_path=str(path),
                   envelope_sha256="d"*64)
        self.n.reader.run.return_value = run
        st = dict(run_id=rid, coordination_sha256="c"*64,
                  coordination=dict(run=run, status="coordinated",
                                    lease=dict(status="terminal-released-or-expired")),
                  execution_binding=dict(external_binding=dict(present=False)))
        bound = (st, self.spec, path, "b"*40, self.pin)
        result = dict(action="WAIT", stage="contrast", state="provider_failed",
                      source_receipt="e"*64, packet_sha256="f"*64)
        self.n.p.resume_interactive_orphan.side_effect = TimeoutError
        with (patch.object(i, "_binding", return_value=bound) as bind,
              patch.object(i, "_authority", return_value="h"),
              patch.object(i, "_origin", return_value="bound"),
              patch.object(i, "_stage", return_value=result) as stage):
            self.assertEqual(i.cycle(self.n, scope)["action"], "RECONCILE")
            stage.assert_called_once_with(self.n, scope, self.g, bound, observe_only=True)
            req = self.n.p.resume_interactive_orphan.call_args.args[0]
            self.assertEqual(req["expected_claim"]["attempt"], 10)
            self.n.reader.active_runs.return_value = [dict(run, state="assigned")]
            self.n.reader.run.return_value = dict(run, state="assigned")
            bind.side_effect = i.ChangedEnvelope
            self.assertEqual(i.cycle(self.n, scope)["action"], "RECONCILE")
            self.n.p.resume_interactive_orphan.assert_called_once()
            stage.assert_called_once()
            self.n.p.resume_interactive_orphan.side_effect = None
            self.n.p.grabowski_bureau_pickup_status.return_value = dict(
                run_id=rid, execution_binding=dict(actively_bound=True),
                coordination=dict(lease=dict(status="active-bound"),
                                  run=dict(run, state="assigned", envelope_sha256="b"*64)))
            bind.side_effect = None
            with patch.object(i, "_generation") as validate:
                recovered = i._recover_review(self.n, scope, self.g, rid)
                validate.assert_called_once()
                self.assertEqual(recovered["recovery"], "same_run")
                self.assertEqual(recovered["action"], "WAIT")
                self.assertEqual(recovered["current_envelope"], "b"*64)
            stage.return_value = dict(action="RECONCILE")
            self.n.p.resume_interactive_orphan.reset_mock()
            i._recover_review(self.n, scope, self.g, rid)
            self.n.p.resume_interactive_orphan.assert_not_called()
        self.n.pickup.assert_not_called()
        self.agent.grabowski_agent_competition_start.assert_not_called()

    def _confirmed_successor(self):
        scope = i.Scope.parse(json.dumps(dict(self.raw, policy="review-before-effect")))
        rid = "BUR-RUN-20261231T121212Z-abcdef1234"
        prior, current = "a"*64, "b"*64
        path = Path.home() / "repos/.bureau-worktrees" / rid
        head = "c"*40
        source = f"{scope.source(self.g)} {head} {self.pin}"
        approval = dict(approved=True, level="operator", reviewer=i.WORKER, reference=rid,
                        task_id=self.g.task, source=source)
        original = dict(intent_sha256="1"*64, operator_approval=approval,
                        required_resource_keys=["repo:"+str(scope.root)],
                        workspace=dict(workspace_path=str(path), repository=str(scope.root),
                                       baseline_commit=head))
        link = dict(run_id=rid, same_scope=True, added_resource_keys=[], workspace_head=head,
                    previous_envelope_sha256=prior, previous_intent_sha256="1"*64,
                    previous_spec_sha256=self.g.digest, task_spec_sha256=self.g.digest,
                    task_revision=self.g.revision)
        intent = dict(original, intent_sha256="2"*64, operator_approval=dict(approval, orphan_scope_amendment=link))
        run = dict(worker_id=i.WORKER, run_id=rid, task_id=self.g.task, attempt=self.g.attempt,
                   envelope_sha256=current, workspace_path=str(path), workspace_branch="w", task_sha256="h",
                   state="assigned", external_system=None, external_id=None, error=None)
        request = dict(task_id=self.g.task, worker_id=i.WORKER, approval_source=source,
                       registry_root="/old", registry_binding_sha256="3"*64, coordination_root=str(self.n.root))
        status = dict(request, run_id=rid, journal_available=True, root_binding_source="journal-bound",
                      coordination=dict(run=run, claim_intent_sha256=intent["intent_sha256"]))
        self.n.reader.run.return_value = run
        self.n.reader.active_runs.return_value = [run]
        self.n.binding = {"identity": {"binding_sha256": "4"*64}}
        self.n.v2._claim_bound_envelope.return_value = dict(claim_intent=intent, task_sha256="h", task_id=self.g.task)
        self.n.v2._task_from_authoritative_spec.return_value.sha256 = "h"
        api = self.n.p
        api.grabowski_bureau_pickup_status.return_value = status
        api._run_directory.return_value = Path("/journal")
        api._read_bound_json.side_effect = lambda path, label: {
            "request": request, "commit-result": {"envelope": {"claim_intent": original}}}[label]
        api._sha256.return_value = prior
        identity = dict(attempt=self.g.attempt, envelope_sha256=current)
        api._journal_run_identity.return_value = identity
        self.spec["execution"]["policy"] = scope.policy
        self.spec["execution"]["approval"] = dict(action_class="repository_mutation", required_level="operator")
        return scope, status, intent, request, identity, original

    def test_confirmed_same_scope_is_observation_only(self):
        scope, status, intent, request, identity, _ = self._confirmed_successor()
        approval = intent["operator_approval"]
        link = approval["orphan_scope_amendment"]
        prior, current = link["previous_envelope_sha256"], identity["envelope_sha256"]
        path = Path(intent["workspace"]["workspace_path"])
        head, api = link["workspace_head"], self.n.p
        result = dict(stage="contrast", action="WAIT", state="provider_failed",
                      packet_sha256="5"*64, source_receipt="6"*64)
        with (patch.object(i, "_stage", return_value=result) as stage,
              patch.object(i, "_delivery_binding", return_value="waiting") as repair, patch.object(i, "_admission") as admission):
            answer = i.cycle(self.n, scope)
            self.assertEqual(answer, dict(result, original_envelope=prior, current_envelope=current,
                                          review_lease="waiting"))
            api.grabowski_bureau_pickup_status.assert_called_once_with(status["coordination"]["run"]["run_id"])
            self.n.contract.assert_called_once_with(self.spec, observe_only=True)
            stage.assert_called_once_with(self.n, scope, self.g, (status, self.spec, path, head, self.pin),
                                          observe_only=True, prior_envelope=prior)
            repair.assert_called_once_with(self.n, scope, self.g, (status, self.spec, path, head, self.pin),
                                           prior_envelope=prior)
            api._read_journal_registry_binding.assert_called_once_with(
                Path("/journal"), "/old", expected_sha256="3"*64)
            stage.return_value = {"action": "RECONCILE"}
            self.assertEqual(i.cycle(self.n, scope)["action"], "RECONCILE")
            repair.assert_called_once()
            stage.reset_mock()
            for item, key, wrong in (
                (link, "previous_envelope_sha256", "9"*64), (link, "previous_spec_sha256", "9"*64),
                (link, "same_scope", False), (link, "added_resource_keys", ["repo:other"]),
                (request, "registry_binding_sha256", "4"*64), (request, "registry_root", "/other"),
                (identity, "envelope_sha256", prior), (identity, "attempt", 11),
                (approval, "source", "different"), (link, "workspace_head", "d"*40),
            ):
                with self.subTest(key=key), patch.dict(item, {key: wrong}):
                    self.assertEqual(i.cycle(self.n, scope)["action"], "RECONCILE")
            api._read_journal_registry_binding.side_effect = ValueError("inventory drift")
            self.assertEqual(i.cycle(self.n, scope)["action"], "RECONCILE")
            stage.assert_not_called()
            admission.assert_not_called()
            self.n.pickup.assert_not_called()
            api.resume_interactive_orphan.assert_not_called()

    def test_terminal_review_wait_never_repairs_even_after_repeated_expiry(self):
        from copy import deepcopy
        from tempfile import TemporaryDirectory

        class Missing(Exception):
            code = "existing-assignment-lease-repair-heartbeat-readback-missing"

        scope, st, intent, request, identity, old = self._confirmed_successor()
        api = self.n.p
        rid, co = st["run_id"], st["coordination"]
        key, = intent["required_resource_keys"]
        owner = "bureau-run:" + rid
        before = dict(owner_id=owner, resource_key=key, expires_at_unix=1)
        expired, live = dict(before, expires_at_unix=2), dict(before, expires_at_unix=int(i.time.time())+120)
        st.update(coordination_sha256="7"*64, execution_binding=dict(
            actively_bound=True, external_binding=dict(present=False)))
        co.update(status="coordinated", blocking=True, stored_lease_binding=dict(lease_snapshots=[before]),
                  lease=dict(status="active-binding-drift", error=dict(
                      code="lease-expired", details=dict(resource_key=key, expires_at_unix=2))))
        co["run"]["reservations"] = ["held"]
        intent["run_id"] = old["run_id"] = rid
        request["expected_claim"] = i._request(scope, self.g, self.obs, "c"*40, self.choice)["expected_claim"]
        original = dict(claim_intent_sha256=old["intent_sha256"])
        acquisition = dict(claim_intent_sha256=intent["intent_sha256"])
        api._scope_document.side_effect = lambda path, label: {"intent": intent, "acquisition": acquisition}[label]
        api._lease_snapshot.side_effect = lambda v: v
        api.resources.inspect_resource.return_value = expired
        api.BureauPickupError = Missing
        api._lease_repair_receipt_sha256.side_effect = lambda r: i._digest(
            {k: v for k, v in r.items() if k != "receipt_sha256"})
        prior = intent["operator_approval"]["orphan_scope_amendment"]["previous_envelope_sha256"]
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        api._run_directory.return_value = root
        files = {"request": request, "commit-result": {"envelope": {"claim_intent": old}},
                 "acquisition": original}
        api._read_bound_json.side_effect = lambda path, label: files[label]

        def record(envelope, snapshot, source):
            r = dict(envelope_sha256=envelope, lease_generation=[snapshot], run_id=rid,
                     claim_intent_sha256=source["intent_sha256"])
            r["receipt_sha256"] = api._lease_repair_receipt_sha256(r)
            name = "lease-repair-obligation-" + r["receipt_sha256"]
            (root / (name + ".json")).touch()
            files[name] = r
            return r

        def validate(name, kind, r, path, source, req, acq):
            self.assertEqual((path, req, r["run_id"]), (root, request, rid))
            self.assertEqual(r["receipt_sha256"], api._lease_repair_receipt_sha256(r))
            self.assertEqual(r["claim_intent_sha256"], source["intent_sha256"])
            self.assertEqual(r["claim_intent_sha256"], acq["claim_intent_sha256"])
            self.assertEqual(r["envelope_sha256"], prior if source == old else identity["envelope_sha256"])
            return r, {}, {}

        api._validate_existing_assignment_lease_repair_receipt.side_effect = validate
        files["lease-rebind"] = record(prior, before, old)
        files["lease-reacquire"] = record(identity["envelope_sha256"], expired, intent)
        bound, predecessor = i._binding(self.n, scope, self.g, rid, prior_only=True)
        self.assertEqual(predecessor, prior)
        fresh = deepcopy(st)
        fresh["coordination"]["blocking"] = False
        fresh["coordination"]["lease"] = dict(status="active-bound", binding=dict(
            owner_id=owner, resource_keys=[key], task_id=self.g.task, lease_snapshots=[live]))
        projection = dict(status="valid-bound-activity")
        fresh["coordination"]["run"]["heartbeat_projection"] = projection
        self.n.observe.return_value = Mock(status="ok", task_id=self.g.task, active_run_id=rid, external_state=None)
        repair = api._repair_existing_assignment_lease_binding

        api._lease_repair_activity_id.side_effect = lambda value: "lease-repair:" + value
        projected = dict(status="valid-bound-activity",
                         activity_id="lease-repair:" + files["lease-reacquire"]["receipt_sha256"])
        co["run"]["heartbeat_projection"] = projected
        with patch.object(i, "_origin", return_value=True):
            def deliver(b):
                return i._delivery_binding(self.n, scope, self.g, b, prior_envelope=prior)

            self.assertEqual(deliver(bound), "expired")
            self.assertEqual(deliver(bound), "expired")
            with patch.dict(co, blocking=False):
                with self.assertRaisesRegex(ValueError, "drift"):
                    deliver(bound)
            with patch.dict(co["lease"]["error"]["details"], expires_at_unix=3):
                with self.assertRaisesRegex(ValueError, "drift"):
                    deliver(bound)
            with patch.dict(co["lease"]["error"]["details"], resource_key="repo:other"):
                with self.assertRaisesRegex(ValueError, "drift"):
                    deliver(bound)
            for wrong in (None, dict(expired, owner_id="other"), dict(expired, expires_at_unix=3),
                          dict(expired, resource_key="repo:other")):
                api.resources.inspect_resource.return_value = wrong
                with self.assertRaises(ValueError):
                    deliver(bound)

            # A different owner action may have committed the lease but lost
            # its reply. Only an exact recorded heartbeat proves that generation.
            files["lease-reacquire"] = record(identity["envelope_sha256"], live, intent)
            api.resources.inspect_resource.return_value = live
            api.grabowski_bureau_pickup_status.return_value = fresh
            rebound, _ = i._binding(self.n, scope, self.g, rid, prior_only=True)
            projection["activity_id"] = projected["activity_id"]
            with self.assertRaisesRegex(ValueError, "heartbeat not bound"):
                deliver(rebound)
            projection["activity_id"] = "lease-repair:" + files["lease-reacquire"]["receipt_sha256"]
            self.assertEqual(deliver(rebound), "waiting")
            with self.assertRaisesRegex(ValueError, "short or foreign lease"):
                i._generation(self.n, scope, self.g, rebound)
            execution = fresh["execution_binding"]
            execution.update(actively_bound=False, classification="stale", reason_codes=["heartbeat_stale"])
            self.assertEqual(deliver(rebound), "waiting")
            with self.assertRaisesRegex(ValueError, "inactive delegation"):
                i._generation(self.n, scope, self.g, rebound)
            with patch.dict(execution, reason_codes=["heartbeat_stale", "unknown"]):
                with self.assertRaisesRegex(ValueError, "unverified historical"):
                    deliver(rebound)
            with patch.object(i.time, "time", return_value=live["expires_at_unix"]):
                with self.assertRaisesRegex(ValueError, "drift"):
                    deliver(rebound)
            api._heartbeat_lease_repair.assert_not_called()
            repair.assert_not_called()
            self.n.pickup.assert_not_called()
            api.resume_interactive_orphan.assert_not_called()
            self.agent.grabowski_agent_competition_start.assert_not_called()

    def test_observation_keeps_identity_checks_and_never_opens_mutation_gate(self):
        from moneypenny.native import Native
        n = MagicMock()
        n._verify_coordination.side_effect = ValueError("runtime drift")
        with self.assertRaisesRegex(ValueError, "runtime drift"):
            Native.contract(n, {}, observe_only=True)
        n._effect.assert_not_called()
        n._effect.side_effect = ValueError("audit lost")
        with self.assertRaisesRegex(ValueError, "audit lost"):
            Native.contract(n, {})
        n._effect.assert_called_once_with()

    def test_selects_current_repair_without_discarding_history(self):
        from tempfile import TemporaryDirectory

        api = self.n.p
        prior = "e"*64
        old, current = {"intent": "old"}, {"intent": "current"}
        initial, successor = {"version": 1}, {"version": 2}
        generation = [{"expires_at_unix": 99}]
        api._sha256.return_value = prior
        api._lease_repair_receipt_sha256.side_effect = lambda record: record["id"]
        checked = []

        def validate(name, kind, raw, directory, intent, request, acquisition):
            checked.append((intent, acquisition))
            return raw, {}, {}

        api._validate_existing_assignment_lease_repair_receipt.side_effect = validate
        with TemporaryDirectory() as root:
            directory = Path(root)
            a = dict(id="a"*64, envelope_sha256=prior, lease_generation=[{"expires_at_unix": 1}])
            b = dict(id="b"*64, envelope_sha256="f"*64, lease_generation=generation)
            files = {"commit-result": {"envelope": {"claim_intent": old}}, "acquisition": initial,
                     "lease-reacquire": a, "lease-rebind": b}
            for record in (a, b):
                name = "lease-repair-obligation-" + record["id"]
                files[name] = record
                (directory / (name + ".json")).touch()
            api._read_bound_json.side_effect = lambda path, label: files[label]
            args = api, directory, {}, current, successor, prior, generation
            self.assertEqual(i._successor_obligation(*args)[0], b)
            self.assertIn((old, initial), checked)
            self.assertIn((current, successor), checked)
            for record, changes in ((a, {"lease_generation": generation}),
                                    (b, {"lease_generation": []}), (b, {"id": "c"*64})):
                with patch.dict(record, changes), self.assertRaises(ValueError):
                    i._successor_obligation(*args)
            with patch.dict(files, {"lease-rebind": dict(b, id="c"*64)}), self.assertRaises(ValueError):
                i._successor_obligation(*args)
            api._validate_existing_assignment_lease_repair_receipt.side_effect = ValueError("bad receipt")
            with self.assertRaises(ValueError):
                i._successor_obligation(*args)

    def test_prior_identity_never_allows_submission(self):
        with self.assertRaises(i.ChangedEnvelope):
            i._stage(self.n, self.scope, self.g, None, prior_envelope="7"*64)
        self.agent.grabowski_agent_competition_start.assert_not_called()

    def test_changed_envelope_never_rekeys_a_prior_delivery(self):
        for key in ("orphan_scope_amendment", "active_scope_amendment"):
            rid = "example"
            run = dict(worker_id=i.WORKER, run_id=rid, task_id=self.g.task, attempt=self.g.attempt,
                       envelope_sha256="d"*64, workspace_path="/repo", workspace_branch="w",
                       state="assigned", external_system=None, external_id=None, error=None)
            self.n.reader.active_runs.return_value = [run]
            self.n.reader.run.return_value = run
            self.n.binding = {"identity": {"binding_sha256": "b"}}
            self.n.p.grabowski_bureau_pickup_status.return_value = dict(
                run_id=rid, journal_available=True, root_binding_source="journal-bound",
                registry_binding_sha256="b", coordination_root=str(self.n.root),
                coordination=dict(run=run, claim_intent_sha256="c"))
            approval = dict(approved=True, level="operator", reviewer=i.WORKER,
                            reference=rid, task_id=self.g.task, **{key: {}})
            self.n.v2._claim_bound_envelope.return_value = dict(
                claim_intent=dict(intent_sha256="c", operator_approval=approval))
            with patch.object(i, "_stage") as stage:
                result = i.cycle(self.n, self.scope)
                self.assertEqual(result["action"], "RECONCILE")
                self.assertIn("prior delivery", result["reason"])
                stage.assert_not_called()
            self.n.p.apply_interactive_assignment.assert_not_called()
            self.n.pickup.assert_not_called()

    def test_no_delivery_report_before_start_or_status(self):
        bound = (dict(run_id="rid", coordination=dict(run=dict(envelope_sha256="c"*64))),
                 self.spec, Path("/repo"), "d"*40, self.pin)
        self.agent._competition_dir.return_value.lstat.side_effect = FileNotFoundError
        with patch.object(i, "_admission", return_value=None):
            for previous in (None, dict(receipt="a"*64, proposal="x"*31501)):
                result = i._stage(self.n, self.scope, self.g, bound, previous)
                self.assertEqual(result["action"], "WAIT")
                self.assertNotIn("delivery", result)
        self.agent.grabowski_agent_competition_start.assert_not_called()
        self.agent.grabowski_agent_competition_status.assert_not_called()

    def test_native_start_reply_distinguished_from_readback(self):
        self.n.reg.resources["repo.example"].github_slug = "alexdermohr/example"
        agent = self.agent
        agent._competition_id.return_value = "one"
        agent.tasks.resources.require_bureau_competition_lease.return_value = nullcontext()
        bound = (dict(run_id="rid", coordination=dict(run=dict(task_sha256="h", envelope_sha256="c"*64))),
                 self.spec, Path("/repo"), "d"*40, self.pin)
        status = agent.grabowski_agent_competition_status
        status.return_value = dict(lifecycle_state="provider_running")
        def reply(**args):
            return dict(competition_id="one", request_id=args["request_id"], provider="codex",
                        mode="competitor", route_id="approved", task_id="a"*24,
                        packet_sha256="f"*64, automatic_apply=False, already_started=existing)
        agent.grabowski_agent_competition_start.side_effect = reply
        with patch.object(i, "_binding", return_value=bound), patch.object(i, "_delivery_binding", return_value=bound), \
                patch.object(i, "_generation"), patch.object(i, "_admission", return_value=self.choice), \
                patch.object(i.review, "_reserved_review", side_effect=lambda p,r,f,s,wait: (f(),s())), \
                patch.object(i.c, "_admission_summary", return_value="verified"), \
                patch.object(i.c, "_refused", return_value=False), patch("builtins.print") as emit:
            for existing in (True, False, 0):
                agent._competition_dir.return_value.lstat.side_effect = [FileNotFoundError(), FileNotFoundError(), None]
                emit.reset_mock()
                if type(existing) is not bool:
                    with self.assertRaises(ValueError):
                        i._stage(self.n, self.scope, self.g, bound, initial=(bound[3], self.choice))
                    emit.assert_not_called()
                    continue
                result = i._stage(self.n, self.scope, self.g, bound, initial=(bound[3], self.choice))
                self.assertEqual(result["delivery"], "existing" if existing else "submitted")
                self.assertEqual(agent.tasks.resources.require_bureau_competition_lease.call_args.kwargs["repo"],
                                 "alexdermohr/example")
                event = json.loads(emit.call_args.args[0])
                self.assertIs(event["already_started"], existing)
                self.assertEqual(event["task_id"], "a"*24)
                self.assertEqual(event["packet_sha256"], "f"*64)
                self.assertEqual(event["envelope"], "c"*64)
                self.assertEqual(i._stage(self.n, self.scope, self.g, bound)["delivery"], "status_only")
                emit.assert_called_once()

    def test_response_loss_after_reservation_cannot_resubmit(self):
        agent = Mock()
        agent._competition_id.return_value = "one"
        agent._competition_dir.return_value.lstat.side_effect = [FileNotFoundError(), FileNotFoundError(), None, None]
        agent.operator._redact.side_effect = lambda value: value
        agent.tasks.resources.require_bureau_competition_lease.return_value = nullcontext()
        agent.grabowski_agent_competition_start.side_effect = TimeoutError
        agent.grabowski_agent_competition_status.return_value = dict(lifecycle_state="task_start_outcome_unknown")
        bound = (dict(run_id="rid", coordination=dict(run=dict(task_sha256="h", envelope_sha256="c"*64))),
                 self.spec, Path("/repo"), "d"*40, self.pin)
        with patch.dict(sys.modules, grabowski_agent_competition=agent), \
                patch.object(i, "_binding", return_value=bound), patch.object(i, "_generation"), \
                patch.object(i, "_admission", return_value=self.choice) as admit, \
                patch.object(i.review, "_reserved_review", side_effect=lambda p,r,f,s,wait: (f(),s())), \
                patch.object(i.c, "_admission_summary", create=True, return_value="verified"), \
                patch.object(i.c, "_refused", create=True, return_value=False):
            with patch.object(i.c, "_confirm_codex", return_value=True) as confirm:
                with self.assertRaises(TimeoutError):
                    i._stage(self.n, self.scope, self.g, bound,
                             initial=(bound[3], admit.return_value))
                confirm.assert_not_called()
            for _ in range(2):
                result = i._stage(self.n, self.scope, self.g, bound)
                self.assertEqual(result["action"], "RECONCILE")
                self.assertEqual(result["delivery"], "status_only")
            agent.grabowski_agent_competition_start.assert_called_once()
            self.assertEqual(admit.call_count, 1)

    def test_frozen_workspace_survives_main_advancing(self):
        import time

        path = Path("/workspace")
        root = str(self.scope.root)
        snapshot = dict(owner_id="bureau-run:r", resource_key="repo:"+root,
                        expires_at_unix=int(time.time())+3600)
        run = dict(run_id="r", workspace_path=str(path), state="assigned", reservations=["held"])
        lease = dict(status="active-bound", binding=dict(owner_id="bureau-run:r",
                     resource_keys=["repo:"+root], task_id=self.g.task, lease_snapshots=[snapshot]))
        state = dict(coordination=dict(status="coordinated", blocking=False, run=run, lease=lease),
                     execution_binding=dict(actively_bound=True, external_binding=dict(present=False)))
        self.n.observe.return_value = Observation(**dict(vars(self.obs), active_run_id="r"))
        bound = (state, self.spec, path, "d"*40, self.pin)
        with patch.object(i, "_source", return_value="e"*40) as lookup, patch.object(
                i, "_origin", return_value="git@github.com:heimgewebe/example.git"):
            self.assertEqual(i._generation(self.n, self.scope, self.g, bound), snapshot)
            self.n.workspace.assert_called_once_with(run)
            lookup.assert_not_called()
            # Both proposal and contrast revalidate the active assignment.
            # New frontier revisions cannot replace or strand its frozen task.
            moved = dict(vars(self.obs), active_run_id="r", spec_revision=4, spec_sha256="f"*64)
            self.n.observe.return_value = Observation(**moved)
            self.assertEqual(i._generation(self.n, self.scope, self.g, bound), snapshot)
            for change in (dict(active_run_id=None), dict(active_run_id="other"), dict(status="failed"),
                           dict(task_id="OTHER"), dict(external_state="dispatching")):
                self.n.observe.return_value = Observation(**dict(moved, **change))
                with self.assertRaisesRegex(ValueError, "active assignment"):
                    i._generation(self.n, self.scope, self.g, bound)
            self.n.pickup.assert_not_called()
            self.n.p.apply_interactive_assignment.assert_not_called()

    def test_changed_admission_or_crossed_pickup_cannot_start(self):
        live = (dict(run_id="rid", coordination=dict(run=dict(envelope_sha256="c"*64))),
                self.spec, Path("/repo"), "d"*40, self.pin)
        contract = self.choice[0]
        self.agent._competition_dir.return_value.lstat.side_effect = FileNotFoundError
        with patch.object(i, "_generation"), patch.object(i, "_admission", return_value=(contract, "new")), patch.object(
                i.review, "_reserved_review", side_effect=lambda p,r,f,s,wait: (f(),s())):
            for head, message in (("e"*40, "different pickup baseline"),
                                  ("d"*40, "provider admission changed")):
                with self.assertRaisesRegex(ValueError, message):
                    i._stage(self.n, self.scope, self.g, live, initial=(head, self.choice))
        self.agent.grabowski_agent_competition_start.assert_not_called()

    def test_lost_reply_preserves_original_baseline_and_account(self):
        base = "d"*40
        source = i._request(self.scope, self.g, self.obs, base, self.choice)["approval_source"]
        self.assertNotIn("account", source)
        self.assertIsNone(i._approval_pin(self.scope, self.g, source, "e"*40))
        with self.assertRaises(ValueError):
            i._approval_pin(self.scope, self.g, source, "bad")
        with self.assertRaises(ValueError):
            i._approval_pin(self.scope, self.g, source[:-1], "e"*40)
        with self.assertRaises(ValueError):
            i._approval_pin(self.scope, self.second, source, base)
        pin = i._approval_pin(self.scope, self.g, source, base)
        live = (dict(run_id="rid", coordination=dict(run=dict(envelope_sha256="c"*64))),
                self.spec, Path("/repo"), base, pin)
        self.agent._competition_dir.return_value.lstat.side_effect = FileNotFoundError
        for changed in ((self.choice[0], "other"), (dict(self.choice[0], route_id="other"), "account"),
                        (dict(self.choice[0], model="other"), "account")):
            with patch.object(i, "_admission", return_value=changed), patch.object(
                    i.review, "_reserved_review") as reserve:
                result = i._stage(self.n, self.scope, self.g, live)
                self.assertEqual(result["action"], "WAIT")
                reserve.assert_not_called()
        self.agent.grabowski_agent_competition_start.assert_not_called()

    def test_invalid_live_account_consumes_no_claim(self):
        with patch.object(i, "_source", return_value="b"*40), patch.object(
                i, "_admission", return_value=self.choice), patch.object(
                i.c, "_confirm_codex", return_value=False) as proof:
            self.assertEqual(i.cycle(self.n, self.scope)["action"], "WAIT")
            proof.assert_called_once_with(self.choice)
            self.n.pickup.assert_not_called()

    def test_post_claim_baseline_race_returns_only_the_provably_unstarted_run(self):
        rid = "BUR-RUN-20261230T010000Z-1234567890"
        self.n.reader.active_runs.return_value = [dict(
            task_id=self.g.task, attempt=self.g.attempt, worker_id=i.WORKER, run_id=rid)]
        snaps = [dict(owner_id="bureau-run:"+rid)]
        st = dict(coordination_sha256="b"*64, coordination=dict(
            run=dict(envelope_sha256="c"*64), lease=dict(binding=dict(lease_snapshots=snaps))))
        source = i._request(self.scope, self.g, self.obs, "a"*40, self.choice)["approval_source"]
        pin = i._approval_pin(self.scope, self.g, source, "e"*40)
        frozen = (st, self.spec, Path("/repo"), "e"*40, pin)
        give_back = self.n.p.apply_interactive_assignment
        give_back.return_value = dict(kind="grabowski_bureau_pickup_release", status="released",
                                      run_id=rid, owner_id="bureau-run:"+rid)
        with patch.object(i, "_binding", return_value=frozen), patch.object(i, "_stage") as stage:
            self.assertEqual(i.cycle(self.n, self.scope)["action"], "RETURNED")
            give_back.assert_called_once_with(
                self.n, run_id=rid, worker_id=i.WORKER, attempt=self.g.attempt,
                envelope_sha256="c"*64, expected_coordination_sha256="b"*64,
                expected_leases=snaps, return_without_effects=True)
            stage.assert_not_called()
            self.n.pickup.assert_not_called()
            give_back.side_effect = TimeoutError
            self.assertEqual(i.cycle(self.n, self.scope)["action"], "RECONCILE")
            stage.assert_not_called()
        give_back.reset_mock()
        with patch.object(i, "_binding", side_effect=ValueError("ambiguous")):
            self.assertEqual(i.cycle(self.n, self.scope)["action"], "RECONCILE")
            give_back.assert_not_called()

    def test_receipt_bound_independent_followup(self):
        agent = Mock()
        bound = (dict(run_id="rid", coordination=dict(run=dict(task_sha256="h", envelope_sha256="c"*64))),
                 self.spec, Path("/repo"), "d"*40, self.pin)
        records, packets, receipts = {}, {}, {}
        def lookup(provider, mode, digest, req):
            route = dict(route_id=provider+"-high", model=provider, catalog_sha256="e"*64,
                         route_contract_sha256="f"*64, quota_pools=[provider])
            receipt = dict(schema_version=3, provider_cwd_kind="isolated_provider_workspace",
                           automatic_apply=False, automatic_commit=False,
                           receipt_sha256=("a" if provider=="codex" else "b")*64, candidate=dict(patch="diff"))
            receipts[provider] = receipt
            candidate = dict(competition_id=provider, receipt_sha256=receipt["receipt_sha256"],
                             route_evidence=route, patch_available=True, patch_applies=True,
                             patch_sha256=sha256(b"diff").hexdigest())
            records[provider] = dict(competition_id=provider, request_id=req, provider=provider,
                task_sha256=digest, expected_head="d"*40, repository="/repo", mode=mode,
                task=dict(state="completed", attempt=1, task_id="native"), task_id="native",
                route_contract=route, packet_sha256="f"*64, authority="advisory_only",
                automatic_apply=False, receipt_present=True, candidate_ready=True, candidate=candidate,
                budget_contract=dict(requested_max_usd=0, paid_execution_authorized=False,
                                     cost_basis="catalog-zero-marginal-route"))
            packets[provider] = dict(packet_sha256="f"*64, allowed_paths=["docs/intro.md"],
                primary_summary="verified"+('\n"diff"' if provider=="grok" else ""))
            return provider
        agent._competition_id.side_effect = lookup
        agent._receipt.side_effect = lambda key, manifest: receipts[key]
        agent._validated_manifest.side_effect = records.__getitem__
        agent._validated_packet.side_effect = packets.__getitem__
        agent.grabowski_agent_competition_status.side_effect = records.__getitem__
        with patch.dict(sys.modules, grabowski_agent_competition=agent), patch.object(i,"_contract"), \
                patch.object(i.c, "_admission_summary", create=True, return_value="verified"), \
                patch.object(i.c, "_refused", create=True, return_value=False):
            result = i._stage(self.n,self.scope,self.g,bound)
            self.assertEqual(result["action"], "OPERATOR_REVIEW")
            self.assertEqual(result["source_receipt"], "a"*64)
            self.assertEqual(result["receipt"], "b"*64)
            agent.grabowski_agent_competition_start.assert_not_called()
            for changed in (dict(schema_version=2),dict(provider_cwd_kind="repository"),
                            dict(automatic_apply=True),dict(automatic_commit=True)):
                agent._receipt.side_effect = lambda key, manifest: dict(receipts[key], **changed)
                with self.assertRaises(ValueError):
                    i._stage(self.n,self.scope,self.g,bound)
            agent._receipt.side_effect = lambda key, manifest: receipts[key]
            def terminal(key):
                if key != "grok":
                    return records[key]
                return dict(records[key], lifecycle_state="provider_failed", retry_blocked=True,
                            task=dict(task_id="native", attempt=1, state="failed", resume_policy="never"),
                            candidate_ready=False, receipt_present=False, candidate=None)
            agent.grabowski_agent_competition_status.side_effect = terminal
            for _ in range(3):
                wait = i._stage(self.n, self.scope, self.g, bound)
                self.assertEqual(wait["action"], "WAIT")
                self.assertEqual(wait["source_receipt"], "a"*64)
                self.assertIn("no retry", wait["reason"])
            agent.grabowski_agent_competition_start.assert_not_called()
            self.n.pickup.assert_not_called()
            agent._receipt.side_effect = lambda key, manifest: dict(receipts[key], receipt_sha256="9"*64)
            with self.assertRaises(ValueError):
                i._stage(self.n,self.scope,self.g,bound)

    def test_service_is_the_only_delegating_caller(self):
        import os
        from moneypenny import uptake
        root = Path("/run/user") / str(os.getuid()) / "credentials/moneypenny-uptake.service"
        group = "0::/user.slice/app.slice/moneypenny-uptake.service"
        grant = json.dumps(self.raw)
        info = Mock(st_uid=os.getuid(), st_mode=0o100400, st_size=len(grant))
        with patch.object(uptake, "_require_operator_release"), \
                patch("moneypenny.native.Native", return_value=self.n), \
                patch.dict(os.environ, CREDENTIALS_DIRECTORY=str(root)), \
                patch.object(Path, "resolve", return_value=root), patch.object(Path, "lstat", return_value=info), \
                patch.object(Path, "read_text", side_effect=[group, grant, group, grant]), \
                patch.object(i, "cycle") as cycle:
            with self.assertRaises(ValueError):
                uptake.uptake(Mock(task="B-1"))
            cycle.assert_not_called()
            uptake.uptake(Mock(task="OTHER-1"))
            cycle.assert_called_once_with(self.n, self.scope)

    def test_explicit_review_authority_and_bureau_decision_both_required(self):
        scope = i.Scope.parse(json.dumps(dict(self.raw, policy="review-before-effect")))
        self.assertNotEqual(scope.source(self.g), self.scope.source(self.g))
        with self.assertRaises(ValueError):
            i.Scope.parse(json.dumps(dict(self.raw, policy="break-glass")))
        cfg = self.spec["execution"]
        self.assertFalse(scope.permits(self.spec))
        cfg.update(policy=scope.policy, approval=dict(action_class="repository_mutation",
                                                       required_level="operator"))
        self.assertFalse(self.scope.permits(self.spec))
        self.assertTrue(scope.permits(self.spec))
        for bad in (None, {}, dict(cfg["approval"], required_level="owner"),
                    dict(cfg["approval"], action_class="deployment"), dict(cfg["approval"], approved=True)):
            with patch.dict(cfg, approval=bad):
                self.assertFalse(scope.permits(self.spec))
        self.rows[0].update(eligible=False, claim_reasons=["policy"], claim_eligible_with_approval=False)
        self.assertEqual(i._select(self.n, scope), (None, None))
        self.rows[0].update(claim_eligible_with_approval=True)
        self.assertEqual(i._select(self.n, scope), (self.g, None))
        self.n.operational_frontier.assert_called_with("example", i.CAPS, review_tasks={"A-1", "B-1"})
        cfg.pop("grabowski_resources")
        self.assertTrue(scope.permits(self.spec))
        self.n.contract.return_value = ("h", ["repo:foreign"], ["git"], True)
        with self.assertRaises(ValueError):
            i._authority(self.n, scope, self.spec)
        self.n.pickup.assert_not_called()

    def test_review_wake_waits_for_contrast_then_claims_once(self):
        from moneypenny import uptake
        scope = i.Scope.parse(json.dumps(dict(self.raw, policy="review-before-effect")))
        self.spec["execution"].update(policy=scope.policy, approval=dict(
            action_class="repository_mutation", required_level="operator"))
        for row in self.rows:
            row.update(eligible=False, claim_reasons=["policy"], claim_eligible_with_approval=True)
        self.n.pickup.return_value = dict(kind="grabowski_bureau_pickup", status="claimed",
                                          task_id="A-1", run_id="run")
        with patch.object(uptake, "_require_operator_release"), \
                patch.object(uptake, "_service_grant", return_value=scope), \
                patch("moneypenny.native.Native", return_value=self.n), \
                patch.object(i, "_source", return_value="b"*40), \
                patch.object(i.c, "_confirm_codex", return_value=True), \
                patch.object(i, "_admission", side_effect=[self.choice, None, self.choice, self.choice]), \
                patch.object(i, "_continue", return_value=dict(action="RECONCILE")) as follow:
            self.assertEqual(uptake.uptake()["action"], "WAIT")
            self.n.pickup.assert_not_called()
            self.assertEqual(uptake.uptake()["action"], "RECONCILE")
            self.n.pickup.assert_called_once()
            request = self.n.pickup.call_args.args[0]
            self.assertEqual(request["approval_level"], "operator")
            self.assertEqual(request["task_id"], self.g.task)
            self.assertTrue(request["approval_source"].startswith(scope.source(self.g)+" "))
            self.assertEqual(request["expected_claim"]["expected_task_spec_sha256"], self.g.digest)
            follow.assert_called_once_with(self.n, scope, self.g, "run", initial=("b"*40, self.choice))

    def test_expiry_repairs_only_existing_generation_and_requires_heartbeat(self):
        from copy import deepcopy
        key = "repo:" + str(self.scope.root)
        prior = dict(owner_id="bureau-run:r", resource_key=key, expires_at_unix=1,
                     metadata_sha256="b"*64)
        run = dict(state="assigned", reservations=["held"], workspace_path="/repo",
                   task_sha256="h", envelope_sha256="e"*64)
        co = dict(run=run, status="coordinated", stored_lease_binding=dict(lease_snapshots=[prior]),
                  lease=dict(status="active-binding-drift", error=dict(code="lease-expired")))
        st = dict(run_id="r", coordination=co, coordination_sha256="c"*64, registry_root="/r",
                  registry_binding_sha256="a"*64, coordination_root="/s",
                  execution_binding=dict(external_binding=dict(present=False)))
        bound = (st, self.spec, Path("/repo"), "d"*40, self.pin)
        request = i._request(self.scope, self.g, self.obs, "d"*40, self.choice)
        for k in ("registry_root", "registry_binding_sha256", "coordination_root"):
            request[k] = st[k]
        intent = dict(run_id="r", required_resource_keys=[key],
                      operator_approval=dict(source=request["approval_source"]))
        api = self.n.p
        api._run_directory.return_value = Path("/journal")
        api._read_bound_json.side_effect = lambda path, label: {
            "request": request, "intent": intent, "acquisition": {}}[label]
        intent["intent_sha256"] = co["claim_intent_sha256"] = "7"*64
        api._scope_document.side_effect = lambda path, label: {
            "intent": intent, "acquisition": dict(claim_intent_sha256="7"*64)}[label]
        api._lease_snapshot.side_effect = lambda v: v
        api.resources.inspect_resource.return_value = prior
        api.grabowski_bureau_pickup_status.return_value = st
        repair = api._repair_existing_assignment_lease_binding
        fresh = deepcopy(bound)
        fresh[0]["coordination"]["run"]["heartbeat_projection"] = dict(status="valid-bound-activity")
        fresh[0]["coordination"]["lease"] = dict(status="active-bound")
        with patch.object(i, "_binding", return_value=fresh), patch.object(i, "_generation") as check:
            self.assertIs(i._delivery_binding(self.n, self.scope, self.g, bound), fresh)
            repair.assert_called_once()
            check.assert_called_once_with(self.n, self.scope, self.g, fresh)
            self.n.pickup.assert_not_called()
            check.reset_mock()
            fresh[0]["coordination"]["run"]["heartbeat_projection"]["status"] = "unknown"
            with self.assertRaisesRegex(ValueError, "unverified recovery"):
                i._delivery_binding(self.n, self.scope, self.g, bound)
            repair.reset_mock()
            fresh[0]["coordination"]["run"]["heartbeat_projection"]["status"] = "valid-bound-activity"
            digest = "f"*64
            projection = dict(status="valid-bound-activity", activity_id="lease-repair:"+digest)
            run["heartbeat_projection"] = projection
            successor = dict(prior, expires_at_unix=2)
            receipt = dict(receipt_sha256=digest, lease_generation=[successor])
            api.resources.inspect_resource.return_value = successor
            import tempfile
            directory = tempfile.TemporaryDirectory()
            self.addCleanup(directory.cleanup)
            journal = Path(directory.name)
            api._run_directory.return_value = journal
            def obligation(data):
                (journal / ("lease-repair-obligation-"+data["receipt_sha256"]+".json")).write_text(json.dumps(data))
            obligation(receipt)
            api._read_bound_json.side_effect = lambda path, label: request if label == "request" else json.loads(path.read_text())
            api._validate_existing_assignment_lease_repair_receipt.side_effect = lambda name, kind, r, *args: (r, {}, {})
            for last in (digest, "0"*64):
                # The latter wake lost the prior heartbeat before a second expiry.
                projection["activity_id"] = "lease-repair:"+last
                i._delivery_binding(self.n, self.scope, self.g, bound)
                repair.assert_called_once()
                self.n.pickup.assert_not_called()
                self.agent.grabowski_agent_competition_start.assert_not_called()
                repair.reset_mock()
            obligation(dict(receipt, receipt_sha256="9"*64))
            with self.assertRaisesRegex(ValueError, "changed lease generation"):
                i._delivery_binding(self.n, self.scope, self.g, bound)
            check.reset_mock()
            api.resources.inspect_resource.return_value = dict(successor, expires_at_unix=3)
            with self.assertRaisesRegex(ValueError, "changed lease generation"):
                i._delivery_binding(self.n, self.scope, self.g, bound)
            api.resources.inspect_resource.return_value = dict(prior, owner_id="foreign")
            with self.assertRaisesRegex(ValueError, "changed lease generation"):
                i._delivery_binding(self.n, self.scope, self.g, bound)
            request["expected_claim"]["attempt"] += 1
            with self.assertRaisesRegex(ValueError, "changed original delegation"):
                i._delivery_binding(self.n, self.scope, self.g, bound)
            repair.assert_not_called()
            check.assert_not_called()

    def test_lost_repair_reply_reads_activity_before_same_id_heartbeat(self):
        class Missing(Exception):
            code = "existing-assignment-lease-repair-heartbeat-readback-missing"

        api = self.n.p
        api.BureauPickupError = Missing
        generation = [{"expires_at_unix": 50}]
        receipt = dict(receipt_sha256="c"*64, lease_generation=generation)
        api._read_existing_assignment_lease_repair_obligation.return_value = receipt, {}, {}
        api._current_lease_repair_generation.return_value = generation
        api._lease_repair_activity_id.return_value = "lease-repair:"+"c"*64
        st = {"run_id": "r", "coordination_sha256": "d"*64}
        api.grabowski_bureau_pickup_status.return_value = st
        args = (api, st, Path("/journal"), {}, {}, {}, {})
        api._validate_lease_repair_activity_status.side_effect = [Missing(), {}, Missing()]
        api._heartbeat_lease_repair.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            i._resume_activity(*args)
        self.assertEqual(i._resume_activity(*args), "lease-repair:"+"c"*64)
        api._current_lease_repair_generation.return_value = []
        with self.assertRaisesRegex(ValueError, "changed pending repair"):
            i._resume_activity(*args)
        api._heartbeat_lease_repair.assert_called_once()
        api._repair_existing_assignment_lease_binding.assert_not_called()
        self.n.pickup.assert_not_called()

    def test_no_model_slot_before_generation_check(self):
        bound = (dict(run_id="rid", coordination=dict(run=dict(envelope_sha256="c"*64))),
                 self.spec, Path("/repo"), "d"*40, self.pin)
        self.agent._competition_dir.return_value.lstat.side_effect = FileNotFoundError
        with patch.object(i, "_admission", return_value=self.choice), \
                patch.object(i, "_generation", side_effect=ValueError("short")), \
                patch.object(i.review, "_reserved_review") as reserve:
            with self.assertRaisesRegex(ValueError, "short"):
                i._stage(self.n, self.scope, self.g, bound)
            reserve.assert_not_called()
            self.n.pickup.assert_not_called()

    def test_missing_contrast_executable_denies_admission(self):
        router = Mock()
        with patch.dict(sys.modules, grabowski_coding_agent_router=router), \
                patch("shutil.which", return_value=None):
            self.assertIsNone(i._admission(self.scope.root, True, 1))
            router.select_contrast_routes.assert_not_called()
