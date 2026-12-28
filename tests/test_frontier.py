import json
import unittest

from moneypenny.frontier import parse_frontier


class Tests(unittest.TestCase):
    def test_current_native_cli_envelope(self):
        raw = json.dumps({"schema_version": 1, "runtime_identity": {}, "result": [{
            "task_id": "TASK-EXAMPLE", "title": "Synthetic fixture",
            "effective_state": "ready", "eligible": False,
            "claim_reasons": ["missing capabilities: git"],
        }]})
        task, = parse_frontier(raw)
        self.assertFalse(task.advisory_eligible)
        self.assertEqual(task.state, "ready")

    def test_missing_eligibility_is_not_admission(self):
        with self.assertRaises(ValueError):
            parse_frontier(json.dumps({"schema_version": 1, "result": [
                {"task_id": "TASK-EXAMPLE", "title": "Fixture", "effective_state": "ready"}
            ]}))

    def test_repeated_id_not_interpreted_as_two_tasks(self):
        row = {"task_id": "TASK-EXAMPLE", "title": "Fixture", "effective_state": "ready",
               "eligible": False, "claim_reasons": []}
        with self.assertRaises(ValueError):
            parse_frontier(json.dumps({"schema_version": 1, "result": [row, row]}))
