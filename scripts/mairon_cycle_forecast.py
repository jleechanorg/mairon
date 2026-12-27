#!/usr/bin/env python3
"""Score Mairon cycle forecasts against the previous-window baseline (bd-kzjr).

Evaluates per-window forecast accuracy without summing overlapping periods so
overlapping audit/cycle windows are never double-counted. Stdlib only.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime
import json
from statistics import median
import sys
from typing import Iterable, Sequence


@dataclass(frozen=True)
class ForecastWindow:
    label: str
    forecast: float
    actual: float
    start: str | None = None
    end: str | None = None
    actual_items: tuple[str, ...] | None = None


BD_KZJR_WINDOWS: tuple[ForecastWindow, ...] = (
    ForecastWindow(label="w1", forecast=24, actual=10),
    ForecastWindow(label="w2", forecast=60, actual=10),
    ForecastWindow(label="w3", forecast=16, actual=9),
    ForecastWindow(label="w4", forecast=17, actual=11),
)


def _parse_ts(value: str) -> datetime:
    dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError(f"window timestamp must include timezone offset: {value!r}")
    return dt


def has_overlap(windows: Sequence[ForecastWindow]) -> bool:
    """Return True if any two windows with start/end timestamps overlap."""
    intervals: list[tuple[datetime, datetime]] = []
    for w in windows:
        if w.start is None and w.end is None:
            continue
        if w.start is None or w.end is None:
            raise ValueError(f"window {w.label!r} must specify both start and end or neither")
        start_dt = _parse_ts(w.start)
        end_dt = _parse_ts(w.end)
        if end_dt <= start_dt:
            raise ValueError(f"window {w.label!r} has end <= start ({w.start!r}, {w.end!r})")
        intervals.append((start_dt, end_dt))
    intervals.sort(key=lambda pair: (pair[0], pair[1]))
    for i in range(1, len(intervals)):
        if intervals[i][0] < intervals[i - 1][1]:
            return True
    return False


def _mean(values: Sequence[float]) -> float | None:
    return (sum(values) / len(values)) if values else None


def score_windows(
    windows: Iterable[ForecastWindow],
    *,
    overlapping: bool | None = None,
) -> dict:
    """Score forecast windows per-window and vs previous-window persistence baseline.

    When windows overlap (either detected from start/end timestamps or passed via
    ``overlapping=True``), ``total_forecast`` and ``total_actual`` are set to
    ``None`` to prevent double-counting. If every window supplies ``actual_items``,
    ``deduplicated_actual_count`` reports the unique union count instead.
    """
    seq = list(windows)
    if not seq:
        raise ValueError("at least one forecast window is required")

    detected_overlap = has_overlap(seq)
    is_overlapping = detected_overlap if overlapping is None else (overlapping or detected_overlap)

    per_window: list[dict] = []
    abs_errors: list[float] = []
    biases: list[float] = []
    forecasts: list[float] = []
    actuals: list[float] = []
    paired_forecast_errors: list[float] = []
    paired_baseline_errors: list[float] = []
    over_count = under_count = exact_count = 0
    beat_count = tied_count = worse_count = 0

    prev_actual: float | None = None
    for w in seq:
        err = w.forecast - w.actual
        abs_err = abs(err)
        pct_err = (err / w.actual) if w.actual != 0 else None
        forecasts.append(w.forecast)
        actuals.append(w.actual)
        biases.append(err)
        abs_errors.append(abs_err)
        if err > 0:
            over_count += 1
        elif err < 0:
            under_count += 1
        else:
            exact_count += 1

        entry: dict = {
            "label": w.label,
            "forecast": w.forecast,
            "actual": w.actual,
            "error": err,
            "abs_error": abs_err,
            "pct_error": pct_err,
            "baseline": None,
            "baseline_abs_error": None,
            "beat_baseline": None,
        }
        if prev_actual is not None:
            b_abs_err = abs(prev_actual - w.actual)
            paired_forecast_errors.append(abs_err)
            paired_baseline_errors.append(b_abs_err)
            beat = abs_err < b_abs_err
            if beat:
                beat_count += 1
            elif abs_err == b_abs_err:
                tied_count += 1
            else:
                worse_count += 1
            entry["baseline"] = prev_actual
            entry["baseline_abs_error"] = b_abs_err
            entry["beat_baseline"] = beat
        per_window.append(entry)
        prev_actual = w.actual

    paired_f_mae = _mean(paired_forecast_errors)
    baseline_mae = _mean(paired_baseline_errors)
    mae_delta = (
        paired_f_mae - baseline_mae
        if paired_f_mae is not None and baseline_mae is not None
        else None
    )
    mae_skill = (
        1.0 - (paired_f_mae / baseline_mae)
        if paired_f_mae is not None and baseline_mae not in (None, 0.0)
        else None
    )

    dedup_count: int | None = None
    if all(w.actual_items is not None for w in seq):
        unique_items: set[str] = set()
        for w in seq:
            assert w.actual_items is not None
            unique_items.update(w.actual_items)
        dedup_count = len(unique_items)

    return {
        "window_count": len(seq),
        "overlapping": is_overlapping,
        "double_counting_prevented": is_overlapping,
        "total_forecast": None if is_overlapping else sum(forecasts),
        "total_actual": None if is_overlapping else sum(actuals),
        "deduplicated_actual_count": dedup_count,
        "mae": _mean(abs_errors),
        "mean_bias": _mean(biases),
        "mean_forecast": _mean(forecasts),
        "mean_actual": _mean(actuals),
        "median_forecast": float(median(forecasts)),
        "median_actual": float(median(actuals)),
        "over_forecast_count": over_count,
        "under_forecast_count": under_count,
        "exact_hit_count": exact_count,
        "baseline_window_count": len(paired_baseline_errors),
        "paired_forecast_mae": paired_f_mae,
        "baseline_mae": baseline_mae,
        "mae_delta_vs_baseline": mae_delta,
        "mae_skill_score": mae_skill,
        "beat_baseline_count": beat_count,
        "tied_baseline_count": tied_count,
        "worse_than_baseline_count": worse_count,
        "windows": per_window,
    }


def replay_bd_kzjr() -> dict:
    """Replay the 4 overlapping bd-kzjr windows (24/60/16/17 vs 10/10/9/11)."""
    return score_windows(BD_KZJR_WINDOWS, overlapping=True)


def _format_text(report: dict) -> str:
    totals_line = (
        "suppressed (overlapping periods not summed)"
        if report["overlapping"]
        else f"forecast={report['total_forecast']} actual={report['total_actual']}"
    )
    lines = [
        f"Windows: {report['window_count']} (overlapping={report['overlapping']})",
        f"Totals: {totals_line}",
        f"Per-window MAE: {report['mae']:.2f} | Mean bias: {report['mean_bias']:+.2f} "
        f"| Mean F/A: {report['mean_forecast']:.2f}/{report['mean_actual']:.2f} "
        f"| Median F/A: {report['median_forecast']:.2f}/{report['median_actual']:.2f}",
    ]
    if report["baseline_window_count"]:
        skill = f"{report['mae_skill_score']:.2f}" if report["mae_skill_score"] is not None else "n/a"
        lines.append(
            f"Vs previous-window baseline ({report['baseline_window_count']} paired): "
            f"forecast MAE={report['paired_forecast_mae']:.2f} vs baseline MAE={report['baseline_mae']:.2f} "
            f"(delta={report['mae_delta_vs_baseline']:+.2f}, skill={skill}, "
            f"beat/tied/worse={report['beat_baseline_count']}/{report['tied_baseline_count']}/{report['worse_than_baseline_count']})"
        )
    for w in report["windows"]:
        base = "n/a" if w["baseline"] is None else f"{w['baseline']:g} (err {w['baseline_abs_error']:g})"
        lines.append(
            f"  {w['label']}: forecast={w['forecast']:g} actual={w['actual']:g} "
            f"err={w['error']:+g} | baseline={base}"
        )
    return "\n".join(lines)


def _load_windows(path: str) -> tuple[list[ForecastWindow], bool | None]:
    with open(path, encoding="utf-8") as fh:
        raw = json.load(fh)
    items = raw["windows"] if isinstance(raw, dict) else raw
    overlapping = raw.get("overlapping") if isinstance(raw, dict) else None
    windows = [
        ForecastWindow(
            label=str(item["label"]),
            forecast=float(item["forecast"]),
            actual=float(item["actual"]),
            start=item.get("start"),
            end=item.get("end"),
            actual_items=tuple(item["actual_items"]) if item.get("actual_items") is not None else None,
        )
        for item in items
    ]
    return windows, overlapping


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    src = parser.add_mutually_exclusive_group()
    src.add_argument("--replay-bd-kzjr", action="store_true", help="Replay the 4 overlapping bd-kzjr windows")
    src.add_argument("--input", help="JSON file containing forecast windows")
    parser.add_argument("--format", choices=("json", "text"), default="json")
    args = parser.parse_args(argv)

    if args.input:
        windows, overlapping = _load_windows(args.input)
        report = score_windows(windows, overlapping=overlapping)
    else:
        report = replay_bd_kzjr()

    if args.format == "text":
        print(_format_text(report))
    else:
        print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
