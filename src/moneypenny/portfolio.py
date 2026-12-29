"""Global read-only planning against deployed Bureau and a bound GitHub PR.

Use Bureau's ranking, not a local task database. No action in this module
is an execution grant. Missing evidence can only result in a hold.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess

from .bureau import _digest, _integer, _object, _task_id
from .core import Action, Decision
from .coordination_evidence import existing_action

_RUN = re.compile(r"BUR-RUN-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{10}")
_PR = re.compile(r"github-pr:([A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+)#([1-9][0-9]{0,9})@([0-9a-f]{40})")
_SHA = re.compile(r"[0-9a-f]{40}")
_RANK = ("verify", "continue", "check_handoff", "check_existing", "check_new", "decide", "wait")


@dataclass(frozen=True)
class Pins:
    launcher: str
    commit: str
    package: str
    state: Path

    def verify(self, identity: dict) -> None:
        m = _object(identity.get("manifest"))
        module = _object(identity.get("module"))
        state = _object(identity.get("state"))
        if (identity.get("kind") != "bureau_runtime_identity"
                or m.get("valid") is not True or module.get("source_kind") != "immutable-release"
                or not _SHA.fullmatch(self.commit) or m.get("source_commit") != self.commit
                or m.get("package_tree_sha256") != _digest(self.package)
                or m.get("observed_package_tree_sha256") != self.package
                or state.get("integrity") != "ok" or state.get("available") is not True
                or state.get("schema_version") not in (6, 7)
                or not self.state.is_absolute() or state.get("path") != str(self.state)):
            raise ValueError("unexpected Bureau release or StateStore")


def _json(argv: list[str]) -> dict:
    p = subprocess.run(argv, capture_output=True, timeout=20, check=True)
    if len(p.stdout) > 2_000_000:
        raise ValueError("oversized reply")
    return _object(json.loads(p.stdout))


class SourceMismatch(ValueError):
    """Stop the complete scan if the native source is no longer trusted."""


class Portfolio:
    def __init__(self, executable: Path, gh: Path, pins: Pins):
        if not all(p.is_absolute() and p.is_file() for p in (executable, gh)):
            raise ValueError("absolute Bureau and gh launchers required")
        self.executable, self.gh, self.pins = executable, gh, pins

    def read(self, *args: str) -> dict:
        if sha256(self.executable.read_bytes()).hexdigest() != _digest(self.pins.launcher):
            raise SourceMismatch("unexpected Bureau executable")
        envelope = _json([str(self.executable), "--json-envelope", *args])
        if envelope.get("schema_version") != 1:
            raise ValueError("unknown envelope")
        try:
            self.pins.verify(_object(envelope.get("runtime_identity")))
        except ValueError as exc:
            raise SourceMismatch("runtime identity changed") from exc
        return _object(envelope.get("result"))

    def pull(self, repo: str, number: int) -> dict:
        return _json([str(self.gh), "pr", "view", str(number), "--repo", repo,
                      "--json", "url,number,state,headRefOid,mergeCommit,isDraft"])

    def scan(self, *, catalog: dict | None = None) -> dict:
        data = self.read("what-now", "--brief", "--limit", "100")
        rows = data.get("items")
        counts = _object(data.get("sample_counts"))
        if (data.get("schema_version") != 1 or data.get("projection") != "brief"
                or data.get("advisory_only") is not True
                or type(data.get("sample_truncated")) is not bool
                or not isinstance(rows, list) or len(rows) > 100 or set(counts) - set(_RANK)):
            raise ValueError("invalid planning sample")
        seen, ordered = set(), []
        for row in rows:
            task = _task_id(_object(row).get("task_id"))
            action = row.get("action")
            if task in seen or action not in _RANK:
                raise ValueError("ambiguous planning item")
            seen.add(task)
            ordered.append((action, task, row))
        for action in _RANK:
            if _integer(counts.get(action, 0)) < sum(a == action for a, _, _ in ordered):
                raise ValueError("inconsistent sample counts")
        # Prefer finishing previous work. Keep native order within each group.
        ordered.sort(key=lambda t: _RANK.index(t[0]))
        report = {
            "schema_version": 1, "advisory_only": True, "dispatch_authorized": False,
            "source_complete_for_effects": False, "bureau_commit": self.pins.commit,
            "sample_size": len(rows),
            "partial_sample": data["sample_truncated"] or sum(counts.values()) > len(rows),
            "sample_counts": counts,
        }
        if catalog is not None:
            try:
                report["capacity"] = capacity_window(ordered, catalog)
            except (ValueError, TypeError, KeyError):
                report["capacity"] = {"status": "unavailable", "scope_checks": [], "reserved": False}
        if not ordered:
            decision = Decision(Action.WAIT, "no candidate in Bureau sample")
        else:
            action, task, row = ordered[0]
            report.update(task_id=task, native_action=action)
            if action == "verify":
                decision = self._verification(ordered, report)
            elif action in ("continue", "check_existing", "check_handoff"):
                decision = Decision(Action.RECONCILE, "recover native run and delivery before pickup")
            else:
                decision = Decision(Action.WAIT, "needs live scope, route and pickup admission")
        report["decision"] = asdict(decision)
        return report

    def _verification(self, ordered: list[tuple], report: dict) -> Decision:
        # Keep the first blocker visible. Rotate two alternatives per wake.
        rows = [r for a, _, r in ordered if a == "verify"]
        alternatives = rows[1:]
        start = getattr(self, "_offset", 0) % max(1, len(alternatives))
        candidates = [rows[0], *(alternatives[start:] + alternatives[:start])[:2]]
        deferred = []
        first = None
        for index, row in enumerate(candidates):
            result = {"task_id": row["task_id"]}
            try:
                decision = self.bound_pr(row, result)
            except SourceMismatch:
                raise
            except (ValueError, TypeError, OSError, subprocess.SubprocessError) as exc:
                if len(rows) == 1:
                    raise
                decision = Decision(Action.WAIT, type(exc).__name__)
            if index:
                self._offset = start + index
            if decision.action in (Action.VERIFY, Action.REVIEW):
                report.update(result)
                if deferred:
                    report["deferred"] = deferred
                return decision
            if first is None:
                first = result, decision
            deferred.append({"task_id": row["task_id"], "reason": decision.reason})
        assert first is not None
        report.update(first[0], deferred=deferred)
        return first[1]

    def bound_pr(self, row: dict, report: dict) -> Decision:
        run_id = row.get("last_run")
        if not isinstance(run_id, str) or not _RUN.fullmatch(run_id) or row.get("last_state") != "verifying":
            raise ValueError("missing verifying run")
        run = self.read("run", run_id, "--progress")
        if (run.get("run_id") != run_id or run.get("task_id") != row["task_id"]
                or run.get("state") != "verifying"):
            raise ValueError("stale run binding")
        report["run_id"] = run_id
        ref = run.get("external_id")
        match = _PR.fullmatch(ref) if isinstance(ref, str) else None
        if run.get("external_system") != "github-pr" or not match:
            return Decision(Action.RECONCILE, "no authoritative PR binding")
        repo, number, head = match.groups()
        pr = self.pull(repo, int(number))
        if (pr.get("url") != f"https://github.com/{repo}/pull/{number}"
                or pr.get("number") != int(number) or pr.get("headRefOid") != head):
            return Decision(Action.RECONCILE, "PR changed; require native successor binding")
        # A concurrent closeout or successor invalidates this decision.
        latest = self.read("run", run_id, "--progress")
        if any(run.get(k) != latest.get(k) for k in (
                "run_id", "task_id", "state", "external_id", "external_system",
                "task_sha256", "plan_sha256", "attempt", "acceptance_progress")):
            return Decision(Action.RECONCILE, "run changed during observation")
        report["pr"] = {"url": pr["url"], "head": head, "state": pr.get("state")}
        criteria = _object(_object(run.get("acceptance_progress")).get("criteria"))
        report["criteria"] = {k: _object(_object(v).get("current")).get("state")
                              for k, v in criteria.items()}
        if pr.get("isDraft") is not False or not criteria:
            return Decision(Action.WAIT, "draft or missing acceptance contract")
        merge = pr.get("mergeCommit")
        merge_id = _object(merge).get("oid") if merge is not None else None
        if merge_id is not None and (not isinstance(merge_id, str) or not _SHA.fullmatch(merge_id)):
            raise ValueError("invalid merge commit")
        report["pr"]["merge"] = merge_id
        return existing_action(pr.get("state"), merge_id)


def capacity_window(ordered: list[tuple], catalog: dict) -> dict:
    """Budget parallel scope checks, never reservations or writer assignments.

    Count logical pools, not models. More than one route can share the last
    slot. Only the native launch transaction can actually hold that slot.
    """
    from .coordination_evidence import parse_native_catalog, _zero_policy

    routes = parse_native_catalog(catalog)
    pools = _object(catalog.get("quota_pools"))
    runtime = _object(catalog.get("quota_pool_runtime"))
    free: dict[str, int] = {}
    groups = set()
    for route in routes:
        if not (route.writer_candidate and route.catalog_current and route.runtime_status == "available"
                and route.zero_marginal_policy and route.authority_role == "scoped_writer"):
            continue
        required = set()
        for key in route.quota_pools:
            chain = set()
            while key is not None:
                if not isinstance(key, str) or key in chain or key not in pools:
                    raise ValueError("invalid native parent pool")
                chain.add(key)
                info = _object(pools[key])
                usage = _object(runtime.get(key))
                limit = _integer(info.get("max_concurrency"), minimum=1)
                if _integer(usage.get("max_concurrency"), minimum=1) != limit:
                    raise ValueError("capacity disagreement")
                active = _integer(usage.get("active_sessions"))
                free[key] = max(0, limit - active) if _zero_policy(info) else 0
                key = info.get("parent_pool")
            required.update(chain)
        groups.add(tuple(sorted(required)))
    initial = dict(free)
    checks = []
    # Already running work does not need another slot. A check only
    # prioritizes inspection; scope, prior work and account remain unproven.
    for action, task, _ in ordered:
        if action not in ("check_handoff", "check_existing", "check_new"):
            continue
        possible = [g for g in groups if all(free[k] > 0 for k in g)]
        if not possible:
            break
        group = min(possible, key=lambda g: (len(g), -min(free[k] for k in g), g))
        for key in group:
            free[key] -= 1
        checks.append(task)
    return {"catalog_sha256": _digest(catalog["validation"].get("catalog_sha256")),
            "observed_free": initial, "scope_checks": checks, "reserved": False}
