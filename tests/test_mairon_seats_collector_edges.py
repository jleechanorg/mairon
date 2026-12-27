"""Offline edge-case unit tests for scripts/mairon_seats_collector.py."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import mairon_seats_collector as collector  # noqa: E402


def _dt(minute: int, hour: int = 12) -> datetime:
    return datetime(2026, 12, 27, hour, minute, 0, tzinfo=timezone.utc)


class MaironSeatsCollectorEdgeTests(unittest.TestCase):
    def test_normalize_seat_name_edges(self) -> None:
        self.assertEqual(collector.normalize_seat_name("G2"), "G2")
        self.assertEqual(collector.normalize_seat_name("  grok main  "), "GrokMain")
        self.assertEqual(collector.normalize_seat_name("TestDot(dot-secondary)"), "TestDot")
        self.assertEqual(collector.normalize_seat_name("grokalerting"), "GrokAlerting")
        self.assertIsNone(collector.normalize_seat_name(None))
        self.assertIsNone(collector.normalize_seat_name(123))
        self.assertIsNone(collector.normalize_seat_name("   "))
        self.assertIsNone(collector.normalize_seat_name("unknown-seat"))

    def test_seat_class_for_override_and_fallbacks(self) -> None:
        seat_map = {
            "G1": {"class": " DOT "},
            "G2": {"class": "invalid_class"},
            "G3": "not-a-dict",
        }
        self.assertEqual(collector.seat_class_for("G1", seat_map), "dot")
        self.assertEqual(collector.seat_class_for("G2", seat_map), "gemini")
        self.assertEqual(collector.seat_class_for("G3", seat_map), "gemini")
        self.assertEqual(collector.seat_class_for("NonExistent", None), "dot")

    def test_extract_held_payment_variants(self) -> None:
        self.assertEqual(collector._extract_held_payment({"held_payment": True, "heldPayment": 2}), 2)
        self.assertEqual(collector._extract_held_payment({"held_payment": -3, "payment_held": 4}), 4)
        self.assertEqual(collector._extract_held_payment({"paymentHeld": 1}), 1)
        self.assertEqual(
            collector._extract_held_payment(
                {
                    "heldApprovals": [
                        {"reason": "payment"},
                        {"reason": "PAYMENT_HOLD"},
                        {"reason": "billing"},
                        {"reason": "other"},
                        "ignored",
                    ]
                }
            ),
            3,
        )
        self.assertEqual(
            collector._extract_held_payment({"paymentHold": True, "needsApprovalRemaining": 5}),
            5,
        )
        self.assertEqual(
            collector._extract_held_payment(
                {"approvalHoldReason": "payment_hold", "needsApprovalRemaining": 2}
            ),
            2,
        )
        self.assertEqual(collector._extract_held_payment({"paymentHold": True}), 0)
        self.assertEqual(collector._extract_held_payment({}), 0)

    def test_is_readable_entry_edges(self) -> None:
        self.assertTrue(collector._is_readable_entry({"active": 0, "err": "   "}))
        self.assertTrue(collector._is_readable_entry({"active": 2, "err": 0}))
        self.assertFalse(collector._is_readable_entry({"action": "unverified", "active": 1}))
        self.assertFalse(collector._is_readable_entry({"active": True}))
        self.assertFalse(collector._is_readable_entry({"active": None}))
        self.assertFalse(collector._is_readable_entry({"active": 1, "err": "timeout"}))
        self.assertFalse(collector._is_readable_entry({"active": 1, "err": {"code": 500}}))

    def test_is_blocked_entry_edges(self) -> None:
        self.assertTrue(collector._is_blocked_entry({"blocker": "auth required"}, 0))
        self.assertFalse(collector._is_blocked_entry({"blocker": "   "}, 0))
        self.assertFalse(collector._is_blocked_entry({"active": None, "needsApprovalRemaining": 2}, 0))
        self.assertTrue(
            collector._is_blocked_entry(
                {"active": 2, "needsApproval": 2, "needsApprovalRemaining": 2},
                held_payment=0,
            )
        )
        self.assertFalse(
            collector._is_blocked_entry(
                {"active": 2, "needsApproval": 2, "needsApprovalRemaining": 2},
                held_payment=2,
            )
        )
        self.assertTrue(
            collector._is_blocked_entry(
                {"active": 1, "activeProgressing": 0, "needsApprovalRemaining": 1},
                held_payment=0,
            )
        )
        self.assertFalse(
            collector._is_blocked_entry(
                {"active": 1, "activeProgressing": 1, "needsApprovalRemaining": 1},
                held_payment=0,
            )
        )

    def test_extract_artifacts_with_ts_edges(self) -> None:
        fallback_ts = _dt(15)
        self.assertEqual(collector._extract_artifacts_with_ts({"artifacts": "bad"}, fallback_ts), [])
        arts = collector._extract_artifacts_with_ts(
            {
                "artifacts": [
                    "not-a-dict",
                    {"kind": "invalid", "ref": "abc"},
                    {"kind": "pr", "ref": "   "},
                    {"kind": "PR", "ref": "mairon#1", "time": "2026-12-27T12:10:00Z"},
                    {"kind": "commit", "ref": "abc123", "time": "not-a-timestamp"},
                ]
            },
            fallback_ts,
        )
        self.assertEqual(
            arts,
            [
                (_dt(10), "pr", "mairon#1"),
                (fallback_ts, "commit", "abc123"),
            ],
        )

    def test_load_receipts_and_dispatches_skip_invalid_entries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            receipts = root / "receipts.jsonl"
            receipts.write_text(
                "\n".join(
                    [
                        "",
                        "{corrupt",
                        json.dumps([1, 2, 3]),
                        json.dumps({"seat": "nobody", "time": "2026-12-27T12:00:00Z", "active": 1}),
                        json.dumps({"seat": "G1", "time": "bad-ts", "active": 1}),
                        json.dumps({"agent": "grok main", "time": "2026-12-27T12:05:00Z", "active": 2, "seq": 1}),
                        json.dumps({"seat": "GrokMain", "time": "2026-12-27T12:05:00Z", "active": 3, "seq": 2}),
                        json.dumps({"seat": "GrokMain", "time": "2026-12-27T12:01:00Z", "active": 1, "seq": 0}),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            by_seat = collector._load_receipts_by_seat(receipts)
            self.assertEqual(list(by_seat.keys()), ["GrokMain"])
            self.assertEqual([item[2]["seq"] for item in by_seat["GrokMain"]], [0, 1, 2])

            dispatches_dir = root / "dispatches"
            dispatches_dir.mkdir()
            (dispatches_dir / ".hidden.json").write_text(
                json.dumps({"seat": "G1"}), encoding="utf-8"
            )
            (dispatches_dir / "bad.json").write_text("{bad", encoding="utf-8")
            (dispatches_dir / "list.json").write_text("[]", encoding="utf-8")
            (dispatches_dir / "unknown.json").write_text(
                json.dumps({"seat": "nope"}), encoding="utf-8"
            )
            (dispatches_dir / "ok.json").write_text(
                json.dumps({"seat": "G1", "id": "d1"}), encoding="utf-8"
            )
            dispatches = collector._load_dispatches(dispatches_dir)
            self.assertEqual(list(dispatches.keys()), ["G1"])
            self.assertEqual(dispatches["G1"][0]["id"], "d1")
            self.assertEqual(collector._load_dispatches(None), {})

    def test_flatline_span_and_blocked_minutes(self) -> None:
        self.assertEqual(collector._flatline_span([]), (0, 0))
        self.assertEqual(
            collector._flatline_span([(_dt(0), 0, {"action": "unverified", "active": 1})]),
            (0, 0),
        )
        entries = [
            (_dt(0), 0, {"active": 1}),
            (_dt(10), 1, {"active": 2}),
            (_dt(20), 2, {"action": "unverified", "active": 9}),
            (_dt(30), 3, {"active": 2}),
        ]
        self.assertEqual(collector._flatline_span(entries), (2, 20))
        self.assertEqual(collector._blocked_minutes([], _dt(30)), 0)
        self.assertEqual(collector._blocked_minutes(entries, _dt(30)), 0)
        blocked_entries = [
            (_dt(0), 0, {"active": 1}),
            (_dt(10), 1, {"active": 1, "blocker": "wait"}),
            (_dt(25), 2, {"active": 1, "needsApproval": 1, "needsApprovalRemaining": 1}),
        ]
        self.assertEqual(collector._blocked_minutes(blocked_entries, _dt(40)), 30)

    def test_is_rate_limited_and_fetch_live_edges(self) -> None:
        self.assertTrue(collector._is_rate_limited("HTTP 403"))
        self.assertTrue(collector._is_rate_limited("", "403 Forbidden"))
        self.assertTrue(collector._is_rate_limited("API rate limit exceeded"))
        self.assertFalse(collector._is_rate_limited("network timeout"))

        calls: list[list[str]] = []

        def fake_ok_runner(cmd, **kwargs):
            calls.append(cmd)
            payload = {
                "data": {
                    "repository": {
                        "pullRequests": {
                            "nodes": [
                                {
                                    "number": 12,
                                    "updatedAt": "2026-12-27T12:00:00Z",
                                    "headRefName": "g2/feature-x",
                                    "author": {"login": "Other"},
                                },
                                {
                                    "number": 13,
                                    "updatedAt": "2026-12-27T12:05:00Z",
                                    "headRefName": "main-fix",
                                    "author": {"login": "BotUser"},
                                },
                                {
                                    "number": "not-int",
                                    "updatedAt": "2026-12-27T12:05:00Z",
                                    "headRefName": "g2/ignored",
                                    "author": {"login": "BotUser"},
                                },
                                {
                                    "number": 14,
                                    "updatedAt": "invalid",
                                    "headRefName": "g2/ignored",
                                    "author": {"login": "BotUser"},
                                },
                            ]
                        }
                    }
                }
            }
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")

        arts, rate_limited = collector.fetch_live_seat_artifacts(
            ["invalid-repo-name", "jleechanorg/mairon"],
            {"G2": {"branch_prefix": "g2/"}, "Muse": {"gh_login": "botuser"}},
            runner=fake_ok_runner,
        )
        self.assertFalse(rate_limited)
        self.assertEqual(len(calls), 1)
        self.assertEqual(arts["G2"], [(_dt(0), "pr", "mairon#12")])
        self.assertEqual(arts["Muse"], [(_dt(5), "pr", "mairon#13")])

        def fake_err_runner(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="boom")

        with self.assertRaises(RuntimeError):
            collector.fetch_live_seat_artifacts(["jleechanorg/mairon"], {}, runner=fake_err_runner)

    def test_encode_seats_payload_trims_to_4kb(self) -> None:
        long_ref = "x" * 600
        payload = {
            "updated_at": "2026-12-27T12:00:00Z",
            "seats": {
                seat: {
                    "state": "DEGRADED",
                    "last_artifact": {"kind": "pr", "ref": long_ref, "age_min": 1},
                }
                for seat in collector.SEATS
            },
        }
        encoded = collector.encode_seats_payload(payload)
        self.assertLessEqual(len(encoded), collector.MAX_SEATS_JSON_BYTES)
        decoded = json.loads(encoded.decode("utf-8"))
        self.assertEqual(len(decoded["seats"]["G1"]["last_artifact"]["ref"]), 24)

    def test_collect_seats_invalid_now_and_main_cli_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_path = root / "seats.json"
            with self.assertRaises(ValueError):
                collector.collect_seats(
                    receipts_path=root / "missing.jsonl",
                    dispatches_dir=root / "missing_dir",
                    seat_map_path=root / "missing_map.json",
                    output_path=out_path,
                    now="not-a-timestamp",
                )

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = collector.main(
                    [
                        "--receipts-path",
                        str(root / "missing.jsonl"),
                        "--dispatches-dir",
                        str(root / "missing_dir"),
                        "--seat-map",
                        str(root / "missing_map.json"),
                        "--output",
                        str(out_path),
                        "--now",
                        "2026-12-27T12:00:00Z",
                        "--dry-run",
                    ]
                )
            self.assertEqual(rc, 0)
            self.assertFalse(out_path.exists())
            parsed = json.loads(buf.getvalue())
            self.assertEqual(parsed["updated_at"], "2026-12-27T12:00:00Z")

            def rate_limit_runner(cmd, **kwargs):
                return subprocess.CompletedProcess(
                    cmd, 1, stdout="", stderr="HTTP 403 rate limit exceeded"
                )

            rl_buf = io.StringIO()
            with redirect_stdout(rl_buf):
                rl_rc = collector.main(
                    [
                        "--receipts-path",
                        str(root / "missing.jsonl"),
                        "--dispatches-dir",
                        str(root / "missing_dir"),
                        "--seat-map",
                        str(root / "missing_map.json"),
                        "--output",
                        str(out_path),
                        "--now",
                        "2026-12-27T12:00:00Z",
                        "--live",
                    ],
                    runner=rate_limit_runner,
                )
            self.assertEqual(rl_rc, 1)
            self.assertEqual(rl_buf.getvalue().strip(), "RATE_LIMITED")


if __name__ == "__main__":
    unittest.main()
