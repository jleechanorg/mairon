#!/usr/bin/env python3
"""Offline stdlib unittest edge-case coverage for scripts/mairon_drain_report.py."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import mairon_drain_report as mdr  # noqa: E402


class MaironDrainReportEdgesTests(unittest.TestCase):
    def test_extract_pr_refs_and_slash_chained_inheritance(self) -> None:
        self.assertEqual(
            mdr._extract_pr_refs("wa#12996/#12946 fe#42 ai_pet#99 wa#12x"),
            [("wa", 12996), ("", 12946), ("fe", 42), ("ai_pet", 99), ("wa", 12)],
        )
        entry = {
            "scope": "wa#12894/#12946",
            "pr": 13001,
            "prs": [True, 13002, "fe#7", 3.5],
        }
        self.assertEqual(
            mdr._entry_pr_refs(entry),
            [
                ("wa", 12894),
                ("wa", 12946),
                ("", 13001),
                ("", 13002),
                ("fe", 7),
            ],
        )

    def test_is_entry_marked_closed_variants(self) -> None:
        self.assertTrue(mdr._is_entry_marked_closed({"state": " merged "}))
        self.assertTrue(mdr._is_entry_marked_closed({"pr_state": "CLOSED"}))
        self.assertTrue(mdr._is_entry_marked_closed({"stale": True}))
        self.assertFalse(mdr._is_entry_marked_closed({"stale": "true"}))
        self.assertFalse(mdr._is_entry_marked_closed({"state": "OPEN"}))

    def test_entry_has_closed_pr_mixed_open_and_wildcard_fallback(self) -> None:
        # Empty refs -> never stale
        self.assertEqual(mdr._entry_has_closed_pr({}, {}), (False, []))

        # Marked closed directly
        stale, labels = mdr._entry_has_closed_pr(
            {"state": "MERGED", "pr": "wa#10"}, {}
        )
        self.assertTrue(stale)
        self.assertEqual(labels, ["wa#10"])

        # One closed and one still open -> not stale
        pr_states = {("wa", 10): "MERGED", ("wa", 11): "OPEN"}
        stale, labels = mdr._entry_has_closed_pr(
            {"scope": "wa#10/#11"}, pr_states
        )
        self.assertFalse(stale)
        self.assertEqual(labels, ["wa#10 (MERGED)"])

        # Wildcard fallback when repo alias absent
        stale, labels = mdr._entry_has_closed_pr(
            {"pr": 55}, {("*", 55): "CLOSED"}
        )
        self.assertTrue(stale)
        self.assertEqual(labels, ["#55 (CLOSED)"])

    def test_lookup_pr_owner_explicit_area_prefix_guard_and_fallback_regex(self) -> None:
        areas = {
            "explicit_slot": {"surface": "surf-a", "workspace": "ws-1"},
            "fe_only": {"scope": "fe#42", "surface": "surf-fe"},
            "fallback_area": {"surface": "worker wa-77"},
            "empty_surface": {"scope": "wa#88"},
        }
        # Explicit owner_area wins
        res = mdr.lookup_pr_owner(
            "jleechanorg/worldai",
            {"number": 999, "owner_area": "explicit_slot"},
            areas,
            {},
        )
        self.assertEqual(res["owner_status"], "OWNED")
        self.assertEqual(res["owner"], "surf-a")
        self.assertEqual(res["owner_workspace"], "ws-1")

        # Prefix mismatch (fe#42 must NOT own worldai#42)
        res = mdr.lookup_pr_owner(
            "jleechanorg/worldai", {"number": 42}, areas, {}
        )
        self.assertEqual(res["owner_status"], "UNOWNED")

        # Fallback regex matches "<alias>-<number>"
        res = mdr.lookup_pr_owner(
            "jleechanorg/worldai", {"number": 77}, areas, {}
        )
        self.assertEqual(res["owner_status"], "OWNED")
        self.assertEqual(res["owner_area"], "fallback_area")

        # Boundary check: 7 must not match wa-77
        res = mdr.lookup_pr_owner(
            "jleechanorg/worldai", {"number": 7}, areas, {}
        )
        self.assertEqual(res["owner_status"], "UNOWNED")

        # Empty surface falls back to matched_area
        res = mdr.lookup_pr_owner(
            "jleechanorg/worldai", {"number": 88}, areas, {}
        )
        self.assertEqual(res["owner"], "empty_surface")

    def test_compute_repo_ratio_alias_keys_clamp_and_zero_total(self) -> None:
        r1 = mdr._compute_repo_ratio(
            {
                "repo": "org/a",
                "commits_reaching_main": 10,
                "total_remote_commits": 4,
            }
        )
        self.assertEqual(r1["remote_branch_only_commits"], 0)
        self.assertEqual(r1["total_remote_commits"], 4)

        r2 = mdr._compute_repo_ratio(
            {
                "repo": "org/b",
                "main_commits": 3,
                "remote_commits": 12,
            }
        )
        self.assertEqual(r2["remote_branch_only_commits"], 9)
        self.assertEqual(r2["reached_main_pct"], 25)

        r3 = mdr._compute_repo_ratio(
            {
                "repo": "org/c",
                "main_commits": 0,
                "branch_only_commits": 0,
            }
        )
        self.assertEqual(r3["reached_main_pct"], 0)
        self.assertEqual(
            r3["summary"], "0 of 0 remote commits reached main = 0%"
        )

    def test_has_no_review_decisions_and_counts(self) -> None:
        self.assertFalse(mdr._has_no_review({"reviewDecision": "APPROVED"}))
        self.assertFalse(
            mdr._has_no_review({"reviewDecision": "CHANGES_REQUESTED"})
        )
        self.assertFalse(
            mdr._has_no_review(
                {"reviewDecision": "REVIEW_REQUIRED", "reviews": [{"id": 1}]}
            )
        )
        self.assertFalse(
            mdr._has_no_review({"reviews": {"totalCount": 2}})
        )
        self.assertFalse(mdr._has_no_review({"reviewCount": 1}))
        self.assertTrue(
            mdr._has_no_review(
                {"reviewDecision": "REVIEW_REQUIRED", "reviews": []}
            )
        )

    def test_build_drain_report_dict_repos_invalid_now_and_skipped_prs(self) -> None:
        with self.assertRaises(ValueError):
            mdr.build_drain_report({"repos": []}, owners={}, now="not-a-timestamp")

        report = mdr.build_drain_report(
            {
                "generated_at": "2026-12-27T12:00:00Z",
                "repos": {
                    "jleechanorg/mairon": {
                        "main_commits": 5,
                        "branch_only_commits": 5,
                        "prs": [
                            {"number": 1, "state": "CLOSED", "updatedAt": "2026-12-20T00:00:00Z"},
                            {"number": 2, "state": "OPEN", "updatedAt": "invalid"},
                            {"number": 3, "state": "OPEN", "updatedAt": "2026-12-27T07:59:59Z", "title": "Idle"},
                        ],
                    }
                },
            },
            owners={},
            idle_hours=4.0,
        )
        self.assertEqual(len(report["repos"]), 1)
        self.assertEqual(report["repos"][0]["repo"], "jleechanorg/mairon")
        self.assertEqual([pr["number"] for pr in report["idle_prs"]], [3])

    def test_is_rate_limited_error_patterns(self) -> None:
        self.assertTrue(mdr._is_rate_limited_error("HTTP 403 error"))
        self.assertTrue(mdr._is_rate_limited_error("", "403 Forbidden"))
        self.assertTrue(mdr._is_rate_limited_error("API rate limit exceeded"))
        self.assertTrue(mdr._is_rate_limited_error("RATE_LIMITED"))
        self.assertFalse(mdr._is_rate_limited_error("network timeout"))

    def test_fetch_live_repo_stats_error_paths(self) -> None:
        with self.assertRaises(ValueError):
            mdr.fetch_live_repo_stats(["invalid-repo-name"])

        def run_nonzero(*args, **kwargs):
            return subprocess.CompletedProcess(args[0], 1, "", "boom")

        with self.assertRaises(RuntimeError) as ctx:
            mdr.fetch_live_repo_stats(["org/repo"], runner=run_nonzero)
        self.assertIn("boom", str(ctx.exception))

        def run_non_object(*args, **kwargs):
            return subprocess.CompletedProcess(args[0], 0, "[]", "")

        with self.assertRaises(RuntimeError) as ctx:
            mdr.fetch_live_repo_stats(["org/repo"], runner=run_non_object)
        self.assertIn("non-object payload", str(ctx.exception))

        def run_string_rate_limit_err(*args, **kwargs):
            payload = {"errors": ["rate limit exceeded"]}
            return subprocess.CompletedProcess(args[0], 0, json.dumps(payload), "")

        data, rate_limited = mdr.fetch_live_repo_stats(
            ["org/repo"], runner=run_string_rate_limit_err
        )
        self.assertIsNone(data)
        self.assertTrue(rate_limited)

        def run_missing_repo_with_msg(*args, **kwargs):
            payload = {"errors": [{"type": "NOT_FOUND", "message": "Could not resolve"}]}
            return subprocess.CompletedProcess(args[0], 0, json.dumps(payload), "")

        with self.assertRaises(RuntimeError) as ctx:
            mdr.fetch_live_repo_stats(["org/repo"], runner=run_missing_repo_with_msg)
        self.assertIn("Could not resolve", str(ctx.exception))

    def test_main_no_args_returns_2_and_human_input_mode_returns_0(self) -> None:
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            rc = mdr.main([])
        self.assertEqual(rc, 2)
        self.assertIn("Specify --input", stderr.getvalue())

        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp) / "stats.json"
            fixture.write_text(
                json.dumps(
                    {
                        "generated_at": "2026-12-27T12:00:00Z",
                        "repos": [
                            {
                                "repo": "jleechanorg/mairon",
                                "main_commits": 2,
                                "remote_branch_only_commits": 2,
                                "prs": [],
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            owners = Path(tmp) / "owners.json"
            owners.write_text('{"areas": {}}', encoding="utf-8")
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                rc = mdr.main(["--input", str(fixture), "--owners", str(owners)])
            self.assertEqual(rc, 0)
            self.assertIn("jleechanorg/mairon: 2 of 4 remote commits reached main = 50%", stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
