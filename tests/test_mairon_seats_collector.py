"""Unit tests for scripts/mairon_seats_collector.py (offline, injected fixtures)."""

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


class MaironSeatsCollectorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.receipts_path = self.root / "receipts.jsonl"
        self.dispatches_dir = self.root / "dispatches"
        self.dispatches_dir.mkdir()
        self.seat_map_path = self.root / "seat-map.json"
        self.output_path = self.root / "seats.json"
        self.now = datetime(2026, 12, 24, 19, 0, 0, tzinfo=timezone.utc)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _ts(self, minutes_ago: int) -> str:
        return (self.now - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def _write_receipts(self, entries: list[dict]) -> None:
        self.receipts_path.write_text(
            "\n".join(json.dumps(e) for e in entries) + "\n",
            encoding="utf-8",
        )

    def test_fresh_plus_artifact_is_healthy_and_progressing_tracks_delta(self) -> None:
        self._write_receipts(
            [
                {
                    "time": self._ts(10),
                    "agent": "G1",
                    "active": 3,
                    "action": "observe",
                    "needsApproval": 0,
                    "needsApprovalRemaining": 0,
                    "artifacts": [{"kind": "pr", "ref": "wa#13040"}],
                },
                {
                    "time": self._ts(5),
                    "agent": "jlc-wa",
                    "active": 1,
                    "action": "observe",
                    "needsApprovalRemaining": 0,
                    "artifacts": [{"kind": "commit", "ref": "abc1234"}],
                },
            ]
        )
        snap1, raw1, rate_limited = sc.collect_seats(
            receipts_path=self.receipts_path,
            dispatches_dir=self.dispatches_dir,
            seat_map_path=self.seat_map_path,
            output_path=self.output_path,
            now=self.now,
        )
        self.assertFalse(rate_limited)
        assert snap1 is not None
        self.assertLessEqual(len(raw1), 4096)
        self.assertTrue(self.output_path.is_file())
        self.assertEqual(set(snap1["seats"].keys()), set(sc.SEATS))

        g1 = snap1["seats"]["G1"]
        self.assertEqual(g1["state"], "HEALTHY")
        self.assertTrue(g1["readable"])
        self.assertEqual(g1["last_probe_age_min"], 10)
        self.assertEqual(g1["needs_approval"], 0)
        self.assertEqual(g1["held_payment"], 0)
        self.assertTrue(g1["progressing"])
        self.assertEqual(g1["last_artifact"], {"kind": "pr", "ref": "wa#13040", "age_min": 10})

        jlc = snap1["seats"]["jlc-wa"]
        self.assertEqual(jlc["state"], "HEALTHY")
        self.assertTrue(jlc["progressing"])

        # Re-run with same artifact -> progressing flips to False
        snap2, _, _ = sc.collect_seats(
            receipts_path=self.receipts_path,
            dispatches_dir=self.dispatches_dir,
            seat_map_path=self.seat_map_path,
            output_path=self.output_path,
            now=self.now + timedelta(minutes=1),
        )
        assert snap2 is not None
        self.assertFalse(snap2["seats"]["G1"]["progressing"])

    def test_stuck_flatline_unverified_and_artifact_timeout(self) -> None:
        entries: list[dict] = [
            # G1: stuck approvals (1 of 4 needs approval, NOT all held by payment) -> never HEALTHY
            {
                "time": self._ts(5),
                "agent": "G1",
                "active": 4,
                "action": "observe",
                "needsApproval": 2,
                "needsApprovalRemaining": 2,
                "artifacts": [{"kind": "pr", "ref": "wa#1"}],
            },
            # G2: unverified latest receipt -> UNVERIFIED, never HEALTHY
            {
                "time": self._ts(20),
                "agent": "G2",
                "active": 2,
                "action": "observe",
                "artifacts": [{"kind": "pr", "ref": "wa#2"}],
            },
            {
                "time": self._ts(5),
                "agent": "G2",
                "active": None,
                "action": "unverified",
                "err": "osascript ETIMEDOUT",
            },
            # jlc-wa (dot class, 90m artifact timeout): fresh probe, artifact 95m old -> DEGRADED
            {
                "time": self._ts(95),
                "agent": "jlc-wa",
                "active": 1,
                "action": "observe",
                "artifacts": [{"kind": "commit", "ref": "old95"}],
            },
            {
                "time": self._ts(5),
                "agent": "jlc-wa",
                "active": 1,
                "action": "observe",
                "needsApprovalRemaining": 0,
            },
        ]
        # G3: 6 identical active reads over 75m without fresh artifact -> flatline, never HEALTHY
        for mins in (80, 65, 50, 35, 20, 5):
            entries.append(
                {
                    "time": self._ts(mins),
                    "agent": "G3",
                    "active": 5,
                    "action": "observe",
                    "needsApprovalRemaining": 0,
                    "artifacts": [{"kind": "finding", "ref": "F-old"}] if mins == 80 else [],
                }
            )
        self._write_receipts(entries)

        snap, raw, _ = sc.collect_seats(
            receipts_path=self.receipts_path,
            dispatches_dir=self.dispatches_dir,
            seat_map_path=self.seat_map_path,
            output_path=self.output_path,
            now=self.now,
        )
        assert snap is not None
        self.assertLessEqual(len(raw), 4096)

        self.assertNotEqual(snap["seats"]["G1"]["state"], "HEALTHY")
        self.assertEqual(snap["seats"]["G1"]["state"], "BUSY_BLOCKED")
        self.assertEqual(snap["seats"]["G1"]["needs_approval"], 2)

        self.assertEqual(snap["seats"]["G2"]["state"], "UNVERIFIED")
        self.assertFalse(snap["seats"]["G2"]["readable"])

        self.assertEqual(snap["seats"]["G3"]["state"], "DEGRADED")
        self.assertGreaterEqual(snap["seats"]["G3"]["flatline_span_min"], 60)

        self.assertEqual(snap["seats"]["jlc-wa"]["state"], "DEGRADED")
        self.assertEqual(snap["seats"]["jlc-wa"]["last_artifact"]["age_min"], 95)

    def test_held_payment_not_counted_as_stuck(self) -> None:
        self._write_receipts(
            [
                {
                    "time": self._ts(5),
                    "agent": "G1",
                    "active": 3,
                    "action": "observe",
                    "needsApproval": 2,
                    "needsApprovalRemaining": 2,
                    "held_payment": 2,
                    "artifacts": [{"kind": "pr", "ref": "wa#13050"}],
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
        self.assertEqual(g1["held_payment"], 2)
        self.assertEqual(g1["needs_approval"], 2)
        self.assertEqual(g1["blocked_min"], 0)
        self.assertEqual(g1["state"], "HEALTHY")

    def test_missing_files_tolerated_and_probe_over_45m_never_healthy(self) -> None:
        missing_receipts = self.root / "no-receipts.jsonl"
        missing_dispatches = self.root / "no-dispatches"
        missing_map = self.root / "no-map.json"
        snap, raw, _ = sc.collect_seats(
            receipts_path=missing_receipts,
            dispatches_dir=missing_dispatches,
            seat_map_path=missing_map,
            output_path=self.output_path,
            now=self.now,
        )
        assert snap is not None
        self.assertLessEqual(len(raw), 4096)
        for seat in sc.SEATS:
            self.assertEqual(snap["seats"][seat]["state"], "UNVERIFIED")
            self.assertIsNone(snap["seats"][seat]["last_artifact"])

        # Probe 46m old (>45m) with fresh artifact -> DEGRADED, never HEALTHY
        self._write_receipts(
            [
                {
                    "time": self._ts(46),
                    "agent": "Instinct",
                    "active": 2,
                    "action": "observe",
                    "needsApprovalRemaining": 0,
                    "artifacts": [{"kind": "pr", "ref": "wa#13055"}],
                }
            ]
        )
        snap2, _, _ = sc.collect_seats(
            receipts_path=self.receipts_path,
            dispatches_dir=missing_dispatches,
            seat_map_path=missing_map,
            output_path=self.output_path,
            now=self.now,
        )
        assert snap2 is not None
        self.assertEqual(snap2["seats"]["Instinct"]["state"], "DEGRADED")

    def test_live_mode_rate_limit_and_seat_map_artifact(self) -> None:
        self.seat_map_path.write_text(
            json.dumps({"jlc-wa": {"gh_login": "dot-bot", "branch_prefix": "dot/wa-"}}),
            encoding="utf-8",
        )
        self._write_receipts(
            [
                {
                    "time": self._ts(5),
                    "agent": "jlc-wa",
                    "active": 1,
                    "action": "observe",
                    "needsApprovalRemaining": 0,
                }
            ]
        )

        # 1. Rate-limit on HTTP 403 -> aborts after 1 call, prints RATE_LIMITED
        calls: list[list[str]] = []

        def rate_limit_runner(cmd, **kwargs):
            calls.append(list(cmd))
            return subprocess.CompletedProcess(
                args=cmd, returncode=1, stdout="", stderr="HTTP 403 rate limit exceeded"
            )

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
                    "--live",
                    "--repo",
                    "jleechanorg/worldai",
                    "--repo",
                    "jleechanorg/worldai_fe",
                ],
                runner=rate_limit_runner,
            )
        self.assertEqual(rc, 1)
        self.assertEqual(buf.getvalue().strip(), "RATE_LIMITED")
        self.assertEqual(len(calls), 1)

        # 2. Live success maps PR artifact via branch_prefix -> jlc-wa becomes HEALTHY
        def ok_runner(cmd, **kwargs):
            payload = {
                "data": {
                    "repository": {
                        "pullRequests": {
                            "nodes": [
                                {
                                    "number": 13060,
                                    "state": "OPEN",
                                    "updatedAt": self._ts(10),
                                    "headRefName": "dot/wa-fix",
                                    "author": {"login": "other"},
                                }
                            ]
                        }
                    }
                }
            }
            return subprocess.CompletedProcess(
                args=cmd, returncode=0, stdout=json.dumps(payload), stderr=""
            )

        snap, _, rl = sc.collect_seats(
            receipts_path=self.receipts_path,
            dispatches_dir=self.dispatches_dir,
            seat_map_path=self.seat_map_path,
            output_path=self.output_path,
            now=self.now,
            live=True,
            repos=["jleechanorg/worldai"],
            runner=ok_runner,
        )
        self.assertFalse(rl)
        assert snap is not None
        self.assertEqual(snap["seats"]["jlc-wa"]["state"], "HEALTHY")
        self.assertEqual(
            snap["seats"]["jlc-wa"]["last_artifact"],
            {"kind": "pr", "ref": "worldai#13060", "age_min": 10},
        )


if __name__ == "__main__":
    unittest.main()
