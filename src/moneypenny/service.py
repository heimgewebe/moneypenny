"""Independent event-driven service loop with authority-provided recovery scan.

The event source and reconciliation scan are adapters of canonical authority.
No in-memory queue is treated as durable and no local task state is persisted.
"""
from __future__ import annotations

import logging
import math
import subprocess
from threading import Event
from time import monotonic
from typing import Callable, Iterable, Protocol

from .core import Coordinator, Result, Wake


class Source(Protocol):
    def next(self, timeout: float) -> Wake | None: ...
    def reconcile(self) -> Iterable[Wake]: ...


def diagnostic(exc: Exception) -> str:
    """Bounded operator hints without argv, paths, response bodies or credentials."""
    if isinstance(exc, subprocess.TimeoutExpired):
        return "native read timed out"
    if isinstance(exc, subprocess.CalledProcessError):
        return f"native read exited with status {exc.returncode}"
    if isinstance(exc, OSError):
        return f"native I/O failed (errno {exc.errno})"
    if isinstance(exc, ValueError):
        if type(exc).__name__ == "SourceMismatch":
            return "source identity changed; check launcher, release, manifest, gh and StateStore"
        return "invalid native response or unexpected schema"
    return "unexpected response type"


def observe_one(coordinator: Coordinator, wake: Wake, report: Callable[[Wake, Result], None]) -> bool:
    """A broken advisory read cannot starve the next task. Never swallow effects."""
    try:
        result = coordinator.handle(wake)
    except (OSError, ValueError, TypeError, subprocess.SubprocessError) as exc:
        if not coordinator.advisory_only:
            raise
        logging.warning("task %s: %s (%s)", wake.task_id, diagnostic(exc), type(exc).__name__)
        return False
    report(wake, result)
    return True


def serve(
    coordinator: Coordinator,
    source: Source,
    stop: Event,
    report: Callable[[Wake, Result], None],
    *,
    reconciliation_seconds: float = 60,
    clock: Callable[[], float] = monotonic,
) -> None:
    if not math.isfinite(reconciliation_seconds) or reconciliation_seconds <= 0:
        raise ValueError("positive reconciliation interval required")
    # Reconcile after restart, then periodically even if the wake stream never
    # goes idle. A wake is a hint, not proof that all prior wakes arrived.
    next_scan = clock()
    while not stop.is_set():
        try:
            now = clock()
            if now >= next_scan:
                for recovered in source.reconcile():
                    if stop.is_set():
                        return
                    observe_one(coordinator, recovered, report)
                next_scan = clock() + reconciliation_seconds
            timeout = max(0.0, next_scan - clock())
            wake = source.next(timeout)
            if stop.is_set():
                return
            if wake is not None:
                observe_one(coordinator, wake, report)
            else:
                remaining = max(0.0, next_scan - clock())
                if remaining:
                    stop.wait(remaining)
        except (OSError, ValueError, TypeError, subprocess.SubprocessError) as exc:
            if not coordinator.advisory_only:
                raise
            logging.warning("%s (%s), scheduling full rescan", diagnostic(exc), type(exc).__name__)
            stop.wait(min(60, max(5, reconciliation_seconds)))
            next_scan = clock()
