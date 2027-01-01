"""Unit and replay tests for bd-kzjr cycle inputs, surfaces --all, and forecast scoring."""
import importlib.util, json, subprocess, sys, unittest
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

    def test_collect_disk_headroom_uses_data_on_darwin_and_root_on_linux(self):
        data_mount = "/System/Volumes/Data"
        for platform, target, pct in (("darwin", data_mount, 95), ("linux", "/", 29)):
            for outcome in ("ok", "missing", "wrong_mount", "missing_mount_field"):
                with self.subTest(platform=platform, outcome=outcome):
                    disk_calls = []

                    def runner(cmd, **kwargs):
                        if cmd[0] == "gh":
                            return subprocess.CompletedProcess(cmd, 0, '{"total_count":0,"incomplete_results":false}', "")
                        disk_calls.append(cmd)
                        mount = cmd[-1]
                        if outcome == "missing":
                            return subprocess.CompletedProcess(cmd, 1, "", "volume unavailable")
                        if outcome == "wrong_mount":
                            mount = "/" if mount == data_mount else data_mount
                        elif outcome == "missing_mount_field":
                            mount = ""
                        used = 950 if mount == data_mount else 290
                        df = ("Filesystem 1024-blocks Used Available Capacity Mounted on\n"
                              f"/dev/test 1000 {used} {1000-used} {used//10}% {mount}\n")
                        return subprocess.CompletedProcess(cmd, 0, df, "")

                    with mock.patch.object(sys, "platform", platform):
                        disk = mf.collect_cycle_extras(runner=runner)["disk"]
                    self.assertEqual(disk_calls, [["df", "-Pk", target]])
                    self.assertEqual(disk["mount"], target)
                    self.assertEqual(disk["unverified"], outcome != "ok")
                    self.assertEqual(disk.get("used_pct"), pct if outcome == "ok" else None)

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

    def test_search_total_count_rejects_bool_and_negative_values(self):
        for bad in (True, False, -1, 1.5, "3", None):
            with self.subTest(total_count=bad):
                res = mf._search_total_count(
                    "org:jleechanorg is:pr",
                    lambda cmd, val=bad, **k: subprocess.CompletedProcess(cmd, 0, json.dumps({"total_count": val, "incomplete_results": False}), ""),
                )
                self.assertEqual(res, {"count": None, "incomplete": True, "error": "missing_total_count"})
        ok = mf._search_total_count(
            "org:jleechanorg is:pr",
            lambda cmd, **k: subprocess.CompletedProcess(cmd, 0, json.dumps({"total_count": 0, "incomplete_results": False}), ""),
        )
        self.assertEqual(ok, {"count": 0, "incomplete": False})

    def test_parse_df_k_rejects_non_string_and_negative_blocks(self):
        for bad in (None, 123, ["df"]):
            with self.subTest(output=bad):
                res = mf.parse_df_k(bad, mount="/")
                self.assertEqual(res, {"unverified": True, "error": "empty df output", "mount": "/"})
        for row in (
            "/dev/disk3s5 -1 100 50 50% /",
            "/dev/disk3s5 100 -1 50 50% /",
            "/dev/disk3s5 100 50 -1 50% /",
        ):
            with self.subTest(row=row):
                df = f"Filesystem 1024-blocks Used Available Capacity Mounted on\n{row}\n"
                res = mf.parse_df_k(df, mount="/")
                self.assertEqual(res, {"unverified": True, "error": "negative df blocks", "mount": "/"})

if __name__ == "__main__":
    unittest.main()
