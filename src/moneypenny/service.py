"""Independent event-driven service loop with authority-provided recovery scan.

The event source and reconciliation scan are adapters of canonical authority.
No in-memory queue is treated as durable and no local task state is persisted.
"""
from __future__ import annotations

from threading import Event
from typing import Callable, Iterable, Protocol

from .core import Coordinator, Result, Wake


class Source(Protocol):
    def next(self, timeout: float) -> Wake | None: ...
    def reconcile(self) -> Iterable[Wake]: ...


def serve(
    coordinator: Coordinator,
    source: Source,
    stop: Event,
    report: Callable[[Wake, Result], None],
    *,
    reconciliation_seconds: float = 60,
) -> None:
    if reconciliation_seconds <= 0:
        raise ValueError("positive reconciliation interval required")
    # Always reconcile after process restart before trusting new wake delivery.
    for wake in source.reconcile():
        if stop.is_set():
            return
        report(wake, coordinator.handle(wake))
    while not stop.is_set():
        wake = source.next(reconciliation_seconds)
        if stop.is_set():
            return
        if wake is None:
            # Native adapter controls the bounded recoverable frontier.
            for recovered in source.reconcile():
                if stop.is_set():
                    return
                report(recovered, coordinator.handle(recovered))
        else:
            report(wake, coordinator.handle(wake))
