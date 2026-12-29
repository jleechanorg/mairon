"""Scheduled Cloud Sat assignment comparison tests."""
from __future__ import annotations

import datetime as dt
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import mairon_cloud_sat_routine as routine


class ComparisonRoutineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.stamp = self.root / "cloud-sat-routine.json"
        self.assignment_path = self.root / "dispatches" / "A.json"
        self.assignment_path.parent.mkdir()
        self.now = int(dt.datetime.now(dt.timezone.utc).timestamp() // 60)
        self.sample = {
            "now": self.now,
            "work": {"id": "A", "attempt_id": "attempt-1", "seat": "TestDot",
                     "repo": "jleechanorg/mairon", "head": "020084732ff7b3881e4e4f22e4ab2986ff2c9b9e",
                     "finding_ref": None, "owner": "coord", "sent": self.now-120, "check": self.now-30, "expected": "review"},
            "probe": {"at": self.now-2, "status": "ok"}, "hold": None, "events": [],
        }
        self.write({"seat": "TestDot", "owner": "coord", "backlog_id": "A",
                    "dispatched_at": dt.datetime.fromtimestamp((self.now-120)*60, dt.timezone.utc).isoformat(),
                    "comparison": self.sample})
        self.cmux = patch.object(routine, "_cmux", return_value=subprocess.CompletedProcess([], 0, "ready", ""))
        self.sent = self.cmux.start()
        self.enterContext(patch.multiple(routine, ORCH=self.root, STAMP=self.stamp))
        (self.root / "cloud.json").write_text(json.dumps({"seats": {}, "alerts": []}))
        (self.root / "watchdog.json").write_text(json.dumps({"alerts": []}))

    def tearDown(self):
        self.cmux.stop()
        self.tmp.cleanup()

    def write(self, record):
        self.assignment_path.write_text(json.dumps(record))

    def run_once(self):
        with redirect_stdout(StringIO()):
            return routine.main()

    def test_records_matched_result_and_alerts_only_on_change(self):
        identity = {k: self.sample["work"][k] for k in ("id", "attempt_id", "seat", "repo", "head", "finding_ref")}
        event = dict(identity, at=self.now-5, kind="review", ev_ref="review-1",
                     verified_by="artifact_verifier", outcome="withheld")
        record = json.loads(self.assignment_path.read_text())
        record["comparison"] = dict(self.sample, events=[event])
        self.write(record)
        self.run_once()
        stamp = json.loads(self.stamp.read_text())
        self.assertEqual(stamp["comparisons"][0]["proof"], "matched")
        self.assertEqual(stamp["comparisons"][0]["action"], "verify_outcome")
        self.assertEqual(self.sent.call_args.args[:2], ("agent", "message"))
        count = len(self.sent.call_args_list)
        self.run_once()
        self.assertEqual(len(self.sent.call_args_list), count)

    def test_incomplete_and_legacy_rows_are_unknown_not_overdue(self):
        record = json.loads(self.assignment_path.read_text())
        record.pop("comparison")
        self.write(record)
        self.run_once()
        row = json.loads(self.stamp.read_text())["comparisons"][0]
        self.assertEqual(row["proof"], "unknown")
        self.assertIsNone(row["legacy_overdue"])
        self.assertIn("comparison", row["missing"])

    def test_p0_summary_rows_remain_unknown(self):
        p0 = self.root / "dispatches" / "p0-review-assignments.json"
        p0.write_text(json.dumps({"assignments": {"A": [{"seat": "TestDot",
                          "sent_at": "2026-12-24T00:00:00Z", "status": "DOT_SENT_VERIFIED"}]}}))
        self.run_once()
        self.assertTrue(any(row["proof"] == "unknown" for row in json.loads(self.stamp.read_text())["comparisons"]))

    def test_malformed_comparison_does_not_break_health(self):
        self.write({"seat": "TestDot", "owner": "coord", "backlog_id": "A",
                    "dispatched_at": "2026-12-24T00:00:00Z", "comparison": {"bad": True}})
        (self.root / "cloud.json").write_text(json.dumps({"alerts": ["G1:stale"]}))
        self.run_once()
        stamp = json.loads(self.stamp.read_text())
        self.assertTrue(any(row["proof"] == "unknown" for row in stamp["comparisons"]))
        self.assertEqual(stamp["alarms"], ["G1:stale"])
        self.assertIn("G1:stale", self.sent.call_args.args[-1])

    def test_same_seat_unrelated_result_cannot_hide_due_work(self):
        (self.root / "seats.json").write_text(json.dumps({"seats": {"TestDot": {
            "last_artifact": {"kind": "review", "ref": "other", "age_min": 5}}}}))
        before = self.assignment_path.read_bytes()
        self.run_once()
        row = json.loads(self.stamp.read_text())["comparisons"][0]
        self.assertFalse(row["legacy_overdue"])
        self.assertEqual(row["action"], "inspect_now")
        self.assertEqual(self.assignment_path.read_bytes(), before)
        self.assertIn("inspect_now", self.sent.call_args.args[-1])

    def test_held_closed_and_wrong_binding(self):
        record = json.loads(self.assignment_path.read_text())
        self.sample["hold"] = {"reason": "quota", "release_condition": "renewal"}
        for fields, action in (({"comparison": self.sample}, "respect_hold"), ({"seat": "G2"}, None)):
            self.write(dict(record, **fields))
            self.run_once()
            self.assertEqual(json.loads(self.stamp.read_text())["comparisons"][0]["action"], action)
        self.write(dict(record, completed=True))
        self.run_once()
        self.assertEqual(json.loads(self.stamp.read_text())["comparisons"], [])
        self.assertEqual(len(self.sent.call_args_list), 2)  # one capture and one unknown summary
        self.assertIn("unknown", self.sent.call_args.args[-1])

    def test_failed_delivery_retries_until_ack_and_never_echoes_identifiers(self):
        self.sent.return_value = subprocess.CompletedProcess([], 1, "", "unavailable")
        self.run_once()
        self.assertFalse(json.loads(self.stamp.read_text())["work_notified"])
        self.sent.return_value = subprocess.CompletedProcess([], 0, "ready", "")
        self.run_once()
        self.assertTrue(json.loads(self.stamp.read_text())["work_notified"])
        self.assertNotIn("attempt-1", self.sent.call_args.args[-1])
        self.sent.reset_mock()
        self.run_once()
        self.sent.assert_not_called()

    def test_p0_scheduled_check_and_recovery_after_invalid_record(self):
        record = json.loads(self.assignment_path.read_text())
        record["comparison"]["work"]["check"] = self.now + 20
        record["sent_at"] = record.pop("dispatched_at")
        p0 = self.root / "dispatches" / "p0-review-assignments.json"
        p0.write_text(json.dumps({"assignments": {"A": [record]}}))
        self.write({"completed": True, **record})
        self.run_once()
        row, = json.loads(self.stamp.read_text())["comparisons"]
        self.assertEqual(row["action"], "wait_for_check")
        self.sent.assert_not_called()
        self.assignment_path.write_text('{"comparison":null,"comparison":{}}')
        self.run_once()
        self.assertIn("unknown", self.sent.call_args.args[-1])
        self.assertEqual(len(json.loads(self.stamp.read_text())["comparisons"]), 2)

    def test_clock_advances_without_promoting_future_data(self):
        record = json.loads(self.assignment_path.read_text())
        sample = record["comparison"]
        sample["now"] -= 60
        sample["probe"]["at"] = sample["now"] + 1
        self.write(record)
        self.run_once()
        row = json.loads(self.stamp.read_text())["comparisons"][0]
        self.assertEqual((row["action"], row["reachability"]), ("inspect_now", "unknown"))


if __name__ == "__main__":
    unittest.main()
