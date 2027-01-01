#!/usr/bin/env python3
"""Cycle input collector and forecast accuracy scorer (bd-kzjr, stdlib only)."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

DEFAULT_REPOS = (
    "worldarchitect.ai",
    "worldai_frontend",
    "ai_pet",
    "mairon",
    "worldai_2d",
    "disk_magician",
    "jleechan-skills",
)
Runner = Callable[..., subprocess.CompletedProcess]


def _parse_iso(value: str | None) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def parse_df_k(output: str, mount: str = "/") -> dict[str, Any]:
    """Parse POSIX `df -k` output into GiB headroom metrics."""
    if not isinstance(output, str):
        return {"unverified": True, "error": "empty df output", "mount": mount}
    lines = [ln.strip() for ln in output.splitlines() if ln.strip()]
    if len(lines) < 2:
        return {"unverified": True, "error": "empty df output", "mount": mount}
    parts = lines[-1].split(maxsplit=5)
    if len(parts) < 6:
        return {"unverified": True, "error": "malformed df output", "mount": mount}
    try:
        total_kb, used_kb, avail_kb = int(parts[1]), int(parts[2]), int(parts[3])
    except ValueError:
        return {"unverified": True, "error": "non-integer df blocks", "mount": mount}
    if min(total_kb, used_kb, avail_kb) < 0:
        return {"unverified": True, "error": "negative df blocks", "mount": mount}
    pct_raw = parts[4].rstrip("%")
    used_pct = int(pct_raw) if pct_raw.isdigit() else None
    gib = 1024 * 1024
    return {
        "unverified": False,
        "mount": parts[5],
        "total_gib": round(total_kb / gib, 2),
        "used_gib": round(used_kb / gib, 2),
        "free_gib": round(avail_kb / gib, 2),
        "used_pct": used_pct,
    }


def capture_disk_headroom(path: str = "/", runner: Runner = subprocess.run) -> dict[str, Any]:
    """Collect free disk headroom for `path` via `df -k`."""
    try:
        proc = runner(["df", "-Pk", path], capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"unverified": True, "error": str(exc), "mount": path}
    if proc.returncode != 0:
        return {"unverified": True, "error": (proc.stderr or f"exit {proc.returncode}").strip(), "mount": path}
    return parse_df_k(proc.stdout, mount=path)


def _search_total_count(query: str, runner: Runner) -> dict[str, Any]:
    encoded = urllib.parse.quote(query, safe="")
    cmd = ["gh", "api", f"search/issues?q={encoded}&per_page=1"]
    try:
        proc = runner(cmd, capture_output=True, text=True, timeout=20, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"count": None, "incomplete": True, "error": str(exc)}
    if proc.returncode != 0:
        return {"count": None, "incomplete": True, "error": (proc.stderr or f"exit {proc.returncode}").strip()[:160]}
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        return {"count": None, "incomplete": True, "error": "invalid_json"}
    total_count = data.get("total_count") if isinstance(data, dict) else None
    if isinstance(total_count, bool) or not isinstance(total_count, int) or total_count < 0:
        return {"count": None, "incomplete": True, "error": "missing_total_count"}
    return {"count": total_count, "incomplete": bool(data.get("incomplete_results"))}


def fetch_pr_backlog_counts(
    repos: Sequence[str] = DEFAULT_REPOS,
    *,
    org: str = "jleechanorg",
    runner: Runner = subprocess.run,
) -> dict[str, Any]:
    """Fetch uncapped ready and draft PR backlog counts using GitHub search total_count."""
    per_repo: dict[str, dict[str, Any]] = {}
    totals = {"open": 0, "ready": 0, "draft": 0}
    any_unverified = False
    for repo in repos:
        base = f"repo:{org}/{repo} is:pr is:open"
        open_r = _search_total_count(base, runner)
        ready_r = _search_total_count(f"{base} -is:draft", runner)
        draft_r = _search_total_count(f"{base} is:draft", runner)
        incomplete = open_r["incomplete"] or ready_r["incomplete"] or draft_r["incomplete"]
        counts = (open_r["count"], ready_r["count"], draft_r["count"])
        consistent = all(c is not None for c in counts) and ready_r["count"] + draft_r["count"] == open_r["count"]
        if incomplete or not consistent:
            any_unverified = True
        per_repo[repo] = {
            "open": open_r["count"],
            "ready": ready_r["count"],
            "draft": draft_r["count"],
            "incomplete": incomplete,
            "consistent": consistent,
        }
        if all(c is not None for c in counts):
            totals["open"] += open_r["count"]
            totals["ready"] += ready_r["count"]
            totals["draft"] += draft_r["count"]
    return {"org": org, "source": "github_search_total_count", "unverified": any_unverified, "totals": totals, "repos": per_repo}


def extract_renewal_assumptions(
    p0: dict[str, Any] | None,
    *,
    now: datetime | None = None,
    horizon_end: datetime | None = None,
) -> dict[str, Any]:
    """Build explicit no-renewal vs renewed assumptions from p0 autonomy_timebox."""
    ts = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    tb = (p0 or {}).get("autonomy_timebox") if isinstance(p0, dict) else None
    if not isinstance(tb, dict):
        return {
            "state": "MISSING",
            "approved_until": None,
            "covers_full_horizon": False,
            "scenarios": {"no_renewal": {"stops_at": None}, "renewed": {"assumes_extension_past": None}},
        }
    until = _parse_iso(tb.get("approved_until"))
    state = str(tb.get("state") or "UNKNOWN")
    active = until is not None and ts < until and not state.upper().startswith(("PAUSED", "EXPIRED", "STOPPED", "HALTED", "REVOKED"))
    covers = bool(active and horizon_end is not None and until >= horizon_end) if horizon_end else None
    return {
        "state": state,
        "approved_until": tb.get("approved_until"),
        "renewed_at": tb.get("renewed_at"),
        "active": active,
        "covers_full_horizon": covers,
        "scenarios": {
            "no_renewal": {"stops_at": tb.get("approved_until")},
            "renewed": {"assumes_extension_past": tb.get("approved_until")},
        },
    }


def windows_overlap(a_start: datetime, a_end: datetime, b_start: datetime, b_end: datetime) -> bool:
    return a_start < b_end and b_start < a_end


def evaluate_forecast_windows(
    windows: Sequence[dict[str, Any]],
    *,
    baseline_merges_per_hour: float | None = None,
) -> dict[str, Any]:
    """Score aggregate merge forecasts and named decisions separately; never sum overlapping windows."""
    parsed: list[tuple[dict[str, Any], datetime, datetime]] = []
    for w in windows:
        s, e = _parse_iso(w["start"]), _parse_iso(w["end"])
        if s is None or e is None or e <= s:
            raise ValueError(f"invalid window bounds: {w.get('id')}")
        parsed.append((w, s, e))
    overlaps: list[tuple[str, str]] = []
    for i in range(len(parsed)):
        for j in range(i + 1, len(parsed)):
            if windows_overlap(parsed[i][1], parsed[i][2], parsed[j][1], parsed[j][2]):
                overlaps.append((str(parsed[i][0]["id"]), str(parsed[j][0]["id"])))

    aggregate_rows: list[dict[str, Any]] = []
    named_terms: list[float] = []
    for idx, (w, s, e) in enumerate(parsed):
        hours = (e - s).total_seconds() / 3600.0
        pred = w["predicted_merges"]
        actual = w["actual_merges"]
        lo = w.get("lo", pred)
        hi = w.get("hi", pred)
        base_rate = w.get("baseline_merges_per_hour", baseline_merges_per_hour)
        if base_rate is None and idx > 0:
            prev_w, prev_s, prev_e = parsed[idx - 1]
            prev_h = (prev_e - prev_s).total_seconds() / 3600.0
            base_rate = prev_w["actual_merges"] / prev_h if prev_h > 0 else None
        base_pred = round(base_rate * hours, 2) if base_rate is not None else None
        abs_err = abs(actual - pred)
        base_err = round(abs(actual - base_pred), 2) if base_pred is not None else None
        aggregate_rows.append({
            "id": w["id"],
            "hours": round(hours, 2),
            "predicted": pred,
            "lo": lo,
            "hi": hi,
            "actual": actual,
            "delta": actual - pred,
            "abs_err": abs_err,
            "in_range": lo <= actual <= hi,
            "observed_rate_per_hour": round(actual / hours, 2),
            "baseline_predicted": base_pred,
            "baseline_abs_err": base_err,
            "beats_baseline": (abs_err < base_err) if base_err is not None else None,
        })
        for item in w.get("named", ()):
            p, hit = float(item["p"]), 1.0 if item["actual"] else 0.0
            named_terms.append((hit - p) ** 2)

    sum_allowed = len(overlaps) == 0
    base_errs = [r["baseline_abs_err"] for r in aggregate_rows if r["baseline_abs_err"] is not None]
    return {
        "aggregate": aggregate_rows,
        "named_decisions": {
            "count": len(named_terms),
            "brier": round(sum(named_terms) / len(named_terms), 4) if named_terms else None,
        },
        "overlapping_pairs": overlaps,
        "sum_allowed": sum_allowed,
        "total_actual_merges": sum(r["actual"] for r in aggregate_rows) if sum_allowed else None,
        "mean_abs_err": round(sum(r["abs_err"] for r in aggregate_rows) / len(aggregate_rows), 2) if aggregate_rows else None,
        "baseline_mean_abs_err": round(sum(base_errs) / len(base_errs), 2) if base_errs else None,
        "range_hit_rate": round(sum(1 for r in aggregate_rows if r["in_range"]) / len(aggregate_rows), 2) if aggregate_rows else None,
    }


def fetch_recent_merge_rates(
    *,
    org: str = "jleechanorg",
    now: datetime | None = None,
    windows_hours: Sequence[int] = (4, 12, 24),
    runner: Runner = subprocess.run,
) -> dict[str, Any]:
    """Fetch recent org-wide PR merge counts and merges/hour without summing overlapping windows."""
    ts = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    rates: dict[str, dict[str, Any]] = {}
    any_unverified = False
    for hours in windows_hours:
        since = (ts - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
        res = _search_total_count(f"org:{org} is:pr merged:>={since}", runner)
        cnt = res["count"]
        if res["incomplete"] or cnt is None:
            any_unverified = True
        rates[f"{hours}h"] = {"hours": hours, "merged": cnt, "rate_per_hour": round(cnt / hours, 2) if cnt is not None else None, "incomplete": res["incomplete"]}
    return {"org": org, "source": "github_search_total_count", "overlapping": True, "sum_allowed": False, "unverified": any_unverified, "windows": rates}


_MAIN_CI_FAILURES = frozenset(("failure", "timed_out", "action_required", "startup_failure"))
_MAIN_CI_OTHER = frozenset(("cancelled", "skipped", "neutral", "stale"))
_MAIN_CI_PENDING = frozenset(("queued", "in_progress", "requested", "waiting", "pending"))
# Push, schedule and workflow_dispatch carry the pushed/directly selected ref.
# workflow_run and repository_dispatch can use default-main
# SHA/ref without proving the triggering work was on main:
# https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows
_MAIN_CI_EVENTS = frozenset(("push", "schedule", "workflow_dispatch"))
_INDIRECT_EVENTS = frozenset(("workflow_run", "repository_dispatch"))
_PR_EVENTS = frozenset(("pull_request", "pull_request_target", "merge_group"))


def _gh_json(path: str, runner: Runner) -> tuple[dict[str, Any] | None, str | None]:
    try:
        proc = runner(["gh", "api", path], capture_output=True, text=True, timeout=20, check=False)
    except subprocess.TimeoutExpired:
        return None, "timeout"
    except (OSError, subprocess.SubprocessError):
        return None, "command_error"
    if proc.returncode:
        return None, f"exit_{proc.returncode}"
    try:
        data = json.loads(proc.stdout)
    except (TypeError, ValueError):
        return None, "invalid_json"
    return (data, None) if isinstance(data, dict) else (None, "invalid_json")


def _main_sha(path: str, runner: Runner) -> tuple[str | None, str | None]:
    data, error = _gh_json(path, runner)
    obj = (data or {}).get("object")
    sha = obj.get("sha") if isinstance(obj, dict) else None
    if ((data or {}).get("ref") != "refs/heads/main" or not isinstance(obj, dict)
            or obj.get("type") != "commit" or not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha)):
        return None, error or "invalid_main_ref"
    return sha, None


def _latest_main_runs(rows: list[Any], sha: str, repository: str) -> tuple[list[dict[str, Any]], int] | None:
    """Select latest direct main runs by workflow ID; count unknown indirect provenance."""
    latest: dict[int, dict[str, Any]] = {}
    indirect = 0
    for row in rows:
        if not isinstance(row, dict):
            return None
        event = row.get("event")
        if isinstance(event, str) and event in _PR_EVENTS:
            continue
        if isinstance(event, str) and event in _INDIRECT_EVENTS:
            indirect += 1
            continue
        ids = [row.get(k) for k in ("id", "workflow_id", "run_number", "run_attempt")]
        head_repo = row.get("head_repository")
        if (not isinstance(event, str) or event not in _MAIN_CI_EVENTS
                or row.get("head_sha") != sha or row.get("head_branch") != "main"
                or not isinstance(head_repo, dict) or head_repo.get("full_name") != repository
                or any(type(x) is not int or x <= 0 for x in ids)):
            return None
        name, status, conclusion = (row.get(k) for k in ("name", "status", "conclusion"))
        if not isinstance(name, str) or not name or not isinstance(status, str):
            return None
        if status == "completed":
            if not isinstance(conclusion, str) or conclusion not in _MAIN_CI_FAILURES | _MAIN_CI_OTHER | {"success"}:
                return None
        elif status not in _MAIN_CI_PENDING or conclusion is not None:
            return None
        run = dict(zip(("run_id", "workflow_id", "run_number", "run_attempt"), ids))
        run.update(name=name, status=status, conclusion=conclusion, event=event)
        key = run["workflow_id"]
        rank = (run["run_number"], run["run_attempt"])
        previous = latest.get(key)
        if previous is None or rank > (previous["run_number"], previous["run_attempt"]):
            latest[key] = run
        elif rank == (previous["run_number"], previous["run_attempt"]) and previous != run:
            return None
    return [latest[k] for k in sorted(latest)], indirect


def _repo_main_ci(repository: str, runner: Runner) -> dict[str, Any]:
    ref = f"repos/{repository}/git/ref/heads/main"
    sha, error = _main_sha(ref, runner)
    report: dict[str, Any] = {"main_sha": sha, "status": "unverified", "unverified": True,
                              "failures": [], "latest": [], "indirect_unverified_count": 0}
    if error:
        return dict(report, error=error)
    data, error = _gh_json(f"repos/{repository}/actions/runs?branch=main&head_sha={sha}&per_page=100", runner)
    if error:
        return dict(report, error=error)
    rows, count = (data or {}).get("workflow_runs"), (data or {}).get("total_count")
    # One bounded page. An incomplete set cannot establish latest or healthy.
    if ((data or {}).get("incomplete_results") or not isinstance(rows, list)
            or type(count) is not int or count != len(rows) or count > 100):
        return dict(report, error="incomplete_runs")
    observed = _latest_main_runs(rows, sha, repository)
    if observed is None:
        return dict(report, error="invalid_run_scope_or_state")
    latest, indirect = observed
    current, error = _main_sha(ref, runner)
    if error or current != sha:
        return dict(report, error=error or "main_moved")
    if indirect:
        report.update(indirect_unverified_count=indirect, error="indirect_event_provenance")
    if not latest:
        return report if indirect else dict(report, status="no_runs", error="no_current_main_runs")
    failures = [run for run in latest if run["conclusion"] in _MAIN_CI_FAILURES]
    status = ("failing" if failures else "pending" if any(run["status"] != "completed" for run in latest)
              else "unverified" if indirect else "completed_non_success" if any(run["conclusion"] != "success" for run in latest)
              else "observed_success")
    return dict(report, status=status, unverified=bool(indirect), failures=failures, latest=latest)


def fetch_current_main_ci(repos: Sequence[str] = DEFAULT_REPOS, *, org: str = "jleechanorg",
                          runner: Runner = subprocess.run) -> dict[str, Any]:
    """Direct push/schedule/manual-main observations, not required-check/branch-green authority."""
    reports = {repo: _repo_main_ci(f"{org}/{repo}", runner) for repo in repos}
    return {"org": org, "unverified": any(r["unverified"] for r in reports.values()),
            "failing_repos": [repo for repo, report in reports.items() if report["failures"]],
            "repos": reports}


def collect_cycle_extras(p0_path: Path | None = None, *, now: datetime | None = None, runner: Runner = subprocess.run) -> dict[str, Any]:
    ts = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    p0 = None
    if p0_path and p0_path.is_file():
        try:
            p0 = json.loads(p0_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            p0 = None
    merge_rates = fetch_recent_merge_rates(now=ts, runner=runner)
    r12 = (merge_rates["windows"].get("12h") or {}).get("rate_per_hour")
    # macOS's sealed system root is not the writable Data volume.
    disk_path = "/System/Volumes/Data" if sys.platform == "darwin" else "/"
    disk = capture_disk_headroom(disk_path, runner=runner)
    if not disk["unverified"] and disk["mount"] != disk_path:
        disk = {"unverified": True, "error": "expected volume not mounted", "mount": disk_path}
    return {
        "collected_at": ts.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "disk": disk,
        "pr_backlog": fetch_pr_backlog_counts(runner=runner),
        "main_ci": fetch_current_main_ci(runner=runner),
        "recent_merge_rates": merge_rates,
        "prior_window_baseline": {"basis": "recent_12h_rate", "rate_per_hour": r12, "projected_4h": round(r12 * 4, 1) if r12 is not None else None, "projected_12h": round(r12 * 12, 1) if r12 is not None else None},
        "renewal_assumptions": extract_renewal_assumptions(p0, now=ts),
    }


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("collect")
    c.add_argument("--p0", type=Path, default=None)
    c.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    if args.cmd == "collect":
        payload = collect_cycle_extras(args.p0)
        args.out.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
