"""Offline stdlib edge-case unit tests for scripts/mairon_forecast.py."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import mairon_forecast as mf  # noqa: E402


class ParseIsoEdgeTests(unittest.TestCase):
    def test_empty_non_string_and_invalid_values(self) -> None:
        for bad in (None, "", "   ", "not-a-date", "2026-13-45T00:00:00Z", 123):
            with self.subTest(value=bad):
                self.assertIsNone(mf._parse_iso(bad))  # type: ignore[arg-type]

    def test_naive_offset_and_z_normalization(self) -> None:
        self.assertEqual(
            mf._parse_iso("2026-12-27T10:00:00"),
            datetime(2026, 12, 27, 10, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(
            mf._parse_iso("2026-12-27T02:00:00-08:00"),
            datetime(2026, 12, 27, 10, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(
            mf._parse_iso("  2026-12-27T10:00:00Z  "),
            datetime(2026, 12, 27, 10, 0, tzinfo=timezone.utc),
        )


class DiskHeadroomEdgeTests(unittest.TestCase):
    def test_parse_df_k_structural_and_type_errors(self) -> None:
        self.assertEqual(
            mf.parse_df_k("Filesystem 1024-blocks Used Available Capacity Mounted on\n", "/tmp"),
            {"unverified": True, "error": "empty df output", "mount": "/tmp"},
        )
        self.assertEqual(
            mf.parse_df_k("header\n/dev/sda1 100 50 50\n", "/tmp"),
            {"unverified": True, "error": "malformed df output", "mount": "/tmp"},
        )
        self.assertEqual(
            mf.parse_df_k("header\n/dev/sda1 abc 50 50 50% /\n", "/"),
            {"unverified": True, "error": "non-integer df blocks", "mount": "/"},
        )

    def test_parse_df_k_five_columns_and_non_digit_pct(self) -> None:
        out = "header\n/dev/sda1 1048576 524288 524288 N/A\n"
        parsed = mf.parse_df_k(out, mount="/data")
        self.assertEqual(
            parsed,
            {
                "unverified": False,
                "mount": "/data",
                "total_gib": 1.0,
                "used_gib": 0.5,
                "free_gib": 0.5,
                "used_pct": None,
            },
        )

    def test_parse_df_k_uses_sixth_column_mount(self) -> None:
        out = "header\n/dev/sda1 2097152 1048576 1048576 50% /var\n"
        parsed = mf.parse_df_k(out, mount="/")
        self.assertFalse(parsed["unverified"])
        self.assertEqual(parsed["mount"], "/var")
        self.assertEqual(parsed["used_pct"], 50)

    def test_capture_disk_headroom_errors(self) -> None:
        def raise_timeout(cmd, **kwargs):
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=10)

        res = mf.capture_disk_headroom("/tmp", runner=raise_timeout)
        self.assertTrue(res["unverified"])
        self.assertEqual(res["mount"], "/tmp")

        def fail_with_stderr(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 1, "", "  permission denied  \n")

        self.assertEqual(
            mf.capture_disk_headroom("/root", runner=fail_with_stderr),
            {"unverified": True, "error": "permission denied", "mount": "/root"},
        )

        def fail_empty_stderr(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 2, "", "")

        self.assertEqual(
            mf.capture_disk_headroom("/", runner=fail_empty_stderr),
            {"unverified": True, "error": "exit 2", "mount": "/"},
        )


class SearchAndBacklogEdgeTests(unittest.TestCase):
    def test_search_total_count_subprocess_json_and_incomplete_edges(self) -> None:
        def raise_oserror(cmd, **kwargs):
            raise OSError("gh missing")

        self.assertEqual(
            mf._search_total_count("org:jleechanorg is:pr", raise_oserror),
            {"count": None, "incomplete": True, "error": "gh missing"},
        )

        long_err = "x" * 200
        res_err = mf._search_total_count(
            "org:jleechanorg is:pr",
            lambda cmd, **k: subprocess.CompletedProcess(cmd, 1, "", long_err),
        )
        self.assertEqual(res_err, {"count": None, "incomplete": True, "error": "x" * 160})

        res_empty_err = mf._search_total_count(
            "org:jleechanorg is:pr",
            lambda cmd, **k: subprocess.CompletedProcess(cmd, 3, "", ""),
        )
        self.assertEqual(res_empty_err, {"count": None, "incomplete": True, "error": "exit 3"})

        res_bad_json = mf._search_total_count(
            "org:jleechanorg is:pr",
            lambda cmd, **k: subprocess.CompletedProcess(cmd, 0, "{not-json", ""),
        )
        self.assertEqual(res_bad_json, {"count": None, "incomplete": True, "error": "invalid_json"})

        res_list_json = mf._search_total_count(
            "org:jleechanorg is:pr",
            lambda cmd, **k: subprocess.CompletedProcess(cmd, 0, "[]", ""),
        )
        self.assertEqual(res_list_json, {"count": None, "incomplete": True, "error": "missing_total_count"})

        res_incomplete = mf._search_total_count(
            "org:jleechanorg is:pr merged:>=2026-12-27T00:00:00Z",
            lambda cmd, **k: subprocess.CompletedProcess(
                cmd,
                0,
                json.dumps({"total_count": 7, "incomplete_results": True}),
                "",
            ),
        )
        self.assertEqual(res_incomplete, {"count": 7, "incomplete": True})

    def test_fetch_pr_backlog_counts_inconsistent_and_partial_none(self) -> None:
        empty = mf.fetch_pr_backlog_counts((), runner=lambda cmd, **k: self.fail("should not call"))
        self.assertEqual(
            empty,
            {
                "org": "jleechanorg",
                "source": "github_search_total_count",
                "unverified": False,
                "totals": {"open": 0, "ready": 0, "draft": 0},
                "repos": {},
            },
        )

        def fake_inconsistent(cmd, **k):
            q = cmd[2]
            if "-is%3Adraft" in q:
                cnt = 4
            elif "is%3Adraft" in q:
                cnt = 5
            else:
                cnt = 10
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"total_count": cnt, "incomplete_results": False}), "")

        res = mf.fetch_pr_backlog_counts(["alpha"], runner=fake_inconsistent)
        self.assertTrue(res["unverified"])
        self.assertFalse(res["repos"]["alpha"]["consistent"])
        self.assertEqual(res["totals"], {"open": 10, "ready": 4, "draft": 5})

        def fake_partial_fail(cmd, **k):
            if "is%3Adraft" in cmd[2] and "-is%3Adraft" not in cmd[2]:
                return subprocess.CompletedProcess(cmd, 1, "", "rate limit")
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"total_count": 3, "incomplete_results": False}), "")

        res_partial = mf.fetch_pr_backlog_counts(["beta"], runner=fake_partial_fail)
        self.assertTrue(res_partial["unverified"])
        self.assertFalse(res_partial["repos"]["beta"]["consistent"])
        self.assertIsNone(res_partial["repos"]["beta"]["draft"])
        self.assertEqual(res_partial["totals"], {"open": 0, "ready": 0, "draft": 0})


class RenewalAssumptionsEdgeTests(unittest.TestCase):
    def test_missing_or_non_dict_inputs(self) -> None:
        for bad in (None, [], "bad", {}, {"autonomy_timebox": "not-a-dict"}):
            with self.subTest(p0=bad):
                res = mf.extract_renewal_assumptions(bad)  # type: ignore[arg-type]
                self.assertEqual(res["state"], "MISSING")
                self.assertFalse(res["covers_full_horizon"])

    def test_inactive_states_and_expired_or_invalid_until(self) -> None:
        now = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
        for state in ("PAUSED", "expired_manual", "STOPPED_SAFE", "HALTED", "REVOKED"):
            with self.subTest(state=state):
                res = mf.extract_renewal_assumptions(
                    {"autonomy_timebox": {"state": state, "approved_until": "2026-12-28T00:00:00Z"}},
                    now=now,
                    horizon_end=datetime(2026, 12, 27, 18, 0, tzinfo=timezone.utc),
                )
                self.assertFalse(res["active"])
                self.assertFalse(res["covers_full_horizon"])

        past = mf.extract_renewal_assumptions(
            {"autonomy_timebox": {"state": "ACTIVE", "approved_until": "2026-12-27T11:59:59Z"}},
            now=now,
        )
        self.assertFalse(past["active"])
        self.assertIsNone(past["covers_full_horizon"])

        bad_until = mf.extract_renewal_assumptions(
            {"autonomy_timebox": {"approved_until": "bogus"}},
            now=now,
        )
        self.assertEqual(bad_until["state"], "UNKNOWN")
        self.assertFalse(bad_until["active"])

    def test_active_covers_horizon_exactly(self) -> None:
        now = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
        horizon = datetime(2026, 12, 28, 0, 0, tzinfo=timezone.utc)
        res = mf.extract_renewal_assumptions(
            {"autonomy_timebox": {"state": "ACTIVE", "approved_until": "2026-12-28T00:00:00Z", "renewed_at": "2026-12-27T00:00:00Z"}},
            now=now,
            horizon_end=horizon,
        )
        self.assertTrue(res["active"])
        self.assertTrue(res["covers_full_horizon"])
        self.assertEqual(res["renewed_at"], "2026-12-27T00:00:00Z")


class ForecastWindowsEdgeTests(unittest.TestCase):
    def test_windows_overlap_boundary_cases(self) -> None:
        t0 = datetime(2026, 12, 27, 0, 0, tzinfo=timezone.utc)
        t1 = datetime(2026, 12, 27, 4, 0, tzinfo=timezone.utc)
        t2 = datetime(2026, 12, 27, 8, 0, tzinfo=timezone.utc)
        self.assertFalse(mf.windows_overlap(t0, t1, t1, t2))
        self.assertTrue(mf.windows_overlap(t0, t2, t1, t2))
        self.assertTrue(mf.windows_overlap(t0, t2, datetime(2026, 12, 27, 2, 0, tzinfo=timezone.utc), t1))

    def test_empty_and_invalid_windows(self) -> None:
        empty = mf.evaluate_forecast_windows([])
        self.assertTrue(empty["sum_allowed"])
        self.assertEqual(empty["total_actual_merges"], 0)
        self.assertIsNone(empty["mean_abs_err"])
        self.assertIsNone(empty["baseline_mean_abs_err"])
        self.assertIsNone(empty["range_hit_rate"])
        self.assertEqual(empty["named_decisions"], {"count": 0, "brier": None})

        for bad_window in (
            {"id": "zero", "start": "2026-12-27T00:00:00Z", "end": "2026-12-27T00:00:00Z", "predicted_merges": 1, "actual_merges": 1},
            {"id": "rev", "start": "2026-12-27T04:00:00Z", "end": "2026-12-27T00:00:00Z", "predicted_merges": 1, "actual_merges": 1},
            {"id": "bad-iso", "start": "nope", "end": "2026-12-27T04:00:00Z", "predicted_merges": 1, "actual_merges": 1},
        ):
            with self.subTest(window=bad_window["id"]):
                with self.assertRaises(ValueError):
                    mf.evaluate_forecast_windows([bad_window])

    def test_disjoint_windows_summing_and_baseline_override(self) -> None:
        windows = [
            {
                "id": "w1",
                "start": "2026-12-27T00:00:00Z",
                "end": "2026-12-27T02:00:00Z",
                "predicted_merges": 5,
                "actual_merges": 4,
            },
            {
                "id": "w2",
                "start": "2026-12-27T02:00:00Z",
                "end": "2026-12-27T06:00:00Z",
                "predicted_merges": 10,
                "lo": 8,
                "hi": 12,
                "actual_merges": 9,
                "baseline_merges_per_hour": 1.0,
            },
        ]
        res = mf.evaluate_forecast_windows(windows, baseline_merges_per_hour=2.0)
        self.assertTrue(res["sum_allowed"])
        self.assertEqual(res["total_actual_merges"], 13)
        self.assertEqual(res["overlapping_pairs"], [])
        self.assertEqual(res["aggregate"][0]["baseline_predicted"], 4.0)
        self.assertFalse(res["aggregate"][0]["beats_baseline"])
        self.assertFalse(res["aggregate"][0]["in_range"])
        self.assertEqual(res["aggregate"][1]["baseline_predicted"], 4.0)
        self.assertTrue(res["aggregate"][1]["beats_baseline"])
        self.assertTrue(res["aggregate"][1]["in_range"])
        self.assertEqual(res["mean_abs_err"], 1.0)
        self.assertEqual(res["baseline_mean_abs_err"], 2.5)
        self.assertEqual(res["range_hit_rate"], 0.5)


class RecentRatesExtrasAndCliEdgeTests(unittest.TestCase):
    def test_fetch_recent_merge_rates_failure_and_custom_windows(self) -> None:
        now = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
        seen_cmds = []

        def fake_gh(cmd, **k):
            seen_cmds.append(cmd[2])
            if "2026-12-27T06%3A00%3A00Z" in cmd[2]:
                return subprocess.CompletedProcess(cmd, 1, "", "err")
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"total_count": 4, "incomplete_results": False}), "")

        res = mf.fetch_recent_merge_rates(org="acme", now=now, windows_hours=(2, 6), runner=fake_gh)
        self.assertTrue(res["unverified"])
        self.assertTrue(res["overlapping"])
        self.assertFalse(res["sum_allowed"])
        self.assertEqual(res["windows"]["2h"]["rate_per_hour"], 2.0)
        self.assertIsNone(res["windows"]["6h"]["merged"])
        self.assertIsNone(res["windows"]["6h"]["rate_per_hour"])
        self.assertTrue(any("2026-12-27T10%3A00%3A00Z" in q for q in seen_cmds))

    def test_collect_cycle_extras_invalid_p0_and_missing_12h(self) -> None:
        now = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as td:
            p0_bad = Path(td) / "p0.json"
            p0_bad.write_text("{corrupt", encoding="utf-8")

            def fake_runner(cmd, **k):
                if cmd[0] == "df":
                    return subprocess.CompletedProcess(cmd, 0, "hdr\n/dev/sda1 1048576 0 1048576 0% /\n", "")
                return subprocess.CompletedProcess(cmd, 1, "", "down")

            payload = mf.collect_cycle_extras(p0_bad, now=now, runner=fake_runner)
            self.assertEqual(payload["collected_at"], "2026-12-27T12:00:00Z")
            self.assertIsNone(payload["prior_window_baseline"]["rate_per_hour"])
            self.assertIsNone(payload["prior_window_baseline"]["projected_4h"])
            self.assertIsNone(payload["prior_window_baseline"]["projected_12h"])
            self.assertEqual(payload["renewal_assumptions"]["state"], "MISSING")

    def test_main_collect_writes_sorted_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "out.json"
            sample = {"b": 2, "a": 1}
            with mock.patch.object(mf, "collect_cycle_extras", return_value=sample) as m_collect:
                rc = mf.main(["collect", "--out", str(out)])
            self.assertEqual(rc, 0)
            m_collect.assert_called_once_with(None)
            self.assertEqual(out.read_text(encoding="utf-8"), json.dumps(sample, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    unittest.main()
