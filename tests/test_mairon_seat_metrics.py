"""Unit tests for scripts/mairon_seat_metrics.py."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import mairon_seat_metrics as sm  # noqa: E402


class MaironSeatMetricsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = datetime(2026, 12, 24, 19, 0, 0, tzinfo=timezone.utc)

    def _ts(self, minutes_ago: int) -> str:
        return (self.now - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def test_classify_seat_every_state_and_never_healthy_invariants(self) -> None:
        # HEALTHY: fresh, verified, active > 0, progressing
        healthy = {
            "time": self._ts(5),
            "agent": "G1",
            "active": 7,
            "action": "observe",
            "needsApproval": 2,
            "needsApprovalRemaining": 2,
            "activeProgressing": 5,
        }
        self.assertEqual(sm.classify_seat(healthy, self.now), "HEALTHY")

        # BUSY_BLOCKED: all active tasks blocked by approval
        blocked_approval = {
            "time": self._ts(5),
            "agent": "G1",
            "active": 4,
            "action": "observe",
            "needsApproval": 4,
            "needsApprovalRemaining": 4,
        }
        self.assertEqual(sm.classify_seat(blocked_approval, self.now), "BUSY_BLOCKED")

        # BUSY_BLOCKED: explicit blocker label or activeProgressing == 0
        blocked_label = {
            "time": self._ts(5),
            "agent": "G1",
            "active": 2,
            "action": "observe",
            "blocker": "waiting-on-ci",
        }
        self.assertEqual(sm.classify_seat(blocked_label, self.now), "BUSY_BLOCKED")

        # IDLE: active == 0 or idle_minutes >= 20
        idle_zero = {"time": self._ts(5), "agent": "G2", "active": 0, "action": "observe"}
        self.assertEqual(sm.classify_seat(idle_zero, self.now), "IDLE")
        idle_time = {
            "time": self._ts(5),
            "agent": "G2",
            "active": 3,
            "action": "observe",
            "idle_minutes": 20,
        }
        self.assertEqual(sm.classify_seat(idle_time, self.now), "IDLE")

        # UNVERIFIED: missing, action=unverified, active=null, invalid time
        self.assertEqual(sm.classify_seat(None, self.now), "UNVERIFIED")
        self.assertEqual(
            sm.classify_seat(
                {"time": self._ts(5), "agent": "G1", "active": 5, "action": "unverified"},
                self.now,
            ),
            "UNVERIFIED",
        )
        self.assertEqual(
            sm.classify_seat(
                {"time": self._ts(5), "agent": "G1", "active": None, "action": "observe"},
                self.now,
            ),
            "UNVERIFIED",
        )

        # DEGRADED: stale > 90 min (exactly 90 min is still fresh, 91 min is DEGRADED)
        fresh_boundary = {"time": self._ts(90), "agent": "G1", "active": 2, "action": "observe"}
        self.assertEqual(sm.classify_seat(fresh_boundary, self.now), "HEALTHY")
        stale = {"time": self._ts(91), "agent": "G1", "active": 2, "action": "observe"}
        self.assertEqual(sm.classify_seat(stale, self.now), "DEGRADED")

    def test_approval_scan_unknown_never_healthy_in_metrics_or_collector(self) -> None:
        from mairon_seats_collector import _collect_seat_record

        valid = {"time": self._ts(5), "agent": "G2", "active": 2, "action": "observe",
                 "approvalAction": "none", "needsApprovalRemaining": 0,
                 "needsApproval": 0, "activeProgressing": 2,
                 "artifacts": [{"kind": "pr", "ref": "receipt-only"}]}
        unknown = {**valid, "approvalAction": "unverified", "approvalReason": "no_aside",
                   "needsApprovalRemaining": None, "needsApproval": None, "activeProgressing": None}
        for receipt, state, verified in ((unknown, "UNVERIFIED", False), (valid, "HEALTHY", True)):
            with self.subTest(state=state):
                self.assertEqual(sm.classify_seat(receipt, self.now), state)
                metric = sm.output_per_slot_hour([receipt], 1, now=self.now)
                self.assertEqual(metric["status"], state)
                self.assertEqual(metric["verified_receipts"], int(verified))
                self.assertEqual(metric["unverified_receipts"], int(not verified))
                self.assertEqual(metric["artifacts_count"], int(verified))
                entries = [(sm.parse_iso_utc(receipt["time"]), 0, receipt)]
                record = _collect_seat_record("G2", entries, [], [], None, {}, self.now)
                self.assertEqual(record["state"], state)
                self.assertEqual(record["readable"], verified)
                self.assertEqual(record["last_artifact"] is not None, verified)
                actual = [(self.now, "pr", "independent")]
                record = _collect_seat_record("G2", entries, [], actual, None, {}, self.now)
                self.assertEqual(record["state"], state)
                self.assertEqual(record["readable"], verified)
                self.assertEqual(record["last_artifact"]["ref"], "independent")
                self.assertTrue(record["progressing"])  # Independent artifact, not probe progress
                self.assertEqual(record["needs_approval"], 0)  # Legacy integer; unreadable is unknown

        prior = {**valid, "time": self._ts(10), "artifacts": [{"kind": "pr", "ref": "verified-prior"}]}
        metric = sm.output_per_slot_hour([prior, unknown], 1, now=self.now)
        self.assertEqual((metric["status"], metric["verified_receipts"]), ("UNVERIFIED", 1))
        self.assertEqual(metric["artifacts"], [{"kind": "pr", "ref": "verified-prior"}])
        entries = [(sm.parse_iso_utc(r["time"]), i, r) for i, r in enumerate((prior, unknown))]
        record = _collect_seat_record("G2", entries, [], [], None, {}, self.now)
        self.assertEqual((record["state"], record["readable"]), ("UNVERIFIED", False))
        self.assertEqual(record["last_artifact"]["ref"], "verified-prior")

    def test_output_per_slot_hour_artifacts_and_dedup(self) -> None:
        receipts = [
            {
                "time": self._ts(50),
                "agent": "G1",
                "active": 3,
                "action": "observe",
                "artifacts": [
                    {"kind": "pr", "ref": "wa#13001"},
                    {"kind": "commit", "ref": "abc1234"},
                ],
            },
            {
                # Unverified receipt artifact must NOT be counted as verified
                "time": self._ts(25),
                "agent": "G1",
                "active": None,
                "action": "unverified",
                "artifacts": [{"kind": "finding", "ref": "bad-unverified"}],
            },
            {
                # Duplicate wa#13001 plus new finding -> 3 unique verified artifacts total
                "time": self._ts(10),
                "agent": "G1",
                "active": 2,
                "action": "observe",
                "artifacts": [
                    {"kind": "pr", "ref": "wa#13001"},
                    {"kind": "finding", "ref": "F-1"},
                ],
            },
        ]
        res = sm.output_per_slot_hour(receipts, slot_hours=2.0, now=self.now)
        self.assertEqual(res["artifacts_count"], 3)
        self.assertEqual(res["artifacts_per_slot_hour"], 1.5)
        self.assertEqual(res["status"], "HEALTHY")
        self.assertFalse(res["idle"])
        self.assertEqual(res["verified_receipts"], 2)
        self.assertEqual(res["unverified_receipts"], 1)

    def test_output_per_slot_hour_idle_unverified_and_blocked(self) -> None:
        # No verified artifact and no blocker label for >= 20 min -> IDLE
        idle_receipts = [
            {"time": self._ts(25), "agent": "G2", "active": 3, "action": "observe"},
            {"time": self._ts(5), "agent": "G2", "active": 3, "action": "observe"},
        ]
        idle_res = sm.output_per_slot_hour(idle_receipts, slot_hours=1.0, now=self.now)
        self.assertEqual(idle_res["status"], "IDLE")
        self.assertTrue(idle_res["idle"])
        self.assertEqual(idle_res["artifacts_per_slot_hour"], 0.0)

        # Latest receipt unverified -> UNVERIFIED (never HEALTHY)
        unv_receipts = [
            {
                "time": self._ts(5),
                "agent": "G1",
                "active": None,
                "action": "unverified",
                "err": "spawnSync osascript ETIMEDOUT",
            }
        ]
        unv_res = sm.output_per_slot_hour(unv_receipts, slot_hours=0.0, now=self.now)
        self.assertEqual(unv_res["status"], "UNVERIFIED")
        self.assertEqual(unv_res["artifacts_per_slot_hour"], 0.0)

        # Latest receipt blocked -> BLOCKED (never HEALTHY)
        blk_receipts = [
            {
                "time": self._ts(5),
                "agent": "G3",
                "active": 4,
                "action": "observe",
                "needsApproval": 4,
                "needsApprovalRemaining": 4,
            }
        ]
        blk_res = sm.output_per_slot_hour(blk_receipts, slot_hours=1.0, now=self.now)
        self.assertEqual(blk_res["status"], "BLOCKED")


    def test_negative_active_is_unverified_never_healthy(self) -> None:
        neg = {"time": self._ts(5), "agent": "G1", "active": -1, "action": "observe"}
        self.assertEqual(sm.classify_seat(neg, self.now), "UNVERIFIED")
        res = sm.output_per_slot_hour(
            [{**neg, "artifacts": [{"kind": "pr", "ref": "wa#99999"}]}],
            slot_hours=1.0,
            now=self.now,
        )
        self.assertEqual(res["status"], "UNVERIFIED")
        self.assertEqual(res["artifacts_count"], 0)
        self.assertEqual(res["verified_receipts"], 0)
        self.assertEqual(res["unverified_receipts"], 1)

    def test_main_classifies_chronologically_latest_receipt(self) -> None:
        receipts = [
            {
                "time": self._ts(5),
                "agent": "G1",
                "active": 3,
                "action": "observe",
                "artifacts": [{"kind": "commit", "ref": "abc1234"}],
            },
            {
                # Backfilled older receipt appended out of order at EOF
                "time": self._ts(120),
                "agent": "G1",
                "active": 0,
                "action": "observe",
            },
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "receipts.jsonl"
            path.write_text(
                "\n".join(json.dumps(r) for r in receipts) + "\n",
                encoding="utf-8",
            )
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = sm.main(
                    [
                        "--receipts",
                        str(path),
                        "--agent",
                        "G1",
                        "--slot-hours",
                        "1",
                        "--now",
                        self.now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "--json",
                    ]
                )
        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["status"], "HEALTHY")
        self.assertEqual(payload["seat_class"], "HEALTHY")


    def test_non_string_artifact_fields_ignored_and_do_not_mask_idle(self) -> None:
        malformed_only = {
            "time": self._ts(5),
            "agent": "G1",
            "active": 2,
            "action": "observe",
            "idle_minutes": 25,
            "artifacts": [
                {"kind": "pr", "ref": True},
                {"kind": "commit", "ref": 12345},
                {"kind": "finding", "ref": ["not-a-string"]},
                {"kind": "pr", "ref": {"nested": "dict"}},
                {"kind": ["pr"], "ref": "wa#13001"},
                {"kind": "pr", "ref": "   "},
            ],
        }
        self.assertEqual(sm.classify_seat(malformed_only, self.now), "IDLE")
        res = sm.output_per_slot_hour([malformed_only], slot_hours=1.0, now=self.now)
        self.assertEqual(res["artifacts_count"], 0)
        self.assertEqual(res["artifacts"], [])
        self.assertEqual(res["status"], "IDLE")
        self.assertTrue(res["idle"])

        mixed = {
            **malformed_only,
            "artifacts": [*malformed_only["artifacts"], {"kind": "pr", "ref": "wa#13001"}],
        }
        mixed_res = sm.output_per_slot_hour([mixed], slot_hours=1.0, now=self.now)
        self.assertEqual(mixed_res["artifacts_count"], 1)
        self.assertEqual(mixed_res["artifacts"], [{"kind": "pr", "ref": "wa#13001"}])


    def test_output_per_slot_hour_rejects_bool_non_numeric_and_non_finite_slot_hours(self) -> None:
        receipts = [
            {
                "time": self._ts(5),
                "agent": "G1",
                "active": 2,
                "action": "observe",
                "artifacts": [{"kind": "commit", "ref": "abc1234"}],
            }
        ]
        for bad in (True, False, None, "2.0", float("inf"), float("-inf"), float("nan")):
            with self.subTest(slot_hours=bad):
                with self.assertRaises(ValueError):
                    sm.output_per_slot_hour(receipts, slot_hours=bad, now=self.now)


    def test_main_invalid_now_or_slot_hours_returns_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "receipts.jsonl"
            path.write_text("", encoding="utf-8")
            for extra in (["--now", "not-a-timestamp"], ["--slot-hours", "nan"]):
                err_buf = io.StringIO()
                with self.subTest(args=extra), redirect_stderr(err_buf):
                    rc = sm.main(["--receipts", str(path), *extra])
                self.assertEqual(rc, 1)
                self.assertIn("ERROR:", err_buf.getvalue())


if __name__ == "__main__":
    unittest.main()
