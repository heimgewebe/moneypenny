"""First delivery of one operator-approved, zero-cost local Bureau task.

The operator supplies a grant via the trusted service invocation. No task,
wake or model supplies approval. Bureau and Grabowski own all durable state.
"""
from dataclasses import dataclass
import re

from .core import ClaimExpectation

# Bureau updates the worker row on commit. Preserve the interactive
# operator's kind and capabilities by using a stable dispatch role.
WORKER = "grabowski-moneypenny"
CAPABILITIES = ("git", "grabowski", "repository", "testing")
SYSTEM = "grabowski-task"


@dataclass(frozen=True)
class LocalApproval:
    """Operator attests the exact TaskSpec is local, zero cost and authorized."""
    task: str
    revision: int
    digest: str
    attempt: int

    def __post_init__(self):
        if (not re.fullmatch(r"[A-Z0-9][A-Z0-9-]{0,127}", self.task)
                or not re.fullmatch("[a-f0-9]{64}", self.digest)
                or not all(type(v) is int and 0 < v < 2**63 for v in (self.revision, self.attempt))):
            raise ValueError("invalid native approval")

    def source(self):
        return f"Penny approved local zero-cost dispatch {self.task}@{self.revision}/{self.digest}/{self.attempt}"

    def request(self, obs, capabilities, workspace):
        if (obs.status != "ok" or obs.active_run_id is not None or not obs.observation_sha256
                or type(obs.spec_revision) is not int or type(obs.next_claim_attempt) is not int
                or obs.task_id != self.task or obs.spec_revision != self.revision
                or obs.spec_sha256 != self.digest or obs.declared_state != "ready"
                or obs.status_state not in (None, "ready") or obs.next_claim_attempt != self.attempt):
            raise ValueError("stale claim expectation")
        if not set(capabilities).issubset(CAPABILITIES):
            raise ValueError("unavailable worker capabilities")
        expected = ClaimExpectation(self.task, self.revision, self.digest, "ready",
                                    self.attempt, obs.observation_sha256)
        return dict(worker_id=WORKER, task_id=self.task, capabilities=list(CAPABILITIES),
                    expected_claim=expected.expected_claim(), kind=SYSTEM,
                    approval_level="operator", approval_source=self.source(),
                    lease_ttl_seconds=3600, create_workspace=workspace)


def _local(execution):
    if not isinstance(execution, dict):
        return False
    args = execution.get("argv")
    seconds = execution.get("runtime_seconds")
    fields = {"mode", "policy", "preferred_host", "resume_policy", "runtime_seconds", "argv",
              "cwd", "working_repository", "grabowski_resources"}
    return (set(execution) <= fields and execution.get("mode") == SYSTEM and execution.get("policy") == "autonomous"
            and execution.get("preferred_host") == "heim-pc"
            and execution.get("resume_policy") == "never"
            and type(seconds) is int and 1 <= seconds <= 3000
            and isinstance(args, list) and bool(args)
            and all(isinstance(a, str) and a and "\x00" not in a for a in args)
            and args[0].startswith("/nix/store/"))


def _check(grant, run, handoff, execution, keys, digest, workspace):
    rid = run["run_id"]
    if not (run["task_id"] == grant.task and type(run["attempt"]) is int and run["attempt"] == grant.attempt
            and type(handoff["runtime_seconds"]) is int
            and run["worker_id"] == WORKER and run["task_sha256"] == digest
            and run["dispatch_request_id"] == rid + ":dispatch-1"
            and handoff["request_id"] == run["dispatch_request_id"]
            and handoff["origin_ref"] == "bureau:" + rid
            and all(handoff[k] == run[k] for k in (
                "run_id", "task_id", "task_sha256", "plan_sha256", "envelope_sha256"))
            and handoff["mode"] == SYSTEM and handoff["policy"] == "autonomous"
            and handoff["host"] == "heim-pc" and handoff["resource_keys"] == keys
            and workspace == bool(run["workspace_path"])
            and (workspace or run["workspace_path"] is None)
            and handoff["cwd"] == (run["workspace_path"] if workspace else execution.get("cwd"))
            and all(handoff[k] == execution[k] for k in ("argv", "runtime_seconds", "resume_policy"))):
        raise ValueError("frozen handoff mismatch")


def _deliver(native, run, handoff, approval):
    """Only Bureau prepares, registers and binds the exact assignment."""
    rid, key = run["run_id"], handoff["request_id"]
    result = dict(run=rid, request=key, action="RECONCILE")
    initial_expiry = None
    if run["external_state"] is None:
        if (run["state"] != "assigned" or run["external_id"] is not None
                or run["external_system"] is not None or run["error"] is not None):
            return result
        initial_expiry = native.ready(run, handoff)
    elif (run["external_system"] != SYSTEM or not (run["external_id"]
            or run["external_state"] in ("dispatching", "dispatch-uncertain"))):
        return result
    try:
        external = native.dispatch_run(run, handoff, approval, initial_expiry=initial_expiry)
        row = native.store.run(rid)
        if (not isinstance(external, str) or not external or row["external_system"] != SYSTEM
                or row["external_id"] != external or row["dispatch_request_id"] != key
                or row["envelope_sha256"] != run["envelope_sha256"]):
            return result
    except Exception as exc:
        # Even a timeout can follow successful registration. The next wake
        # re-enters Bureau with the original identity, never an alternate send.
        return dict(result, error=type(exc).__name__)
    return dict(result, action="BOUND", executor=external)


def first(native, approval):
    """One exact grant per invocation. The unapproved path stays read-only."""
    if approval is None:
        return native.survey()
    if type(approval) is not LocalApproval:
        raise ValueError("operator delegation required")
    obs = native.observe(approval.task)
    rid = obs.active_run_id
    if not rid:
        if obs.status != "ok":
            return {"action": "WAIT", "reason": "observation unavailable"}
        if (type(obs.spec_revision) is not int or obs.spec_revision != approval.revision
                or obs.spec_sha256 != approval.digest):
            return {"action": "WAIT", "reason": "TaskSpec changed"}
    # A moved frontier must not hide a receipt for a run already claimed.
    # Recover only against the exact operator-approved historical revision.
    spec = native.spec(approval, historical=bool(rid))
    if not _local(spec["execution"]):
        return {"action": "WAIT", "reason": "unsupported execution contract"}
    if not rid and spec["execution"]["argv"] != native.audit_argv():
        return {"action": "WAIT", "reason": "not the installed local executor audit"}
    digest, keys, capabilities, workspace = native.contract(spec)
    if not rid:
        if type(obs.next_claim_attempt) is not int or obs.next_claim_attempt != approval.attempt:
            return {"action": "WAIT", "reason": "attempt exhausted"}
        request = approval.request(obs, capabilities, workspace)
        native.preflight(spec["execution"], workspace)
        native.verify()
        # This is Grabowski's coordinated pickup, never checkout-next.
        claim = native.pickup(request)
        if (claim["kind"] != "grabowski_bureau_pickup" or claim["status"] != "claimed"
                or claim["task_id"] != approval.task):
            return {"action": "RECONCILE"}
        rid = claim["run_id"]
    run, handoff = native.readback(rid, approval)
    _check(approval, run, handoff, spec["execution"], keys, digest, workspace)
    return _deliver(native, run, handoff, approval)
