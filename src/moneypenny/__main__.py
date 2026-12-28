"""Public entry point. Production effects intentionally require native adapters."""

from __future__ import annotations

from dataclasses import asdict
import argparse
import json
from pathlib import Path

from .frontier import read_frontier


def main() -> int:
    parser = argparse.ArgumentParser(prog="moneypenny")
    commands = parser.add_subparsers(dest="command", required=True)
    inspect = commands.add_parser("inspect", help="read advisory Bureau frontier without effects")
    inspect.add_argument("--bureau", type=Path, required=True)
    inspect.add_argument("--resource", required=True)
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
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
