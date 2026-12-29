"""Duration parsing and forecast-vs-actual scoring for mairon-loop / mairon-audit."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / ".claude" / "skills" / "mairon-loop" / "scripts"
sys.path.insert(0, str(SCRIPT))
from window import (  # noqa: E402
    DurationError,
    compare_audit_to_forecast,
    parse_cli_duration,
    parse_duration_token,
    score_forecast,
)


class DurationParseTests(unittest.TestCase):
    def test_default_cli_is_one_hour(self):
        window = parse_cli_duration()
        self.assertEqual(window["slug"], "1h")
        self.assertEqual(window["seconds"], 3600)
        self.assertEqual(window["audit_args"], ["--hours", "1"])

    def test_hours_and_minutes_flags(self):
        self.assertEqual(parse_cli_duration(hours=4)["slug"], "4h")
        self.assertEqual(parse_cli_duration(minutes=30)["slug"], "30m")
        self.assertEqual(parse_cli_duration(hours=1, minutes=30)["slug"], "90m")
        self.assertEqual(parse_cli_duration(minutes=60)["slug"], "1h")

    def test_tokens_used_by_mairon_loop(self):
        self.assertEqual(parse_duration_token("4h")["seconds"], 14400)
        self.assertEqual(parse_duration_token("30m")["audit_args"], ["--minutes", "30"])
        self.assertEqual(parse_duration_token("30 minutes")["slug"], "30m")
        self.assertEqual(parse_duration_token("2")["slug"], "2h")

    def test_rejects_non_positive_and_garbage(self):
        for bad in (lambda: parse_cli_duration(hours=0), lambda: parse_cli_duration(minutes=-5),
                    lambda: parse_duration_token("0h"), lambda: parse_duration_token("soon")):
            with self.assertRaises(DurationError):
                bad()


class ForecastScoreTests(unittest.TestCase):
    FORECAST = {
        "duration": "4h",
        "expected_merges": {"point": 3, "lo": 1, "hi": 6},
        "expected_opens": {"point": 6, "lo": 3, "hi": 10},
        "expected_main_commits": 22,
        "prs": [
            {"pr": "worldarchitect.ai#12999", "target": "merged", "p": 0.5},
            {"pr": "worldai_frontend#1388", "target": "merged", "p": 0.7},
        ],
    }

    def test_scores_range_hits_and_named_pr_targets(self):
        totals = {"merged": 3, "opened": 8, "main": 20}
        prs = [
            {"repo": "worldarchitect.ai", "number": 12999, "metric": "merged"},
            {"repo": "worldai_frontend", "number": 1000, "metric": "opened"},
        ]
        score = score_forecast(self.FORECAST, totals, prs)
        by_metric = {row["metric"]: row for row in score["metrics"]}
        self.assertEqual(by_metric["merged"]["status"], "hit")
        self.assertEqual(by_metric["opened"]["status"], "hit")
        self.assertEqual(by_metric["main"]["status"], "miss")
        self.assertEqual(by_metric["main"]["delta"], -2)
        named = {row["pr"]: row["status"] for row in score["prs"]}
        self.assertEqual(named["worldarchitect.ai#12999"], "hit")
        self.assertEqual(named["worldai_frontend#1388"], "miss")
        self.assertEqual(score["metric_hits"], 2)
        self.assertEqual(score["pr_hits"], 1)

    def test_missing_prior_forecast_is_explicit(self):
        with tempfile.TemporaryDirectory() as tmp:
            found, score, lines = compare_audit_to_forecast(
                "4h", "2026-12-24T20:00:00Z", {"merged": 1, "opened": 1, "main": 1}, [],
                roots=[Path(tmp)],
            )
        self.assertIsNone(found)
        self.assertIsNone(score)
        self.assertEqual(lines[0], "No prior forecast for 4h.")

    def test_reads_most_recent_prior_forecast_for_duration(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            older = root / "forecasts" / "4h"
            older.mkdir(parents=True)
            (older / "old.json").write_text(json.dumps({
                **self.FORECAST, "issued_at": "2026-12-24T08:00:00Z", "expected_merges": 1,
            }))
            (older / "new.json").write_text(json.dumps({
                **self.FORECAST, "issued_at": "2026-12-24T12:00:00Z",
            }))
            (older / "future.json").write_text(json.dumps({
                **self.FORECAST, "issued_at": "2099-12-24T18:00:00Z", "expected_merges": 99,
            }))
            (older / "midwindow.json").write_text(json.dumps({
                **self.FORECAST, "issued_at": "2026-12-24T17:00:00Z",
            }))
            other = root / "forecasts" / "1h"
            other.mkdir()
            (other / "hourly.json").write_text(json.dumps({
                "duration": "1h", "issued_at": "2026-12-24T12:30:00Z", "expected_merges": 50,
            }))
            found, score, lines = compare_audit_to_forecast(
                "4h", "2026-12-24T20:00:00Z",
                {"merged": 3, "opened": 6, "main": 22},
                [{"repo": "worldarchitect.ai", "number": 12999, "metric": "merged"},
                 {"repo": "worldai_frontend", "number": 1388, "metric": "merged"}],
                roots=[root],
            )
        self.assertEqual(found["path"].name, "midwindow.json")
        self.assertEqual(score["metric_hits"], 3)
        self.assertTrue(any("Forecast vs actual (4h)" in line for line in lines))


if __name__ == "__main__":
    unittest.main()
