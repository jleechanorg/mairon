"""Unit tests for scripts/mairon_cycle_forecast.py (bd-kzjr)."""
import importlib.util
import io
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "mairon_cycle_forecast.py"
spec = importlib.util.spec_from_file_location("mairon_cycle_forecast", SCRIPT)
mod = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = mod
spec.loader.exec_module(mod)


class CycleForecastTests(unittest.TestCase):
    def test_replay_bd_kzjr_accuracy_and_baseline(self):
        report = mod.replay_bd_kzjr()

        self.assertEqual(report["window_count"], 4)
        self.assertTrue(report["overlapping"])
        self.assertTrue(report["double_counting_prevented"])
        # Overlapping periods must never be summed (naive sums would be 117 / 40).
        self.assertIsNone(report["total_forecast"])
        self.assertIsNone(report["total_actual"])

        self.assertAlmostEqual(report["mae"], 19.25)
        self.assertAlmostEqual(report["mean_bias"], 19.25)
        self.assertAlmostEqual(report["mean_forecast"], 29.25)
        self.assertAlmostEqual(report["mean_actual"], 10.0)
        self.assertAlmostEqual(report["median_forecast"], 20.5)
        self.assertAlmostEqual(report["median_actual"], 10.0)
        self.assertEqual(report["over_forecast_count"], 4)
        self.assertEqual(report["under_forecast_count"], 0)
        self.assertEqual(report["exact_hit_count"], 0)

        # Paired previous-window persistence baseline over w2..w4:
        #   w2: F=60 A=10 prev=10 -> f_err=50, b_err=0
        #   w3: F=16 A=9  prev=10 -> f_err=7,  b_err=1
        #   w4: F=17 A=11 prev=9  -> f_err=6,  b_err=2
        self.assertEqual(report["baseline_window_count"], 3)
        self.assertAlmostEqual(report["paired_forecast_mae"], 21.0)
        self.assertAlmostEqual(report["baseline_mae"], 1.0)
        self.assertAlmostEqual(report["mae_delta_vs_baseline"], 20.0)
        self.assertAlmostEqual(report["mae_skill_score"], -20.0)
        self.assertEqual(report["beat_baseline_count"], 0)
        self.assertEqual(report["tied_baseline_count"], 0)
        self.assertEqual(report["worse_than_baseline_count"], 3)

        self.assertIsNone(report["windows"][0]["baseline"])
        self.assertEqual(
            [w["error"] for w in report["windows"]],
            [14, 50, 7, 6],
        )
        self.assertEqual(
            [w["baseline_abs_error"] for w in report["windows"][1:]],
            [0, 1, 2],
        )

    def test_timestamp_overlap_detection_suppresses_sums(self):
        windows = [
            mod.ForecastWindow("w1", 24, 10, start="2026-12-26T00:00:00Z", end="2026-12-26T04:00:00Z"),
            mod.ForecastWindow("w2", 60, 10, start="2026-12-26T02:00:00Z", end="2026-12-26T06:00:00Z"),
        ]
        self.assertTrue(mod.has_overlap(windows))
        report = mod.score_windows(windows)
        self.assertTrue(report["overlapping"])
        self.assertTrue(report["double_counting_prevented"])
        self.assertIsNone(report["total_forecast"])
        self.assertIsNone(report["total_actual"])

    def test_disjoint_windows_allow_exact_sums(self):
        windows = [
            mod.ForecastWindow("w1", 10, 9, start="2026-12-26T00:00:00Z", end="2026-12-26T04:00:00Z"),
            mod.ForecastWindow("w2", 9, 11, start="2026-12-26T04:00:00Z", end="2026-12-26T08:00:00Z"),
        ]
        self.assertFalse(mod.has_overlap(windows))
        report = mod.score_windows(windows)
        self.assertFalse(report["overlapping"])
        self.assertFalse(report["double_counting_prevented"])
        self.assertEqual(report["total_forecast"], 19)
        self.assertEqual(report["total_actual"], 20)
        # w2: forecast=9 equals previous actual=9 -> tie with baseline.
        self.assertEqual(report["tied_baseline_count"], 1)
        self.assertAlmostEqual(report["mae_skill_score"], 0.0)

    def test_overlapping_windows_deduplicate_unique_actual_items(self):
        windows = [
            mod.ForecastWindow("w1", 24, 3, actual_items=("a", "b", "c")),
            mod.ForecastWindow("w2", 16, 3, actual_items=("b", "c", "d")),
        ]
        report = mod.score_windows(windows, overlapping=True)
        self.assertIsNone(report["total_actual"])
        self.assertEqual(report["deduplicated_actual_count"], 4)

    def test_zero_baseline_mae_returns_none_skill_score(self):
        windows = [
            mod.ForecastWindow("w1", 10, 10),
            mod.ForecastWindow("w2", 12, 10),
        ]
        report = mod.score_windows(windows)
        self.assertEqual(report["baseline_mae"], 0.0)
        self.assertIsNone(report["mae_skill_score"])
        self.assertEqual(report["worse_than_baseline_count"], 1)

    def test_invalid_inputs_rejected(self):
        with self.assertRaises(ValueError):
            mod.score_windows([])
        with self.assertRaises(ValueError):
            mod.has_overlap([mod.ForecastWindow("w1", 1, 1, start="2026-12-26T00:00:00", end="2026-12-26T04:00:00")])
        with self.assertRaises(ValueError):
            mod.has_overlap([mod.ForecastWindow("w1", 1, 1, start="2026-12-26T04:00:00Z", end="2026-12-26T00:00:00Z")])

    def test_cli_json_and_text_modes(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(mod.main(["--replay-bd-kzjr", "--format", "json"]), 0)
        payload = json.loads(buf.getvalue())
        self.assertIsNone(payload["total_forecast"])
        self.assertAlmostEqual(payload["baseline_mae"], 1.0)

        with tempfile.NamedTemporaryFile("w", suffix=".json") as f:
            json.dump(
                {
                    "overlapping": True,
                    "windows": [
                        {"label": "w1", "forecast": 24, "actual": 10},
                        {"label": "w2", "forecast": 60, "actual": 10},
                    ],
                },
                f,
            )
            f.flush()
            text_buf = io.StringIO()
            with redirect_stdout(text_buf):
                self.assertEqual(mod.main(["--input", f.name, "--format", "text"]), 0)
        self.assertIn("suppressed (overlapping periods not summed)", text_buf.getvalue())


if __name__ == "__main__":
    unittest.main()
