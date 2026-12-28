"""Public entry point. Production effects intentionally require native adapters."""

from __future__ import annotations

from dataclasses import asdict
import argparse
import json
from pathlib import Path
from threading import Event
import signal

from .frontier import read_frontier
from .bureau import BureauReadClient, BureauEventSource, ReadOnlyAuthority
from .core import Coordinator
from .service import serve


def main() -> int:
    parser = argparse.ArgumentParser(prog="moneypenny")
    commands = parser.add_subparsers(dest="command", required=True)
    inspect = commands.add_parser("inspect", help="read advisory Bureau frontier without effects")
    inspect.add_argument("--bureau", type=Path, required=True)
    inspect.add_argument("--resource", required=True)
    watch = commands.add_parser("watch", help="read native Bureau events and reconcile scoped tasks; no effects")
    watch.add_argument("--bureau", type=Path, required=True)
    watch.add_argument("--resource", action="append", required=True)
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
        client = BureauReadClient(args.bureau)
        source = BureauEventSource(client, tuple(args.resource), stop, poll_seconds=args.poll_seconds)
        authority = ReadOnlyAuthority(client)
        coordinator = Coordinator(authority, "penny-read-only", advisory_only=True)

        def report(wake, result):
            observation = authority.last_observation
            if observation is None or observation.task_id != wake.task_id:
                raise RuntimeError("observation/report binding mismatch")
            print(json.dumps({
                "schema_version": 1, "advisory_only": True, "dispatch_authorized": False,
                "task_id": wake.task_id, "event_id": wake.event_id,
                "canonical_observation": asdict(observation),
                "source_complete_for_effects": False,
                "decision": asdict(result.decision),
            }), flush=True)

        if args.once:
            for wake in source.reconcile():
                report(wake, coordinator.handle(wake))
            return 0
        serve(coordinator, source, stop, report, reconciliation_seconds=args.reconcile_seconds)
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
