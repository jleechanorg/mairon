"""Unit and replay tests for bd-kzjr cycle inputs, surfaces --all, and forecast scoring."""
import importlib.util, json, subprocess, sys, tempfile, unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import mairon_forecast as mf  # noqa: E402

_spec = importlib.util.spec_from_file_location("babysit_surfaces", ROOT / ".claude/skills/mairon-babysit/surfaces.py")
surfaces = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(surfaces)


class ForecastInputsTests(unittest.TestCase):
    def test_surfaces_all_captures_past_p1_marker(self):
        ws = [{"index": i, "ref": f"workspace:{i}", "title": "------ P1" if i == 8 else f"ws{i}"} for i in range(15)]
        tree = {"windows": [{"workspaces": [{"ref": f"workspace:{i}", "panes": [{"surfaces": [{"ref": f"s:{i}:{j}", "type": "terminal"} for j in range(5)]}]} for i in range(15)]}]}
        # Also include one extra workspace only in tree to prove no silent drops
        tree["windows"][0]["workspaces"].append({"ref": "workspace:extra", "panes": [{"surfaces": [{"ref": "s:ex:0", "type": "terminal"}]}]})
        with mock.patch.object(surfaces, "command", side_effect=[json.dumps({"workspaces": ws}), json.dumps(tree), json.dumps({"workspaces": ws}), json.dumps(tree)]):
            _, _, inc_def, _, surf_def, _ = surfaces.inventory(include_all=False)
            _, total_all, inc_all, _, surf_all, _ = surfaces.inventory(include_all=True)
        self.assertEqual((inc_def, len(surf_def)), (8, 40))
        self.assertEqual((total_all, inc_all, len(surf_all)), (16, 16, 76))
        self.assertGreater(len(surf_all), 22)

    def test_disk_headroom_backlog_and_renewal_assumptions(self):
        df = "Filesystem 1024-blocks Used Available Capacity Mounted on\n/dev/disk3s5 971350180 800000000 71303168 92% /\n"
        df_cmds = []
        self.assertEqual(mf.capture_disk_headroom("/", runner=lambda cmd, **k: (df_cmds.append(cmd), subprocess.CompletedProcess(cmd, 0, df, ""))[1])["free_gib"], 68.0)
        self.assertEqual(df_cmds, [["df", "-Pk", "/"]])
        def fake_gh(cmd, **k):
            q = cmd[2]
            cnt = 12 if "merged%3A" in q else (43 if "-is%3Adraft" in q else (259 if "is%3Adraft" in q else 302))
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"total_count": cnt, "incomplete_results": False}), "")
        backlog = mf.fetch_pr_backlog_counts(["worldarchitect.ai"], runner=fake_gh)
        rates = mf.fetch_recent_merge_rates(runner=fake_gh)
        self.assertEqual((backlog["unverified"], backlog["totals"], rates["sum_allowed"], rates["windows"]["12h"]["rate_per_hour"]), (False, {"open": 302, "ready": 43, "draft": 259}, False, 1.0))
        ra = mf.extract_renewal_assumptions({"autonomy_timebox": {"approved_until": "2026-12-26T07:58:29Z", "state": "ACTIVE"}}, now=datetime(2026, 12, 26, 4, 0, tzinfo=timezone.utc), horizon_end=datetime(2026, 12, 26, 16, 10, tzinfo=timezone.utc))
        self.assertEqual((ra["covers_full_horizon"], sorted(ra["scenarios"]), type(mf.extract_renewal_assumptions(None)["scenarios"]), sorted(mf.extract_renewal_assumptions(None)["scenarios"])), (False, ["no_renewal", "renewed"], dict, ["no_renewal", "renewed"]))

    def test_replay_four_overlapping_forecast_windows_without_summing(self):
        windows = [
            {"id": "4h-1410", "start": "2026-12-25T22:30:00Z", "end": "2026-12-26T02:30:00Z", "predicted_merges": 10, "lo": 5, "hi": 20, "actual_merges": 24, "named": [{"p": 0.9, "actual": True}, {"p": 0.1, "actual": False}]},
            {"id": "12h-0721", "start": "2026-12-25T15:30:00Z", "end": "2026-12-26T03:30:00Z", "predicted_merges": 10, "lo": 2, "hi": 30, "actual_merges": 60, "named": [{"p": 0.15, "actual": True}]},
            {"id": "4h-1810", "start": "2026-12-26T02:30:00Z", "end": "2026-12-26T06:30:00Z", "predicted_merges": 9, "lo": 5, "hi": 18, "actual_merges": 16},
            {"id": "12h-1921", "start": "2026-12-26T04:10:00Z", "end": "2026-12-26T16:10:00Z", "predicted_merges": 11, "lo": 4, "hi": 30, "actual_merges": 17},
        ]
        res = mf.evaluate_forecast_windows(windows)
        self.assertFalse(res["sum_allowed"])
        self.assertIsNone(res["total_actual_merges"])
        self.assertIn(("4h-1410", "12h-0721"), res["overlapping_pairs"])
        self.assertEqual([r["delta"] for r in res["aggregate"]], [14, 50, 7, 6])
        self.assertEqual([r["in_range"] for r in res["aggregate"]], [False, False, True, True])
        self.assertIsNotNone(res["aggregate"][1]["baseline_predicted"])
        self.assertEqual(res["named_decisions"]["count"], 3)
        self.assertAlmostEqual(res["named_decisions"]["brier"], round((0.01 + 0.01 + 0.7225) / 3, 4))


class ForecastEdgeCasesTests(unittest.TestCase):
    def test_parse_df_k_error_and_fallback_cases(self):
        self.assertTrue(mf.parse_df_k("header only")["unverified"])
        self.assertTrue(mf.parse_df_k("hdr\ntoo few cols")["unverified"])
        self.assertTrue(mf.parse_df_k("hdr\n/dev/x bad used avail 50% /")["unverified"])
        parsed = mf.parse_df_k("hdr\n/dev/x 2097152 1048576 1048576 n/a", mount="/tmp")
        self.assertFalse(parsed["unverified"])
        self.assertEqual((parsed["mount"], parsed["total_gib"], parsed["used_pct"]), ("/tmp", 2.0, None))

    def test_capture_disk_headroom_errors(self):
        def boom(cmd, **k):
            raise subprocess.TimeoutExpired(cmd, 10)
        res_exc = mf.capture_disk_headroom("/data", runner=boom)
        self.assertTrue(res_exc["unverified"])
        self.assertEqual(res_exc["mount"], "/data")
        res_rc = mf.capture_disk_headroom("/data", runner=lambda cmd, **k: subprocess.CompletedProcess(cmd, 1, "", "permission denied"))
        self.assertTrue(res_rc["unverified"])
        self.assertEqual(res_rc["error"], "permission denied")

    def test_search_total_count_error_paths(self):
        def boom(cmd, **k):
            raise OSError("gh missing")
        self.assertTrue(mf._search_total_count("is:pr", boom)["incomplete"])
        self.assertEqual(mf._search_total_count("is:pr", lambda cmd, **k: subprocess.CompletedProcess(cmd, 1, "", "rate limited"))["error"], "rate limited")
        self.assertEqual(mf._search_total_count("is:pr", lambda cmd, **k: subprocess.CompletedProcess(cmd, 0, "{bad", ""))["error"], "invalid_json")
        self.assertEqual(mf._search_total_count("is:pr", lambda cmd, **k: subprocess.CompletedProcess(cmd, 0, json.dumps({"items": []}), ""))["error"], "missing_total_count")
        ok = mf._search_total_count("is:pr", lambda cmd, **k: subprocess.CompletedProcess(cmd, 0, json.dumps({"total_count": 7, "incomplete_results": True}), ""))
        self.assertEqual(ok, {"count": 7, "incomplete": True})

    def test_fetch_pr_backlog_counts_inconsistent_and_incomplete(self):
        def fake_gh(cmd, **k):
            q = cmd[2]
            if "-is%3Adraft" in q:
                cnt, inc = 5, False
            elif "is%3Adraft" in q:
                cnt, inc = 4, True
            else:
                cnt, inc = 10, False
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"total_count": cnt, "incomplete_results": inc}), "")
        res = mf.fetch_pr_backlog_counts(["mairon"], runner=fake_gh)
        self.assertTrue(res["unverified"])
        self.assertFalse(res["repos"]["mairon"]["consistent"])
        self.assertTrue(res["repos"]["mairon"]["incomplete"])

    def test_extract_renewal_assumptions_states_and_horizon(self):
        now = datetime(2026, 12, 26, 4, 0, tzinfo=timezone.utc)
        end = datetime(2026, 12, 26, 8, 0, tzinfo=timezone.utc)
        active = mf.extract_renewal_assumptions({"autonomy_timebox": {"approved_until": "2026-12-26T10:00:00Z", "state": "ACTIVE", "renewed_at": "2026-12-26T03:00:00Z"}}, now=now, horizon_end=end)
        self.assertTrue(active["active"])
        self.assertTrue(active["covers_full_horizon"])
        paused = mf.extract_renewal_assumptions({"autonomy_timebox": {"approved_until": "2026-12-26T10:00:00Z", "state": "PAUSED_BY_USER"}}, now=now)
        self.assertFalse(paused["active"])
        self.assertIsNone(paused["covers_full_horizon"])
        bad_ts = mf.extract_renewal_assumptions({"autonomy_timebox": {"approved_until": "not-a-date", "state": "ACTIVE"}}, now=now)
        self.assertFalse(bad_ts["active"])

    def test_windows_overlap_boundaries(self):
        t0 = datetime(2026, 12, 26, 0, 0, tzinfo=timezone.utc)
        t1 = datetime(2026, 12, 26, 2, 0, tzinfo=timezone.utc)
        t2 = datetime(2026, 12, 26, 4, 0, tzinfo=timezone.utc)
        self.assertFalse(mf.windows_overlap(t0, t1, t1, t2))
        self.assertTrue(mf.windows_overlap(t0, t2, t1, t2))

    def test_evaluate_forecast_windows_non_overlapping_baseline_and_invalid(self):
        with self.assertRaises(ValueError):
            mf.evaluate_forecast_windows([{"id": "bad", "start": "2026-12-26T04:00:00Z", "end": "2026-12-26T02:00:00Z", "predicted_merges": 1, "actual_merges": 1}])
        empty = mf.evaluate_forecast_windows([])
        self.assertTrue(empty["sum_allowed"])
        self.assertEqual((empty["total_actual_merges"], empty["mean_abs_err"], empty["named_decisions"]["brier"]), (0, None, None))
        windows = [
            {"id": "w1", "start": "2026-12-26T00:00:00Z", "end": "2026-12-26T02:00:00Z", "predicted_merges": 5, "actual_merges": 4},
            {"id": "w2", "start": "2026-12-26T02:00:00Z", "end": "2026-12-26T06:00:00Z", "predicted_merges": 10, "actual_merges": 10},
        ]
        res = mf.evaluate_forecast_windows(windows, baseline_merges_per_hour=1.0)
        self.assertTrue(res["sum_allowed"])
        self.assertEqual(res["total_actual_merges"], 14)
        self.assertEqual(res["overlapping_pairs"], [])
        self.assertTrue(all(r["beats_baseline"] for r in res["aggregate"]))
        self.assertEqual(res["range_hit_rate"], 0.5)

    def test_fetch_recent_merge_rates_unverified_on_error(self):
        res = mf.fetch_recent_merge_rates(windows_hours=(4, 12), runner=lambda cmd, **k: subprocess.CompletedProcess(cmd, 1, "", "boom"))
        self.assertTrue(res["unverified"])
        self.assertIsNone(res["windows"]["4h"]["merged"])
        self.assertIsNone(res["windows"]["12h"]["rate_per_hour"])

    def test_collect_cycle_extras_p0_and_baseline(self):
        now = datetime(2026, 12, 26, 4, 0, tzinfo=timezone.utc)
        def fake_runner(cmd, **k):
            if cmd[0] == "df":
                return subprocess.CompletedProcess(cmd, 0, "hdr\n/dev/x 1048576 524288 524288 50% /\n", "")
            cnt = 24 if "merged%3A" in cmd[2] else 2
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"total_count": cnt, "incomplete_results": False}), "")
        with tempfile.TemporaryDirectory() as td:
            p0 = Path(td) / "p0.json"
            p0.write_text(json.dumps({"autonomy_timebox": {"approved_until": "2026-12-26T10:00:00Z", "state": "ACTIVE"}}), encoding="utf-8")
            out = mf.collect_cycle_extras(p0, now=now, runner=fake_runner)
            self.assertEqual(out["prior_window_baseline"], {"basis": "recent_12h_rate", "rate_per_hour": 2.0, "projected_4h": 8.0, "projected_12h": 24.0})
            self.assertTrue(out["renewal_assumptions"]["active"])
            p0.write_text("{invalid", encoding="utf-8")
            bad_out = mf.collect_cycle_extras(p0, now=now, runner=fake_runner)
            self.assertEqual(bad_out["renewal_assumptions"]["state"], "MISSING")

    def test_main_collect_writes_sorted_json(self):
        with tempfile.TemporaryDirectory() as td:
            out_path = Path(td) / "extras.json"
            with mock.patch.object(mf, "collect_cycle_extras", return_value={"b": 2, "a": 1}) as m_collect:
                rc = mf.main(["collect", "--out", str(out_path)])
            self.assertEqual(rc, 0)
            m_collect.assert_called_once_with(None)
            self.assertEqual(out_path.read_text(encoding="utf-8"), '{\n  "a": 1,\n  "b": 2\n}\n')


if __name__ == "__main__":
    unittest.main()
