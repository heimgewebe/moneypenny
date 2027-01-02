"""Live operator binding for first pickup. No shadow registry or executor."""
import json
import os
from pathlib import Path
import sys
import time

from .bureau import BureauReadClient, Pins
from .first import LocalApproval, WORKER, first, _local
from .review import _require_operator_release


class Native:
    def __init__(self):
        _require_operator_release()
        import grabowski_bureau_pickup as p
        import grabowski_tasks as tasks

        self.p = p
        self.tasks = tasks
        self.binding = p._canonical_registry_binding()
        identity = self.binding["identity"]
        home = Path.home()
        self.root = home / ".local/state/bureau"
        self.db = self.root / "bureau.sqlite3"
        self.registry = Path(identity["registry_root"])
        install = home / ".local/share/bureau"
        manifest = install / "deployment-manifest.json"
        launcher = home / ".local/bin/bureau"
        if os.environ.get("BUREAU_RUNTIME_MANIFEST", str(manifest)) != str(manifest):
            raise ValueError("unexpected Bureau manifest")
        pins = Pins(identity["launcher_sha256"], "", "", self.db, manifest).for_scan(launcher)
        if pins.scan_digest != identity["manifest_sha256"] or pins.commit != identity["source_commit"]:
            raise ValueError("registry drift")
        self.client = BureauReadClient(launcher, pins)
        self.client.full("runtime-identity")
        pins.check_manifest()
        release = Path(json.loads(manifest.read_bytes())["immutable_release_path"])
        if release.resolve(strict=True) != release or release.parent != install / "releases":
            raise ValueError("unexpected immutable release")
        self.source = release / "src"
        self.verify()
        sys.path.insert(0, str(self.source))
        try:
            from bureau import effect_scope, grabowski_adapter, runtime_identity, v2
            from bureau.read_only_state import ReadOnlyStateStore
        finally:
            sys.path.pop(0)
        if any(Path(module.__file__).resolve().parent != self.source / "bureau"
               for module in (effect_scope, grabowski_adapter, runtime_identity, v2)):
            raise ValueError("Bureau import drift")
        self.v2 = v2
        self.adapter_module = grabowski_adapter
        self.reader = ReadOnlyStateStore(self.db, self.root)
        self._store = None
        self._scope = effect_scope
        self._runtime = runtime_identity

    def verify(self):
        _require_operator_release()
        self.p._assert_registry_binding(self.binding)
        self.client.pins.check_manifest()

    def operational_frontier(self, repo, capabilities, *, review_tasks=()):
        # Exclude terminal history in Bureau itself. A full historical
        # frontier already exceeds the CLI response limit on repo.grabowski.
        self.verify()
        identity = self._runtime.bureau_runtime_identity(self.registry, state_path=self.db)
        self.client.pins.verify(identity)
        dispatcher = self.v2.Dispatcher(
            self.v2.Registry.load(self.registry), self.reader,
            enforce_runtime_gate=True, runtime_identity=identity)
        rows = dispatcher.frontier(set(capabilities), "repo."+repo,
                                   advisory=False, operational_only=True)
        # Use the same Bureau decision as what-now, against these live PR
        # observations. Never remove individual rejection strings in Penny.
        if review_tasks:
            for row in rows:
                if row["task_id"] in review_tasks:
                    card = dispatcher._what_now_task_card(row, set(capabilities))
                    row["claim_eligible_with_approval"] = card["claim_eligible_with_approval"]
        self.verify()
        return rows

    def survey(self):
        rows = self.client.full("frontier", "--resource", "repo.moneypenny")["result"]
        ready = [r["task_id"] for r in rows if r["effective_state"] == "ready"]
        candidates = invalid = 0
        for task in ready:
            try:
                execution = self.reader.task_spec(task)["spec"]["execution"]
                if not isinstance(execution, dict):
                    invalid += 1
                elif _local(execution) and execution["argv"] == self.audit_argv():
                    candidates += 1
            except (KeyError, TypeError, ValueError):
                invalid += 1
        return dict(action="WAIT", ready=len(ready), supported=candidates, invalid=invalid,
                    reason="operator approval required" if candidates else "no native executor contract")

    def observe(self, task):
        return self.client.snapshot(task)

    def spec(self, approval, *, historical):
        if historical:
            # A -> B -> A can reproduce a digest at a different revision.
            # Bureau validates the exact immutable revision on its own reader.
            from contextlib import closing
            with closing(self.reader.connect()) as db:
                row = self.v2.task_specs.get_revision(db, approval.task, approval.revision)
        else:
            row = self.reader.task_spec(approval.task)
        if (not row or row["revision"] != approval.revision or row["spec_sha256"] != approval.digest
                or row["spec"]["id"] != approval.task):
            raise ValueError("TaskSpec changed")
        return row["spec"]

    def current_followup_baseline(self, spec):
        """Use Bureau's existing current-followup import contract, not origin/main.

        This is a read-only preflight. Only the subsequent guarded native
        pickup may materialize missing objects under the task-bound lease.
        """
        from contextlib import closing
        import re

        self.verify()
        task = self.v2._task_from_authoritative_spec(spec, "", decoded_json=True)
        with closing(self.reader.connect()) as db:
            initial = self.v2._initial_task_source(db, task.id)
        if not self.v2._uses_current_followup_baseline(task, initial):
            return None
        identity = self._runtime.bureau_runtime_identity(self.registry, state_path=self.db)
        self.client.pins.verify(identity)
        plan = self.v2._current_followup_baseline_plan(
            self.reg, self.reader, task, runtime_identity=identity)
        self.verify()
        source = plan["source"]
        head = source["commit_sha"]
        if (plan["allowed"] is not True or source["remote"] != "origin"
                or source["ref"] != "refs/heads/main"
                or not isinstance(head, str) or not re.fullmatch("[0-9a-f]{40}", head)
                or plan["repo"]["path"] != task.execution["working_repository"]):
            raise ValueError("unbound current followup baseline")
        return head

    def _verify_coordination(self):
        self.verify()
        identity = self._runtime.bureau_runtime_identity(self.registry, state_path=self.db)
        self.client.pins.verify(identity)
        blocked, scope = self._scope.canonical_coordination_state_binding(
            state_root_value=str(self.root), state_db_value=str(self.db),
            registry_root=self.registry, runtime_identity=identity)
        if (blocked is not None or not scope or scope["state_db"] != str(self.db)
                or scope["state_root"] != str(self.root) or not scope["state_db_existed_at_binding"]
                or scope["registry_source_commit"] != self.client.pins.commit):
            raise ValueError("coordination authority unavailable")

    def _effect(self):
        self._verify_coordination()
        self.p.operator._require_operator_mutation("bureau_mutation", path=str(self.root))

    @property
    def store(self):
        self._effect()
        if self._store is None:
            self._store = self.v2.StateStore(self.db, self.root)
        return self._store

    def contract(self, spec, *, observe_only=False):
        if observe_only:
            self._verify_coordination()
        else:
            self._effect()
        # Refuse the claim before allocating a workspace on older deployments.
        import inspect
        dispatch = getattr(self.v2.Dispatcher, "dispatch_run", None)
        window = getattr(self.adapter_module.GrabowskiTaskAdapter, "registration_window", None)
        try:
            # Bind the actual call shape without constructing a dispatcher or
            # acquiring a registration window. **kwargs alone proves no guard.
            signature = inspect.signature(dispatch)
            options = dict(worker_id=WORKER, expected_envelope_sha256=None, approval=None,
                           validate_prepared=None, verify_receipt=None, recover_unstarted=True)
            if not options.keys() <= signature.parameters.keys():
                raise TypeError("incomplete dispatch interface")
            signature.bind(None, None, **options)
            inspect.signature(window).bind(None, None)
        except (TypeError, ValueError) as exc:
            raise ValueError("Bureau guarded dispatch unavailable") from exc
        self.reg = self.v2.Registry.load(self.registry)
        task = self.v2._task_from_authoritative_spec(spec, "", decoded_json=True)
        keys = sorted(self.v2.grabowski_resource_keys_for_task(self.reg.resources, task))
        workspace = self.v2._task_uses_worktree_workspace(task)
        repositories = [k for k in keys if k.startswith("repo:")]
        if workspace:
            repo = Path(task.execution["working_repository"]).expanduser().resolve(strict=True)
            if repositories != ["repo:" + str(repo)]:
                raise ValueError("workspace resource mismatch")
        elif repositories:
            raise ValueError("repository pickup requires an isolated workspace")
        if not keys or any(k.startswith("bureau:") for k in keys):
            raise ValueError("unsupported resource scope")
        self.adapter = self.adapter_module.GrabowskiTaskAdapter(source_root=Path(self.tasks.__file__).resolve().parent)
        if self.adapter.tasks is not self.tasks:
            raise ValueError("executor import drift")
        return task.sha256, keys, sorted(set(task.capabilities) | {"grabowski"}), workspace

    def audit_argv(self):
        # The first supported operation fingerprints the active executor.
        # Neither the executable, options nor input are chosen by a task.
        tool = Path("/run/current-system/sw/bin/sha256sum").resolve(strict=True)
        executable = tool.with_name("sha256sum")
        release = Path("/nix/var/nix/profiles/grabowski-operator").resolve(strict=True)
        module = Path(self.tasks.__file__).resolve(strict=True)
        if (tool.parent.parent.parent != Path("/nix/store") or tool.name not in ("coreutils", "sha256sum")
                or executable.resolve(strict=True) != tool or release.parent != Path("/nix/store")
                or not module.is_relative_to(release) or module.name != "grabowski_tasks.py"
                or not module.is_file()):
            raise ValueError("unverified local audit program")
        return [str(executable), "--", str(module)]

    def preflight(self, cfg, workspace):
        if (cfg["argv"] != self.audit_argv()
                or self.tasks._validate_command(cfg["argv"]) != cfg["argv"]
                or self.p.operator._job_runtime(cfg["runtime_seconds"]) != cfg["runtime_seconds"]
                or not Path(cfg["argv"][0]).is_file() or not os.access(cfg["argv"][0], os.X_OK)
                or Path(cfg["argv"][0]).resolve().is_relative_to("/nix/store") is False
                or self.tasks._resolve_task_dispatch_host("heim-pc")[1]["transport"] != "local"
                or (not workspace and (not cfg.get("cwd")
                    or self.tasks._validate_cwd("heim-pc", cfg["cwd"]) != cfg["cwd"]))):
            raise ValueError("unsupported local handoff")
        self.p.operator._require_operator_mutation("durable_job")

    def pickup(self, request):
        return self.p.grabowski_bureau_pickup_execute(request)

    def readback(self, rid, approval):
        self.verify()
        status = self.p.grabowski_bureau_pickup_status(rid)
        if (not status["journal_available"] or status["root_binding_source"] != "journal-bound"
                or status["registry_binding_sha256"] != self.binding["identity"]["binding_sha256"]
                or status["coordination_root"] != str(self.root)):
            raise ValueError("unbound journal")
        run = self.reader.run(rid)
        envelope = self.v2._claim_bound_envelope(self.reader, rid, run["envelope_sha256"])
        auth = envelope["claim_intent"]["operator_approval"]
        if (run["run_id"] != rid or auth["reference"] != rid or auth["source"] != approval.source()
                or auth["approved"] is not True or auth["reviewer"] != WORKER
                or auth["level"] != "operator" or auth["task_id"] != approval.task):
            raise ValueError("foreign assignment")
        return run, self.v2.grabowski_handoff(self.reg, self.reader, rid)

    def workspace(self, run):
        if run["workspace_path"] is None:
            return
        rid = run["run_id"]
        envelope = self.v2._claim_bound_envelope(self.reader, rid, run["envelope_sha256"])
        plan = envelope["claim_intent"]["workspace"]
        live = self.v2.workspace_status(self.reader, rid)
        path = Path(run["workspace_path"])
        if (path.resolve(strict=True) != path or live["exists"] is not True
                or str(path) != plan["workspace_path"] or live["workspace_path"] != str(path)
                or live["repository_path"] != plan["repository"] or live["dirty"] is not False
                or live["head"] != plan["baseline_commit"] or run["workspace_branch"] != plan["workspace_branch"]
                or self.v2._git(path, "branch", "--show-current").stdout.strip() != run["workspace_branch"]
                or self.v2._git(path, "rev-parse", "--path-format=absolute",
                                "--git-common-dir").stdout.strip() != self.v2._git(
                    Path(plan["repository"]), "rev-parse", "--path-format=absolute",
                    "--git-common-dir").stdout.strip()):
            raise ValueError("checkout no longer matches the original workspace intent")

    def ready(self, run, handoff):
        # Bureau has materialized the worktree and bound handoff.cwd by now.
        # Never skip the live cwd check at the point of delivery.
        self.preflight(handoff, False)
        status = self.p.grabowski_bureau_pickup_status(run["run_id"])
        if status["execution_binding"]["actively_bound"] is not True:
            raise ValueError("execution binding inactive")
        self.verify()
        self.workspace(run)
        coord = status["coordination"]
        lease = coord["lease"]
        binding = lease["binding"]
        if (coord["status"] != "coordinated" or coord["blocking"] is not False
                or lease["status"] != "active-bound" or not coord["run"]["reservations"]
                or binding["owner_id"] != "bureau-run:" + run["run_id"]
                or binding["task_id"] != run["task_id"] or binding["resource_keys"] != handoff["resource_keys"]
                or not binding["lease_snapshots"]
                or binding["lease_snapshots"] != coord["stored_lease_binding"]["lease_snapshots"]
                or type(binding.get("min_expires_at_unix")) is not int
                or binding["min_expires_at_unix"] <= time.time() + handoff["runtime_seconds"] + 300):
            raise ValueError("executor lease not current")
        return binding["min_expires_at_unix"]

    def dispatch_run(self, run, handoff, approval, *, initial_expiry=None):
        """Use Bureau's single dispatch transaction, including recovery."""
        rid = run["run_id"]
        dispatcher = self.v2.Dispatcher(
            self.reg, self.store, self.v2.AdapterRegistry([self.adapter]), enforce_runtime_gate=True,
            runtime_identity=self._runtime.bureau_runtime_identity(self.registry, state_path=self.db))
        auth = self.v2.explicit_operator_approval(
            source=approval.source(), approved=True, reviewer=WORKER,
            reference=rid, task_id=approval.task, scope="agent_dispatch")

        # Initial Git checks already ran in ready(). On a committed pending
        # intent do them before the registration lock, but still let Bureau
        # recover an existing receipt if the checkout no longer matches.
        retry_error = None
        # A previously observed ID remains receipt-only even if a later
        # Bureau read no longer exposes it. Never downgrade to a new send.
        unbound = run["external_id"] is None
        if unbound and run["external_state"] == "dispatching":
            try:
                # A prepared intent might still require its first launch.
                # Preserve receipt lookup even when new execution is forbidden.
                self.preflight(handoff, False)
                self.verify()
                self.workspace(run)
            except Exception as exc:
                retry_error = exc

        def validate():
            if retry_error is not None:
                raise ValueError("prepared execution no longer admitted") from retry_error
            # This connection sees the committed pre-state. Bureau owns
            # validation of the new row on its own writing connection.
            self.client.pins.check_manifest()
            current = self.reader.run(rid)
            if (any(current[k] != run[k] for k in (
                    "external_state", "external_id", "worker_id", "envelope_sha256", "attempt"))
                    or self.v2.grabowski_handoff(self.reg, self.reader, rid) != handoff):
                raise ValueError("assignment or frozen handoff changed")
            # Never resume a prepared send on a different deployment. Receipt
            # lookup for work already registered does not need new admission.
            if handoff["argv"] != self.audit_argv():
                raise ValueError("executor audit program changed")
            # A committed dispatching row is intentionally not an interactive
            # assignment. Grabowski verifies its original worker, heartbeat,
            # journal, execution identity and lease snapshots in this state.
            if run["external_state"] == "dispatching":
                identity = self.adapter_module._bureau_operation_identity(handoff)
                execution = {key: handoff[key] for key in (
                    "host", "cwd", "argv", "runtime_seconds", "cpu_weight", "io_weight",
                    "memory_max_bytes", "resume_policy", "resource_keys")}
                rows = self.p.prepared_task_leases(rid, identity, execution)
                expiries = [row.get("expires_at_unix") for row in rows]
            elif run["external_state"] is None:
                # The read-only connection cannot see the uncommitted prepare.
                # Recheck the original admission deadline locally under the lock.
                expiries = [initial_expiry]
            else:
                raise ValueError("not eligible for registration")
            deadline = time.time() + handoff["runtime_seconds"] + 300
            if not expiries or any(type(expiry) is not int or expiry <= deadline for expiry in expiries):
                raise ValueError("insufficient remaining executor lease")

        def receipt(external, actual):
            if actual != handoff or self.adapter.recover(handoff["request_id"]) != external:
                raise ValueError("executor request binding changed")
            self.check_receipt(external, actual)
            self.verify()

        response = dispatcher.dispatch_run(
            rid, worker_id=WORKER, expected_envelope_sha256=run["envelope_sha256"],
            approval=auth, validate_prepared=validate, verify_receipt=receipt,
            # A lost response permits only receipt lookup. No new send
            # without a native proof of non-registration.
            recover_unstarted=unbound and run["external_state"] in (None, "dispatching"))
        return response["dispatch"]["external_id"]

    def check_receipt(self, external, handoff):
        expected = self.adapter_module._bureau_operation_identity(handoff)
        record = self.tasks._row_raw(external)
        actual = self.tasks._persisted_task_operation_identity(record)
        launcher = json.loads(record["launcher_json"])
        if (not actual or any(actual.get(k) != v for k, v in expected.items())
                or record["task_id"] != external or launcher.get("bureau_executor_run") != handoff["run_id"]
                or actual["canonical_cwd"] != handoff["cwd"]):
            raise ValueError("unrelated executor receipt")


def cycle(*approved):
    """Only trusted systemd ExecStart arguments may delegate an exact local task."""
    grant = None
    if approved:
        task, revision, digest, attempt = approved
        grant = LocalApproval(task, int(revision), digest, int(attempt))
    return first(Native(), grant)


if __name__ == "__main__":
    # Public diagnostic entry point. Never interpret CLI input as approval.
    if len(sys.argv) != 1:
        raise SystemExit("usage: python -m moneypenny.native")
    print(json.dumps(cycle()), flush=True)
