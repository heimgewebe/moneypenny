"""Global read-only planning against deployed Bureau and a bound GitHub PR.

Use Bureau's ranking, not a local task database. No action in this module
is an execution grant. Missing evidence can only result in a hold.
"""
from __future__ import annotations

from dataclasses import asdict
from hashlib import sha256

from .service import diagnostic
import json
from pathlib import Path
import re
import subprocess

from .bureau import BureauReadClient, Cursor, Pins, SourceMismatch, _digest, _integer, _object, _task_id
from .core import Action, Decision
from .coordination_evidence import existing_action

_RUN = re.compile(r"BUR-RUN-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{10}")
_PR = re.compile(r"github-pr:([A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+)#([1-9][0-9]{0,9})@([0-9a-f]{40})")
_SHA = re.compile(r"[0-9a-f]{40}")
_RANK = ("verify", "continue", "check_handoff", "check_existing", "check_new", "decide", "wait")


def _json(argv: list[str]) -> dict:
    p = subprocess.run(argv, capture_output=True, timeout=20, check=True)
    if len(p.stdout) > 2_000_000:
        raise ValueError("oversized reply")
    return _object(json.loads(p.stdout))


class Portfolio:
    def __init__(self, executable: Path, gh: Path, pins: Pins, *, gh_sha256: str | None = None):
        if not all(p.is_absolute() and p.is_file() for p in (executable, gh)):
            raise ValueError("absolute Bureau and gh launchers required")
        self.gh, self.pins = gh.resolve(strict=True), pins
        if gh_sha256 is None and not self.gh.is_relative_to("/nix/store"):
            raise SourceMismatch("explicit GitHub CLI hash required outside the Nix store")
        self.gh_sha256 = (_digest(gh_sha256) if gh_sha256 is not None
                          else sha256(self.gh.read_bytes()).hexdigest())
        self.client = BureauReadClient(executable, pins, timeout=20)
        # Only immutable, positive Git object proofs, never PR or Bureau state.
        self._squash_proofs: dict[tuple[str, int, str, str], tuple[str, str]] = {}

    def read(self, *args: str) -> dict:
        return _object(self.client.full(*args)["result"])

    def pull(self, repo: str, number: int) -> dict:
        if sha256(self.gh.read_bytes()).hexdigest() != self.gh_sha256:
            raise SourceMismatch("GitHub CLI changed")
        return _json([str(self.gh), "pr", "view", str(number), "--repo", repo,
                      "--json", "url,number,state,headRefOid,mergeCommit,isDraft,statusCheckRollup"])

    def commit(self, repo: str, oid: str) -> dict:
        if sha256(self.gh.read_bytes()).hexdigest() != self.gh_sha256:
            raise SourceMismatch("GitHub CLI changed")
        return _json([str(self.gh), "api", f"repos/{repo}/git/commits/{oid}"])

    def scan(self, *, catalog: dict | None = None, verify_run: str | None = None) -> dict:
        if self.pins.follow_manifest is not None:
            self.client.begin_scan()
            self.pins = self.client.pins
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
        # The brief projection exposes the FIRST reason only. The caller
        # supplies no capabilities, so missing is not fleet unavailability.
        waits = {}
        for action, _, item in ordered:
            if action != "wait":
                continue
            reason = str(item.get("reason", ""))
            if reason.startswith("invalid acceptance contract:"):
                category = "invalid_acceptance"
            elif reason.startswith("missing capabilities:"):
                category = "capabilities_unchecked"
            else:
                category = "other"
            waits[category] = waits.get(category, 0) + 1
        report["wait_first_reasons"] = waits
        if catalog is not None:
            try:
                # Even a complete leader cannot order new work ahead of
                # an omitted handoff. Keep pool telemetry, drop scope hints.
                report["capacity"] = capacity_window([] if report["partial_sample"] else ordered, catalog)
            except (ValueError, TypeError, KeyError) as exc:
                report["capacity"] = {"status": "unavailable", "scope_checks": [],
                                      "reason": diagnostic(exc), "reserved": False}
        if verify_run is not None:
            # One live recheck of an existing item. Never take a URL or
            # standalone task from the caller, even on a manual read.
            selected = [item for item in ordered
                        if item[0] == "verify" and item[2].get("last_run") == verify_run]
            if (not _RUN.fullmatch(verify_run) or report["partial_sample"] or len(selected) != 1):
                raise ValueError("unavailable verification run")
        leading = next((a for a in _RANK if counts.get(a, 0)), None)
        if (data["sample_truncated"] or (leading is not None and
                counts[leading] > sum(a == leading for a, _, _ in ordered))):
            report["native_action"] = leading
            report["decision"] = asdict(Decision(Action.RECONCILE, "incomplete leading cohort"))
            self.pins.check_manifest()
            return report
        if verify_run is not None:
            ordered = selected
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
        self.pins.check_manifest()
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
                decision = Decision(Action.RECONCILE, diagnostic(exc))
            if index:
                self._offset = start + index
            if index:
                report.setdefault("alternatives", []).append(dict(result, decision=asdict(decision)))
            else:
                first = result, decision
            if decision.action not in (Action.VERIFY, Action.REVIEW):
                deferred.append({"task_id": row["task_id"], "reason": decision.reason})
        assert first is not None
        report.update(first[0], deferred=deferred)
        return first[1]

    def _head_drift(self, task: str, run_id: str, report: dict) -> Decision:
        # A recorded event is a hint, never a substitute for its validated SHA.
        snapshot = self.client.snapshot(task)
        if snapshot.active_run_id != run_id or snapshot.successor_event_id is None:
            return Decision(Action.RECONCILE, "head drift; check native PR succession")
        event_id = snapshot.successor_event_id
        page = self.client.events(Cursor(after=event_id - 1, through=event_id, limit=1))
        if page.status == "ok" and len(page.events) == 1:
            event = page.events[0]
            if (event.event_id == event_id and event.task_id == task and event.run_id == run_id
                    and event.event_type == "pr-head-successor-bound"):
                report["successor_event_id"] = event_id
                return Decision(Action.RECONCILE, "successor recorded; read effective head from Bureau")
        return Decision(Action.RECONCILE, "effective PR binding unavailable")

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
        repo, number, bound = match.groups()
        report["bound_head"] = bound
        pr = self.pull(repo, int(number))
        if (type(pr.get("number")) is not int or pr["number"] != int(number)
                or pr.get("url") != f"https://github.com/{repo}/pull/{number}"):
            return Decision(Action.RECONCILE, "repository or PR identity changed; verify canonical identity")
        successor = run.get("pr_head_successor_sha")
        if "pr_head_successor_sha" in run and (
                not isinstance(successor, str) or not _SHA.fullmatch(successor)):
            return Decision(Action.RECONCILE, "invalid native successor binding")
        head = successor if successor is not None else bound
        report["effective_head"] = head
        if pr.get("headRefOid") != head:
            if head != bound:
                return Decision(Action.RECONCILE, "head differs from effective native successor")
            return self._head_drift(row["task_id"], run_id, report)
        # A concurrent closeout or successor invalidates this decision.
        latest = self.read("run", run_id, "--progress")
        if any(run.get(k) != latest.get(k) for k in (
                "run_id", "task_id", "state", "external_id", "external_system",
                "task_sha256", "plan_sha256", "attempt", "acceptance_progress", "pr_head_successor_sha")) or (
                ("pr_head_successor_sha" in run) != ("pr_head_successor_sha" in latest)):
            return Decision(Action.RECONCILE, "run changed during observation")
        # Run and GitHub are separate authorities. Close the second-read
        # window as far as a read-only observation allows. No effect permit.
        fresh = self.pull(repo, int(number))
        if (type(pr.get("number")) is not int or type(fresh.get("number")) is not int
                or type(pr.get("isDraft")) is not bool or type(fresh.get("isDraft")) is not bool
                or any(pr.get(k) != fresh.get(k) for k in (
                    "url", "number", "headRefOid", "state", "isDraft", "mergeCommit"))):
            return Decision(Action.RECONCILE, "PR changed during run readback")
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
        if pr.get("state") == "MERGED":
            if merge_id is None:
                return Decision(Action.RECONCILE, "missing merge commit")
            relation = "identical"
            if merge_id != head:
                # The PR's current head may have moved after merge. A squash
                # or rebase alone is not proof of the required parent edge.
                key = (repo, int(number), head, merge_id)
                proof = self._squash_proofs.get(key)
                if proof is not None:
                    relation = "same_tree_same_parent"
                else:
                    obj = self.commit(repo, merge_id)
                    parents = obj.get("parents")
                    if (obj.get("sha") != merge_id or not isinstance(parents, list)
                            or not all(isinstance(p, dict) and isinstance(p.get("sha"), str)
                                       and _SHA.fullmatch(p["sha"]) for p in parents)):
                        return Decision(Action.RECONCILE, "invalid merge commit evidence")
                    if any(p["sha"] == head for p in parents):
                        relation = "direct_parent"
                    else:
                        # For a squash on the exact same base, an equal tree proves
                        # the same immutable contents, not a general ancestry claim.
                        tree = obj.get("tree")
                        if (len(parents) != 1 or not isinstance(tree, dict)
                                or not isinstance(tree.get("sha"), str)
                                or not _SHA.fullmatch(tree["sha"])):
                            return Decision(Action.RECONCILE, "effective head neither merge commit nor direct parent")
                        source = self.commit(repo, head)
                        source_parents = source.get("parents")
                        source_tree = source.get("tree")
                        if (source.get("sha") != head or not isinstance(source_parents, list)
                                or len(source_parents) != 1 or not isinstance(source_parents[0], dict)
                                or source_parents[0].get("sha") != parents[0]["sha"]
                                or not isinstance(source_tree, dict)
                                or source_tree.get("sha") != tree["sha"]):
                            return Decision(Action.RECONCILE, "unproved squash equivalence")
                        relation = "same_tree_same_parent"
                        proof = (parents[0]["sha"], tree["sha"])
                        if len(self._squash_proofs) >= 100:
                            self._squash_proofs.pop(next(iter(self._squash_proofs)))
                        self._squash_proofs[key] = proof
                if proof is not None:
                    report["pr"]["equivalence"] = {"parent": proof[0], "tree": proof[1]}
            report["pr"]["merge_relation"] = relation
        decision = existing_action(pr.get("state"), merge_id)
        if decision.action in (Action.VERIFY, Action.REVIEW):
            # Only observations on the verified PR. Rollups may be partial,
            # include optional checks and never establish acceptance.
            report["verification"] = {
                "checks_may_be_partial": True,
                "head_checks": _check_counts(fresh.get("statusCheckRollup")),
                "criteria_observed": len(criteria),
                "acceptance_written": False,
            }
        return decision


def _check_counts(checks) -> dict[str, int] | None:
    if not isinstance(checks, list) or not checks:
        return None
    counts = {}
    for entry in checks:
        check = _object(entry)
        status = check.get("conclusion") or check.get("state") or check.get("status")
        if status not in ("SUCCESS", "FAILURE", "ERROR", "CANCELLED", "TIMED_OUT",
                          "STARTUP_FAILURE", "ACTION_REQUIRED", "STALE", "EXPECTED", "WAITING", "REQUESTED",
                          "IN_PROGRESS", "QUEUED", "PENDING", "SKIPPED", "NEUTRAL"):
            status = "UNKNOWN"
        counts[status] = counts.get(status, 0) + 1
    return counts


def capacity_window(ordered: list[tuple], catalog: dict) -> dict:
    """Budget parallel scope checks, never reservations or writer assignments.

    Count logical pools, not models. More than one route can share the last
    slot. Only the native launch transaction can actually hold that slot.
    """
    from .coordination_evidence import parse_native_catalog

    excluded: list[str] = []
    routes = parse_native_catalog(catalog, available_only=True, invalid_routes=excluded)
    pools = _object(catalog.get("quota_pools"))
    runtime = _object(catalog.get("quota_pool_runtime"))
    free: dict[str, int] = {}
    groups = set()
    for route in routes:
        if not (route.writer_candidate and route.catalog_current and route.runtime_status == "available"
                and route.zero_marginal_policy and route.authority_role == "scoped_writer"):
            continue
        try:
            available = _route_capacity(route.quota_pools, pools, runtime)
        except ValueError:
            # Never keep partial headroom from an invalid chain.
            excluded.append(route.route_id)
            continue
        free.update(available)
        groups.add(tuple(sorted(available)))
    if excluded and not groups:
        raise ValueError("no coherent writer capacity")

    pending = [task for action, task, _ in ordered
               if action in ("check_handoff", "check_existing", "check_new")]
    slots = _scope_slots(groups, free, len(pending))
    return {"status": "partial" if excluded else "ok", "excluded_routes": len(excluded),
            "catalog_sha256": _digest(catalog["validation"].get("catalog_sha256")),
            "observed_free": free, "scope_checks": pending[:slots], "reserved": False}


def _route_capacity(keys: tuple[str, ...], pools: dict, runtime: dict) -> dict[str, int]:
    from .coordination_evidence import _zero_policy

    free = {}
    for key in keys:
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
    return free


def _scope_slots(groups: set, free: dict[str, int], limit: int) -> int:
    """Compare two feasible packings. Neither grants a reservation."""
    from collections import Counter

    def count(pressure):
        remaining = free.copy()
        for i in range(limit):
            possible = [g for g in groups if all(remaining[k] > 0 for k in g)]
            if not possible:
                return i
            group = min(possible, key=lambda g: (
                pressure.get(g, 0), len(g), -min(remaining[k] for k in g), g))
            for key in group:
                remaining[key] -= 1
        return limit

    shortest = count({})
    if shortest == limit or len(groups) < 3:
        return shortest
    # Prefer routes that leave contested pools free. Keep the original
    # result if this heuristic would reduce the number of checks.
    uses = Counter(k for g in groups if all(free[x] for x in g) for k in g)
    penalty = {g: sum(max(uses[k] - free[k], 0) for k in g) for g in groups}
    return max(shortest, count(penalty))
