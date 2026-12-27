"""Unit tests for scripts/mairon_drain_report.py (offline, injected fixtures)."""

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

import mairon_drain_report as dr  # noqa: E402


class MaironDrainReportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = datetime(2026, 12, 24, 19, 0, 0, tzinfo=timezone.utc)
        self.owners = {
            "living-world": {
                "surface": "agy world",
                "workspace": "world",
                "scope": "wa#12995 living world",
            },
            "closed-task": {
                "surface": "old-surface",
                "workspace": "old-ws",
                "scope": "wa#12800 completed feature",
            },
            "stale-open-marker": {
                "surface": "stale-surface",
                "workspace": "misc",
                "scope": "wa#12998",
                "state": "MERGED",
            },
        }

    def test_ratio_math_and_human_text(self) -> None:
        data = {
            "generated_at": self.now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "repos": [
                {
                    "repo": "jleechanorg/worldai",
                    "main_commits": 107,
                    "remote_branch_only_commits": 285,
                    "prs": [],
                },
                {
                    "repo": "jleechanorg/empty",
                    "main_commits": 0,
                    "total_remote_commits": 0,
                    "prs": [],
                },
            ],
        }
        report = dr.build_drain_report(data, owners=self.owners, now=self.now)
        self.assertEqual(report["repos"][0]["total_remote_commits"], 392)
        self.assertEqual(report["repos"][0]["reached_main_pct"], 27)
        self.assertEqual(
            report["repos"][0]["summary"],
            "107 of 392 remote commits reached main = 27%",
        )
        self.assertEqual(report["repos"][1]["summary"], "0 of 0 remote commits reached main = 0%")
        text = dr.format_human_report(report)
        self.assertIn("107 of 392 remote commits reached main = 27%", text)

    def test_idle_4h_boundary_and_flags_and_owners(self) -> None:
        data = {
            "repos": [
                {
                    "repo": "jleechanorg/worldai",
                    "main_commits": 10,
                    "remote_branch_only_commits": 5,
                    "prs": [
                        # Exactly 4h -> MUST NOT be flagged idle
                        {
                            "number": 12990,
                            "title": "Exact 4h boundary",
                            "state": "OPEN",
                            "updatedAt": (self.now - timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                            "mergeable": "MERGEABLE",
                            "reviewDecision": "APPROVED",
                        },
                        # 4h 1s -> owned, no review, conflicting
                        {
                            "number": 12995,
                            "title": "Owned idle conflicting",
                            "state": "OPEN",
                            "updatedAt": (self.now - timedelta(hours=4, seconds=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                            "mergeable": "CONFLICTING",
                            "reviewDecision": "",
                            "reviews": [],
                        },
                        # Unowned + reviewed
                        {
                            "number": 13035,
                            "title": "Unowned idle PR",
                            "state": "OPEN",
                            "updatedAt": (self.now - timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                            "mergeable": "MERGEABLE",
                            "reviewDecision": "REVIEW_REQUIRED",
                        },
                        # Open PR whose owner entry is marked MERGED -> STALE_OWNER
                        {
                            "number": 12998,
                            "title": "Stale owner open PR",
                            "state": "OPEN",
                            "updatedAt": (self.now - timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                            "mergeable": "MERGEABLE",
                            "reviewDecision": "APPROVED",
                        },
                        # Closed/merged PR tracked by closed-task -> triggers stale_owners entry
                        {
                            "number": 12800,
                            "title": "Already merged",
                            "state": "MERGED",
                            "updatedAt": (self.now - timedelta(hours=10)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        },
                    ],
                }
            ]
        }
        report = dr.build_drain_report(data, owners=self.owners, now=self.now)
        idle_nums = [pr["number"] for pr in report["idle_prs"]]
        self.assertEqual(idle_nums, [12995, 13035, 12998])

        pr_12995, pr_13035, pr_12998 = report["idle_prs"]
        self.assertEqual(pr_12995["owner"], "agy world")
        self.assertEqual(pr_12995["owner_status"], "OWNED")
        self.assertTrue(pr_12995["conflicting"])
        self.assertTrue(pr_12995["no_review"])
        self.assertEqual(pr_12995["flags"], ["CONFLICTING", "no review"])

        self.assertEqual(pr_13035["owner"], "UNOWNED")
        self.assertEqual(pr_13035["owner_status"], "UNOWNED")
        self.assertFalse(pr_13035["conflicting"])
        self.assertTrue(pr_13035["no_review"])

        self.assertEqual(pr_12998["owner"], "STALE_OWNER")
        self.assertEqual(pr_12998["owner_status"], "STALE_OWNER")
        self.assertFalse(pr_12998["no_review"])

        stale_areas = {item["area"]: item for item in report["stale_owners"]}
        self.assertIn("closed-task", stale_areas)
        self.assertEqual(stale_areas["closed-task"]["status"], "STALE_OWNER")
        self.assertIn("stale-open-marker", stale_areas)

        text = dr.format_human_report(report)
        self.assertIn("UNOWNED", text)
        self.assertIn("STALE_OWNER", text)
        self.assertIn("CONFLICTING", text)
        self.assertIn("no review", text)

    def test_cli_json_and_input_with_real_owners_loader(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            owners_file = root / "surface-owners.json"
            owners_file.write_text(
                json.dumps({"areas": self.owners}),
                encoding="utf-8",
            )
            input_file = root / "stats.json"
            input_file.write_text(
                json.dumps(
                    {
                        "generated_at": self.now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "repos": [
                            {
                                "repo": "jleechanorg/worldai",
                                "main_commits": 107,
                                "remote_branch_only_commits": 285,
                                "prs": [],
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = dr.main(
                    ["--input", str(input_file), "--owners", str(owners_file), "--json"]
                )
            self.assertEqual(rc, 0)
            parsed = json.loads(buf.getvalue())
            self.assertEqual(
                parsed["repos"][0]["summary"],
                "107 of 392 remote commits reached main = 27%",
            )

    def test_live_mode_rate_limit_aborts_cleanly_without_looping(self) -> None:
        calls: list[tuple[list[str], dict[str, str]]] = []

        def fake_runner(cmd, **kwargs):
            calls.append((list(cmd), dict(kwargs.get("env") or {})))
            return subprocess.CompletedProcess(
                args=cmd,
                returncode=1,
                stdout="",
                stderr="gh: HTTP 403: API rate limit exceeded",
            )

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = dr.main(
                [
                    "--live",
                    "--repo",
                    "jleechanorg/worldai",
                    "--repo",
                    "jleechanorg/worldai_fe",
                ],
                runner=fake_runner,
            )
        self.assertEqual(rc, 1)
        self.assertEqual(buf.getvalue().strip(), "RATE_LIMITED")
        # Must abort on first 403 without querying second repo or retrying
        self.assertEqual(len(calls), 1)
        cmd, env = calls[0]
        self.assertIn("gh", cmd)
        self.assertEqual(env["GH_PROMPT_DISABLED"], "1")
        self.assertEqual(env["GH_NO_UPDATE_NOTIFIER"], "1")
        self.assertEqual(env["GH_PAGER"], "")

    def test_live_mode_one_call_per_repo_success(self) -> None:
        calls: list[list[str]] = []

        def fake_runner(cmd, **kwargs):
            calls.append(list(cmd))
            payload = {
                "data": {
                    "repository": {
                        "defaultBranchRef": {
                            "name": "main",
                            "target": {"history": {"totalCount": 50}},
                        },
                        "pullRequests": {
                            "nodes": [
                                {
                                    "number": 12995,
                                    "title": "Test",
                                    "url": "https://github.com/jleechanorg/worldai/pull/12995",
                                    "state": "OPEN",
                                    "updatedAt": "2026-12-24T10:00:00Z",
                                    "mergeable": "CONFLICTING",
                                    "reviewDecision": "",
                                    "headRefName": "feat/test",
                                    "commits": {"totalCount": 50},
                                    "reviews": {"totalCount": 0},
                                }
                            ]
                        },
                    }
                }
            }
            return subprocess.CompletedProcess(
                args=cmd, returncode=0, stdout=json.dumps(payload), stderr=""
            )

        data, rate_limited = dr.fetch_live_repo_stats(
            ["jleechanorg/worldai"], runner=fake_runner
        )
        self.assertFalse(rate_limited)
        self.assertEqual(len(calls), 1)
        assert data is not None
        report = dr.build_drain_report(data, owners=self.owners, now=self.now)
        self.assertEqual(
            report["repos"][0]["summary"],
            "50 of 100 remote commits reached main = 50%",
        )
        self.assertEqual(report["idle_prs"][0]["owner"], "agy world")
        self.assertEqual(report["idle_prs"][0]["flags"], ["CONFLICTING", "no review"])


    def test_live_mode_graphql_200_rate_limited_payload_aborts_cleanly(self) -> None:
        calls: list[list[str]] = []

        def fake_runner(cmd, **kwargs):
            calls.append(list(cmd))
            payload = {
                "data": None,
                "errors": [
                    {
                        "type": "RATE_LIMITED",
                        "message": "API rate limit already exceeded for user ID 123.",
                    }
                ],
            }
            return subprocess.CompletedProcess(
                args=cmd, returncode=0, stdout=json.dumps(payload), stderr=""
            )

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = dr.main(
                [
                    "--live",
                    "--repo",
                    "jleechanorg/worldai",
                    "--repo",
                    "jleechanorg/worldai_fe",
                ],
                runner=fake_runner,
            )
        self.assertEqual(rc, 1)
        self.assertEqual(buf.getvalue().strip(), "RATE_LIMITED")
        self.assertEqual(len(calls), 1)

    def test_bool_pr_number_ignored_for_owner_and_stale_state_index(self) -> None:
        owners = {
            "pr-one": {
                "surface": "real-owner",
                "workspace": "ws",
                "scope": "wa#1 real PR",
            }
        }
        data = {
            "repos": [
                {
                    "repo": "jleechanorg/worldai",
                    "main_commits": 10,
                    "remote_branch_only_commits": 1,
                    "prs": [
                        {
                            "number": 1,
                            "title": "Actual PR 1",
                            "state": "OPEN",
                            "updatedAt": (self.now - timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                            "mergeable": "MERGEABLE",
                            "reviewDecision": "APPROVED",
                        },
                        {
                            "number": True,
                            "title": "Boolean PR number",
                            "state": "CLOSED",
                            "updatedAt": (self.now - timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        },
                    ],
                }
            ]
        }
        report = dr.build_drain_report(data, owners=owners, now=self.now)
        self.assertEqual(report["stale_owners"], [])
        self.assertEqual(len(report["idle_prs"]), 1)
        self.assertEqual(report["idle_prs"][0]["owner"], "real-owner")
        self.assertEqual(report["idle_prs"][0]["owner_status"], "OWNED")

        owner_info = dr.lookup_pr_owner(
            "jleechanorg/worldai", {"number": True}, owners, {}
        )
        self.assertEqual(owner_info["owner_status"], "UNOWNED")


    def test_live_mode_missing_or_non_dict_repository_payload_raises(self) -> None:
        cases = [
            ("non-dict payload", "[]"),
            ("non-dict data", json.dumps({"data": "bad"})),
            ("null repository", json.dumps({"data": {"repository": None}})),
            ("missing repository", json.dumps({"data": {}})),
            ("non-dict repository", json.dumps({"data": {"repository": []}})),
            (
                "non-rate-limit graphql error",
                json.dumps(
                    {
                        "data": {"repository": None},
                        "errors": [{"type": "NOT_FOUND", "message": "Could not resolve"}],
                    }
                ),
            ),
        ]
        for label, raw_stdout in cases:
            with self.subTest(case=label):
                def fake_runner(cmd, _out=raw_stdout, **kwargs):
                    return subprocess.CompletedProcess(
                        args=cmd, returncode=0, stdout=_out, stderr=""
                    )

                with self.assertRaises(RuntimeError):
                    dr.fetch_live_repo_stats(["jleechanorg/missing"], runner=fake_runner)

    def test_live_mode_skips_non_dict_pr_nodes(self) -> None:
        def fake_runner(cmd, **kwargs):
            payload = {
                "data": {
                    "repository": {
                        "defaultBranchRef": {
                            "name": "main",
                            "target": {"history": {"totalCount": 10}},
                        },
                        "pullRequests": {
                            "nodes": [
                                None,
                                "bad",
                                {
                                    "number": 12995,
                                    "title": "Valid PR",
                                    "state": "OPEN",
                                    "updatedAt": "2026-12-24T10:00:00Z",
                                    "commits": {"totalCount": 2},
                                },
                            ]
                        },
                    }
                }
            }
            return subprocess.CompletedProcess(
                args=cmd, returncode=0, stdout=json.dumps(payload), stderr=""
            )

        data, rate_limited = dr.fetch_live_repo_stats(
            ["jleechanorg/worldai"], runner=fake_runner
        )
        self.assertFalse(rate_limited)
        assert data is not None
        self.assertEqual(data["repos"][0]["main_commits"], 10)
        self.assertEqual(data["repos"][0]["remote_branch_only_commits"], 2)
        self.assertEqual(len(data["repos"][0]["prs"]), 1)


    def test_live_mode_handles_malformed_branch_and_commit_counts(self) -> None:
        cases = [
            (
                "non-dict defaultBranchRef and pullRequests",
                {
                    "defaultBranchRef": ["bad"],
                    "pullRequests": "bad",
                },
                0,
                0,
                0,
            ),
            (
                "non-dict target and non-dict commits",
                {
                    "defaultBranchRef": {"name": "main", "target": "bad"},
                    "pullRequests": {
                        "nodes": [
                            {"number": 1, "state": "OPEN", "commits": "bad"},
                            {"number": 2, "state": "OPEN", "commits": []},
                            {"number": 3, "state": "OPEN", "commits": {"totalCount": 4}},
                        ]
                    },
                },
                0,
                4,
                3,
            ),
            (
                "non-dict history and malformed totalCount values",
                {
                    "defaultBranchRef": {
                        "name": "main",
                        "target": {"history": {"totalCount": "oops"}},
                    },
                    "pullRequests": {
                        "nodes": [
                            {"number": 1, "state": "OPEN", "commits": {"totalCount": True}},
                            {"number": 2, "state": "OPEN", "commits": {"totalCount": -3}},
                            {"number": 3, "state": "OPEN", "commits": {"totalCount": "bad"}},
                            {"number": 4, "state": "OPEN", "commits": {"totalCount": 5}},
                        ]
                    },
                },
                0,
                5,
                4,
            ),
            (
                "bool and negative main totalCount",
                {
                    "defaultBranchRef": {
                        "name": "main",
                        "target": {"history": {"totalCount": True}},
                    },
                    "pullRequests": {"nodes": []},
                },
                0,
                0,
                0,
            ),
        ]
        for label, repo_node, expected_main, expected_branch, expected_pr_count in cases:
            with self.subTest(case=label):
                payload = {"data": {"repository": repo_node}}

                def fake_runner(cmd, _out=json.dumps(payload), **kwargs):
                    return subprocess.CompletedProcess(
                        args=cmd, returncode=0, stdout=_out, stderr=""
                    )

                data, rate_limited = dr.fetch_live_repo_stats(
                    ["jleechanorg/mairon"], runner=fake_runner
                )
                self.assertFalse(rate_limited)
                assert data is not None
                entry = data["repos"][0]
                self.assertEqual(entry["main_commits"], expected_main)
                self.assertEqual(entry["remote_branch_only_commits"], expected_branch)
                self.assertEqual(len(entry["prs"]), expected_pr_count)


    def test_has_no_review_ignores_bool_counts(self) -> None:
        self.assertTrue(dr._has_no_review({"reviewDecision": "", "reviews": {"totalCount": True}}))
        self.assertTrue(dr._has_no_review({"reviewDecision": "REVIEW_REQUIRED", "reviewCount": True}))
        self.assertTrue(dr._has_no_review({"reviewDecision": "", "reviews": {"totalCount": False}}))
        self.assertFalse(dr._has_no_review({"reviewDecision": "", "reviews": {"totalCount": 1}}))
        self.assertFalse(dr._has_no_review({"reviewDecision": "", "reviewCount": 2}))

    def test_compute_repo_ratio_sanitizes_bool_negative_and_non_int_counts(self) -> None:
        cases = [
            (
                "bool counts",
                {
                    "repo": "jleechanorg/bools",
                    "main_commits": True,
                    "remote_branch_only_commits": True,
                },
                0,
                0,
                0,
                0,
            ),
            (
                "non-int string and list counts",
                {
                    "repo": "jleechanorg/bad-types",
                    "main_commits": "oops",
                    "total_remote_commits": ["bad"],
                },
                0,
                0,
                0,
                0,
            ),
            (
                "negative main and remote_commits",
                {
                    "repo": "jleechanorg/negatives",
                    "main_commits": -4,
                    "remote_commits": -10,
                },
                0,
                0,
                0,
                0,
            ),
            (
                "alias fallback with malformed main",
                {
                    "repo": "jleechanorg/alias-bad",
                    "main_commits": None,
                    "commits_reaching_main": "3",
                    "branch_only_commits": 5,
                },
                0,
                5,
                5,
                0,
            ),
            (
                "bool main with valid total_remote_commits",
                {
                    "repo": "jleechanorg/bool-main",
                    "main_commits": True,
                    "total_remote_commits": 4,
                },
                0,
                4,
                4,
                0,
            ),
        ]
        for label, entry, exp_main, exp_branch, exp_total, exp_pct in cases:
            with self.subTest(case=label):
                result = dr._compute_repo_ratio(entry)
                self.assertEqual(result["main_commits"], exp_main)
                self.assertEqual(result["remote_branch_only_commits"], exp_branch)
                self.assertEqual(result["total_remote_commits"], exp_total)
                self.assertEqual(result["reached_main_pct"], exp_pct)
                self.assertEqual(
                    result["summary"],
                    f"{exp_main} of {exp_total} remote commits reached main = {exp_pct}%",
                )


if __name__ == "__main__":
    unittest.main()
