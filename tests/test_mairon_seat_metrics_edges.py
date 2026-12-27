"""Edge-case offline unit tests for scripts/mairon_seat_metrics.py."""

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


class MaironSeatMetricsEdgesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = datetime(2026, 12, 27, 16, 0, 0, tzinfo=timezone.utc)

    def _ts(self, minutes_ago: int) -> str:
        return (self.now - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def test_parse_iso_utc_edge_cases(self) -> None:
        naive = datetime(2026, 12, 27, 12, 30, 0)
        self.assertEqual(
            sm.parse_iso_utc(naive),
            datetime(2026, 12, 27, 12, 30, 0, tzinfo=timezone.utc),
        )
        plus_two = datetime(2026, 12, 27, 14, 30, 0, tzinfo=timezone(timedelta(hours=2)))
        self.assertEqual(
            sm.parse_iso_utc(plus_two),
            datetime(2026, 12, 27, 12, 30, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(
            sm.parse_iso_utc("  2026-12-27T12:30:00Z  "),
            datetime(2026, 12, 27, 12, 30, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(
            sm.parse_iso_utc("2026-12-27T07:30:00-05:00"),
            datetime(2026, 12, 27, 12, 30, 0, tzinfo=timezone.utc),
        )
        for bad in ("", "   ", "not-a-timestamp", None, 12345, ["2026-12-27T12:30:00Z"]):
            with self.subTest(value=bad):
                self.assertIsNone(sm.parse_iso_utc(bad))

    def test_classify_seat_err_field_and_unverified_shapes(self) -> None:
        base = {"time": self._ts(5), "agent": "G1", "active": 2, "action": "observe"}
        # Non-empty string or truthy non-string err -> DEGRADED
        self.assertEqual(sm.classify_seat({**base, "err": "timeout"}, self.now), "DEGRADED")
        self.assertEqual(sm.classify_seat({**base, "err": {"code": 502}}, self.now), "DEGRADED")
        self.assertEqual(sm.classify_seat({**base, "err": True}, self.now), "DEGRADED")
        # Whitespace string or falsy err -> remains HEALTHY
        self.assertEqual(sm.classify_seat({**base, "err": "   "}, self.now), "HEALTHY")
        self.assertEqual(sm.classify_seat({**base, "err": False}, self.now), "HEALTHY")
        self.assertEqual(sm.classify_seat({**base, "err": 0}, self.now), "HEALTHY")

        # Empty dict, non-dict, missing/invalid time, bool/non-int active -> UNVERIFIED
        for bad in ({}, "not-a-dict", [], {**base, "time": "bad"}, {**base, "active": True}, {**base, "active": False}, {**base, "active": "2"}, {**base, "active": 2.0}):
            with self.subTest(receipt=bad):
                self.assertEqual(sm.classify_seat(bad, self.now), "UNVERIFIED")

        # Invalid now raises ValueError
        with self.assertRaises(ValueError):
            sm.classify_seat(base, now="invalid-now")

    def test_classify_seat_blocker_and_idle_boundaries(self) -> None:
        base = {"time": self._ts(5), "agent": "G1", "active": 2, "action": "observe"}
        # Whitespace-only or non-string blocker does not block
        self.assertEqual(sm.classify_seat({**base, "blocker": "   "}, self.now), "HEALTHY")
        self.assertEqual(sm.classify_seat({**base, "blocker": ["x"]}, self.now), "HEALTHY")

        # needsApprovalRemaining == 0 or bool values do not block
        self.assertEqual(
            sm.classify_seat({**base, "needsApproval": 2, "needsApprovalRemaining": 0}, self.now),
            "HEALTHY",
        )
        self.assertEqual(
            sm.classify_seat({**base, "needsApproval": True, "needsApprovalRemaining": True}, self.now),
            "HEALTHY",
        )

        # activeProgressing == 0 with active == 0 is IDLE, not BUSY_BLOCKED
        self.assertEqual(
            sm.classify_seat({**base, "active": 0, "activeProgressing": 0}, self.now),
            "IDLE",
        )
        # activeProgressing == 0 with active > 0 is BUSY_BLOCKED
        self.assertEqual(
            sm.classify_seat({**base, "active": 2, "activeProgressing": 0}, self.now),
            "BUSY_BLOCKED",
        )

        # last_artifact_at >= 20 min old without current artifact -> IDLE; 19 min -> HEALTHY
        self.assertEqual(
            sm.classify_seat({**base, "last_artifact_at": self._ts(20)}, self.now),
            "IDLE",
        )
        self.assertEqual(
            sm.classify_seat({**base, "last_artifact_at": self._ts(19)}, self.now),
            "HEALTHY",
        )
        # Valid current artifact overrides stale last_artifact_at and high idle_minutes
        art = [{"kind": "PR", "ref": "  mairon#42  "}]
        self.assertEqual(
            sm.classify_seat({**base, "last_artifact_at": self._ts(45), "artifacts": art}, self.now),
            "HEALTHY",
        )
        self.assertEqual(
            sm.classify_seat({**base, "idle_minutes": 45, "artifacts": art}, self.now),
            "HEALTHY",
        )
        # Invalid last_artifact_at and bool idle_minutes are ignored
        self.assertEqual(
            sm.classify_seat({**base, "last_artifact_at": "invalid", "idle_minutes": True}, self.now),
            "HEALTHY",
        )

    def test_output_per_slot_hour_empty_non_dict_and_negative_slot_hours(self) -> None:
        empty = sm.output_per_slot_hour([], slot_hours=2.0, now=self.now)
        self.assertEqual(empty["status"], "UNVERIFIED")
        self.assertEqual(empty["artifacts_count"], 0)
        self.assertEqual(empty["artifacts_per_slot_hour"], 0.0)
        self.assertFalse(empty["idle"])
        self.assertIsNone(empty["idle_minutes"])
        self.assertEqual(empty["verified_receipts"], 0)
        self.assertEqual(empty["unverified_receipts"], 0)

        mixed = [
            "skip-me",
            {"time": "bad-time", "active": 1, "action": "observe"},
            {
                "time": self._ts(5),
                "agent": "G1",
                "active": 2,
                "action": "observe",
                "artifacts": [
                    {"kind": "  COMMIT ", "ref": " abc1234 "},
                    {"kind": "issue", "ref": "not-valid-kind"},
                ],
            },
        ]
        res = sm.output_per_slot_hour(mixed, slot_hours=-2.0, now=self.now)
        self.assertEqual(res["artifacts_count"], 1)
        self.assertEqual(res["artifacts"], [{"kind": "commit", "ref": "abc1234"}])
        self.assertEqual(res["artifacts_per_slot_hour"], 0.0)
        self.assertEqual(res["status"], "HEALTHY")

    def test_output_per_slot_hour_err_blocker_degraded_and_default_now(self) -> None:
        # err receipt is counted as unverified and its artifacts are excluded
        receipts = [
            {
                "time": self._ts(30),
                "agent": "G1",
                "active": 2,
                "action": "observe",
                "blocker": "waiting-review",
            },
            {
                "time": self._ts(20),
                "agent": "G1",
                "active": 2,
                "action": "observe",
                "err": "transient-500",
                "artifacts": [{"kind": "pr", "ref": "mairon#99"}],
            },
            {
                "time": self._ts(15),
                "agent": "G1",
                "active": 2,
                "action": "observe",
            },
        ]
        # With default now (latest receipt at -15m), time since blocker (-30m) is 15m < 20m -> HEALTHY
        res_default_now = sm.output_per_slot_hour(receipts, slot_hours=1.0)
        self.assertEqual(res_default_now["status"], "HEALTHY")
        self.assertEqual(res_default_now["idle_minutes"], 15)
        self.assertEqual(res_default_now["artifacts_count"], 0)
        self.assertEqual(res_default_now["verified_receipts"], 2)
        self.assertEqual(res_default_now["unverified_receipts"], 1)

        # Custom idle_threshold_minutes=10 turns 15m idle into IDLE
        res_tight = sm.output_per_slot_hour(receipts, slot_hours=1.0, idle_threshold_minutes=10)
        self.assertEqual(res_tight["status"], "IDLE")
        self.assertTrue(res_tight["idle"])

        # Latest receipt stale -> DEGRADED
        stale_res = sm.output_per_slot_hour(
            [{"time": self._ts(95), "agent": "G1", "active": 1, "action": "observe"}],
            slot_hours=1.0,
            now=self.now,
        )
        self.assertEqual(stale_res["status"], "DEGRADED")

    def test_load_receipts_jsonl_and_latest_receipt_edges(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "does_not_exist.jsonl"
            self.assertEqual(sm.load_receipts_jsonl(missing), [])

            path = Path(tmp) / "receipts.jsonl"
            path.write_text(
                "\n".join(
                    [
                        "",
                        "not valid json",
                        json.dumps(["list", "not", "dict"]),
                        json.dumps({"time": self._ts(10), "agent": "G1", "active": 1}),
                        json.dumps({"time": self._ts(5), "agent": "G2", "active": 2}),
                        "   ",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            all_rows = sm.load_receipts_jsonl(path)
            self.assertEqual(len(all_rows), 2)
            g1_rows = sm.load_receipts_jsonl(path, agent="G1")
            self.assertEqual(len(g1_rows), 1)
            self.assertEqual(g1_rows[0]["agent"], "G1")

        self.assertIsNone(sm._latest_receipt([]))
        no_ts = [{"agent": "G1", "active": 1}, {"agent": "G1", "active": 2}]
        self.assertEqual(sm._latest_receipt(no_ts), {"agent": "G1", "active": 2})

    def test_main_text_output_and_agent_filter(self) -> None:
        receipts = [
            {
                "time": self._ts(5),
                "agent": "G1",
                "active": 2,
                "action": "observe",
                "artifacts": [{"kind": "pr", "ref": "mairon#101"}],
            },
            {
                "time": self._ts(2),
                "agent": "G2",
                "active": 0,
                "action": "observe",
                "artifacts": [{"kind": "commit", "ref": "deadbeef"}],
            },
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "receipts.jsonl"
            path.write_text("\n".join(json.dumps(r) for r in receipts) + "\n", encoding="utf-8")
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = sm.main(
                    [
                        "--receipts",
                        str(path),
                        "--agent",
                        "G1",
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
