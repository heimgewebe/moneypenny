"""Public entry point. Production effects intentionally require native adapters."""

from __future__ import annotations

from dataclasses import asdict
import argparse
import json
from pathlib import Path
from threading import Event
import signal
import math
import subprocess
import sys

from .portfolio import Portfolio

from .frontier import read_frontier
from .bureau import Pins, BureauReadClient, BureauEventSource, ReadOnlyAuthority
from .coordination_evidence import prepare_claim_expectation
from .core import Coordinator
from .service import diagnostic, observe_one, serve


def main() -> int:
    parser = argparse.ArgumentParser(prog="moneypenny")
    commands = parser.add_subparsers(dest="command", required=True)
    inspect = commands.add_parser("inspect", help="read advisory Bureau frontier without effects")
    inspect.add_argument("--bureau", type=Path, required=True)
    inspect.add_argument("--resource", required=True)
    watch = commands.add_parser("watch", help="read native Bureau events and reconcile scoped tasks; no effects")
    watch.add_argument("--bureau", type=Path, required=True)
    mode = watch.add_mutually_exclusive_group(required=True)
    mode.add_argument("--resource", action="append")
    mode.add_argument("--portfolio", action="store_true", help="rank native work and reconcile the leading bound PR")
    watch.add_argument("--verify-run", help="inspect one existing verification (exit 0 verify, 1 held, 2 error, 3 review. JSON controls, never dispatch)")
    watch.add_argument("--gh", type=Path)
    watch.add_argument("--gh-sha256")
    watch.add_argument("--grabowski-python", type=Path,
                       help="absolute operator interpreter for the inventory CLI")
    watch.add_argument("--capacity", action="store_true", help="read installed Grabowski capacity for scope checks")
    watch.add_argument("--bureau-sha256")
    watch.add_argument("--bureau-commit")
    watch.add_argument("--follow-manifest", type=Path,
                       help="track verified immutable Bureau releases between scans")
    watch.add_argument("--package-sha256")
    watch.add_argument("--state", type=Path)
    watch.add_argument("--once", action="store_true", help="one reconciliation, then exit")
    watch.add_argument("--poll-seconds", type=float, default=5)
    watch.add_argument("--reconcile-seconds", type=float, default=60)
    args = parser.parse_args()
    if args.command == "inspect":
        tasks = read_frontier(args.bureau, args.resource)
        print(json.dumps({
            "schema_version": 1,
            "advisory_only": True,
            "dispatch_authorized": False,
            "tasks": [asdict(task) for task in tasks],
            "does_not_establish": [
                "revision-bound execution authority", "live PR status",
                "task completion", "production readiness",
            ],
        }, ensure_ascii=False))
        return 0
    if args.command == "watch":
        stop = Event()
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, lambda *_: stop.set())
        if not (math.isfinite(args.poll_seconds) and math.isfinite(args.reconcile_seconds)
                and args.poll_seconds >= 1 and args.reconcile_seconds >= 5):
            parser.error("require finite polling >= 1s and reconciliation >= 5s")
        if not args.bureau_sha256 or not args.state:
            parser.error("watch requires --bureau-sha256 and --state")
        if args.follow_manifest:
            if args.bureau_commit is not None or args.package_sha256 is not None:
                parser.error("choose either --follow-manifest or a fixed release")
        elif not args.bureau_commit or not args.package_sha256:
            parser.error("provide both release pins or --follow-manifest")
        pins = Pins(args.bureau_sha256, args.bureau_commit or "", args.package_sha256 or "",
                    args.state, args.follow_manifest)
        if args.verify_run is not None and not (args.portfolio and args.once):
            parser.error("--verify-run requires --portfolio --once")
        if args.portfolio:
            if not args.gh:
                parser.error("--portfolio requires --gh")
            if args.grabowski_python and not args.grabowski_python.is_absolute():
                parser.error("--grabowski-python needs an absolute path")
            portfolio = Portfolio(args.bureau, args.gh, pins, gh_sha256=args.gh_sha256)
            previous, delay = None, args.reconcile_seconds
            while not stop.is_set():
                try:
                    catalog = None
                    capacity_error = None
                    if args.capacity:
                        try:
                            # Isolated installed module, no shell or user import path.
                            result = subprocess.run(
                                [str(args.grabowski_python or sys.executable), "-I", "-B", "-m",
                                 "grabowski_coding_agent_router_cli", "inventory"],
                                capture_output=True, check=True, timeout=30)
                            if len(result.stdout) > 2_000_000:
                                raise ValueError("oversized catalog")
                            catalog = json.loads(result.stdout)
                            if not isinstance(catalog, dict):
                                raise ValueError("invalid catalog")
                        except (ValueError, TypeError, OSError, subprocess.SubprocessError) as exc:
                            capacity_error = diagnostic(exc)
                            catalog = {}  # No scope checks. Existing work can still be verified.
                    record = portfolio.scan(catalog=catalog, verify_run=args.verify_run)
                    if capacity_error:
                        record["capacity"]["reason"] = capacity_error
                except (ValueError, TypeError, OSError, subprocess.SubprocessError) as exc:
                    record = {"advisory_only": True, "dispatch_authorized": False,
                              "error": type(exc).__name__, "reason": diagnostic(exc), "decision": {"action": "wait"}}
                print(json.dumps(record), flush=True)
                if args.once:
                    if "error" in record:
                        return 2
                    if args.verify_run is not None:
                        return {"verify": 0, "review": 3}.get(record["decision"]["action"], 1)
                    return 0
                delay = (min(max(300, args.reconcile_seconds), delay * 2)
                         if previous == record else args.reconcile_seconds)
                previous = record
                stop.wait(delay)
            return 0
        if args.capacity or args.gh or args.gh_sha256 or args.grabowski_python:
            parser.error("capacity and GitHub lookup require --portfolio")
        client = BureauReadClient(args.bureau, pins)
        source = BureauEventSource(client, tuple(args.resource), stop, poll_seconds=args.poll_seconds)
        authority = ReadOnlyAuthority(client)
        coordinator = Coordinator(authority, "penny-read-only", advisory_only=True)

        def report(wake, result):
            observation = authority.last_observation
            if observation is None or observation.task_id != wake.task_id:
                raise RuntimeError("observation/report binding mismatch")
            # A stale frontier can only supply a candidate for native CAS.
            claim = prepare_claim_expectation(observation, source.known[wake.task_id])
            print(json.dumps({
                "schema_version": 1, "advisory_only": True,
                "expected_claim": claim.expected_claim() if claim else None, "dispatch_authorized": False,
                "bureau_commit": client.pins.commit,
                "task_id": wake.task_id, "event_id": wake.event_id,
                "canonical_observation": asdict(observation),
                "source_complete_for_effects": False,
                "decision": asdict(result.decision),
            }), flush=True)

        if args.once:
            successful = True
            try:
                for wake in source.reconcile():
                    if not observe_one(coordinator, wake, report):
                        successful = False
            except (ValueError, TypeError, OSError, subprocess.SubprocessError) as exc:
                print(json.dumps({"dispatch_authorized": False, "error": type(exc).__name__, "reason": diagnostic(exc)}), file=sys.stderr)
                return 2
            return 0 if successful else 2
        serve(coordinator, source, stop, report, reconciliation_seconds=args.reconcile_seconds)
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
