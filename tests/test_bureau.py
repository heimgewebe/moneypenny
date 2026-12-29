from hashlib import sha256
import json
from threading import Event
import unittest

from moneypenny.bureau import (BureauEvent, BureauEventSource, Cursor, Page,
                              parse_events, parse_snapshot)
from moneypenny.frontier import AdvisoryTask

T = "PENNY-T001"
D = "a" * 64
A = "b" * 64
B = "c" * 64

def envelope(kind, **fields):
    return json.dumps({"schema_version": 1, "result": {
        "schema_version": 1, "kind": kind, "source": {"system": "bureau", "package_version": "0.2.1", "state_schema_version": 7},
        "read_only": True, "dispatch_authorized": False, "does_not_establish": ["claim"],
        "status": "ok", **fields}})

def snapshot(**changes):
    row = {"task_id": T, "task_spec": {"revision": 1, "spec_sha256": D, "declared_state": "ready"},
           "task_status": None, "active_run": None, "next_claim_attempt": 1}
    canonical = json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return envelope("bureau.coordination_snapshot", task_id=T,
        operational_observation_sha256=sha256(canonical.encode()).hexdigest(),
        observation=row, **changes)

def page(**changes):
    fields = dict(after_event_id=7, limit=2, high_water_event_id=9, through_event_id=9,
                  next_after_event_id=9, next_anchor_sha256=B, anchor_verified=True,
                  has_more=False, filtered_count=1,
                  events=[{"event_id": 8, "event_type": "run-completed", "task_id": T}])
    fields.update(changes)
    return envelope("bureau.coordination_events", **fields)

class Tests(unittest.TestCase):
    def test_native_snapshot_never_claims_effect_authority(self):
        obs = parse_snapshot(snapshot(), T, 0)
        self.assertEqual(obs.spec_revision, 1)
        self.assertFalse(obs.snapshot().source_complete)

    def test_snapshot_identity_mismatch(self):
        with self.assertRaises(ValueError):
            parse_snapshot(snapshot(), "PENNY-T002", 0)

    def test_snapshot_digest_mismatch(self):
        raw = json.loads(snapshot())
        raw["result"]["observation"]["task_spec"]["revision"] = 2
        with self.assertRaises(ValueError):
            parse_snapshot(json.dumps(raw), T, 0)

    def test_stream_unavailable_does_not_busy_reconcile(self):
        class Client:
            def events(self, c): raise AssertionError("no event calls until next periodic scan")
        s = BureauEventSource(Client(), ("repo.magic",), Event())
        s.advance()
        self.assertIsNone(s.next(0.001))

    def test_page_anchor_and_accounting(self):
        cursor = Cursor(7, A, None, 2)
        p = parse_events(page(), cursor, 0)
        self.assertEqual(p.successor(cursor), Cursor(9, B, None, 2))
        for changes in ({"anchor_verified": False}, {"filtered_count": 0},
                        {"next_anchor_sha256": None}, {"next_after_event_id": 8},
                        {"dispatch_authorized": True}):
            with self.assertRaises(ValueError):
                parse_events(page(**changes), cursor, 0)

    def test_rewind_no_advancement(self):
        c = Cursor(7, A, None, 2)
        p = parse_events(page(status="cursor_rewound", reason="cursor_anchor_changed",
                              next_after_event_id=None, next_anchor_sha256=None,
                              anchor_verified=False, has_more=None, filtered_count=None, events=[]), c, 2)
        with self.assertRaises(ValueError):
            p.successor(c)

    def test_reconcile_captures_highwater_before_frontier_and_handles_gap(self):
        class Client:
            def __init__(self): self.calls = []
            def events(self, c):
                self.calls.append(("events", c.after))
                if c.after == 0:
                    return Page("ok", None, 7, 0, 0, None, False, False, ())
                if c.through == c.after:
                    return Page("ok", None, 7, 7, 7, A, False, False, ())
                return Page("cursor_rewound", "cursor_anchor_changed", 7, 7, None, None, False, None, ())
            def frontier(self, r):
                self.calls.append(("frontier", r))
                return (AdvisoryTask(T, "task", "ready", False, ()),)
        c = Client()
        s = BureauEventSource(c, ("repo.magic",), Event())
        self.assertEqual([w.task_id for w in s.reconcile()], [T])
        self.assertEqual(c.calls, [("events", 0), ("events", 7), ("frontier", "repo.magic")])
        self.assertEqual(s.cursor, Cursor(7, A))
        s.advance()
        self.assertEqual(s.pending.popleft().task_id, T)
        self.assertEqual(s.cursor, Cursor(7, A))

    def test_event_cursor_advances_without_redundant_scan_for_known_task(self):
        class Client:
            def events(self, c):
                return Page("ok", None, 8, 8, 8, B, True, False, (BureauEvent(8, "run-completed", T),))
        s = BureauEventSource(Client(), ("repo.magic",), Event())
        s.cursor, s.known = Cursor(7, A), {T}
        s.advance()
        self.assertEqual(s.cursor, Cursor(8, B))
        self.assertEqual(s.pending.popleft().event_id, "bureau:8")

    def test_active_delivery_is_observable_without_effect_authority(self):
        from dataclasses import replace
        from moneypenny.core import Action, classify
        s = replace(parse_snapshot(snapshot(), T, 0), active_run_id="run",
                    external_state="dispatching").snapshot()
        self.assertFalse(s.source_complete)
        self.assertIs(classify(s).action, Action.RECONCILE)

    def test_unavailable_stream_cannot_hide_frontier_or_advance(self):
        from pathlib import Path
        import subprocess
        from unittest.mock import patch
        from moneypenny.bureau import BureauReadClient, Pins, SourceMismatch
        client = BureauReadClient(Path(__file__).resolve(), Pins(D, "c" * 40, B, Path("/state")))
        client._identity = dict(module=dict(package_version="0.2.1"), state=dict(schema_version=7))
        reply = json.loads(page(after_event_id=0, limit=1, status="unavailable",
                                events=[], high_water_event_id=None, through_event_id=0,
                                next_after_event_id=None, next_anchor_sha256=None,
                                anchor_verified=False, has_more=None, filtered_count=None))
        reply["result"]["source"]["state_schema_version"] = None
        reply["runtime_identity"] = dict(module=dict(package_version="0.2.1"),
                                         state=dict(schema_version=None))
        def checked(*args):
            return subprocess.CompletedProcess(args, 2, json.dumps(reply)), reply
        with patch.object(client, "_checked", side_effect=checked), patch.object(client, "_manifest"), \
                patch.object(client, "frontier", return_value=()) as frontier:
            stream = BureauEventSource(client, ("repo.test",), Event())
            self.assertEqual(stream.reconcile(), ())
            frontier.assert_called_once_with("repo.test")
            self.assertIsNone(stream.cursor)
            reply["result"]["next_after_event_id"] = 1
            with self.assertRaises(ValueError):
                stream.reconcile()
            reply["result"]["next_after_event_id"] = None
            reply["result"]["source"]["state_schema_version"] = 6
            with self.assertRaises(SourceMismatch):
                stream.reconcile()

    def test_pinned_resource_reads_bind_launcher_manifest_schema_and_state(self):
        import subprocess
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from moneypenny.bureau import BureauReadClient, Pins, SourceMismatch
        with tempfile.TemporaryDirectory() as folder:
            launcher, manifest = Path(folder) / "bureau", Path(folder) / "manifest"
            launcher.write_bytes(b"launcher")
            manifest.write_bytes(b"deployed")
            pins = Pins(sha256(launcher.read_bytes()).hexdigest(), "c" * 40, B, Path("/state"))
            full = dict(kind="bureau_runtime_identity",
                        module=dict(source_kind="immutable-release", package_version="0.2.1"),
                        state=dict(available=True, path="/state", integrity="ok", schema_version=7),
                        manifest=dict(valid=True, source_commit=pins.commit, package_tree_sha256=B,
                                      path=str(manifest), sha256=sha256(manifest.read_bytes()).hexdigest(),
                                      observed_package_tree_sha256=B))
            small = dict(module=dict(package_version="0.2.1"), state=dict(schema_version=7))
            calls = []
            def run(args, **kwargs):
                self.assertEqual(args[:4], [str(launcher), "--json-envelope", "--state-db", "/state"])
                cmd = args[4]
                calls.append(cmd)
                if cmd in ("runtime-identity", "frontier"):
                    reply = dict(schema_version=1, result=[], runtime_identity=full)
                else:
                    reply = json.loads(snapshot() if cmd == "coordination-snapshot" else page())
                    reply["runtime_identity"] = small
                return subprocess.CompletedProcess(args, 0, json.dumps(reply))
            client = BureauReadClient(launcher, pins)
            with patch("subprocess.run", side_effect=run):
                client.events(Cursor(7, A, None, 2))
                self.assertEqual(client.frontier("repo.test"), ())
                self.assertEqual(client.snapshot(T).task_id, T)
                self.assertEqual(calls, ["runtime-identity", "coordination-events", "frontier",
                                         "coordination-snapshot"])
                small["state"]["schema_version"] = 6
                with self.assertRaises(SourceMismatch):
                    client.snapshot(T)
                small["state"]["schema_version"] = 7
                manifest.write_bytes(b"drift")
                with self.assertRaises(SourceMismatch):
                    client.snapshot(T)
                full["state"]["path"] = "/wrong"
                with self.assertRaises(SourceMismatch):
                    client.frontier("repo.test")
                launcher.write_bytes(b"another")
                before = len(calls)
                with self.assertRaises(SourceMismatch):
                    client.events(Cursor())
                self.assertEqual(before, len(calls))
