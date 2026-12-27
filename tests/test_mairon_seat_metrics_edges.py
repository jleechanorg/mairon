"""Offline edge-case unit tests for scripts/mairon_seat_metrics.py."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import mairon_seat_metrics as sm  # noqa: E402


class MaironSeatMetricsEdgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = datetime(2026, 12, 27, 20, 0, 0, tzinfo=timezone.utc)

    def _ts(self, minutes_ago: int) -> str:
        return (self.now - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def test_parse_iso_utc_edge_inputs(self) -> None:
        naive = datetime(2026, 12, 27, 20, 0, 0)
        self.assertEqual(sm.parse_iso_utc(naive), self.now)

        plus_offset = datetime.fromisoformat("2026-12-28T01:30:00+05:30")
        self.assertEqual(sm.parse_iso_utc(plus_offset), self.now)

        self.assertEqual(sm.parse_iso_utc("  2026-12-27T12:00:00-08:00  "), self.now)
        self.assertEqual(sm.parse_iso_utc("2026-12-27T20:00:00"), self.now)
        self.assertEqual(sm.parse_iso_utc("2026-12-27T20:00:00Z"), self.now)

        for bad in ("", "   ", "not-a-date", None, 12345, ["2026-12-27T20:00:00Z"], {}):
            with self.subTest(value=bad):
                self.assertIsNone(sm.parse_iso_utc(bad))

    def test_classify_seat_rejects_bool_float_and_empty_receipts(self) -> None:
        for bad_receipt in ({}, [], "receipt", 0):
            with self.subTest(receipt=bad_receipt):
                self.assertEqual(sm.classify_seat(bad_receipt, self.now), "UNVERIFIED")

        for bad_active in (True, False, 1.0, "2"):
            with self.subTest(active=bad_active):
                receipt = {"time": self._ts(5), "active": bad_active}
                self.assertEqual(sm.classify_seat(receipt, self.now), "UNVERIFIED")

        with self.assertRaises(ValueError):
            sm.classify_seat({"time": self._ts(5), "active": 1}, now="bad-now")

        self.assertEqual(
            sm.classify_seat({"time": self._ts(5), "active": 1}, now="2026-12-27T12:00:00-08:00"),
            "HEALTHY",
        )

    def test_classify_seat_err_field_semantics(self) -> None:
        base = {"time": self._ts(5), "active": 2, "action": "observe"}
        for truthy_err in ("timeout", "  err  ", True, 1, {"code": 500}, ["boom"]):
            with self.subTest(err=truthy_err):
                self.assertEqual(sm.classify_seat({**base, "err": truthy_err}, self.now), "DEGRADED")

        for falsy_err in (None, "", "   ", False, 0, [], {}):
            with self.subTest(err=falsy_err):
                self.assertEqual(sm.classify_seat({**base, "err": falsy_err}, self.now), "HEALTHY")

    def test_classify_seat_blocker_and_progressing_edges(self) -> None:
        base = {"time": self._ts(5), "action": "observe"}

        # Whitespace-only blocker label does not block.
        self.assertEqual(sm.classify_seat({**base, "active": 2, "blocker": "   "}, self.now), "HEALTHY")

        # needsApprovalRemaining == 0 or needsApproval != active does not block.
        self.assertEqual(
            sm.classify_seat(
                {**base, "active": 3, "needsApproval": 3, "needsApprovalRemaining": 0},
                self.now,
            ),
            "HEALTHY",
        )
        self.assertEqual(
            sm.classify_seat(
                {**base, "active": 3, "needsApproval": 2, "needsApprovalRemaining": 1},
                self.now,
            ),
            "HEALTHY",
        )

        # Boolean approval/progressing fields are ignored.
        self.assertEqual(
            sm.classify_seat(
                {**base, "active": 1, "needsApproval": True, "needsApprovalRemaining": True},
                self.now,
            ),
            "HEALTHY",
        )
        self.assertEqual(
            sm.classify_seat({**base, "active": 2, "activeProgressing": False}, self.now),
            "HEALTHY",
        )

        # activeProgressing == 0 blocks only when active > 0.
        self.assertEqual(
            sm.classify_seat({**base, "active": 2, "activeProgressing": 0}, self.now),
            "BUSY_BLOCKED",
        )
        self.assertEqual(
            sm.classify_seat({**base, "active": 0, "activeProgressing": 0}, self.now),
            "IDLE",
        )

    def test_classify_seat_last_artifact_at_and_current_artifact_override(self) -> None:
        base = {"time": self._ts(5), "active": 2, "action": "observe"}

        self.assertEqual(
            sm.classify_seat({**base, "last_artifact_at": self._ts(19)}, self.now),
            "HEALTHY",
        )
        self.assertEqual(
            sm.classify_seat({**base, "last_artifact_at": self._ts(20)}, self.now),
            "IDLE",
        )
        self.assertEqual(
            sm.classify_seat(
                {
                    **base,
                    "last_artifact_at": self._ts(45),
                    "artifacts": [{"kind": "commit", "ref": "abc123"}],
                },
                self.now,
            ),
            "HEALTHY",
        )
        self.assertEqual(
            sm.classify_seat(
                {
                    **base,
                    "idle_minutes": 45,
                    "artifacts": [{"kind": "finding", "ref": "F-9"}],
                },
                self.now,
            ),
            "HEALTHY",
        )

    def test_output_per_slot_hour_empty_and_skips_invalid_entries(self) -> None:
        empty = sm.output_per_slot_hour([], slot_hours=2.0, now=self.now)
        self.assertEqual(empty["status"], "UNVERIFIED")
        self.assertEqual(empty["artifacts_count"], 0)
        self.assertFalse(empty["idle"])
        self.assertIsNone(empty["idle_minutes"])
        self.assertEqual(empty["verified_receipts"], 0)
        self.assertEqual(empty["unverified_receipts"], 0)

        only_invalid = sm.output_per_slot_hour(
            ["bad", {"time": "nope", "active": 1}, {"active": 1}],
            slot_hours=1.0,
            now=self.now,
        )
        self.assertEqual(only_invalid["status"], "UNVERIFIED")

    def test_output_per_slot_hour_artifact_normalization_and_negative_slot_hours(self) -> None:
        receipts = [
            {
                "time": self._ts(5),
                "active": 2,
                "artifacts": [
                    {"kind": " PR ", "ref": "  mairon#12  "},
                    {"kind": "Commit", "ref": "def456"},
                    {"kind": "FINDING", "ref": "F-2"},
                    {"kind": "doc", "ref": "ignored"},
                    "not-a-dict",
                ],
            },
            {
                "time": self._ts(3),
                "active": 2,
                "artifacts": "not-a-list",
            },
        ]
        res = sm.output_per_slot_hour(receipts, slot_hours=-2.0, now=self.now)
        self.assertEqual(res["artifacts_count"], 3)
        self.assertEqual(res["artifacts_per_slot_hour"], 0.0)
        self.assertEqual(
            res["artifacts"],
            [
                {"kind": "commit", "ref": "def456"},
                {"kind": "finding", "ref": "F-2"},
                {"kind": "pr", "ref": "mairon#12"},
            ],
        )

    def test_output_per_slot_hour_error_receipt_is_degraded_and_drops_artifacts(self) -> None:
        receipts = [
            {
                "time": self._ts(10),
                "active": 2,
                "err": "relay-timeout",
                "artifacts": [{"kind": "pr", "ref": "should-not-count"}],
            }
        ]
        res = sm.output_per_slot_hour(receipts, slot_hours=1.0, now=self.now)
        self.assertEqual(res["status"], "DEGRADED")
        self.assertEqual(res["artifacts_count"], 0)
        self.assertEqual(res["verified_receipts"], 0)
        self.assertEqual(res["unverified_receipts"], 1)

    def test_output_per_slot_hour_blocker_updates_activity_and_custom_idle_threshold(self) -> None:
        receipts = [
            {"time": self._ts(40), "active": 2, "blocker": "waiting-review"},
            {"time": self._ts(10), "active": 2},
        ]
        # 40 min since blocker -> IDLE under default 20 min threshold, HEALTHY under 45 min.
        default_res = sm.output_per_slot_hour(receipts, slot_hours=1.0, now=self.now)
        self.assertEqual(default_res["status"], "IDLE")
        self.assertTrue(default_res["idle"])
        self.assertEqual(default_res["idle_minutes"], 40)

        wide_res = sm.output_per_slot_hour(
            receipts,
            slot_hours=1.0,
            now=self.now,
            idle_threshold_minutes=45,
        )
        self.assertEqual(wide_res["status"], "HEALTHY")
        self.assertFalse(wide_res["idle"])

    def test_output_per_slot_hour_default_now_uses_latest_receipt_and_tie_breaks_by_order(self) -> None:
        same_ts = self._ts(15)
        receipts = [
            {"time": same_ts, "active": 2, "action": "observe"},
            {"time": same_ts, "active": 0, "action": "observe"},
        ]
        res = sm.output_per_slot_hour(receipts, slot_hours=1.0)
        self.assertEqual(res["status"], "IDLE")
        self.assertTrue(res["idle"])
        self.assertEqual(res["idle_minutes"], 0)

    def test_load_receipts_jsonl_and_latest_receipt_edges(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.jsonl"
            self.assertEqual(sm.load_receipts_jsonl(missing), [])

            path = Path(tmp) / "receipts.jsonl"
            lines = [
                "",
                "   ",
                "{bad json",
                "[]",
                "42",
                "null",
                json.dumps({"time": self._ts(10), "agent": "G1", "active": 1}),
                json.dumps({"time": self._ts(5), "agent": "G2", "active": 2}),
            ]
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")

            all_rows = sm.load_receipts_jsonl(path)
            self.assertEqual(len(all_rows), 2)
            g1_rows = sm.load_receipts_jsonl(path, agent="G1")
            self.assertEqual(len(g1_rows), 1)
            self.assertEqual(g1_rows[0]["agent"], "G1")

        self.assertIsNone(sm._latest_receipt([]))
        unparseable = [{"time": "bad-1", "seq": 1}, {"time": "bad-2", "seq": 2}]
        self.assertEqual(sm._latest_receipt(unparseable), unparseable[-1])

        same_ts = self._ts(5)
        tied = [{"time": same_ts, "seq": 1}, {"time": same_ts, "seq": 2}]
        self.assertEqual(sm._latest_receipt(tied), tied[-1])

    def test_main_plain_text_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "receipts.jsonl"
            path.write_text(
                json.dumps(
                    {
                        "time": self._ts(5),
                        "agent": "G2",
                        "active": 1,
                        "artifacts": [{"kind": "commit", "ref": "abc1234"}],
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = sm.main(
                    [
                        "--receipts",
                        str(path),
                        "--agent",
                        "G2",
                        "--slot-hours",
                        "2",
                        "--now",
                        self.now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    ]
                )
        self.assertEqual(rc, 0)
        self.assertEqual(
            buf.getvalue().strip(),
            "status=HEALTHY seat_class=HEALTHY artifacts=1 rate=0.5/slot-hr idle=False",
        )


if __name__ == "__main__":
    unittest.main()
