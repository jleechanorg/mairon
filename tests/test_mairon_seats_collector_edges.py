"""Offline edge-case unit tests for scripts/mairon_seats_collector.py."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import mairon_seats_collector as sc  # noqa: E402


class MaironSeatsCollectorEdgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.receipts_path = self.root / "receipts.jsonl"
        self.dispatches_dir = self.root / "dispatches"
        self.dispatches_dir.mkdir()
        self.seat_map_path = self.root / "seat-map.json"
        self.output_path = self.root / "seats.json"
        self.now = datetime(2026, 12, 27, 23, 0, 0, tzinfo=timezone.utc)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _ts(self, minutes_ago: int) -> str:
        return (self.now - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def _write_receipts(self, lines: list[dict | str]) -> None:
        rendered = [
            item if isinstance(item, str) else json.dumps(item) for item in lines
        ]
        self.receipts_path.write_text("\n".join(rendered) + "\n", encoding="utf-8")

    def test_normalize_seat_name_and_class_overrides(self) -> None:
        self.assertIsNone(sc.normalize_seat_name(None))
        self.assertIsNone(sc.normalize_seat_name(123))
        self.assertIsNone(sc.normalize_seat_name("   "))
        self.assertIsNone(sc.normalize_seat_name("UnknownSeat"))
        self.assertEqual(sc.normalize_seat_name("  G1  "), "G1")
        self.assertEqual(sc.normalize_seat_name("grok main"), "GrokMain")
        self.assertEqual(sc.normalize_seat_name("GROK ALERTING"), "GrokAlerting")
        self.assertEqual(sc.normalize_seat_name("TestDot(dot-secondary)"), "TestDot")
        self.assertEqual(sc.normalize_seat_name("testdot"), "TestDot")

        self.assertEqual(sc.seat_class_for("jlc-wa"), "dot")
        self.assertEqual(sc.seat_class_for("Unknown"), "dot")
        self.assertEqual(
            sc.seat_class_for("jlc-wa", {"jlc-wa": {"class": "GEMINI"}}),
            "gemini",
        )
        self.assertEqual(
            sc.seat_class_for("G1", {"G1": {"class": "invalid_class"}}),
            "gemini",
        )

    def test_extract_held_payment_variants(self) -> None:
        self.assertEqual(sc._extract_held_payment({"heldPayment": 3}), 3)
        self.assertEqual(sc._extract_held_payment({"payment_held": 2}), 2)
        self.assertEqual(sc._extract_held_payment({"paymentHeld": 1}), 1)
        # Bools and negative ints are ignored in favor of later valid sources
        self.assertEqual(
            sc._extract_held_payment(
                {"held_payment": True, "heldPayment": -2, "paymentHeld": 4}
            ),
            4,
        )
        self.assertEqual(
            sc._extract_held_payment(
                {
                    "heldApprovals": [
                        {"reason": "payment"},
                        {"reason": "PAYMENT_HOLD"},
                        {"reason": "billing"},
                        {"reason": "other"},
                        "not-a-dict",
                    ]
                }
            ),
            3,
        )
        self.assertEqual(
            sc._extract_held_payment(
                {"paymentHold": True, "needsApprovalRemaining": 5}
            ),
            5,
        )
        self.assertEqual(
            sc._extract_held_payment(
                {"approvalHoldReason": "payment_hold", "needsApprovalRemaining": 2}
            ),
            2,
        )
        self.assertEqual(sc._extract_held_payment({"paymentHold": True}), 0)

    def test_readable_and_blocked_entry_edges(self) -> None:
        self.assertFalse(sc._is_readable_entry({"action": "unverified", "active": 1}))
        self.assertFalse(sc._is_readable_entry({"active": True}))
        self.assertFalse(sc._is_readable_entry({"active": None}))
        self.assertFalse(sc._is_readable_entry({"active": 1, "err": "timeout"}))
        self.assertFalse(sc._is_readable_entry({"active": 1, "err": 1}))
        self.assertTrue(sc._is_readable_entry({"active": 0, "err": "   "}))
        self.assertTrue(sc._is_readable_entry({"active": 2, "err": False}))

        self.assertTrue(sc._is_blocked_entry({"blocker": "auth required"}, 0))
        self.assertFalse(sc._is_blocked_entry({"blocker": "   ", "active": None}, 0))
        self.assertTrue(
            sc._is_blocked_entry(
                {"active": 2, "activeProgressing": 0, "needsApprovalRemaining": 1},
                0,
            )
        )
        self.assertFalse(
            sc._is_blocked_entry(
                {"active": 2, "activeProgressing": 0, "needsApprovalRemaining": 1},
                1,
            )
        )

    def test_malformed_receipts_and_sorting_by_time_and_line_order(self) -> None:
        self._write_receipts(
            [
                "",
                "{not-json",
                json.dumps(["array", "not", "dict"]),
                json.dumps({"time": self._ts(5), "seat": "NoSuchSeat", "active": 1}),
                json.dumps({"time": "not-a-timestamp", "seat": "G1", "active": 1}),
                json.dumps(
                    {
                        "time": self._ts(10),
                        "seat": "G1",
                        "active": 1,
                        "action": "observe",
                        "artifacts": [{"kind": "commit", "ref": "first"}],
                    }
                ),
                json.dumps(
                    {
                        "time": self._ts(10),
                        "seat": "G1",
                        "active": 1,
                        "action": "observe",
                        "artifacts": [{"kind": "commit", "ref": "second"}],
                    }
                ),
                json.dumps(
                    {
                        "time": self._ts(30),
                        "seat": "G1",
                        "active": 2,
                        "action": "observe",
                    }
                ),
            ]
        )
        by_seat = sc._load_receipts_by_seat(self.receipts_path)
        self.assertEqual(list(by_seat.keys()), ["G1"])
        entries = by_seat["G1"]
        self.assertEqual(len(entries), 3)
        self.assertEqual(entries[0][2]["active"], 2)
        self.assertEqual(entries[1][2]["artifacts"][0]["ref"], "first")
        self.assertEqual(entries[2][2]["artifacts"][0]["ref"], "second")

    def test_dispatches_skip_dotfiles_and_feed_last_artifact(self) -> None:
        (self.dispatches_dir / ".hidden.json").write_text(
            json.dumps(
                {
                    "seat": "G1",
                    "completed_at": self._ts(1),
                    "completed_artifact": {"kind": "pr", "ref": "hidden#1"},
                }
            ),
            encoding="utf-8",
        )
        (self.dispatches_dir / "bad.json").write_text("{broken", encoding="utf-8")
        (self.dispatches_dir / "list.json").write_text("[]", encoding="utf-8")
        (self.dispatches_dir / "unknown.json").write_text(
            json.dumps({"seat": "Nobody"}), encoding="utf-8"
        )
        (self.dispatches_dir / "ok_old.json").write_text(
            json.dumps(
                {
                    "seat": "G1",
                    "dispatched_at": self._ts(20),
                    "artifact": {"kind": "commit", "ref": "disp-old"},
                }
            ),
            encoding="utf-8",
        )
        (self.dispatches_dir / "ok_new.json").write_text(
            json.dumps(
                {
                    "seat": "G1",
                    "completed_at": self._ts(5),
                    "completed_artifact": {"kind": "pr", "ref": "mairon#99"},
                }
            ),
            encoding="utf-8",
        )
        self._write_receipts(
            [
                {
                    "time": self._ts(5),
                    "seat": "G1",
                    "active": 1,
                    "action": "observe",
                    "needsApprovalRemaining": 0,
                }
            ]
        )
        snap, _, _ = sc.collect_seats(
            receipts_path=self.receipts_path,
            dispatches_dir=self.dispatches_dir,
            seat_map_path=self.seat_map_path,
            output_path=self.output_path,
            now=self.now,
        )
        assert snap is not None
        g1 = snap["seats"]["G1"]
        self.assertEqual(g1["state"], "HEALTHY")
        self.assertEqual(
            g1["last_artifact"], {"kind": "pr", "ref": "mairon#99", "age_min": 5}
        )

    def test_flatline_skips_unreadable_and_blocked_minutes_tracks_streak(self) -> None:
        # 5 identical active reads over 80m -> NOT flatline (needs >= 6)
        entries_five = [
            (
                self.now - timedelta(minutes=m),
                i,
                {"active": 3, "action": "observe"},
            )
            for i, m in enumerate((80, 60, 40, 20, 5))
        ]
        # Insert an unreadable entry in the middle; still only 5 readable
        entries_five.insert(
            3, (self.now - timedelta(minutes=30), 99, {"action": "unverified"})
        )
        entries_five.sort(key=lambda item: item[0])
        self.assertEqual(sc._flatline_span(entries_five), (5, 75))

        # Single readable entry -> (1, 0)
        self.assertEqual(
            sc._flatline_span([(self.now, 0, {"active": 1})]),
            (1, 0),
        )
        self.assertEqual(sc._flatline_span([]), (0, 0))

        # Blocked streak broken by an unblocked entry at 50m ago
        blocked_entries = [
            (self.now - timedelta(minutes=70), 0, {"active": 1, "blocker": "old"}),
            (self.now - timedelta(minutes=50), 1, {"active": 1, "action": "observe"}),
            (self.now - timedelta(minutes=30), 2, {"active": 1, "blocker": "new"}),
            (self.now - timedelta(minutes=10), 3, {"active": 1, "blocker": "new"}),
        ]
        self.assertEqual(sc._blocked_minutes(blocked_entries, self.now), 30)
        self.assertEqual(
            sc._blocked_minutes(blocked_entries[:2], self.now),
            0,
        )
        self.assertEqual(sc._blocked_minutes([], self.now), 0)

    def test_fetch_live_artifacts_login_match_skip_invalid_and_error(self) -> None:
        seat_map = {"G2": {"gh_login": "G2-Bot"}}
        seen_envs: list[dict] = []
        seen_cmds: list[list[str]] = []

        def ok_runner(cmd, **kwargs):
            seen_cmds.append(list(cmd))
            seen_envs.append(dict(kwargs.get("env") or {}))
            payload = {
                "data": {
                    "repository": {
                        "pullRequests": {
                            "nodes": [
                                {
                                    "number": "bad",
                                    "updatedAt": self._ts(5),
                                    "headRefName": "main",
                                    "author": {"login": "g2-bot"},
                                },
                                {
                                    "number": 42,
                                    "updatedAt": None,
                                    "headRefName": "main",
                                    "author": {"login": "g2-bot"},
                                },
                                {
                                    "number": 77,
                                    "updatedAt": self._ts(12),
                                    "headRefName": "feat/something",
                                    "author": {"login": "g2-bot"},
                                },
                            ]
                        }
                    }
                }
            }
            return subprocess.CompletedProcess(
                args=cmd, returncode=0, stdout=json.dumps(payload), stderr=""
            )

        arts, rl = sc.fetch_live_seat_artifacts(
            ["invalid-no-slash", "jleechanorg/mairon"],
            seat_map,
            runner=ok_runner,
        )
        self.assertFalse(rl)
        self.assertEqual(len(seen_cmds), 1)
        self.assertEqual(seen_envs[0]["GH_PROMPT_DISABLED"], "1")
        self.assertEqual(seen_envs[0]["GH_NO_UPDATE_NOTIFIER"], "1")
        self.assertEqual(seen_envs[0]["GH_PAGER"], "")
        assert arts is not None
        self.assertEqual(len(arts["G2"]), 1)
        self.assertEqual(arts["G2"][0][1:], ("pr", "mairon#77"))

        def fail_runner(cmd, **kwargs):
            return subprocess.CompletedProcess(
                args=cmd, returncode=2, stdout="", stderr="network reset"
            )

        with self.assertRaises(RuntimeError) as ctx:
            sc.fetch_live_seat_artifacts(
                ["jleechanorg/mairon"], seat_map, runner=fail_runner
            )
        self.assertIn("jleechanorg/mairon", str(ctx.exception))
        self.assertIn("rc=2", str(ctx.exception))

        self.assertTrue(sc._is_rate_limited("", "403 Forbidden"))
        self.assertFalse(sc._is_rate_limited("timeout", "ok"))

    def test_encode_seats_payload_trims_then_drops_refs_to_fit_4kb(self) -> None:
        # Moderate overflow -> refs trimmed to 24 chars
        seats_trim = {
            f"seat_{i}": {
                "state": "HEALTHY",
                "last_artifact": {"kind": "pr", "ref": "x" * 200, "age_min": 5},
            }
            for i in range(20)
        }
        encoded_trim = sc.encode_seats_payload(
            {"updated_at": "2026-12-27T23:00:00Z", "seats": seats_trim}
        )
        self.assertLessEqual(len(encoded_trim), sc.MAX_SEATS_JSON_BYTES)
        decoded_trim = json.loads(encoded_trim.decode("utf-8"))
        self.assertEqual(len(decoded_trim["seats"]["seat_0"]["last_artifact"]["ref"]), 24)

        # Extreme overflow -> refs dropped entirely, kind and age_min preserved
        seats_drop = {
            f"seat_{i}": {
                "state": "HEALTHY",
                "last_artifact": {"kind": "pr", "ref": "y" * 200, "age_min": i},
            }
            for i in range(45)
        }
        encoded_drop = sc.encode_seats_payload(
            {"updated_at": "2026-12-27T23:00:00Z", "seats": seats_drop}
        )
        decoded_drop = json.loads(encoded_drop.decode("utf-8"))
        art0 = decoded_drop["seats"]["seat_0"]["last_artifact"]
        self.assertNotIn("ref", art0)
        self.assertEqual(art0, {"kind": "pr", "age_min": 0})

    def test_dry_run_previous_seats_invalid_now_and_healthy_gates(self) -> None:
        with self.assertRaises(ValueError):
            sc.collect_seats(
                receipts_path=self.receipts_path,
                dispatches_dir=self.dispatches_dir,
                seat_map_path=self.seat_map_path,
                output_path=self.output_path,
                now="not-iso",
            )

        self._write_receipts(
            [
                # G1: exact 45m probe boundary with fresh artifact -> stays HEALTHY
                {
                    "time": self._ts(45),
                    "seat": "G1",
                    "active": 1,
                    "action": "observe",
                    "needsApprovalRemaining": 0,
                    "artifacts": [{"kind": "pr", "ref": "wa#100"}],
                },
                # G2: no artifact, idle_min == 25 (>= 20) -> IDLE
                {
                    "time": self._ts(25),
                    "seat": "G2",
                    "active": 1,
                    "action": "observe",
                    "needsApprovalRemaining": 0,
                },
                # G3: no artifact, idle_min == 10 (< 20) -> DEGRADED
                {
                    "time": self._ts(10),
                    "seat": "G3",
                    "active": 1,
                    "action": "observe",
                    "needsApprovalRemaining": 0,
                },
            ]
        )
        prev_path = self.root / "prev-seats.json"
        prev_path.write_text(
            json.dumps(
                {
                    "seats": {
                        "G1": {
                            "last_artifact": {"kind": "pr", "ref": "wa#100", "age_min": 1}
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        snap, _, rl = sc.collect_seats(
            receipts_path=self.receipts_path,
            dispatches_dir=self.dispatches_dir,
            seat_map_path=self.seat_map_path,
            output_path=self.output_path,
            previous_seats_path=prev_path,
            now=self.now,
            dry_run=True,
        )
        self.assertFalse(rl)
        self.assertFalse(self.output_path.exists())
        assert snap is not None
        self.assertEqual(snap["seats"]["G1"]["state"], "HEALTHY")
        self.assertFalse(snap["seats"]["G1"]["progressing"])
        self.assertEqual(snap["seats"]["G2"]["state"], "IDLE")
        self.assertEqual(snap["seats"]["G3"]["state"], "DEGRADED")

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = sc.main(
                [
                    "--receipts-path",
                    str(self.receipts_path),
                    "--dispatches-dir",
                    str(self.dispatches_dir),
                    "--seat-map",
                    str(self.seat_map_path),
                    "--output",
                    str(self.output_path),
                    "--now",
                    self.now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "--dry-run",
                ]
            )
        self.assertEqual(rc, 0)
        self.assertFalse(self.output_path.exists())
        parsed = json.loads(buf.getvalue())
        self.assertEqual(parsed["seats"]["G1"]["state"], "HEALTHY")


if __name__ == "__main__":
    unittest.main()
