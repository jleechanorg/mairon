#!/usr/bin/env python3
"""Duration parsing and forecast-vs-actual scoring for mairon-audit / mairon-loop."""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path

TOKEN = re.compile(
    r"^\s*(\d+)\s*(s|sec|secs|second|seconds|m|min|mins|minute|minutes|h|hr|hrs|hour|hours|d|day|days)\s*$",
    re.I,
)
PR_REF = re.compile(r"(?:(?P<repo>[A-Za-z0-9._-]+)#|#)?(?P<number>\d+)\s*$")
UNIT_SECONDS = {
    "s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1,
    "m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60,
    "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600,
    "d": 86400, "day": 86400, "days": 86400,
}


class DurationError(ValueError):
    pass


def slug_for_seconds(seconds: int) -> str:
    if seconds <= 0:
        raise DurationError("duration must be positive")
    if seconds % 3600 == 0:
        return f"{seconds // 3600}h"
    if seconds % 60 == 0:
        return f"{seconds // 60}m"
    return f"{seconds}s"


def window_from_seconds(seconds: int) -> dict:
    if not isinstance(seconds, int) or seconds <= 0:
        raise DurationError("duration must be a positive number of seconds")
    minutes = seconds / 60
    hours = seconds / 3600
    return {
        "seconds": seconds,
        "minutes": int(minutes) if seconds % 60 == 0 else minutes,
        "hours": int(hours) if seconds % 3600 == 0 else hours,
        "slug": slug_for_seconds(seconds),
        "audit_args": (
            ["--hours", str(seconds // 3600)] if seconds % 3600 == 0
            else ["--minutes", str(seconds // 60)] if seconds % 60 == 0
            else ["--minutes", str(max(1, round(seconds / 60)))]
        ),
    }


def parse_cli_duration(hours=None, minutes=None) -> dict:
    if hours is None and minutes is None:
        hours = 1
    if hours is not None and (not isinstance(hours, int) or hours <= 0):
        raise DurationError("--hours must be a positive integer")
    if minutes is not None and (not isinstance(minutes, int) or minutes <= 0):
        raise DurationError("--minutes must be a positive integer")
    seconds = (0 if hours is None else hours * 3600) + (0 if minutes is None else minutes * 60)
    return window_from_seconds(seconds)


def parse_duration_token(text: str) -> dict:
    if text is None:
        raise DurationError("duration is required")
    raw = str(text).strip()
    if not raw:
        raise DurationError("duration is required")
    if raw.isdigit():
        return parse_cli_duration(hours=int(raw))
    match = TOKEN.match(raw)
    if not match:
        raise DurationError(f"unrecognized duration: {text}")
    count = int(match.group(1))
    if count <= 0:
        raise DurationError("duration must be positive")
    unit = match.group(2).lower()
    return window_from_seconds(count * UNIT_SECONDS[unit])


def _point(value):
    if value is None:
        return None, None, None
    if isinstance(value, bool):
        return None, None, None
    if isinstance(value, (int, float)):
        return float(value), None, None
    if isinstance(value, dict):
        point = value.get("point", value.get("expected", value.get("value")))
        lo, hi = value.get("lo"), value.get("hi")
        return (
            None if point is None else float(point),
            None if lo is None else float(lo),
            None if hi is None else float(hi),
        )
    return None, None, None


def _metric_score(name, expected, actual):
    point, lo, hi = _point(expected)
    actual_n = 0 if actual is None else float(actual)
    if point is None and lo is None and hi is None:
        return {"metric": name, "expected": expected, "actual": actual_n, "status": "unscored"}
    delta = None if point is None else actual_n - point
    if lo is not None and hi is not None:
        hit = lo <= actual_n <= hi
    elif point is not None:
        hit = actual_n == point
    else:
        hit = False
    return {
        "metric": name,
        "expected": point,
        "lo": lo,
        "hi": hi,
        "actual": actual_n,
        "delta": delta,
        "status": "hit" if hit else "miss",
    }


def _pr_key(entry):
    if isinstance(entry, str):
        match = PR_REF.search(entry.replace(" ", ""))
        if not match:
            return None
        repo = match.group("repo")
        return (repo, int(match.group("number")))
    if isinstance(entry, dict):
        repo = entry.get("repo")
        number = entry.get("number", entry.get("pr"))
        if isinstance(number, str):
            parsed = _pr_key(number if "#" in number or repo is None else f"{repo}#{number}")
            if parsed:
                return parsed if repo is None else (repo, parsed[1])
        if repo and number is not None:
            try:
                return (str(repo), int(number))
            except (TypeError, ValueError):
                return None
        if isinstance(entry.get("pr"), str):
            return _pr_key(entry["pr"])
    return None


def _actual_pr_sets(prs):
    merged, opened = set(), set()
    for row in prs or []:
        repo, number, metric = row.get("repo"), row.get("number"), row.get("metric")
        if not repo or number is None:
            continue
        key = (str(repo), int(number))
        short = (str(repo).split("/")[-1], int(number))
        if metric == "merged":
            merged.update((key, short))
        elif metric == "opened":
            opened.update((key, short))
    return merged, opened


def _pr_hit(target, key, merged, opened):
    label = (target or "merged").strip().lower()
    if key is None:
        return "unscored"
    aliases = {key, (key[0].split("/")[-1], key[1])}
    if label in {"merged", "merge", "stage 5", "stage5"}:
        return "hit" if aliases & merged else "miss"
    if label in {"opened", "open"}:
        return "hit" if aliases & opened else "miss"
    if aliases & merged:
        return "hit"
    return "unverified"


def score_forecast(forecast: dict, totals: dict, prs: list) -> dict:
    metrics = [
        _metric_score("merged", forecast.get("expected_merges", forecast.get("merges")), totals.get("merged")),
        _metric_score("opened", forecast.get("expected_opens", forecast.get("opens")), totals.get("opened")),
        _metric_score("main", forecast.get("expected_main_commits", forecast.get("main_commits", forecast.get("main"))), totals.get("main")),
    ]
    merged, opened = _actual_pr_sets(prs)
    targets = []
    for entry in forecast.get("prs") or forecast.get("targets") or []:
        key = _pr_key(entry)
        target = entry.get("target") if isinstance(entry, dict) else "merged"
        status = _pr_hit(target, key, merged, opened)
        targets.append({
            "pr": None if key is None else f"{key[0]}#{key[1]}",
            "target": target,
            "p": entry.get("p") if isinstance(entry, dict) else None,
            "status": status,
        })
    scored = [m for m in metrics if m["status"] in {"hit", "miss"}]
    hits = sum(1 for m in scored if m["status"] == "hit")
    named = [t for t in targets if t["status"] in {"hit", "miss"}]
    named_hits = sum(1 for t in named if t["status"] == "hit")
    return {
        "metrics": metrics,
        "prs": targets,
        "metric_hits": hits,
        "metric_scored": len(scored),
        "pr_hits": named_hits,
        "pr_scored": len(named),
    }


def _parse_time(value):
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, timezone.utc)
    text = str(value).strip()
    if not text:
        return None
    text = text.replace("Z", "+00:00")
    # Cycle stamps like 2026-12-24T10:48-08:00 omit seconds.
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}[+-]\d{2}:\d{2}", text):
        text = text[:16] + ":00" + text[16:]
    try:
        return datetime.fromisoformat(text).astimezone(timezone.utc)
    except ValueError:
        return None


def _forecast_duration_slug(payload: dict, path: Path) -> str | None:
    for key in ("duration", "slug", "window"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            try:
                return parse_duration_token(value).get("slug")
            except DurationError:
                pass
    if payload.get("minutes") and not payload.get("hours"):
        try:
            return parse_cli_duration(minutes=int(payload["minutes"]))["slug"]
        except (DurationError, TypeError, ValueError):
            pass
    if payload.get("hours") is not None:
        try:
            hours = payload["hours"]
            if isinstance(hours, float) and not hours.is_integer():
                return parse_cli_duration(minutes=int(round(hours * 60)))["slug"]
            return parse_cli_duration(hours=int(hours))["slug"]
        except (DurationError, TypeError, ValueError):
            pass
    cycle = str(payload.get("cycle") or "")
    for part in path.parts:
        if re.fullmatch(r"\d+[hms]", part):
            return part
    match = re.search(r"(\d+[hms])", path.name)
    if match:
        return match.group(1)
    match = re.search(r"(\d+[hms])", cycle)
    return match.group(1) if match else None


def _load_json(path: Path):
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return None


def _extract_forecast_json(text: str):
    if "FORECAST_JSON" not in text:
        return None
    fence = re.search(r"FORECAST_JSON\s*```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    blob = fence.group(1) if fence else None
    if blob is None:
        brace = re.search(r"FORECAST_JSON\s*(\{.*\})", text, re.S)
        blob = brace.group(1) if brace else None
    if not blob:
        return None
    try:
        return json.loads(blob)
    except json.JSONDecodeError:
        return None


def iter_forecast_candidates(duration_slug: str, roots=None):
    home = Path.home()
    roots = roots or [
        home / ".local/state/mairon-audit/forecasts",
        home / ".local/state/mairon-cycle",
        home / "roadmap",
    ]
    seen = set()
    for root in roots:
        if not root.exists():
            continue
        if root.is_dir() and root.name == "roadmap":
            paths = list(root.glob("mairon-cycle*.md")) + list(root.glob("*forecast*.json"))
        else:
            paths = list(root.rglob("*")) if root.is_dir() else [root]
        for path in paths:
            if not path.is_file() or path in seen:
                continue
            seen.add(path)
            payload = None
            if path.suffix == ".json":
                payload = _load_json(path)
            elif path.suffix in {".md", ".txt"}:
                try:
                    payload = _extract_forecast_json(path.read_text(encoding="utf-8", errors="replace"))
                except OSError:
                    payload = None
            if not isinstance(payload, dict):
                continue
            if not any(k in payload for k in ("expected_merges", "expected_opens", "expected_main_commits", "prs", "merges")):
                continue
            slug = _forecast_duration_slug(payload, path)
            if slug and slug != duration_slug:
                continue
            if slug is None and duration_slug not in path.parts and duration_slug not in path.name:
                continue
            issued = _parse_time(payload.get("issued_at") or payload.get("cycle") or payload.get("at"))
            yield {
                "path": path,
                "payload": payload,
                "issued": issued,
                "mtime": path.stat().st_mtime,
            }


def find_prior_forecast(duration_slug: str, before_iso: str, roots=None, now=None):
    # A forecast issued during the audit window still counts: last-N vs forecast
    # scores the forecast that covered this window, even if it was written mid-window.
    cutoff_dt = _parse_time(before_iso)
    if cutoff_dt is not None:
        cutoff = cutoff_dt.timestamp()
    else:
        cutoff = time.time() if now is None else float(now)
    prior = []
    for item in iter_forecast_candidates(duration_slug, roots=roots):
        issued = item["issued"]
        stamp = issued.timestamp() if issued else item["mtime"]
        if stamp > cutoff + 1:
            continue
        prior.append((stamp, item))
    if not prior:
        return None
    prior.sort(key=lambda row: row[0], reverse=True)
    return prior[0][1]


def format_forecast_markdown(duration_slug: str, found, score) -> list[str]:
    if not found:
        return [f"No prior forecast for {duration_slug}.", ""]
    path = found["path"]
    lines = [
        f"Forecast vs actual ({duration_slug}) from `{path}`:",
        "",
        "| Metric | Expected | Actual | Delta | Result |",
        "|---|---:|---:|---:|---|",
    ]
    for row in score["metrics"]:
        expected = "n/a" if row.get("expected") is None else str(row["expected"]).rstrip("0").rstrip(".")
        if row.get("lo") is not None and row.get("hi") is not None:
            expected = f"{expected} ({row['lo']:g}–{row['hi']:g})"
        delta = "n/a" if row.get("delta") is None else f"{row['delta']:+g}"
        actual = row.get("actual")
        actual_s = "n/a" if actual is None else f"{actual:g}"
        lines.append(f"| {row['metric']} | {expected} | {actual_s} | {delta} | {row['status']} |")
    if score["prs"]:
        lines += ["", "Named PR targets:"]
        for row in score["prs"]:
            lines.append(f"- {row['pr'] or 'unknown'} → {row['target']}: {row['status']}")
    lines += [
        "",
        f"Metric hits {score['metric_hits']}/{score['metric_scored']}; named PR hits {score['pr_hits']}/{score['pr_scored']}.",
        "",
    ]
    return lines


def compare_audit_to_forecast(duration_slug: str, before_iso: str, totals: dict, prs: list, roots=None):
    found = find_prior_forecast(duration_slug, before_iso, roots=roots)
    if not found:
        return None, None, format_forecast_markdown(duration_slug, None, None)
    score = score_forecast(found["payload"], totals, prs)
    return found, score, format_forecast_markdown(duration_slug, found, score)


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description="Parse a mairon-loop duration or score a forecast")
    sub = parser.add_subparsers(dest="cmd", required=True)
    parse_p = sub.add_parser("parse")
    parse_p.add_argument("duration")
    args = parser.parse_args(argv)
    if args.cmd == "parse":
        print(json.dumps(parse_duration_token(args.duration)))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
