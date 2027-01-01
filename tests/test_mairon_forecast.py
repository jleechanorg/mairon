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

    def test_current_main_ci_inputs_report_verified_failures_and_distinguish_unknown(self):
        head = "a" * 40
        old_head = "b" * 40
        def run(repo, workflow=10, number=20, attempt=1, status="completed", conclusion="failure", **changes):
            return dict(id=number * 10 + workflow, workflow_id=workflow, name="Shared name",
                        run_number=number, run_attempt=attempt, head_sha=head, head_branch="main",
                        head_repository={"full_name": f"jleechanorg/{repo}"}, event="push",
                        status=status, conclusion=conclusion, **changes)

        repos = ("red", "rerun", "pending", "empty", "partial", "auth", "timeout", "stale",
                 "moving", "pr_only", "not_success", "mixed", "foreign", "bad_ref", "ambiguous",
                 "bad_state", "partial_flag", "chained_failure", "dispatch_success", "mixed_scope",
                 "direct_failure_with_indirect", "scheduled", "manual")
        rows = {
            "red": [run("red", workflow=10), run("red", workflow=11, conclusion="success")],
            "rerun": [run("rerun", attempt=1), run("rerun", attempt=2, conclusion="success")],
            "pending": [run("pending", attempt=1), run("pending", attempt=2, status="queued", conclusion=None)],
            "empty": [],
            "partial": [run("partial")],
            "stale": [{**run("stale"), "head_sha": old_head}],
            "moving": [run("moving")],
            "pr_only": [{**run("pr_only"), "event": "pull_request"}],
            "not_success": [run("not_success", conclusion="cancelled")],
            "foreign": [{**run("foreign"), "head_repository": {"full_name": "another/repo"}}],
            "ambiguous": [run("ambiguous"), run("ambiguous", conclusion="success")],
            "bad_state": [run("bad_state", status="completed", conclusion=None)],
            "partial_flag": [run("partial_flag")],
            "chained_failure": [{**run("chained_failure"), "event": "workflow_run", "name": "Test Infra Retry"}],
            "dispatch_success": [{**run("dispatch_success", conclusion="success"), "event": "repository_dispatch"}],
            "mixed_scope": [run("mixed_scope", number=19, conclusion="success"),
                            {**run("mixed_scope", number=20), "event": "workflow_run"}],
            "direct_failure_with_indirect": [run("direct_failure_with_indirect", number=19),
                            {**run("direct_failure_with_indirect", number=20, conclusion="success"), "event": "repository_dispatch"}],
            "scheduled": [{**run("scheduled"), "event": "schedule"}],
            "manual": [{**run("manual", conclusion="success"), "event": "workflow_dispatch"}],
            "mixed": [run("mixed", workflow=10, number=19, attempt=8), run("mixed", workflow=10, number=20, conclusion="success"),
                      run("mixed", workflow=11, number=21, conclusion="timed_out"),
                      run("mixed", workflow=12, number=22, status="in_progress", conclusion=None)],
        }
        calls = []
        refs = {}
        def runner(cmd, **kwargs):
            calls.append(cmd)
            assert cmd[:2] == ["gh", "api"]
            path = cmd[2]
            repo = path.split("/")[2]
            if path.endswith("/git/ref/heads/main"):
                refs[repo] = refs.get(repo, 0) + 1
                sha = old_head if repo == "moving" and refs[repo] == 2 else head
                obj = {"sha": sha, "type": "commit" if repo != "bad_ref" else "blob"}
                return subprocess.CompletedProcess(cmd, 0, json.dumps({"ref": "refs/heads/main", "object": obj}), "")
            self.assertEqual(path, f"repos/jleechanorg/{repo}/actions/runs?branch=main&head_sha={head}&per_page=100")
            if repo == "auth":
                return subprocess.CompletedProcess(cmd, 1, "", "fake credential error")
            if repo == "timeout":
                raise subprocess.TimeoutExpired(cmd, 20)
            payload = {"total_count": len(rows[repo]) + (repo == "partial"), "workflow_runs": rows[repo]}
            if repo == "partial_flag":
                payload["incomplete_results"] = True
            return subprocess.CompletedProcess(cmd, 0, json.dumps(payload), "")
        result = mf.fetch_current_main_ci(repos, runner=runner)
        self.assertEqual(result["failing_repos"], ["red", "mixed", "direct_failure_with_indirect", "scheduled"])
        by_repo = result["repos"]
        self.assertEqual([x["workflow_id"] for x in by_repo["red"]["failures"]], [10])
        self.assertEqual([x["workflow_id"] for x in by_repo["mixed"]["failures"]], [11])
        self.assertEqual(by_repo["rerun"]["status"], "observed_success")
        self.assertEqual(by_repo["pending"]["status"], "pending")
        self.assertEqual(by_repo["not_success"]["status"], "completed_non_success")
        self.assertEqual(by_repo["empty"]["status"], "no_runs")
        self.assertEqual(by_repo["pr_only"]["status"], "no_runs")
        self.assertEqual(by_repo["manual"]["status"], "observed_success")
        for repo in ("chained_failure", "dispatch_success", "mixed_scope", "direct_failure_with_indirect"):
            self.assertTrue(by_repo[repo]["unverified"], repo)
            self.assertEqual(by_repo[repo]["indirect_unverified_count"], 1, repo)
        for repo in ("chained_failure", "dispatch_success", "mixed_scope"):
            self.assertEqual(by_repo[repo]["status"], "unverified", repo)
            self.assertEqual(by_repo[repo]["failures"], [], repo)
        self.assertEqual(by_repo["mixed_scope"]["latest"][0]["event"], "push")
        self.assertEqual(by_repo["direct_failure_with_indirect"]["failures"][0]["event"], "push")
        for repo in ("empty", "partial", "auth", "timeout", "stale", "moving", "pr_only",
                     "foreign", "bad_ref", "ambiguous", "bad_state", "partial_flag"):
            self.assertTrue(by_repo[repo]["unverified"], repo)
            self.assertEqual(by_repo[repo]["failures"], [], repo)
        self.assertTrue(result["unverified"])
        self.assertTrue(all(not any("fake credential" in str(v) for v in data.values()) for data in by_repo.values()))
        self.assertEqual(sum("/actions/runs?" in cmd[2] for cmd in calls), len(repos) - 1)

    def test_cycle_extras_include_current_main_ci_for_default_repos(self):
        head = "a" * 40
        df = "Filesystem 1024-blocks Used Available Capacity Mounted on\n/dev/test 1000 290 710 29% /\n"
        def runner(cmd, **kwargs):
            if cmd[0] == "df":
                return subprocess.CompletedProcess(cmd, 0, df, "")
            path = cmd[2]
            if path.endswith("/git/ref/heads/main"):
                payload = {"ref": "refs/heads/main", "object": {"sha": head, "type": "commit"}}
            elif "/actions/runs?" in path:
                repo = path.split("/")[2]
                payload = {"total_count": 1, "workflow_runs": [{
                    "id": 1, "workflow_id": 1, "run_number": 1, "run_attempt": 1, "name": "Main CI",
                    "head_sha": head, "head_branch": "main", "head_repository": {"full_name": f"jleechanorg/{repo}"},
                    "event": "push", "status": "completed", "conclusion": "failure" if repo == "worldai_2d" else "success"}]}
            else:
                payload = {"total_count": 0, "incomplete_results": False}
            return subprocess.CompletedProcess(cmd, 0, json.dumps(payload), "")
        with mock.patch.object(sys, "platform", "linux"):
            result = mf.collect_cycle_extras(runner=runner)
        self.assertEqual(result["main_ci"]["failing_repos"], ["worldai_2d"])
        self.assertEqual(list(result["main_ci"]["repos"]), list(mf.DEFAULT_REPOS))
        self.assertFalse(result["main_ci"]["unverified"])
        self.assertEqual(result["disk"]["used_pct"], 29)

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
