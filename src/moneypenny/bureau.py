"""Read-only native Bureau snapshot and committed event stream adapter.

No event queue or task state is persisted here. An initial high-water anchor
is captured before reconciliation; a gap or changed anchor requires a new
scan. All observations remain advisory until the native effect authority is
implemented and independently verified.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import subprocess
from threading import Event
from time import monotonic
from typing import Callable, Iterable

from .core import ClaimExpectation, Decision, Fence, Receipt, Snapshot, Wake
from .frontier import AdvisoryTask, parse_frontier, validate_resource

_DIGEST = re.compile(r"[0-9a-f]{64}")
_ID = re.compile(r"[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+")
_MAX_ID = (1 << 63) - 1


def _integer(value: object, *, minimum: int = 0, maximum: int = _MAX_ID) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError("invalid native integer")
    return value


def _digest(value: object, *, optional: bool = False) -> str | None:
    if value is None and optional:
        return None
    if not isinstance(value, str) or not _DIGEST.fullmatch(value):
        raise ValueError("invalid native digest")
    return value


def _task_id(value: object) -> str:
    if not isinstance(value, str) or len(value) > 128 or not _ID.fullmatch(value):
        raise ValueError("invalid exact task identity")
    return value


def _object(value: object) -> dict:
    if not isinstance(value, dict):
        raise ValueError("native object required")
    return value


def _result(raw: str, kind: str, returncode: int) -> dict:
    if len(raw.encode("utf-8")) > 2_000_000:
        raise ValueError("native envelope exceeds size boundary")
    envelope = _object(json.loads(raw))
    result = _object(envelope.get("result"))
    source = _object(result.get("source"))
    if (envelope.get("schema_version") != 1 or result.get("schema_version") != 1
            or result.get("kind") != kind or source.get("system") != "bureau"
            or result.get("read_only") is not True
            or result.get("dispatch_authorized") is not False
            or not isinstance(source.get("package_version"), str)
            or (source.get("state_schema_version") not in (6, 7)
                and result.get("status") != "unavailable")
            or not isinstance(result.get("does_not_establish"), list)
            or not all(isinstance(v, str) for v in result["does_not_establish"])):
        raise ValueError("unsupported Bureau read contract")
    if result.get("status") not in {"ok", "unavailable", "task_spec_missing",
                                    "cursor_gap", "cursor_rewound"}:
        raise ValueError("unknown Bureau read status")
    if (returncode == 0) != (result["status"] == "ok") or returncode not in (0, 2):
        raise ValueError("native read status/exit mismatch")
    return result


@dataclass(frozen=True)
class Observation:
    task_id: str
    status: str
    observation_sha256: str | None
    spec_revision: int | None
    spec_sha256: str | None
    declared_state: str | None
    status_state: str | None
    active_run_id: str | None
    external_state: str | None
    next_claim_attempt: int | None
    successor_event_id: int | None = None

    def snapshot(self) -> Snapshot:
        # This native read does not prove live PR/CI, dependencies, leases,
        # route entitlement or the effect CAS. Never manufacture completeness.
        return Snapshot(
            task_id=self.task_id, revision=self.observation_sha256 or "",
            state=self.status_state or self.declared_state or "unknown",
            active_writer=self.active_run_id is not None,
            uncertain_delivery=self.external_state in ("dispatch-uncertain", "unknown", "dispatching"),
            source_complete=False,
        )


def parse_snapshot(raw: str, task_id: str, returncode: int) -> Observation:
    result = _result(raw, "bureau.coordination_snapshot", returncode)
    if result.get("task_id") != _task_id(task_id):
        raise ValueError("task substitution")
    if result["status"] not in ("ok", "unavailable", "task_spec_missing"):
        raise ValueError("wrong snapshot status")
    row = result.get("observation")
    digest = _digest(result.get("operational_observation_sha256"), optional=True)
    if result["status"] == "unavailable":
        if row is not None or digest is not None:
            raise ValueError("unavailable observation has data")
        return Observation(task_id, result["status"], None, None, None, None, None, None, None, None)
    row = _object(row)
    if row.get("task_id") != task_id or digest is None:
        raise ValueError("snapshot binding invalid")
    canonical = json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if sha256(canonical.encode()).hexdigest() != digest:
        raise ValueError("native observation digest mismatch")
    spec = row.get("task_spec")
    if result["status"] == "ok":
        spec = _object(spec)
        revision = _integer(spec.get("revision"), minimum=1)
        spec_sha = _digest(spec.get("spec_sha256"))
        declared = spec.get("declared_state")
    else:
        if spec is not None:
            raise ValueError("missing spec has data")
        revision = spec_sha = declared = None
    status = row.get("task_status")
    status_state = _object(status).get("state") if status is not None else None
    run = row.get("active_run")
    active = _object(run).get("run_id") if run is not None else None
    external = _object(run).get("external_state") if run is not None else None
    if run is not None and (not isinstance(active, str) or not active):
        raise ValueError("active run missing identity")
    if not all(v is None or isinstance(v, str) for v in (declared, status_state, external)):
        raise ValueError("invalid native state")
    successor = run.get("latest_verification_successor_event_id") if run else None
    if successor is not None:
        _integer(successor, minimum=1)
    attempt = _integer(row.get("next_claim_attempt"), minimum=1)
    return Observation(task_id, result["status"], digest, revision, spec_sha,
                       declared, status_state, active, external, attempt, successor)


@dataclass(frozen=True)
class Cursor:
    after: int = 0
    anchor: str | None = None
    through: int | None = None
    limit: int = 50

    def __post_init__(self):
        _integer(self.after)
        _integer(self.limit, minimum=1, maximum=100)
        if self.through is not None:
            _integer(self.through, minimum=self.after)
        if self.anchor is not None:
            if not self.after:
                raise ValueError("zero cursor cannot have anchor")
            _digest(self.anchor)


@dataclass(frozen=True)
class BureauEvent:
    event_id: int
    event_type: str | None
    task_id: str | None
    run_id: str | None = None


@dataclass(frozen=True)
class Page:
    status: str
    reason: str | None
    high_water: int | None
    through: int | None
    after: int | None
    anchor: str | None
    anchor_verified: bool
    has_more: bool | None
    events: tuple[BureauEvent, ...]

    def successor(self, cursor: Cursor) -> Cursor:
        if self.status != "ok" or self.after is None:
            raise ValueError("cannot advance unavailable cursor")
        if cursor.anchor and not self.anchor_verified:
            raise ValueError("native cursor anchor was not verified")
        return Cursor(self.after, self.anchor, self.through if self.has_more else None, cursor.limit)


def parse_events(raw: str, cursor: Cursor, returncode: int) -> Page:
    r = _result(raw, "bureau.coordination_events", returncode)
    if (_integer(r.get("after_event_id")) != cursor.after
            or _integer(r.get("limit"), minimum=1, maximum=100) != cursor.limit):
        raise ValueError("cursor substitution")
    high = r.get("high_water_event_id")
    through = r.get("through_event_id")
    if high is not None:
        _integer(high)
    if through is not None:
        _integer(through)
    events = r.get("events")
    if not isinstance(events, list) or len(events) > cursor.limit:
        raise ValueError("unbounded event page")
    verified = r.get("anchor_verified")
    if type(verified) is not bool:
        raise ValueError("unknown anchor status")
    if r["status"] != "ok":
        if r["status"] not in ("unavailable", "cursor_gap", "cursor_rewound"):
            raise ValueError("wrong event status")
        if events or r.get("next_after_event_id") is not None or r.get("next_anchor_sha256") is not None:
            raise ValueError("failed page attempts advancement")
        return Page(r["status"], r.get("reason"), high, through, None, None, False, None, ())
    if high is None or through is None or through > high or (cursor.through is not None and through != cursor.through):
        raise ValueError("native high-water mismatch")
    after = _integer(r.get("next_after_event_id"), minimum=cursor.after, maximum=through)
    if after != min(through, cursor.after + cursor.limit):
        raise ValueError("cursor skipped raw page")
    anchor = _digest(r.get("next_anchor_sha256"), optional=after == 0)
    if after == 0 and anchor is not None:
        raise ValueError("zero cursor has anchor")
    if cursor.anchor and not verified:
        raise ValueError("anchor not verified despite successful page")
    if verified and cursor.anchor is None:
        raise ValueError("unrequested anchor verification")
    more = r.get("has_more")
    if type(more) is not bool or more != (after < through):
        raise ValueError("invalid pagination boundary")
    filtered = _integer(r.get("filtered_count"), maximum=cursor.limit)
    if filtered + len(events) != after - cursor.after:
        raise ValueError("raw cursor accounting mismatch")
    result = []
    last = cursor.after
    for row in events:
        row = _object(row)
        eid = _integer(row.get("event_id"), minimum=last + 1, maximum=after)
        last = eid
        task = row.get("task_id")
        if task is not None:
            _task_id(task)
        event_type = row.get("event_type")
        if event_type is not None and not isinstance(event_type, str):
            raise ValueError("invalid event type")
        run_id = row.get("run_id")
        if run_id is not None and not isinstance(run_id, str):
            raise ValueError("invalid event run")
        result.append(BureauEvent(eid, event_type, task, run_id))
    return Page("ok", None, high, through, after, anchor, verified, more, tuple(result))


@dataclass(frozen=True)
class Pins:
    launcher: str
    commit: str
    package: str
    state: Path
    follow_manifest: Path | None = None
    scan_digest: str | None = None

    def for_scan(self, executable: Path) -> Pins:
        path = self.follow_manifest
        if path is None:
            return self
        if not path.is_absolute() or path.is_symlink() or not path.is_file():
            raise SourceMismatch("invalid deployment manifest path")
        raw = path.read_bytes()
        manifest = _object(json.loads(raw))
        commit = manifest.get("source_commit")
        if (manifest.get("kind") != "bureau_runtime_deployment"
                or type(manifest.get("schema_version")) is not int
                or manifest["schema_version"] != 1
                or manifest.get("launcher_path") != str(executable)
                or not isinstance(commit, str) or not re.fullmatch("[0-9a-f]{40}", commit)):
            raise SourceMismatch("invalid deployment manifest")
        return Pins(self.launcher, commit, _digest(manifest.get("package_tree_sha256")),
                    self.state, path, sha256(raw).hexdigest())

    def check_manifest(self) -> None:
        path = self.follow_manifest
        if path is not None and (not self.scan_digest or path.is_symlink() or not path.is_file()
                                 or sha256(path.read_bytes()).hexdigest() != self.scan_digest):
            raise SourceMismatch("deployment changed during scan")

    def verify(self, identity: dict) -> None:
        m = _object(identity.get("manifest"))
        self.check_manifest()
        if self.follow_manifest is not None and (
                m.get("sha256") != self.scan_digest or m.get("path") != str(self.follow_manifest)):
            raise SourceMismatch("unexpected active manifest")
        module = _object(identity.get("module"))
        state = _object(identity.get("state"))
        if (identity.get("kind") != "bureau_runtime_identity"
                or m.get("valid") is not True or module.get("source_kind") != "immutable-release"
                or not re.fullmatch(r"[a-f0-9]{40}", self.commit) or m.get("source_commit") != self.commit
                or m.get("package_tree_sha256") != _digest(self.package)
                or m.get("observed_package_tree_sha256") != self.package
                or state.get("integrity") != "ok" or state.get("available") is not True
                or type(state.get("schema_version")) is not int
                or state.get("schema_version") not in (6, 7)
                or not self.state.is_absolute() or state.get("path") != str(self.state)):
            raise ValueError("unexpected Bureau release or StateStore")


class SourceMismatch(ValueError):
    """Stop the complete scan if the native source is no longer trusted."""


class BureauReadClient:
    def __init__(self, executable: Path, pins: Pins, *, timeout: float = 30):
        if not executable.is_absolute() or not executable.is_file() or not pins.state.is_absolute():
            raise ValueError("absolute launcher and state required")
        self.executable, self.timeout, self.pins = executable, timeout, pins
        self._identity: dict | None = None

    def begin_scan(self) -> None:
        if self.pins.follow_manifest is not None:
            self._identity = None
            self.pins = self.pins.for_scan(self.executable)

    def _checked(self, *args: str) -> tuple[subprocess.CompletedProcess, dict]:
        self.pins.check_manifest()
        if sha256(self.executable.read_bytes()).hexdigest() != _digest(self.pins.launcher):
            raise SourceMismatch("unexpected Bureau executable")
        proc = subprocess.run([str(self.executable), "--json-envelope", "--state-db",
                               str(self.pins.state), *args],
                              capture_output=True, text=True, timeout=self.timeout)
        self.pins.check_manifest()
        if len(proc.stdout.encode()) > 2_000_000:
            raise ValueError("oversized reply")
        envelope = _object(json.loads(proc.stdout))
        if type(envelope.get("schema_version")) is not int or envelope["schema_version"] != 1:
            raise ValueError("unknown envelope")
        return proc, envelope

    def full(self, *args: str) -> dict:
        proc, envelope = self._checked(*args)
        try:
            identity = _object(envelope.get("runtime_identity"))
            self.pins.verify(identity)
        except ValueError as exc:
            self._identity = None
            raise SourceMismatch("runtime identity changed") from exc
        proc.check_returncode()
        if "result" not in envelope:
            raise ValueError("missing result")
        self._identity = identity
        return envelope

    def _manifest(self) -> None:
        # #2560 intentionally omits the registry scan and integrity check in
        # its fast reads. Verify the pinned deployment across both boundaries.
        if self._identity is None:
            self.full("runtime-identity")
        manifest = self._identity["manifest"]
        path = Path(manifest.get("path") or "")
        if (not path.is_absolute() or path.is_symlink() or not path.is_file()
                or sha256(path.read_bytes()).hexdigest() != _digest(manifest.get("sha256"))):
            self._identity = None
            raise SourceMismatch("deployment changed during observation")

    def _invoke(self, *args: str) -> subprocess.CompletedProcess:
        self._manifest()
        proc, envelope = self._checked(*args)
        self._manifest()
        small = _object(envelope.get("runtime_identity"))
        source = _object(_object(envelope.get("result")).get("source"))
        version = self._identity["module"].get("package_version")
        schema = self._identity["state"]["schema_version"]
        runtime_schema = _object(small.get("state")).get("schema_version", False)
        result_schema = source.get("state_schema_version", False)
        # Bureau can report a failed read before it opens the StateStore.
        # Only an empty, non-advancing event failure may lack both schemas.
        result = envelope["result"]
        unavailable = (args[0] == "coordination-events" and proc.returncode == 2
                       and result.get("status") == "unavailable"
                       and runtime_schema is None and result_schema is None
                       and result.get("high_water_event_id") is None
                       and result.get("anchor_verified") is False)
        verified = (type(runtime_schema) is int and type(result_schema) is int
                    and runtime_schema == result_schema == schema)
        if (not isinstance(version, str) or not version
                or _object(small.get("module")).get("package_version") != version
                or source.get("package_version") != version
                or not (verified or unavailable)):
            self._identity = None
            raise SourceMismatch("coordination source changed")
        return proc

    def snapshot(self, task_id: str) -> Observation:
        p = self._invoke("coordination-snapshot", _task_id(task_id))
        return parse_snapshot(p.stdout, task_id, p.returncode)

    def events(self, cursor: Cursor) -> Page:
        args = ["coordination-events", "--after", str(cursor.after), "--limit", str(cursor.limit)]
        if cursor.through is not None:
            args += ["--through", str(cursor.through)]
        if cursor.anchor is not None:
            args += ["--anchor-sha256", cursor.anchor]
        p = self._invoke(*args)
        return parse_events(p.stdout, cursor, p.returncode)

    def frontier(self, resource: str) -> tuple[AdvisoryTask, ...]:
        validate_resource(resource)
        return parse_frontier(json.dumps(self.full("frontier", "--resource", resource)))


class ReadOnlyAuthority:
    """Explicitly cannot acquire fences, invoke models, or execute effects."""
    def __init__(self, client: BureauReadClient):
        self.client = client
        self.last_observation: Observation | None = None

    def read(self, task_id: str) -> Snapshot:
        self.last_observation = self.client.snapshot(task_id)
        return self.last_observation.snapshot()

    def acquire(self, task_id: str, revision: str, owner: str) -> Fence | None:
        return None

    def revalidate(self, fence: Fence) -> bool:
        return False

    def receipt(self, operation_id: str) -> Receipt | None:
        return None

    def prepare_dispatch(self, fence: Fence, claim: ClaimExpectation, decision: Decision) -> Receipt:
        raise RuntimeError("native write authority is not configured")

    def apply(self, fence: Fence, intent: Receipt, decision: Decision) -> Receipt:
        raise RuntimeError("native write authority is not configured")

    def release(self, fence: Fence) -> None:
        raise RuntimeError("native write authority is not configured")


class BureauEventSource:
    """Adapt committed Bureau pages to process-local wake hints and re-scan."""
    def __init__(self, client: BureauReadClient, resources: tuple[str, ...], stop: Event,
                 *, poll_seconds: float = 5, clock: Callable[[], float] = monotonic):
        if not resources or not math.isfinite(poll_seconds) or poll_seconds < 1:
            raise ValueError("resources and positive poll interval required")
        self.client, self.resources, self.stop = client, resources, stop
        self.poll_seconds, self.clock = poll_seconds, clock
        self.idle_seconds = poll_seconds
        self.cursor: Cursor | None = None
        self.known: dict[str, AdvisoryTask] = {}
        self.pending: deque[Wake] = deque()
        self.pages = 0

    def reconcile(self) -> Iterable[Wake]:
        # Take the stream high water BEFORE the resource scan; tasks created
        # during the scan are seen again from the cursor. Duplicate wakes are
        # harmless, and a process restart scans from the canonical authority.
        if isinstance(self.client, BureauReadClient):
            self.client.begin_scan()
        high = self.client.events(Cursor(0, None, 0, 1)).high_water
        boundary = self.client.events(Cursor(high, None, high, 1)) if high is not None else None
        if boundary is not None and boundary.status == "ok" and boundary.after is not None:
            cursor = Cursor(boundary.after, boundary.anchor)
        else:
            cursor = None
        tasks = {}
        for resource in self.resources:
            for task in self.client.frontier(resource):
                key = _task_id(task.task_id)
                if key in tasks and tasks[key] != task:
                    raise ValueError("conflicting frontier observations")
                tasks[key] = task
        self.cursor, self.known = cursor, tasks
        self.idle_seconds = self.poll_seconds
        self.pending.clear()
        generation = f"{high}:{cursor.anchor if cursor else 'unavailable'}"
        return tuple(Wake(f"reconcile:{generation}", t) for t in tasks)

    def advance(self) -> None:
        if self.cursor is None:
            # When the stream is unavailable, the service's periodic scan is
            # the retry authority. Do not rediscover all tasks in a busy loop.
            return
        page = self.client.events(self.cursor)
        if page.status != "ok":
            self.pending.extend(self.reconcile())
            return
        self.cursor = page.successor(self.cursor)
        relevant = {e.task_id: e.event_id for e in page.events if e.task_id in self.known}
        self.idle_seconds = (self.poll_seconds if relevant else
                             min(max(30.0, self.poll_seconds), self.idle_seconds * 2))
        # A changed TaskSpec can move a known task out of scope.
        if any(e.event_type == "task-spec-revision-set" and e.task_id in self.known
               for e in page.events):
            self.pending.extend(self.reconcile())
            return
        # Foreign/unattributed events are covered by the periodic frontier
        # scan. At most one wake per known task on this bounded page.
        self.pending.extend(Wake(f"bureau:{eid}", task) for task, eid in relevant.items())

    def next(self, timeout: float) -> Wake | None:
        deadline = self.clock() + max(0, timeout)
        while not self.stop.is_set():
            if self.pending:
                return self.pending.popleft()
            if self.clock() >= deadline:
                return None
            if self.cursor is None:
                self.stop.wait(max(0, deadline - self.clock()))
                return None
            if self.pages >= 4:
                self.stop.wait(min(self.poll_seconds, max(0, deadline - self.clock())))
                self.pages = 0
                continue
            self.advance()
            self.pages += 1
            if self.pending:
                continue
            if self.cursor is not None and self.cursor.through is not None:
                continue
            self.stop.wait(min(self.idle_seconds, max(0, deadline - self.clock())))
            self.pages = 0
        return None
