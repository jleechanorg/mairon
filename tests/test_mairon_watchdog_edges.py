"""Edge-case offline unit tests for scripts/mairon_watchdog.py."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import mairon_watchdog as wd


class TestTimestampAndIntHelpers(unittest.TestCase):
    def test_parse_iso_utc_edge_cases(self) -> None:
        self.assertIsNone(wd.parse_iso_utc(None))
        self.assertIsNone(wd.parse_iso_utc(123))
        self.assertIsNone(wd.parse_iso_utc(""))
        self.assertIsNone(wd.parse_iso_utc("   \t  "))
        self.assertIsNone(wd.parse_iso_utc("not-a-timestamp"))

        naive = wd.parse_iso_utc("2026-12-27T10:30:00")
        self.assertEqual(naive, datetime(2026, 12, 27, 10, 30, 0, tzinfo=timezone.utc))

        zulu = wd.parse_iso_utc("  2026-12-27T10:30:00Z ")
        self.assertEqual(zulu, datetime(2026, 12, 27, 10, 30, 0, tzinfo=timezone.utc))

        offset = wd.parse_iso_utc("2026-12-27T02:30:00-08:00")
        self.assertEqual(offset, datetime(2026, 12, 27, 10, 30, 0, tzinfo=timezone.utc))

    def test_format_iso_utc_converts_offset_to_z(self) -> None:
        pst = timezone(timedelta(hours=-8))
        dt = datetime(2026, 12, 27, 4, 15, 5, tzinfo=pst)
        self.assertEqual(wd.format_iso_utc(dt), "2026-12-27T12:15:05Z")

    def test_as_non_bool_int_rejects_booleans_and_non_ints(self) -> None:
        self.assertIsNone(wd._as_non_bool_int(True))
        self.assertIsNone(wd._as_non_bool_int(False))
        self.assertIsNone(wd._as_non_bool_int(1.0))
        self.assertIsNone(wd._as_non_bool_int("5"))
        self.assertIsNone(wd._as_non_bool_int(None))
        self.assertEqual(wd._as_non_bool_int(0), 0)
        self.assertEqual(wd._as_non_bool_int(42), 42)


class TestReceiptsPathAndConfigEdges(unittest.TestCase):
    def test_resolve_receipts_path_precedence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            gdir = Path(tmp) / "gemini"
            explicit = Path(tmp) / "explicit.jsonl"
            env_override = Path(tmp) / "env.jsonl"

            env_name = wd.ENV_GEMINI_RECEIPTS_PATHS[0]
            with patch.dict(os.environ, {env_name: str(env_override)}, clear=False):
                self.assertEqual(wd.resolve_receipts_path(gdir, explicit), explicit)
                self.assertEqual(wd.resolve_receipts_path(gdir, None), env_override)

            clean_env = {k: "" for k in wd.ENV_GEMINI_RECEIPTS_PATHS}
            with patch.dict(os.environ, clean_env, clear=False):
                self.assertEqual(wd.resolve_receipts_path(gdir, None), gdir / "receipts.jsonl")

    def test_check_gemini_config_invalid_and_missing_fields(self) -> None:
        now = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "config.json"
            self.assertEqual(wd.check_gemini_config(p, now), (["gemini_config_missing"], None))

            p.write_text("{bad json", encoding="utf-8")
            self.assertEqual(wd.check_gemini_config(p, now), (["gemini_config_invalid"], None))

            p.write_text("[]", encoding="utf-8")
            self.assertEqual(wd.check_gemini_config(p, now), (["gemini_config_invalid"], None))

            p.write_text("{}", encoding="utf-8")
            self.assertEqual(
                wd.check_gemini_config(p, now), (["gemini_approved_until_missing"], None)
            )


class TestQuotaAndCycleHelpers(unittest.TestCase):
    def test_parse_reset_time_handles_invalid_and_year_rollover(self) -> None:
        ref = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
        self.assertIsNone(wd._parse_reset_time("not a date", ref))
        self.assertIsNone(wd._parse_reset_time("Jan 2 at 3:00pm (Invalid/Zone)", ref))
        self.assertIsNone(wd._parse_reset_time("Feb 30 at 3:00pm (UTC)", ref))

        rolled = wd._parse_reset_time("Jan 2 at 12:00am (UTC)", ref)
        self.assertEqual(rolled, "2027-01-02T00:00:00Z")

        noon = wd._parse_reset_time("Dec 31 at 12:30pm (UTC)", ref)
        self.assertEqual(noon, "2026-12-31T12:30:00Z")

    def test_parse_quota_error_returns_none_without_match(self) -> None:
        self.assertIsNone(wd.parse_quota_error(""))
        self.assertIsNone(wd.parse_quota_error("all checks green, no error here"))

    def test_read_cycle_time_supports_iso_and_date_formats(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            self.assertIsNone(wd._read_cycle_time(run_dir, "missing.txt"))

            (run_dir / "blank.txt").write_text("   \n", encoding="utf-8")
            self.assertIsNone(wd._read_cycle_time(run_dir, "blank.txt"))

            (run_dir / "iso.txt").write_text("2026-12-27T11:00:00Z\n", encoding="utf-8")
            self.assertEqual(
                wd._read_cycle_time(run_dir, "iso.txt"),
                datetime(2026, 12, 27, 11, 0, tzinfo=timezone.utc),
            )

            (run_dir / "ctime.txt").write_text("Sun Dec 27 11:05:00 UTC 2026\n", encoding="utf-8")
            self.assertEqual(
                wd._read_cycle_time(run_dir, "ctime.txt"),
                datetime(2026, 12, 27, 11, 5, tzinfo=timezone.utc),
            )

            (run_dir / "bad.txt").write_text("totally invalid\n", encoding="utf-8")
            self.assertIsNone(wd._read_cycle_time(run_dir, "bad.txt"))

    def test_autonomy_authorized_edge_cases(self) -> None:
        now = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
        self.assertFalse(wd._autonomy_authorized(None, now))
        with tempfile.TemporaryDirectory() as tmp:
            orch = Path(tmp)
            self.assertFalse(wd._autonomy_authorized(orch, now))

            p0 = orch / "p0.json"
            p0.write_text("{corrupt", encoding="utf-8")
            self.assertFalse(wd._autonomy_authorized(orch, now))

            p0.write_text(
                json.dumps({"autonomy_timebox": {"state": "PAUSED_USER", "approved_until": "2026-12-28T00:00:00Z"}}),
                encoding="utf-8",
            )
            self.assertFalse(wd._autonomy_authorized(orch, now))

            p0.write_text(
                json.dumps({"autonomy_timebox": {"state": "ACTIVE", "approved_until": "2026-12-28T00:00:00"}}),
                encoding="utf-8",
            )
            self.assertFalse(wd._autonomy_authorized(orch, now))

            p0.write_text(
                json.dumps({"autonomy_timebox": {"state": "ACTIVE", "approved_until": "2026-12-26T00:00:00Z"}}),
                encoding="utf-8",
            )
            self.assertFalse(wd._autonomy_authorized(orch, now))

            p0.write_text(
                json.dumps({"autonomy_timebox": {"state": "ACTIVE", "approved_until": "2026-12-28T00:00:00Z"}}),
                encoding="utf-8",
            )
            self.assertTrue(wd._autonomy_authorized(orch, now))


class TestOrchTailscaleLaunchdEdges(unittest.TestCase):
    def test_check_orch_file_missing_invalid_mtime_fallback_and_stale(self) -> None:
        now = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "state.json"
            self.assertEqual(wd.check_orch_file("p0", p, now), (["orch_missing:p0"], None))

            p.write_text("[]", encoding="utf-8")
            self.assertEqual(wd.check_orch_file("p0", p, now), (["orch_invalid:p0"], None))

            p.write_text(json.dumps({"updated_at": "bad"}), encoding="utf-8")
            self.assertEqual(wd.check_orch_file("p0", p, now), (["orch_invalid:p0"], None))

            p.write_text(json.dumps({"other": 1}), encoding="utf-8")
            fresh_ts = (now - timedelta(minutes=5)).timestamp()
            os.utime(p, (fresh_ts, fresh_ts))
            self.assertEqual(wd.check_orch_file("p0", p, now, max_age_minutes=30), ([], 5))

            stale_ts = (now - timedelta(minutes=45)).timestamp()
            os.utime(p, (stale_ts, stale_ts))
            self.assertEqual(
                wd.check_orch_file("p0", p, now, max_age_minutes=30),
                (["orch_stale:p0"], 45),
            )

    def test_check_tailscale_invalid_json_and_degraded_states(self) -> None:
        bad_json = lambda *a, **kw: subprocess.CompletedProcess(a[0], 0, stdout="{nope", stderr="")
        self.assertEqual(wd.check_tailscale(runner=bad_json), (["tailscale_unavailable"], "invalid_json"))

        non_dict = lambda *a, **kw: subprocess.CompletedProcess(a[0], 0, stdout="[]", stderr="")
        self.assertEqual(wd.check_tailscale(runner=non_dict), (["tailscale_unavailable"], "invalid_json"))

        degraded_payload = json.dumps(
            {"BackendState": "Needs Login", "Self": {"Online": False}, "Health": ["warning"]}
        )
        degraded = lambda *a, **kw: subprocess.CompletedProcess(
            a[0], 0, stdout=degraded_payload, stderr=""
        )
        alerts, state = wd.check_tailscale(runner=degraded)
        self.assertEqual(state, "degraded")
        self.assertEqual(
            alerts,
            ["tailscale_state:needs_login", "tailscale_self_offline", "tailscale_health_warnings"],
        )

    def test_check_launchd_nonzero_exit_and_double_timeout(self) -> None:
        labels = ["com.example.alpha", "com.example.beta"]
        err_runner = lambda *a, **kw: subprocess.CompletedProcess(a[0], 1, stdout="", stderr="err")
        self.assertEqual(
            wd.check_launchd(labels, runner=err_runner),
            (["launchd_unavailable"], {"alpha": "error", "beta": "error"}),
        )

        def timeout_runner(*a, **kw):
            raise subprocess.TimeoutExpired(a[0], timeout=kw.get("timeout", 5))

        self.assertEqual(
            wd.check_launchd(labels, runner=timeout_runner),
            (["launchd_unavailable"], {"alpha": "unavailable", "beta": "unavailable"}),
        )

        mixed_out = "-\t2\tcom.example.alpha\n1234\t0\tcom.example.beta\nmalformed\n"
        mixed_runner = lambda *a, **kw: subprocess.CompletedProcess(a[0], 0, stdout=mixed_out, stderr="")
        alerts, statuses = wd.check_launchd(labels, runner=mixed_runner)
        self.assertEqual(alerts, ["launchd_exit_nonzero:com.example.alpha"])
        self.assertEqual(statuses, {"alpha": "exit_nonzero", "beta": "ok"})


class TestSnapshotAndNotificationEdges(unittest.TestCase):
    def test_compute_fingerprint_is_order_and_duplicate_invariant(self) -> None:
        self.assertEqual(
            wd.compute_fingerprint(["b", "a", "a"]),
            wd.compute_fingerprint(["a", "b"]),
        )
        self.assertNotEqual(wd.compute_fingerprint([]), wd.compute_fingerprint(["a"]))

    def test_encode_snapshot_truncates_oversized_alerts_under_1kb(self) -> None:
        snap = {
            "checked_at": "2026-12-27T12:00:00Z",
            "ok": False,
            "fingerprint": "a" * 64,
            "alerts": [f"very_long_alert_code_{i:03d}_padding_text" for i in range(40)],
            "extra": "x" * 600,
        }
        payload = wd.encode_snapshot(snap)
        self.assertLess(len(payload), wd.MAX_SNAPSHOT_BYTES)
        decoded = json.loads(payload.decode("utf-8"))
        self.assertTrue(decoded.get("truncated"))
        self.assertEqual(decoded["fingerprint"], "a" * 64)

    def test_load_previous_fingerprint_edge_cases(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "snap.json"
            self.assertIsNone(wd.load_previous_fingerprint(p))

            p.write_text("{bad", encoding="utf-8")
            self.assertIsNone(wd.load_previous_fingerprint(p))

            p.write_text("[]", encoding="utf-8")
            self.assertIsNone(wd.load_previous_fingerprint(p))

            p.write_text(json.dumps({"fingerprint": ""}), encoding="utf-8")
            self.assertIsNone(wd.load_previous_fingerprint(p))

            p.write_text(json.dumps({"fingerprint": 12345}), encoding="utf-8")
            self.assertIsNone(wd.load_previous_fingerprint(p))

            p.write_text(json.dumps({"fingerprint": "abc123"}), encoding="utf-8")
            self.assertEqual(wd.load_previous_fingerprint(p), "abc123")

    def test_format_nudger_message_and_notify_cmux_counts_failures(self) -> None:
        snap = {
            "fingerprint": "0123456789abcdef",
            "alerts": ["a", "b"],
        }
        msg_alert = wd.format_nudger_message(snap, Path("/tmp/s.json"), recovered=False)
        self.assertIn("ALERT (fp=0123456789ab)", msg_alert)
        self.assertIn("a,b", msg_alert)

        msg_rec = wd.format_nudger_message(snap, Path("/tmp/s.json"), recovered=True)
        self.assertIn("RECOVERED (fp=0123456789ab)", msg_rec)

        calls = iter(
            [
                subprocess.CompletedProcess(["cmux"], 0, "", ""),
                subprocess.CompletedProcess(["cmux"], 1, "", "fail"),
                FileNotFoundError("cmux"),
            ]
        )

        def fake_runner(*a, **kw):
            item = next(calls)
            if isinstance(item, Exception):
                raise item
            return item

        failures = wd.notify_cmux(["t1", "t2", "t3"], "hello", runner=fake_runner)
        self.assertEqual(failures, 2)


if __name__ == "__main__":
    unittest.main()
