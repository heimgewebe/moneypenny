"""Bounded read-only adapter for the existing Bureau CLI frontier."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
import subprocess
from typing import Any


@dataclass(frozen=True)
class AdvisoryTask:
    task_id: str
    title: str
    state: str
    advisory_eligible: bool
    claim_reasons: tuple[str, ...]


def parse_frontier(raw: str) -> tuple[AdvisoryTask, ...]:
    if len(raw.encode("utf-8")) > 2_000_000:
        raise ValueError("frontier exceeds bounded adapter input")
    envelope: Any = json.loads(raw)
    if not isinstance(envelope, dict) or envelope.get("schema_version") != 1:
        raise ValueError("unrecognized Bureau envelope")
    rows = envelope.get("result")
    if not isinstance(rows, list) or len(rows) > 10_000:
        raise ValueError("unrecognized or unbounded Bureau frontier")
    result: list[AdvisoryTask] = []
    ids: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("invalid frontier row")
        task_id, title, state = (row.get(k) for k in ("task_id", "title", "effective_state"))
        reasons = row.get("claim_reasons")
        eligible = row.get("eligible")
        if (
            not all(isinstance(v, str) and v for v in (task_id, title, state))
            or type(eligible) is not bool
            or not isinstance(reasons, list)
            or not all(isinstance(r, str) for r in reasons)
            or task_id in ids
        ):
            raise ValueError("malformed or duplicate frontier row")
        ids.add(task_id)
        result.append(AdvisoryTask(task_id, title, state, eligible, tuple(reasons)))
    return tuple(result)


def validate_resource(resource: str) -> None:
    if not re.fullmatch(r"repo\.[a-z0-9][a-z0-9._-]{0,80}", resource):
        raise ValueError("exact repo.* resource required")


def read_frontier(executable: Path, resource: str, *, timeout: float = 30) -> tuple[AdvisoryTask, ...]:
    """Run only the known read-only command through an operator-selected absolute launcher."""
    if not executable.is_absolute() or not executable.is_file():
        raise ValueError("explicit existing absolute Bureau launcher required")
    validate_resource(resource)
    result = subprocess.run(
        [str(executable), "--json", "frontier", "--resource", resource],
        check=True, capture_output=True, text=True, timeout=timeout,
    )
    return parse_frontier(result.stdout)
