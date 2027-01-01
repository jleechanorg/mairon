"""Unit tests for scripts/mairon_watchdog.py."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import mairon_watchdog as wd  # noqa: E402


def _make_proc(stdout: str = "", returncode: int = 0) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr="")


class FakeRunner:
    def __init__(
        self,
        *,
        tailscale_json: dict | None = None,
        tailscale_rc: int = 0,
        launchctl_out: str | None = None,
        launchctl_rc: int = 0,
    ) -> None:
        self.tailscale_json = (
            tailscale_json
            if tailscale_json is not None
            else {"BackendState": "Running", "Self": {"Online": True}, "Health": []}
        )
        self.tailscale_rc = tailscale_rc
        self.launchctl_out = (
            launchctl_out
            if launchctl_out is not None
            else (
                "14543\t0\tcom.jleechanorg.dot-door\n"
                "-\t0\torg.jleechan.gemini-activity\n"
                "-\t0\torg.prw.pr-stage5-scanner\n"
            )
        )
        self.launchctl_rc = launchctl_rc
        self.cmux_calls: list[list[str]] = []
        self._last_sent: dict[str, str] = {}
        self._submitted: set[str] = set()

    def __call__(self, cmd, **kwargs):
        if cmd[:2] == ["tailscale", "status"]:
            return _make_proc(json.dumps(self.tailscale_json), self.tailscale_rc)
        if cmd[:2] == ["launchctl", "list"]:
            return _make_proc(self.launchctl_out, self.launchctl_rc)
        if cmd[:1] == ["cmux"]:
            assert "--force" not in cmd
            assert cmd[1] not in ("select-workspace", "select-pane", "focus-pane", "focus-workspace")
            if cmd[1:3] == ["tree", "--all"]:
                tree = {
                    "workspaces": [
                        {
                            "workspace_ref": "workspace:1000500001",
                            "title": "orch",
                            "surfaces": [
                                {"surface_ref": "surface:1000500289", "title": "coord"},
                                {"surface_ref": "surface:1000500207", "title": "mairon p1"},
                            ],
                        }
                    ]
                }
                return _make_proc(json.dumps(tree), 0)
            if cmd[1] == "capture-pane":
                sf = cmd[cmd.index("--surface") + 1]
                if sf in self._submitted:
                    self._submitted.discard(sf)
                    msg = self._last_sent.get(sf, "")
                    import cmux_steer as _cs; _rid = _cs.extract_receipt_id(msg) or ""; return _make_proc(f"❯ {msg}\n● Acknowledged [steer-id:{_rid}].\n❯ \n", 0)
                return _make_proc("❯ \n", 0)
            if cmd[1] == "send":
                sf = cmd[cmd.index("--surface") + 1]
                self._last_sent[sf] = cmd[-1]
                self.cmux_calls.append(list(cmd))
                return _make_proc("OK", 0)
            if cmd[1] == "send-key":
                assert cmd[-1].lower() != "tab"
                sf = cmd[cmd.index("--surface") + 1]
                if cmd[-1].lower() == "enter" and sf in self._last_sent:
                    self._submitted.add(sf)
                return _make_proc("OK", 0)
        raise AssertionError(f"Unexpected command: {cmd}")


class MaironWatchdogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.orch_dir = self.root / "mairon-orch"
        self.gemini_dir = self.root / "gemini-agent"
        self.orch_dir.mkdir()
        self.gemini_dir.mkdir()
        self.now = datetime(2026, 12, 22, 21, 35, 0, tzinfo=timezone.utc)
        self._sleep_patch = mock.patch("cmux_steer.time.sleep", return_value=None)
        self._sleep_patch.start()

    def tearDown(self) -> None:
        self._sleep_patch.stop()
        self.tmp.cleanup()

    def _seed_healthy(self, secret_url: str = "https://secret-door.example/tok_XYZ") -> None:
        cfg = {
            "approved_until": (self.now + timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "agents": [{"alias": "G1", "url": secret_url}],
            "token": "TOP_SECRET_VALUE",
        }
        (self.gemini_dir / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
        receipt = {
            "time": (self.now - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "agent": "G2",
            "action": "observe",
        }
        (self.gemini_dir / "receipts.jsonl").write_text(json.dumps(receipt) + "\n", encoding="utf-8")
        for name in ("p0", "p1", "cloud"):
            data = {
                "role": name,
                "updated_at": (self.now - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            }
            (self.orch_dir / f"{name}.json").write_text(json.dumps(data), encoding="utf-8")

    def test_all_healthy_snapshot_and_privacy(self) -> None:
        self._seed_healthy()
        cfg_before = (self.gemini_dir / "config.json").read_text(encoding="utf-8")
        runner = FakeRunner()
        snap, payload, msg = wd.run_watchdog(
            orch_dir=self.orch_dir,
            gemini_dir=self.gemini_dir,
            now=self.now,
            notify_on_change=True,
            notify_cmux_enabled=True,
            runner=runner,
        )
        self.assertTrue(snap["ok"])
        self.assertEqual(snap["alerts"], [])
        self.assertEqual(
            snap["fingerprint"],
            hashlib.sha256(b"[]").hexdigest(),
        )
        self.assertLess(len(payload), 1024)
        self.assertIsNone(msg)
        self.assertEqual(runner.cmux_calls, [])
        raw = payload.decode("utf-8")
        self.assertNotIn("secret-door", raw)
        self.assertNotIn("TOP_SECRET_VALUE", raw)
        self.assertEqual((self.gemini_dir / "config.json").read_text(encoding="utf-8"), cfg_before)
        self.assertTrue((self.orch_dir / "watchdog.json").is_file())

    def test_detects_all_failure_modes_and_stays_under_1kb(self) -> None:
        cfg = {"approved_until": (self.now - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")}
        (self.gemini_dir / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
        receipt = {"time": (self.now - timedelta(minutes=45)).strftime("%Y-%m-%dT%H:%M:%SZ")}
        (self.gemini_dir / "receipts.jsonl").write_text(json.dumps(receipt) + "\n", encoding="utf-8")
        (self.orch_dir / "p0.json").write_text(
            json.dumps({"updated_at": (self.now - timedelta(minutes=90)).strftime("%Y-%m-%dT%H:%M:%SZ")}),
            encoding="utf-8",
        )
        (self.orch_dir / "p1.json").write_text("{bad json", encoding="utf-8")
        # cloud.json intentionally missing

        runner = FakeRunner(
            tailscale_json={
                "BackendState": "Stopped",
                "Self": {"Online": False},
                "Health": ["secret https://internal.door/abc"],
            },
            launchctl_out="-\t1\torg.jleechan.gemini-activity\n",
        )
        snap, payload, _ = wd.run_watchdog(
            orch_dir=self.orch_dir,
            gemini_dir=self.gemini_dir,
            now=self.now,
            runner=runner,
        )
        self.assertFalse(snap["ok"])
        self.assertLess(len(payload), 1024)
        expected = {
            "gemini_approved_until_expired",
            "gemini_receipts_stale",
            "orch_stale:p0",
            "orch_invalid:p1",
            "orch_missing:cloud",
            "tailscale_state:stopped",
            "tailscale_self_offline",
            "tailscale_health_warnings",
            "launchd_missing:com.jleechanorg.dot-door",
            "launchd_missing:org.prw.pr-stage5-scanner",
            "launchd_exit_nonzero:org.jleechan.gemini-activity",
        }
        self.assertEqual(set(snap["alerts"]), expected)
        self.assertNotIn("internal.door", payload.decode("utf-8"))

    def test_expiring_soon_and_fingerprint_suppression_across_time(self) -> None:
        self._seed_healthy()
        # Expire in 50m (within 60m threshold)
        cfg = {"approved_until": (self.now + timedelta(minutes=50)).strftime("%Y-%m-%dT%H:%M:%SZ")}
        (self.gemini_dir / "config.json").write_text(json.dumps(cfg), encoding="utf-8")

        runner = FakeRunner()
        snap1, _, msg1 = wd.run_watchdog(
            orch_dir=self.orch_dir,
            gemini_dir=self.gemini_dir,
            now=self.now,
            notify_cmux_enabled=True,
            runner=runner,
        )
        self.assertEqual(snap1["alerts"], ["gemini_approved_until_expiring_soon"])
        self.assertIsNotNone(msg1)
        self.assertIn("ALERT", msg1)
        self.assertEqual(len(runner.cmux_calls), 2)

        # 10 minutes later, still expiring soon (40m left) -> same fingerprint, suppressed!
        snap2, _, msg2 = wd.run_watchdog(
            orch_dir=self.orch_dir,
            gemini_dir=self.gemini_dir,
            now=self.now + timedelta(minutes=10),
            notify_cmux_enabled=True,
            runner=runner,
        )
        self.assertEqual(snap2["alerts"], snap1["alerts"])
        self.assertEqual(snap2["fingerprint"], snap1["fingerprint"])
        self.assertIsNone(msg2)
        self.assertEqual(len(runner.cmux_calls), 2)

        # Recover approval window -> emits RECOVERED once
        cfg["approved_until"] = (self.now + timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        (self.gemini_dir / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
        snap3, _, msg3 = wd.run_watchdog(
            orch_dir=self.orch_dir,
            gemini_dir=self.gemini_dir,
            now=self.now + timedelta(minutes=11),
            notify_cmux_enabled=True,
            runner=runner,
        )
        self.assertTrue(snap3["ok"])
        self.assertIsNotNone(msg3)
        self.assertIn("RECOVERED", msg3)
        self.assertEqual(len(runner.cmux_calls), 4)

    def test_dry_run_does_not_write_or_notify_cmux(self) -> None:
        self._seed_healthy()
        (self.orch_dir / "cloud.json").unlink()
        runner = FakeRunner()
        snap, _, msg = wd.run_watchdog(
            orch_dir=self.orch_dir,
            gemini_dir=self.gemini_dir,
            now=self.now,
            dry_run=True,
            notify_on_change=True,
            notify_cmux_enabled=True,
            runner=runner,
        )
        self.assertEqual(snap["alerts"], ["orch_missing:cloud"])
        self.assertIsNotNone(msg)
        self.assertFalse((self.orch_dir / "watchdog.json").exists())
        self.assertEqual(runner.cmux_calls, [])

    def test_receipts_empty_and_corrupt_tail(self) -> None:
        self._seed_healthy()
        (self.gemini_dir / "receipts.jsonl").write_text("\n\n", encoding="utf-8")
        snap, _, _ = wd.run_watchdog(
            orch_dir=self.orch_dir,
            gemini_dir=self.gemini_dir,
            now=self.now,
            runner=FakeRunner(),
        )
        self.assertIn("gemini_receipts_empty", snap["alerts"])

        (self.gemini_dir / "receipts.jsonl").write_text('{"time":"bad"}\n', encoding="utf-8")
        snap2, _, _ = wd.run_watchdog(
            orch_dir=self.orch_dir,
            gemini_dir=self.gemini_dir,
            now=self.now,
            runner=FakeRunner(),
        )
        self.assertIn("gemini_receipts_invalid", snap2["alerts"])

    def test_launchd_and_tailscale_unavailable(self) -> None:
        self._seed_healthy()
        runner = FakeRunner(tailscale_rc=1, launchctl_rc=1)
        snap, _, _ = wd.run_watchdog(
            orch_dir=self.orch_dir,
            gemini_dir=self.gemini_dir,
            now=self.now,
            runner=runner,
        )
        self.assertEqual(set(snap["alerts"]), {"launchd_unavailable", "tailscale_unavailable"})

    def test_check_launchd_retries_once_on_transient_timeout(self) -> None:
        timeouts: list[int | None] = []

        def runner(cmd, **kwargs):
            self.assertEqual(cmd, ["launchctl", "list"])
            timeouts.append(kwargs.get("timeout"))
            if len(timeouts) == 1:
                raise subprocess.TimeoutExpired(cmd=cmd, timeout=kwargs.get("timeout", 10))
            return _make_proc(
                "14543\t0\tcom.jleechanorg.dot-door\n"
                "-\t0\torg.jleechan.gemini-activity\n"
                "-\t0\torg.prw.pr-stage5-scanner\n"
            )

        alerts, statuses = wd.check_launchd(wd.DEFAULT_LAUNCHD_LABELS, runner=runner)
        self.assertEqual(timeouts, [10, 15])
        self.assertEqual(alerts, [])
        self.assertEqual(
            statuses,
            {"dot-door": "ok", "gemini-activity": "ok", "pr-stage5-scanner": "ok"},
        )

    def _write_receipts(self, lines: list[str | dict], path: Path | None = None) -> Path:
        target = path or (self.gemini_dir / "receipts.jsonl")
        encoded = [ln if isinstance(ln, str) else json.dumps(ln) for ln in lines]
        target.write_text("\n".join(encoded) + "\n", encoding="utf-8")
        return target

    def test_needs_approval_stuck_fires_and_includes_details(self) -> None:
        self._seed_healthy()
        lines = [
            {
                "time": (self.now - timedelta(minutes=50)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "agent": "G1",
                "active": 11,
                "action": "observe",
                "needsApprovalFound": 4,
                "approvedCount": 0,
                "needsApprovalRemaining": 4,
                "approvalAction": "dry_run",
            },
            {
                "time": (self.now - timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "agent": "G1",
                "active": 12,
                "action": "observe",
                "needsApprovalFound": 4,
                "approvedCount": 0,
                "needsApprovalRemaining": 4,
                "approvalAction": "dry_run",
            },
            {
                "time": (self.now - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "agent": "G1",
                "active": 13,
                "action": "observe",
                "needsApprovalFound": 5,
                "approvedCount": 0,
                "needsApprovalRemaining": 5,
                "approvalAction": "dry_run",
            },
        ]
        self._write_receipts(lines)
        snap, payload, _ = wd.run_watchdog(
            orch_dir=self.orch_dir,
            gemini_dir=self.gemini_dir,
            now=self.now,
            runner=FakeRunner(),
        )
        self.assertIn("gemini_needs_approval_stuck", snap["alerts"])
        self.assertEqual(snap["checks"]["needs_approval_stuck"], {"G1": {"found": 5, "remaining": 5}})
        self.assertLess(len(payload), 1024)

    def test_needs_approval_clears_when_approved_count_resolves_remaining(self) -> None:
        self._seed_healthy()
        lines = [
            {
                "time": (self.now - timedelta(minutes=50)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "agent": "G1",
                "active": 11,
                "needsApprovalFound": 4,
                "approvedCount": 0,
                "needsApprovalRemaining": 4,
            },
            {
                "time": (self.now - timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "agent": "G1",
                "active": 11,
                "needsApprovalFound": 4,
                "approvedCount": 0,
                "needsApprovalRemaining": 4,
            },
            {
                "time": (self.now - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "agent": "G1",
                "active": 11,
                "needsApprovalFound": 4,
                "approvedCount": 4,
                "needsApprovalRemaining": 0,
            },
        ]
        self._write_receipts(lines)
        snap, _, _ = wd.run_watchdog(
            orch_dir=self.orch_dir,
            gemini_dir=self.gemini_dir,
            now=self.now,
            runner=FakeRunner(),
        )
        self.assertNotIn("gemini_needs_approval_stuck", snap["alerts"])
        self.assertEqual(snap["checks"]["needs_approval_stuck"], {})

    def test_old_receipts_without_needs_approval_fields_do_not_crash(self) -> None:
        self._seed_healthy()
        lines = [
            {
                "time": (self.now - timedelta(minutes=45)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "agent": "G1",
                "active": 1,
                "action": "observe",
            },
            {
                "time": (self.now - timedelta(minutes=25)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "agent": "G1",
                "active": 2,
                "action": "observe",
                "needsApprovalFound": 2,
                "needsApprovalRemaining": 2,
            },
            {
                "time": (self.now - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "agent": "G1",
                "active": 3,
                "action": "observe",
                "needsApprovalFound": 2,
                "needsApprovalRemaining": 2,
            },
        ]
        self._write_receipts(lines)
        snap, _, _ = wd.run_watchdog(
            orch_dir=self.orch_dir,
            gemini_dir=self.gemini_dir,
            now=self.now,
            runner=FakeRunner(),
        )
        self.assertTrue(snap["ok"])
        self.assertEqual(snap["alerts"], [])

    def test_flatline_fires_at_six_identical_over_60m_and_per_agent_isolation(self) -> None:
        self._seed_healthy()
        lines = []
        for idx, minutes_ago in enumerate([105, 85, 65, 45, 25, 5]):
            ts = (self.now - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
            lines.append({"time": ts, "agent": "G1", "active": 11, "action": "observe"})
            lines.append({"time": ts, "agent": "G2", "active": 100, "action": "observe"})
            lines.append({"time": ts, "agent": "G3", "active": idx + 1, "action": "observe"})
        self._write_receipts(lines)
        snap, payload, _ = wd.run_watchdog(
            orch_dir=self.orch_dir,
            gemini_dir=self.gemini_dir,
            now=self.now,
            runner=FakeRunner(),
        )
        self.assertEqual(
            set(snap["alerts"]),
            {"gemini_flatline:G1", "gemini_flatline:G2"},
        )
        self.assertEqual(snap["checks"]["gemini_flatline"]["G1"]["active"], 11)
        self.assertEqual(snap["checks"]["gemini_flatline"]["G2"]["active"], 100)
        self.assertNotIn("G3", snap["checks"]["gemini_flatline"])
        self.assertLess(len(payload), 1024)

    def test_flatline_does_not_fire_for_five_varying_or_short_span(self) -> None:
        self._seed_healthy()
        # 5 identical spanning 80 minutes -> must NOT fire
        five_lines = [
            {
                "time": (self.now - timedelta(minutes=m)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "agent": "G1",
                "active": 11,
            }
            for m in [85, 65, 45, 25, 5]
        ]
        # 6 varying spanning 100 minutes -> must NOT fire
        varying_lines = [
            {
                "time": (self.now - timedelta(minutes=m)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "agent": "G2",
                "active": 10 if i != 2 else 11,
            }
            for i, m in enumerate([105, 85, 65, 45, 25, 5])
        ]
        # 6 identical spanning 50 minutes (<60 min) -> must NOT fire
        short_span_lines = [
            {
                "time": (self.now - timedelta(minutes=m)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "agent": "G3",
                "active": 1,
            }
            for m in [55, 45, 35, 25, 15, 5]
        ]
        self._write_receipts(five_lines + varying_lines + short_span_lines)
        snap, _, _ = wd.run_watchdog(
            orch_dir=self.orch_dir,
            gemini_dir=self.gemini_dir,
            now=self.now,
            runner=FakeRunner(),
        )
        self.assertEqual(snap["alerts"], [])

    def test_flatline_skips_null_unverified_and_tolerates_junk_and_missing(self) -> None:
        self._seed_healthy()
        # Missing receipts file tolerated by trend checker and run_watchdog
        missing_path = self.root / "nonexistent-receipts.jsonl"
        alerts, stuck, flat = wd.check_gemini_receipt_trends(missing_path)
        self.assertEqual((alerts, stuck, flat), ([], {}, {}))

        # All-null/unverified receipts must NOT fire flatline
        null_only = [
            {
                "time": (self.now - timedelta(minutes=m)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "agent": "G1",
                "active": None,
                "action": "unverified",
            }
            for m in [120, 100, 80, 60, 40, 20, 5]
        ]
        custom_path = self.root / "custom-receipts.jsonl"
        self._write_receipts(null_only, path=custom_path)
        alerts, _, _ = wd.check_gemini_receipt_trends(custom_path)
        self.assertEqual(alerts, [])

        # Interleaved junk lines + null/unverified receipts around 6 valid identical reads
        mixed_lines: list[str | dict] = [
            "not-json-at-all",
            "[1, 2, 3]",
            {"time": "bad-time", "agent": "G1", "active": 11},
            {"time": (self.now - timedelta(minutes=100)).strftime("%Y-%m-%dT%H:%M:%SZ"), "agent": "G1", "active": 11},
            {"time": (self.now - timedelta(minutes=80)).strftime("%Y-%m-%dT%H:%M:%SZ"), "agent": "G1", "active": 11},
            {"time": (self.now - timedelta(minutes=70)).strftime("%Y-%m-%dT%H:%M:%SZ"), "agent": "G1", "active": None, "action": "unverified"},
            {"time": (self.now - timedelta(minutes=60)).strftime("%Y-%m-%dT%H:%M:%SZ"), "agent": "G1", "active": 11},
            "{corrupt json",
            {"time": (self.now - timedelta(minutes=40)).strftime("%Y-%m-%dT%H:%M:%SZ"), "agent": "G1", "active": 11},
            {"time": (self.now - timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%SZ"), "agent": "G1", "active": 11},
            {"time": (self.now - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ"), "agent": "G1", "active": 11},
        ]
        self._write_receipts(mixed_lines, path=custom_path)

        # Verify both explicit receipts_path arg and env override
        snap_arg, _, _ = wd.run_watchdog(
            orch_dir=self.orch_dir,
            gemini_dir=self.gemini_dir,
            receipts_path=custom_path,
            now=self.now,
            runner=FakeRunner(),
        )
        self.assertIn("gemini_flatline:G1", snap_arg["alerts"])

        with mock.patch.dict(os.environ, {"MAIRON_GEMINI_RECEIPTS_PATH": str(custom_path)}):
            snap_env, _, _ = wd.run_watchdog(
                orch_dir=self.orch_dir,
                gemini_dir=self.gemini_dir,
                now=self.now,
                runner=FakeRunner(),
            )
        self.assertIn("gemini_flatline:G1", snap_env["alerts"])

    def test_cloud_healthy_unverified_fires_per_case_and_isolates_seats(self) -> None:
        self._seed_healthy()
        cloud_payload = {
            "role": "cloud",
            "updated_at": (self.now - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "seats": {
                "G1": {"s": "HEALTHY", "fb": "local"},
                "G2": {"s": "HEALTHY", "fb": "local"},
                "G3": {"s": "DEGRADED", "fb": "local"},
                "jlc-wa": {"s": "HEALTHY", "fb": "local"},
            },
        }
        (self.orch_dir / "cloud.json").write_text(json.dumps(cloud_payload), encoding="utf-8")

        # G1: unverified latest receipt -> fires
        # G2: healthy progressing latest receipt -> does NOT fire
        # G3: unverified latest receipt, but cloud.json marks DEGRADED -> does NOT fire
        lines = [
            {
                "time": (self.now - timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "agent": "G1",
                "active": 5,
                "action": "observe",
            },
            {
                "time": (self.now - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "agent": "G1",
                "active": None,
                "action": "unverified",
                "err": "spawnSync osascript ETIMEDOUT",
            },
            {
                "time": (self.now - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "agent": "G2",
                "active": 7,
                "action": "observe",
                "needsApproval": 2,
                "needsApprovalRemaining": 2,
            },
            {
                "time": (self.now - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "agent": "G3",
                "active": None,
                "action": "unverified",
            },
        ]
        self._write_receipts(lines)
        snap, payload, _ = wd.run_watchdog(
            orch_dir=self.orch_dir,
            gemini_dir=self.gemini_dir,
            now=self.now,
            runner=FakeRunner(),
        )
        self.assertEqual(snap["alerts"], ["cloud_healthy_unverified:G1"])
        self.assertEqual(snap["checks"]["cloud_unverified"], {"G1": "unverified"})
        self.assertLess(len(payload), 1024)

    def test_cloud_healthy_unverified_active_null_and_all_blocked(self) -> None:
        self._seed_healthy()
        custom_cloud = self.root / "custom-cloud.json"
        custom_cloud.write_text(
            json.dumps(
                {
                    "seats": {
                        "G1": {"s": "HEALTHY"},
                        "G2": {"s": "HEALTHY"},
                        "G3": {"s": "HEALTHY"},
                    }
                }
            ),
            encoding="utf-8",
        )
        lines = [
            # G1: action != unverified, but active is explicitly null -> fires
            {
                "time": (self.now - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "agent": "G1",
                "active": None,
                "action": "observe",
            },
            # G2: all active tasks blocked by needsApproval -> fires
            {
                "time": (self.now - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "agent": "G2",
                "active": 4,
                "action": "observe",
                "needsApproval": 4,
                "needsApprovalRemaining": 4,
            },
            # G3: had blocked read earlier, now unblocked -> does NOT fire
            {
                "time": (self.now - timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "agent": "G3",
                "active": 4,
                "action": "observe",
                "needsApproval": 4,
                "needsApprovalRemaining": 4,
            },
            {
                "time": (self.now - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "agent": "G3",
                "active": 4,
                "action": "observe",
                "needsApproval": 4,
                "needsApprovalRemaining": 0,
            },
        ]
        self._write_receipts(lines)
        snap, _, _ = wd.run_watchdog(
            orch_dir=self.orch_dir,
            gemini_dir=self.gemini_dir,
            cloud_path=custom_cloud,
            now=self.now,
            runner=FakeRunner(),
        )
        self.assertEqual(
            set(snap["alerts"]),
            {"cloud_healthy_unverified:G1", "cloud_healthy_unverified:G2"},
        )
        self.assertEqual(
            snap["checks"]["cloud_unverified"],
            {"G1": "active_null", "G2": "all_blocked"},
        )

    def test_cloud_healthy_unverified_tolerates_missing_files(self) -> None:
        missing_cloud = self.root / "missing-cloud.json"
        missing_receipts = self.root / "missing-receipts.jsonl"
        alerts, detail = wd.check_cloud_healthy_unverified(missing_cloud, missing_receipts)
        self.assertEqual((alerts, detail), ([], {}))

        # Valid cloud.json with HEALTHY G1 but missing receipts.jsonl -> does not crash or fire
        missing_cloud.write_text(
            json.dumps({"seats": {"G1": {"s": "HEALTHY"}}}),
            encoding="utf-8",
        )
        alerts2, detail2 = wd.check_cloud_healthy_unverified(missing_cloud, missing_receipts)
        self.assertEqual((alerts2, detail2), ([], {}))

    def test_auth_prompts_alerts_on_first_tick(self) -> None:
        receipts = self.root / "auth-receipts.jsonl"
        receipts.write_text(
            json.dumps(
                {
                    "time": "2026-12-25T20:00:00Z",
                    "agent": "G1",
                    "active": 6,
                    "authPrompts": 4,
                    "action": "observe",
                }
            )
            + "\n",
            encoding="utf-8",
        )
        alerts, _, _ = wd.check_gemini_receipt_trends(receipts)
        self.assertIn("gemini_auth_prompt:G1", alerts)

    def test_stale_dated_instruction_in_config_alerts(self) -> None:
        cfg = self.root / "config.json"
        now = datetime(2026, 12, 26, 5, 0, 0, tzinfo=timezone.utc)
        cfg.write_text(
            json.dumps(
                {
                    "approved_until": "2026-12-26T10:00:00Z",
                    "agents": [
                        {
                            "alias": "G1",
                            "instructions": "RELEASE-STEER-20261225T0639Z old task",
                        },
                        {
                            "alias": "G2",
                            "instructions": "Use CLI/git/gh only; pull live queue.",
                        },
                    ],
                }
            ),
            encoding="utf-8",
        )
        alerts, _ = wd.check_gemini_config(cfg, now)
        self.assertEqual(alerts, ["gemini_config_stale_instruction:G1"])

    def test_cycle_quota_five_failed_runs_single_incident_and_authorized_recovery(self) -> None:
        self._seed_healthy()
        cycle_dir = self.root / "mairon-cycle"
        quota_line = "You've hit your weekly limit · resets Dec 28 at 7pm (America/Los_Angeles)\n"
        def mk_run(win: str, slot: str, *, out: str, completed: str | None = None, failed: str | None = None) -> None:
            d = cycle_dir / win / slot; d.mkdir(parents=True)
            (d / "started").write_text("2026-12-26T00:00:00Z\n", encoding="utf-8"); (d / "cycle.out").write_text(out, encoding="utf-8")
            if completed: (d / "completed").write_text(completed + "\n", encoding="utf-8")
            if failed: (d / "failed").write_text(failed + "\n", encoding="utf-8")
        mk_run("4h", "20261226T0210", out="CYCLE_DONE /r/1810.md https://github.com/jleechanorg/roadmap/commit/61f5f109\n", completed="2026-12-26T02:28:07Z")
        runner, fps = FakeRunner(), set()
        for idx, (win, slot) in enumerate([("4h", "20261226T0610"), ("4h", "20261226T1010"), ("4h", "20261226T1410"), ("12h", "20261226T1520"), ("4h", "20261226T1810")]):
            mk_run(win, slot, out=quota_line, failed=f"2026-12-26T{6+idx*3:02d}:10:49Z")
            snap, payload, msg = wd.run_watchdog(orch_dir=self.orch_dir, gemini_dir=self.gemini_dir, cycle_dir=cycle_dir, now=self.now, notify_on_change=True, runner=runner)
            self.assertTrue(snap["alerts"] == ["cycle_analyst_quota_exhausted"] and len(payload) < 1024 and (msg is not None) == (idx == 0))
            fps.add(snap["fingerprint"])
        inc = json.loads((self.orch_dir / "cycle_quota_incident.json").read_text(encoding="utf-8"))
        self.assertEqual((len(fps), inc["state"], inc["failed_stage"], inc["consecutive_failures"], inc["overdue_scores"], inc["last_verified_report"]["run"], inc["reset_at"], inc["steering_replayed"], inc["provider_switched"]), (1, "open", "analysis", 5, 5, "4h/20261226T0210", "2026-12-29T03:00:00Z", False, False))
        mk_run("4h", "20261229T0410", out="CYCLE_DONE /r/rec.md https://github.com/jleechanorg/roadmap/commit/abc123\n", completed="2026-12-29T04:20:00Z")
        snap_unauth, _, _ = wd.run_watchdog(orch_dir=self.orch_dir, gemini_dir=self.gemini_dir, cycle_dir=cycle_dir, now=self.now, runner=runner)
        self.assertTrue("cycle_recovery_unauthorized" in snap_unauth["alerts"] and json.loads((self.orch_dir / "cycle_quota_incident.json").read_text())["state"] == "open")
        (self.orch_dir / "p0.json").write_text(json.dumps({"updated_at": wd.format_iso_utc(self.now), "autonomy_timebox": {"approved_until": wd.format_iso_utc(self.now + timedelta(hours=6)), "state": "ACTIVE"}}))
        snap_ok, _, msg_ok = wd.run_watchdog(orch_dir=self.orch_dir, gemini_dir=self.gemini_dir, cycle_dir=cycle_dir, now=self.now, notify_on_change=True, runner=runner)
        rec = json.loads((self.orch_dir / "cycle_quota_incident.json").read_text(encoding="utf-8"))
        self.assertTrue(snap_ok["ok"] and "RECOVERED" in (msg_ok or "") and rec["opened_at"] and rec["cleared_at"])
        self.assertEqual((rec["state"], rec["backfill_scores_allowed"], rec["overdue_scores_to_backfill"], rec["steering_replayed"], rec["provider_switched"]), ("cleared", True, 5, False, False))
        # Later timebox expiry must NOT reopen a cleared incident; cycle.err quota is parsed too.
        (self.orch_dir / "p0.json").write_text(json.dumps({"updated_at": wd.format_iso_utc(self.now), "autonomy_timebox": {"approved_until": wd.format_iso_utc(self.now - timedelta(hours=1)), "state": "EXPIRED"}}))
        snap_after, _, _ = wd.run_watchdog(orch_dir=self.orch_dir, gemini_dir=self.gemini_dir, cycle_dir=cycle_dir, now=self.now, runner=runner)
        rec_after = json.loads((self.orch_dir / "cycle_quota_incident.json").read_text(encoding="utf-8"))
        self.assertTrue(snap_after["ok"] and rec_after == rec)
        err_run = cycle_dir / "4h" / "20261230T0210"; err_run.mkdir(parents=True)
        (err_run / "cycle.err").write_text(quota_line, encoding="utf-8"); (err_run / "failed").write_text("2026-12-30T02:11:00Z\n", encoding="utf-8")
        self.assertEqual(wd._inspect_cycle_run("4h", err_run, self.now)["quota"]["reset_at"], "2026-12-29T03:00:00Z")



    def test_check_orch_file_parked_skips_stale_alert(self) -> None:
        p = Path(self.tmp.name) / "p1.json"
        p.write_text(
            json.dumps(
                {
                    "updated_at": (self.now - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "parked": True,
                }
            ),
            encoding="utf-8",
        )
        alerts, age = wd.check_orch_file("p1", p, self.now)
        self.assertEqual(alerts, [])
        self.assertEqual(age, 180)

if __name__ == "__main__":
    unittest.main()
