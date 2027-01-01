#!/usr/bin/env python3
"""Deterministic 0-LLM saturation watchdog for Mairon orchestrator state.

Checks Gemini agent approval window and receipt freshness, orchestrator JSON
freshness, Tailscale status, and launchd jobs, then atomically writes a <1KB
snapshot with a deterministic alert fingerprint.

Never prints raw secrets, tokens, or door URLs. Never modifies config.json.
Never calls killall.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Sequence
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_ORCH_DIR = Path.home() / ".local" / "state" / "mairon-orch"
DEFAULT_GEMINI_DIR = Path.home() / ".local" / "state" / "gemini-agent"
DEFAULT_CYCLE_DIR = Path.home() / ".local" / "state" / "mairon-cycle"
CYCLE_WINDOWS = ("4h", "12h")
_QUOTA_RE = re.compile(
    r"(?:hit your (?:weekly|daily|usage|rate) limit|weekly limit|quota exceeded|rate limit reached)",
    re.I,
)
_RESET_RE = re.compile(
    r"resets\s+([A-Z][a-z]{2,8}\s+\d{1,2}(?:,?\s+\d{4})?\s+at\s+\d{1,2}(?::\d{2})?\s*(?:am|pm)?\s*\([^)]+\))",
    re.I,
)
_RESET_PARTS_RE = re.compile(
    r"^([A-Z][a-z]{2,8})\s+(\d{1,2})(?:,?\s+(\d{4}))?\s+at\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\s*\(([^)]+)\)$",
    re.I,
)
_CYCLE_DONE_RE = re.compile(r"CYCLE_DONE\s+(\S+)\s+(\S+)")
_PAUSED_PREFIXES = ("PAUSED", "EXPIRED", "STOPPED", "HALTED", "REVOKED")
DEFAULT_ORCH_NAMES = ("p0", "p1", "cloud")
GEMINI_SEATS = ("G1", "G2", "G3")
DEFAULT_LAUNCHD_LABELS = (
    "com.jleechanorg.dot-door",
    "org.jleechan.gemini-activity",
    "org.prw.pr-stage5-scanner",
)
DEFAULT_CMUX_TARGETS = (
    "surface:1000500289",
    "surface:1000500207",
)

APPROVED_SOON_MINUTES = 60
RECEIPT_MAX_AGE_MINUTES = 40
ORCH_MAX_AGE_MINUTES = 60
NEEDS_APPROVAL_STUCK_COUNT = 3
FLATLINE_MIN_COUNT = 6
FLATLINE_MIN_SPAN_MINUTES = 60
MAX_SNAPSHOT_BYTES = 1024
SUBPROCESS_TIMEOUT_S = 10
ENV_GEMINI_RECEIPTS_PATHS = ("MAIRON_GEMINI_RECEIPTS_PATH", "GEMINI_RECEIPTS_PATH")

Runner = Callable[..., subprocess.CompletedProcess]


def parse_iso_utc(value: Any) -> datetime | None:
    """Parse an ISO-8601 timestamp string into a UTC-aware datetime."""
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def format_iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def check_gemini_config(
    path: Path, now: datetime, soon_minutes: int = APPROVED_SOON_MINUTES
) -> tuple[list[str], int | None]:
    """Read only approved_until from gemini-agent config.json."""
    if not path.is_file():
        return ["gemini_config_missing"], None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ["gemini_config_invalid"], None
    if not isinstance(data, dict):
        return ["gemini_config_invalid"], None
    approved_until = parse_iso_utc(data.get("approved_until"))
    if approved_until is None:
        return ["gemini_approved_until_missing"], None
    remaining_min = int((approved_until - now).total_seconds() // 60)
    if approved_until <= now:
        return ["gemini_approved_until_expired"], remaining_min
    if approved_until < now + timedelta(minutes=soon_minutes):
        return ["gemini_approved_until_expiring_soon"], remaining_min
    alerts: list[str] = []
    for agent in data.get("agents") or []:
        if not isinstance(agent, dict):
            continue
        alias = str(agent.get("alias") or "unknown")
        instr = str(agent.get("instructions") or "")
        for stamp in re.findall(r"\b(20\d{6}T\d{4})Z\b", instr):
            try:
                ts = datetime.strptime(stamp, "%Y%m%dT%H%M").replace(tzinfo=timezone.utc)
            except ValueError:
                continue
            if now - ts > timedelta(hours=12):
                alerts.append(f"gemini_config_stale_instruction:{alias}")
                break
    return alerts, remaining_min


def check_gemini_receipts(
    path: Path, now: datetime, max_age_minutes: int = RECEIPT_MAX_AGE_MINUTES
) -> tuple[list[str], int | None]:
    """Check age of the last entry's timestamp in receipts.jsonl."""
    if not path.is_file():
        return ["gemini_receipts_missing"], None
    try:
        lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    except OSError:
        return ["gemini_receipts_invalid"], None
    if not lines:
        return ["gemini_receipts_empty"], None
    try:
        entry = json.loads(lines[-1])
    except ValueError:
        return ["gemini_receipts_invalid"], None
    if not isinstance(entry, dict):
        return ["gemini_receipts_invalid"], None
    ts = parse_iso_utc(entry.get("time"))
    if ts is None:
        return ["gemini_receipts_invalid"], None
    age_min = max(0, int((now - ts).total_seconds() // 60))
    if now - ts > timedelta(minutes=max_age_minutes):
        return ["gemini_receipts_stale"], age_min
    return [], age_min


def resolve_receipts_path(
    gemini_dir: Path, receipts_path: Path | None = None
) -> Path:
    """Resolve the Gemini receipts.jsonl path with arg and env overrides."""
    if receipts_path is not None:
        return receipts_path
    for env_name in ENV_GEMINI_RECEIPTS_PATHS:
        override = os.environ.get(env_name, "").strip()
        if override:
            return Path(override)
    return gemini_dir / "receipts.jsonl"


def _as_non_bool_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def parse_valid_gemini_receipts(
    path: Path,
) -> dict[str, list[tuple[datetime, int, dict[str, Any]]]]:
    """Parse receipts.jsonl into per-agent chronological lists of valid entries."""
    if not path.is_file():
        return {}
    try:
        raw_lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}

    by_agent: dict[str, list[tuple[datetime, int, dict[str, Any]]]] = {}
    for idx, line in enumerate(raw_lines):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            entry = json.loads(stripped)
        except ValueError:
            continue
        if not isinstance(entry, dict):
            continue
        agent = entry.get("agent")
        if not isinstance(agent, str) or not agent.strip():
            continue
        ts = parse_iso_utc(entry.get("time"))
        if ts is None:
            continue
        by_agent.setdefault(agent.strip(), []).append((ts, idx, entry))

    for entries in by_agent.values():
        entries.sort(key=lambda item: (item[0], item[1]))
    return by_agent


def check_gemini_receipt_trends(
    path: Path,
    *,
    stuck_count: int = NEEDS_APPROVAL_STUCK_COUNT,
    flatline_count: int = FLATLINE_MIN_COUNT,
    flatline_min_span_minutes: int = FLATLINE_MIN_SPAN_MINUTES,
) -> tuple[list[str], dict[str, dict[str, int]], dict[str, dict[str, int]]]:
    """Check receipts.jsonl for consecutive stuck Needs-approval and flatline active counts."""
    by_agent = parse_valid_gemini_receipts(path)
    alerts: list[str] = []
    stuck_detail: dict[str, dict[str, int]] = {}
    flatline_detail: dict[str, dict[str, int]] = {}
    min_span = timedelta(minutes=flatline_min_span_minutes)

    for agent, entries in sorted(by_agent.items()):
        readable_entries = [
            item for item in entries if item[2].get("action") != "unverified"
        ]
        if readable_entries:
            auth_prompts = _as_non_bool_int(readable_entries[-1][2].get("authPrompts"))
            if auth_prompts is not None and auth_prompts > 0:
                alerts.append(f"gemini_auth_prompt:{agent}")
        if len(readable_entries) >= stuck_count:
            latest_stuck = readable_entries[-stuck_count:]
            counts = [
                (
                    _as_non_bool_int(item[2].get("needsApprovalFound")),
                    _as_non_bool_int(item[2].get("needsApprovalRemaining")),
                )
                for item in latest_stuck
            ]
            if all(
                found is not None and found > 0 and remaining is not None and remaining > 0
                for found, remaining in counts
            ):
                last_found, last_remaining = counts[-1]
                assert last_found is not None and last_remaining is not None
                stuck_detail[agent] = {
                    "found": last_found,
                    "remaining": last_remaining,
                }

        active_reads: list[tuple[datetime, int]] = []
        for ts, _, entry in readable_entries:
            active_val = _as_non_bool_int(entry.get("active"))
            if active_val is not None:
                active_reads.append((ts, active_val))

        if len(active_reads) >= flatline_count:
            latest_reads = active_reads[-flatline_count:]
            active_values = {val for _, val in latest_reads}
            span = latest_reads[-1][0] - latest_reads[0][0]
            if len(active_values) == 1 and span >= min_span:
                alerts.append(f"gemini_flatline:{agent}")
                flatline_detail[agent] = {
                    "active": latest_reads[-1][1],
                    "reads": len(latest_reads),
                    "span_min": int(span.total_seconds() // 60),
                }

    if stuck_detail:
        alerts.append("gemini_needs_approval_stuck")

    return alerts, stuck_detail, flatline_detail


def check_cloud_healthy_unverified(
    cloud_path: Path,
    receipts_path: Path,
    seats: Sequence[str] = GEMINI_SEATS,
) -> tuple[list[str], dict[str, str]]:
    """Flag Gemini seats marked HEALTHY in cloud.json despite unverified/null/all-blocked reads."""
    if not cloud_path.is_file():
        return [], {}
    try:
        cloud_data = json.loads(cloud_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [], {}
    if not isinstance(cloud_data, dict):
        return [], {}
    seats_map = cloud_data.get("seats")
    if not isinstance(seats_map, dict):
        return [], {}

    by_agent = parse_valid_gemini_receipts(receipts_path)
    alerts: list[str] = []
    detail: dict[str, str] = {}

    for seat in seats:
        seat_info = seats_map.get(seat)
        if not isinstance(seat_info, dict) or seat_info.get("s") != "HEALTHY":
            continue
        entries = by_agent.get(seat)
        if not entries:
            continue

        latest = entries[-1][2]
        if latest.get("action") == "unverified":
            alerts.append(f"cloud_healthy_unverified:{seat}")
            detail[seat] = "unverified"
            continue
        if "active" in latest and latest.get("active") is None:
            alerts.append(f"cloud_healthy_unverified:{seat}")
            detail[seat] = "active_null"
            continue

        readable_entries = [
            entry
            for _, _, entry in entries
            if entry.get("action") != "unverified"
            and _as_non_bool_int(entry.get("active")) is not None
        ]
        if not readable_entries:
            continue
        latest_valid = readable_entries[-1]
        active_val = _as_non_bool_int(latest_valid.get("active"))
        remaining = _as_non_bool_int(latest_valid.get("needsApprovalRemaining"))
        needs_approval = _as_non_bool_int(latest_valid.get("needsApproval"))
        if (
            active_val is not None
            and remaining is not None
            and needs_approval is not None
            and remaining > 0
            and needs_approval == active_val
        ):
            alerts.append(f"cloud_healthy_unverified:{seat}")
            detail[seat] = "all_blocked"

    return alerts, detail


def _parse_reset_time(raw: str, ref: datetime) -> str | None:
    m = _RESET_PARTS_RE.match(raw.strip())
    if not m:
        return None
    mon_s, day_s, year_s, hr_s, min_s, ampm, tz_name = m.groups()
    try:
        tz = ZoneInfo(tz_name.strip())
    except (ZoneInfoNotFoundError, ValueError):
        return None
    try:
        month = datetime.strptime(mon_s[:3].title(), "%b").month
    except ValueError:
        return None
    hour = int(hr_s)
    minute = int(min_s or "0")
    if ampm:
        ap = ampm.lower()
        if ap == "pm" and hour < 12:
            hour += 12
        elif ap == "am" and hour == 12:
            hour = 0
    year = int(year_s) if year_s else ref.astimezone(tz).year
    try:
        local_dt = datetime(year, month, int(day_s), hour, minute, tzinfo=tz)
    except ValueError:
        return None
    if not year_s:
        ref_utc = ref.astimezone(timezone.utc)
        delta_days = (local_dt.astimezone(timezone.utc) - ref_utc).days
        if delta_days < -180:
            local_dt = local_dt.replace(year=year + 1)
        elif delta_days > 180:
            local_dt = local_dt.replace(year=year - 1)
    return format_iso_utc(local_dt)


def parse_quota_error(
    text: str, reference_utc: datetime | None = None
) -> dict[str, Any] | None:
    """Detect analyst quota exhaustion text and parse any provider reset time."""
    if not text or not _QUOTA_RE.search(text):
        return None
    ref = (reference_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    first_line = next((ln.strip() for ln in text.splitlines() if _QUOTA_RE.search(ln)), "")
    rm = _RESET_RE.search(text)
    reset_raw = rm.group(1).strip() if rm else None
    reset_at = _parse_reset_time(reset_raw, ref) if reset_raw else None
    return {
        "quota_exhausted": True,
        "error": first_line[:240],
        "reset_raw": reset_raw,
        "reset_at": reset_at,
    }


def _read_cycle_time(run_dir: Path, filename: str) -> datetime | None:
    p = run_dir / filename
    if not p.is_file():
        return None
    raw = p.read_text(encoding="utf-8", errors="replace").strip()
    if not raw:
        return None
    dt = parse_iso_utc(raw)
    if dt is not None:
        return dt
    for fmt in ("%a %b %d %H:%M:%S %Z %Y", "%a %b %d %H:%M:%S %Y"):
        try:
            return datetime.strptime(raw, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _autonomy_authorized(orch_dir: Path | None, now: datetime) -> bool:
    if orch_dir is None:
        return False
    p0_path = orch_dir / "p0.json"
    try:
        p0 = json.loads(p0_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    tb = p0.get("autonomy_timebox") if isinstance(p0, dict) else None
    if not isinstance(tb, dict):
        return False
    state_val = str(tb.get("state") or "").strip().upper()
    if any(state_val.startswith(p) for p in _PAUSED_PREFIXES):
        return False
    raw_until = tb.get("approved_until")
    if not isinstance(raw_until, str) or not raw_until.strip():
        return False
    try:
        until = datetime.fromisoformat(raw_until.strip().replace("Z", "+00:00"))
    except ValueError:
        return False
    return until.tzinfo is not None and now < until.astimezone(timezone.utc)


def _iter_cycle_runs(cycle_dir: Path) -> list[tuple[str, Path]]:
    if not cycle_dir.is_dir():
        return []
    candidates: list[tuple[str, Path]] = []
    if any((cycle_dir / w).is_dir() for w in CYCLE_WINDOWS):
        for w in CYCLE_WINDOWS:
            wdir = cycle_dir / w
            if wdir.is_dir():
                for child in wdir.iterdir():
                    if child.is_dir() and re.match(r"^\d{8}T\d{4}$", child.name):
                        candidates.append((w, child))
    else:
        window = cycle_dir.name if cycle_dir.name in CYCLE_WINDOWS else "cycle"
        for child in cycle_dir.iterdir():
            if child.is_dir() and re.match(r"^\d{8}T\d{4}$", child.name):
                candidates.append((window, child))
    candidates.sort(key=lambda item: (item[1].name, item[0]))
    return candidates


def _inspect_cycle_run(window: str, run_dir: Path, ref_now: datetime) -> dict[str, Any]:
    stages_data: dict[str, Any] = {}
    sp = run_dir / "stages.json"
    if sp.is_file():
        try:
            loaded = json.loads(sp.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                stages_data = loaded
        except (OSError, ValueError):
            pass
    started = _read_cycle_time(run_dir, "started")
    failed = _read_cycle_time(run_dir, "failed")
    completed = _read_cycle_time(run_dir, "completed")
    skipped = (run_dir / "skipped").is_file()
    out_path = run_dir / "cycle.out"
    err_path = run_dir / "cycle.err"
    out_text = out_path.read_text(encoding="utf-8", errors="replace") if out_path.is_file() else ""
    err_text = err_path.read_text(encoding="utf-8", errors="replace") if err_path.is_file() else ""
    done_m = _CYCLE_DONE_RE.search(out_text)
    analysis = (stages_data.get("stages") or {}).get("analysis") or {}
    pub = (stages_data.get("stages") or {}).get("publication") or {}
    report_path = done_m.group(1) if done_m else pub.get("report_path")
    commit_url = done_m.group(2) if done_m else pub.get("commit_url")
    verified_report = bool(completed and not skipped and report_path and commit_url)
    quota = None if verified_report else parse_quota_error(out_text + "\n" + err_text, failed or started or ref_now)
    if quota is None and not verified_report and analysis.get("status") == "quota_exhausted":
        quota = {
            "quota_exhausted": True,
            "error": str(analysis.get("error") or "quota_exhausted"),
            "reset_raw": analysis.get("reset_raw"),
            "reset_at": analysis.get("reset_at"),
        }
    return {
        "window": window,
        "run": run_dir.name,
        "started_at": format_iso_utc(started) if started else None,
        "completed_at": format_iso_utc(completed) if completed else None,
        "failed_at": format_iso_utc(failed) if failed else None,
        "skipped": skipped,
        "quota": quota,
        "report_path": report_path,
        "commit_url": commit_url,
        "verified_report": verified_report,
        "stages": stages_data.get("stages") if stages_data else None,
    }


def _write_json_atomic(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".incident.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def check_cycle_quota(
    cycle_dir: Path | None,
    *,
    orch_dir: Path | None = None,
    incident_path: Path | None = None,
    authorized: bool | None = None,
    now: datetime | None = None,
    dry_run: bool = False,
) -> tuple[list[str], dict[str, Any] | None]:
    """Detect analyst quota exhaustion across cycle runs and emit one consolidated incident."""
    if cycle_dir is None or not cycle_dir.is_dir():
        return [], None
    ts = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    runs = [_inspect_cycle_run(w, d, ts) for w, d in _iter_cycle_runs(cycle_dir)]
    if not runs:
        return [], None
    inc_path = incident_path or (orch_dir / "cycle_quota_incident.json" if orch_dir else None)
    prev_inc: dict[str, Any] = {}
    if inc_path and inc_path.is_file():
        try:
            loaded = json.loads(inc_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                prev_inc = loaded
        except (OSError, ValueError):
            pass

    last_verified: dict[str, Any] | None = None
    quota_streak: list[dict[str, Any]] = []
    recovery_run: dict[str, Any] | None = None
    for run in runs:
        if run["skipped"]:
            continue
        if run["verified_report"]:
            if quota_streak:
                recovery_run = run
            else:
                last_verified = run
            continue
        if run["quota"] is not None:
            if recovery_run is not None:
                last_verified = recovery_run
                recovery_run = None
                quota_streak = []
            quota_streak.append(run)

    if not quota_streak:
        return [], None

    last_report_info = (
        {
            "run": f"{last_verified['window']}/{last_verified['run']}",
            "report_path": last_verified["report_path"],
            "commit_url": last_verified["commit_url"],
            "completed_at": last_verified["completed_at"],
        }
        if last_verified
        else None
    )
    first_q = quota_streak[0]
    latest_q = quota_streak[-1]
    qinfo = latest_q["quota"]
    incident: dict[str, Any] = {
        "incident_id": f"cycle-quota:{first_q['window']}/{first_q['run']}",
        "state": "open",
        "failed_stage": "analysis",
        "provider": "claude",
        "reason": "quota_exhausted",
        "first_failed_run": f"{first_q['window']}/{first_q['run']}",
        "latest_failed_run": f"{latest_q['window']}/{latest_q['run']}",
        "consecutive_failures": len(quota_streak),
        "overdue_scores": len(quota_streak),
        "last_verified_report": last_report_info,
        "reset_raw": qinfo.get("reset_raw"),
        "reset_at": qinfo.get("reset_at"),
        "error": qinfo.get("error"),
        "steering_replayed": False,
        "provider_switched": False,
        "backfill_scores_allowed": False,
    }
    opened_at = (
        prev_inc["opened_at"]
        if prev_inc.get("incident_id") == incident["incident_id"] and prev_inc.get("opened_at")
        else format_iso_utc(ts)
    )
    incident["opened_at"] = opened_at
    if recovery_run is not None:
        rec_id = f"{recovery_run['window']}/{recovery_run['run']}"
        if (
            prev_inc.get("incident_id") == incident["incident_id"]
            and prev_inc.get("state") == "cleared"
            and prev_inc.get("recovery_run") == rec_id
        ):
            return [], {
                "state": "cleared",
                "stage": "analysis",
                "backfill": prev_inc.get("overdue_scores_to_backfill", len(quota_streak)),
                "recovery": rec_id,
            }
        is_auth = authorized if authorized is not None else _autonomy_authorized(orch_dir, ts)
        if is_auth:
            incident.update(
                state="cleared",
                cleared_at=format_iso_utc(ts),
                recovery_run=rec_id,
                recovery_report_path=recovery_run["report_path"],
                recovery_commit_url=recovery_run["commit_url"],
                backfill_scores_allowed=True,
                overdue_scores_to_backfill=len(quota_streak),
                overdue_scores=0,
            )
            if inc_path and not dry_run:
                _write_json_atomic(inc_path, incident)
            return [], {
                "state": "cleared",
                "stage": "analysis",
                "backfill": len(quota_streak),
                "recovery": rec_id,
            }
        incident["state"] = "open"
        incident["recovery_blocked_reason"] = "unauthorized"
        if inc_path and not dry_run:
            _write_json_atomic(inc_path, incident)
        return ["cycle_analyst_quota_exhausted", "cycle_recovery_unauthorized"], {
            "stage": "analysis",
            "runs": len(quota_streak),
            "overdue": len(quota_streak),
            "reset_at": qinfo.get("reset_at"),
            "last_report": last_report_info["run"] if last_report_info else None,
            "recovery": "unauthorized",
        }

    if inc_path and not dry_run:
        _write_json_atomic(inc_path, incident)
    return ["cycle_analyst_quota_exhausted"], {
        "stage": "analysis",
        "runs": len(quota_streak),
        "overdue": len(quota_streak),
        "reset_at": qinfo.get("reset_at"),
        "last_report": last_report_info["run"] if last_report_info else None,
    }


def check_orch_file(
    name: str, path: Path, now: datetime, max_age_minutes: int = ORCH_MAX_AGE_MINUTES
) -> tuple[list[str], int | None]:
    """Check existence, JSON validity, and freshness of an orchestrator state file."""
    if not path.is_file():
        return [f"orch_missing:{name}"], None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [f"orch_invalid:{name}"], None
    if not isinstance(data, dict):
        return [f"orch_invalid:{name}"], None
    stamp = data.get("updated_at")
    if path.name == "p0.json" and stamp == data.get("cloud_sat_synced_at"):
        stamp = data.get("coord_updated_at", stamp)
    ts = parse_iso_utc(stamp)
    if ts is None:
        if "updated_at" in data:
            return [f"orch_invalid:{name}"], None
        try:
            ts = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
        except OSError:
            return [f"orch_invalid:{name}"], None
    age_min = max(0, int((now - ts).total_seconds() // 60))
    if data.get("parked") is True:
        return [], age_min
    if now - ts > timedelta(minutes=max_age_minutes):
        return [f"orch_stale:{name}"], age_min
    return [], age_min


def check_tailscale(runner: Runner = subprocess.run) -> tuple[list[str], str]:
    """Inspect only BackendState, Self.Online, and Health count from tailscale."""
    proc = None
    for timeout_s in (max(SUBPROCESS_TIMEOUT_S, 15), max(SUBPROCESS_TIMEOUT_S, 25), max(SUBPROCESS_TIMEOUT_S, 25)):
        try:
            proc = runner(
                ["tailscale", "status", "--json"],
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            proc = None
            continue
        if proc.returncode == 0:
            break
    if proc is None:
        return ["tailscale_unavailable"], "unavailable"
    if proc.returncode != 0:
        return ["tailscale_unavailable"], "error"
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        return ["tailscale_unavailable"], "invalid_json"
    if not isinstance(data, dict):
        return ["tailscale_unavailable"], "invalid_json"

    alerts: list[str] = []
    backend_state = data.get("BackendState")
    if backend_state != "Running":
        state_slug = str(backend_state or "unknown").strip().lower().replace(" ", "_")
        alerts.append(f"tailscale_state:{state_slug}")
    self_info = data.get("Self")
    if not isinstance(self_info, dict) or self_info.get("Online") is not True:
        alerts.append("tailscale_self_offline")
    health = data.get("Health")
    if isinstance(health, list) and len(health) > 0:
        alerts.append("tailscale_health_warnings")
    return alerts, "ok" if not alerts else "degraded"


def check_launchd(
    labels: Sequence[str], runner: Runner = subprocess.run
) -> tuple[list[str], dict[str, str]]:
    """Verify presence and exit status of required launchd labels."""
    short_map = {label: label.rsplit(".", 1)[-1] for label in labels}
    proc = None
    for timeout_s in (SUBPROCESS_TIMEOUT_S, max(SUBPROCESS_TIMEOUT_S, 15)):
        try:
            proc = runner(
                ["launchctl", "list"],
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            proc = None
            continue
        if proc.returncode == 0:
            break
    if proc is None:
        return ["launchd_unavailable"], {short_map[lbl]: "unavailable" for lbl in labels}
    if proc.returncode != 0:
        return ["launchd_unavailable"], {short_map[lbl]: "error" for lbl in labels}

    found: dict[str, tuple[str, str]] = {}
    for line in proc.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) != 3:
            continue
        pid, status, label = parts[0].strip(), parts[1].strip(), parts[2].strip()
        if label in short_map:
            found[label] = (pid, status)

    alerts: list[str] = []
    statuses: dict[str, str] = {}
    for label in labels:
        short = short_map[label]
        if label not in found:
            alerts.append(f"launchd_missing:{label}")
            statuses[short] = "missing"
            continue
        pid, status = found[label]
        if pid == "-" and status != "0":
            alerts.append(f"launchd_exit_nonzero:{label}")
            statuses[short] = "exit_nonzero"
        else:
            statuses[short] = "ok"
    return alerts, statuses


def compute_fingerprint(alerts: Sequence[str]) -> str:
    """SHA-256 of the sorted, deduplicated alert code list."""
    canonical = json.dumps(sorted(set(alerts)), separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def encode_snapshot(snapshot: dict[str, Any]) -> bytes:
    """Serialize snapshot compactly and guarantee size stays under 1KB."""
    payload = json.dumps(snapshot, separators=(",", ":"), sort_keys=True).encode("utf-8")
    if len(payload) < MAX_SNAPSHOT_BYTES:
        return payload
    trimmed = {
        "checked_at": snapshot["checked_at"],
        "ok": snapshot["ok"],
        "fingerprint": snapshot["fingerprint"],
        "alerts": snapshot["alerts"],
    }
    payload = json.dumps(trimmed, separators=(",", ":"), sort_keys=True).encode("utf-8")
    if len(payload) < MAX_SNAPSHOT_BYTES:
        return payload
    kept: list[str] = []
    for code in snapshot["alerts"]:
        candidate = dict(trimmed, alerts=kept + [code], truncated=True)
        encoded = json.dumps(candidate, separators=(",", ":"), sort_keys=True).encode("utf-8")
        if len(encoded) >= MAX_SNAPSHOT_BYTES:
            break
        kept.append(code)
    trimmed["alerts"] = kept
    trimmed["truncated"] = True
    return json.dumps(trimmed, separators=(",", ":"), sort_keys=True).encode("utf-8")


def load_previous_fingerprint(path: Path) -> str | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    fp = data.get("fingerprint")
    return fp if isinstance(fp, str) and fp else None


def write_snapshot_atomic(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".watchdog.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.write(b"\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def format_nudger_message(
    snapshot: dict[str, Any], snapshot_path: Path, recovered: bool
) -> str:
    fp_short = snapshot["fingerprint"][:12]
    if recovered:
        return (
            f"[mairon-watchdog] RECOVERED (fp={fp_short}): "
            f"all checks green. Snapshot: {snapshot_path}"
        )
    joined = ",".join(snapshot["alerts"])
    return (
        f"[mairon-watchdog] ALERT (fp={fp_short}): "
        f"{joined}. Snapshot: {snapshot_path}"
    )


WATCHDOG_NOTIFIED_NAME = "watchdog-notified.json"


def _cmux_steer_module():
    try:
        import cmux_steer as cs
        return cs
    except ImportError:
        scripts_dir = str(Path(__file__).resolve().parent)
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        import cmux_steer as cs
        return cs


def _load_wd_notify_state(path: Path) -> tuple[dict[str, str], dict[str, dict[str, Any]]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}, {}
    if not isinstance(data, dict):
        return {}, {}
    raw_t, raw_u = data.get("targets"), data.get("uncertain")
    targets = {str(k): str(v) for k, v in raw_t.items() if isinstance(k, str) and isinstance(v, str)} if isinstance(raw_t, dict) else {}
    uncertain = {str(k): v for k, v in raw_u.items() if isinstance(k, str) and isinstance(v, dict)} if isinstance(raw_u, dict) else {}
    return targets, uncertain


def load_notified_targets(path: Path) -> dict[str, str]:
    return _load_wd_notify_state(path)[0]


def notify_cmux_results(
    targets: Sequence[str],
    message: str,
    *,
    workspace: str | None = None,
    brief_dir: Path | None = None,
    runner: Runner = subprocess.run,
    settle_seconds: float = 5.0,
):
    return _cmux_steer_module().steer_batch(
        targets, message, workspace=workspace, sender="mairon-watchdog",
        brief_dir=brief_dir, runner=runner, timeout=SUBPROCESS_TIMEOUT_S, settle_seconds=settle_seconds,
    )


def notify_cmux(
    targets: Sequence[str],
    message: str,
    runner: Runner = subprocess.run,
    *,
    workspace: str | None = None,
    settle_seconds: float = 5.0,
) -> int:
    results = notify_cmux_results(
        targets,
        message,
        workspace=workspace,
        runner=runner,
        settle_seconds=settle_seconds,
    )
    return sum(1 for res in results.values() if not res.delivered)


def run_watchdog(
    *,
    orch_dir: Path = DEFAULT_ORCH_DIR,
    gemini_dir: Path = DEFAULT_GEMINI_DIR,
    receipts_path: Path | None = None,
    cloud_path: Path | None = None,
    snapshot_path: Path | None = None,
    cycle_dir: Path | None = None,
    cycle_incident_path: Path | None = None,
    cycle_authorized: bool | None = None,
    launchd_labels: Sequence[str] = DEFAULT_LAUNCHD_LABELS,
    cmux_targets: Sequence[str] = DEFAULT_CMUX_TARGETS,
    now: datetime | None = None,
    dry_run: bool = False,
    notify_on_change: bool = False,
    notify_cmux_enabled: bool = False,
    fleet_target: str | None = None,
    runner: Runner = subprocess.run,
) -> tuple[dict[str, Any], bytes, str | None]:
    ts = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    snap_path = snapshot_path or (orch_dir / "watchdog.json")
    resolved_receipts_path = resolve_receipts_path(gemini_dir, receipts_path)
    resolved_cloud_path = cloud_path or (orch_dir / "cloud.json")
    effective_notify = notify_on_change or notify_cmux_enabled

    alerts: list[str] = []
    from mairon_fleet_watch import monitor
    fleet_alerts, notify_rows = monitor(orch_dir, int(ts.timestamp()))
    cfg_alerts, approved_min = check_gemini_config(gemini_dir / "config.json", ts)
    alerts.extend(cfg_alerts)

    rcpt_alerts, receipt_age_min = check_gemini_receipts(resolved_receipts_path, ts)
    alerts.extend(rcpt_alerts)

    trend_alerts, stuck_detail, flatline_detail = check_gemini_receipt_trends(
        resolved_receipts_path
    )
    alerts.extend(trend_alerts)

    cloud_unverified_alerts, cloud_unverified_detail = check_cloud_healthy_unverified(
        resolved_cloud_path, resolved_receipts_path
    )
    alerts.extend(cloud_unverified_alerts)

    orch_age_min: dict[str, int | None] = {}
    for name in DEFAULT_ORCH_NAMES:
        o_alerts, age = check_orch_file(name, orch_dir / f"{name}.json", ts)
        alerts.extend(o_alerts)
        orch_age_min[name] = age

    ts_alerts, ts_status = check_tailscale(runner=runner)
    alerts.extend(ts_alerts)

    ld_alerts, ld_status = check_launchd(launchd_labels, runner=runner)
    alerts.extend(ld_alerts)

    cycle_alerts, cycle_quota = check_cycle_quota(
        cycle_dir,
        orch_dir=orch_dir,
        incident_path=cycle_incident_path,
        authorized=cycle_authorized,
        now=ts,
        dry_run=dry_run,
    )
    alerts.extend(cycle_alerts)

    sorted_alerts = sorted(set(alerts + fleet_alerts))
    fingerprint = compute_fingerprint(sorted_alerts)
    prev_fp = load_previous_fingerprint(snap_path)

    checks: dict[str, Any] = {
        "approved_until_min": approved_min,
        "receipt_age_min": receipt_age_min,
        "needs_approval_stuck": stuck_detail,
        "gemini_flatline": flatline_detail,
        "cloud_unverified": cloud_unverified_detail,
        "orch_age_min": orch_age_min,
        "tailscale": ts_status,
        "launchd": ld_status,
    }
    if cycle_quota is not None:
        checks["cycle_quota"] = cycle_quota
    if fleet_alerts:
        checks["cloud_sat_missed"] = fleet_alerts
    snapshot: dict[str, Any] = {
        "checked_at": format_iso_utc(ts),
        "ok": len(sorted_alerts) == 0,
        "alerts": sorted_alerts,
        "fingerprint": fingerprint,
        "checks": checks,
    }
    payload = encode_snapshot(snapshot)

    message: str | None = None
    if effective_notify:
        if prev_fp is None:
            changed = len(sorted_alerts) > 0
        else:
            changed = fingerprint != prev_fp
        if changed:
            recovered = len(sorted_alerts) == 0
            visible = [a for a in sorted_alerts if a not in fleet_alerts]
            if visible or recovered:
                message = format_nudger_message({**snapshot,"alerts":visible}, snap_path, recovered=recovered)
        if notify_rows:
            suffix = "Cloud Sat missed operator checks requiring action: " + ", ".join(
                notify_rows
            )
            message = f"{message}\n{suffix}" if message else suffix

    if not dry_run:
        write_snapshot_atomic(snap_path, payload)
        if fleet_target and not notify_cmux_enabled:
            # Helper runs also write watchdog.json. Only the notifying job owns this transition.
            state = orch_dir / "cloud-sat-notified.json"
            if notify_rows:
                res_map = notify_cmux_results(
                    [fleet_target],
                    "Cloud Sat checks requiring action: " + ", ".join(notify_rows),
                    runner=runner,
                )
                if res_map.get(fleet_target) and res_map[fleet_target].delivered:
                    write_snapshot_atomic(state, json.dumps(notify_rows).encode())
            elif not fleet_alerts and state.is_file() and state.read_bytes().strip() != b"[]":
                res_map = notify_cmux_results(
                    [fleet_target],
                    "Cloud Sat has no active alerts. Check the retrospective for expired slots.",
                    runner=runner,
                )
                if res_map.get(fleet_target) and res_map[fleet_target].delivered:
                    write_snapshot_atomic(state, b"[]")
        if notify_cmux_enabled:
            notified_path = orch_dir / WATCHDOG_NOTIFIED_NAME
            notified_targets, uncertain_targets = _load_wd_notify_state(notified_path)
            cs = _cmux_steer_module()
            updated = False
            failures = 0
            to_send: list[str] = []
            for target in cmux_targets:
                if target not in uncertain_targets and notified_targets.get(target) == fingerprint:
                    continue
                if target in uncertain_targets:
                    unc = uncertain_targets[target]
                    res = cs.reconcile(
                        unc.get("surface") or target, unc.get("payload") or "",
                        workspace=unc.get("workspace"), before_screen=unc.get("before_screen") or "",
                        enter_sent=int(unc.get("enter_sent") or 1), brief_path=unc.get("brief_path"), receipt_id=unc.get("receipt_id"),
                        runner=runner, timeout=SUBPROCESS_TIMEOUT_S,
                    )
                    if res.delivered:
                        notified_targets[target] = str(unc.get("fingerprint") or fingerprint)
                        uncertain_targets.pop(target, None)
                    else:
                        uncertain_targets[target] = {**unc, "enter_sent": res.enter_sent, "reason": res.reason}
                        failures += 1
                    updated = True
                    continue
                if message is not None or len(sorted_alerts) > 0 or notified_targets.get(target) is not None:
                    to_send.append(target)
            target_msg = message
            if target_msg is None and to_send:
                recovered = len(sorted_alerts) == 0
                visible = [a for a in sorted_alerts if a not in fleet_alerts]
                target_msg = format_nudger_message({**snapshot, "alerts": visible}, snap_path, recovered=recovered)
            if to_send and target_msg is not None:
                results = notify_cmux_results(to_send, target_msg, brief_dir=orch_dir / "cmux-steer-briefs", runner=runner)
                for target, res in results.items():
                    if res.delivered:
                        notified_targets[target] = fingerprint
                        uncertain_targets.pop(target, None)
                        updated = True
                    elif res.status == "uncertain":
                        uncertain_targets[target] = {
                            "fingerprint": fingerprint, "workspace": res.workspace, "surface": res.surface,
                            "payload": res.payload, "before_screen": res.before_screen,
                            "enter_sent": res.enter_sent, "brief_path": res.brief_path, "receipt_id": res.receipt_id, "reason": res.reason,
                        }
                        updated = True
                        failures += 1
                    else:
                        failures += 1
            if updated:
                write_snapshot_atomic(
                    notified_path,
                    json.dumps({"targets": notified_targets, "uncertain": uncertain_targets}, sort_keys=True).encode("utf-8"),
                )
            if failures:
                print(f"[mairon-watchdog] warning: {failures} cmux notification(s) deferred/uncertain", file=sys.stderr)

    return snapshot, payload, message


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Deterministic 0-LLM saturation watchdog for Mairon."
    )
    parser.add_argument(
        "--orch-dir",
        type=Path,
        default=DEFAULT_ORCH_DIR,
        help="Directory holding p0.json, p1.json, cloud.json, and watchdog.json.",
    )
    parser.add_argument(
        "--gemini-dir",
        type=Path,
        default=DEFAULT_GEMINI_DIR,
        help="Directory holding gemini-agent config.json and receipts.jsonl.",
    )
    parser.add_argument(
        "--receipts-path",
        type=Path,
        default=None,
        help="Override path to gemini-agent receipts.jsonl (or set MAIRON_GEMINI_RECEIPTS_PATH).",
    )
    parser.add_argument(
        "--cloud-path",
        type=Path,
        default=None,
        help="Override path to cloud.json (default: <orch-dir>/cloud.json).",
    )
    parser.add_argument(
        "--snapshot",
        type=Path,
        default=None,
        help="Override snapshot output path (default: <orch-dir>/watchdog.json).",
    )
    parser.add_argument(
        "--cycle-dir",
        type=Path,
        default=DEFAULT_CYCLE_DIR,
        help="Directory holding Mairon cycle run dirs (4h/12h) for quota incident checks.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print snapshot JSON to stdout without writing watchdog.json or calling cmux.",
    )
    parser.add_argument(
        "--notify-on-change",
        action="store_true",
        help="Emit a static nudger message only when alert fingerprint changes.",
    )
    parser.add_argument(
        "--notify-cmux",
        action="store_true",
        help="Send cmux agent messages on fingerprint change (implies --notify-on-change).",
    )
    parser.add_argument("--fleet-target", help="cmux coordinator for missed operator checks only")
    parser.add_argument("--retrospective", metavar="KEY", help="Print missed-slot retrospective for an archived fleet window.")
    parser.add_argument(
        "--cmux-target",
        action="append",
        dest="cmux_targets",
        default=None,
        help="cmux target surface (repeatable; defaults to orchestrator surfaces).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.retrospective is not None:
        import mairon_fleet
        import mairon_fleet_archive
        from mairon_fleet_watch import retrospective

        try:
            if not re.fullmatch(r"[0-9a-f]{64}", args.retrospective):
                raise ValueError("invalid fleet archive key")
            directory = args.orch_dir / "passes" / args.retrospective
            anchor = mairon_fleet.validate_anchor(mairon_fleet.read(directory / "anchor.json"))
            if mairon_fleet.key(anchor) != args.retrospective:
                raise ValueError("fleet archive identity mismatch")
            end = mairon_fleet.end(args.orch_dir, anchor)
            if int(datetime.now(timezone.utc).timestamp()) < end:
                raise ValueError("fleet window has not ended")
            valid = []
            due = anchor["anchor"]
            while due < end:
                if mairon_fleet_archive.valid_receipt(
                    directory, anchor, due, int(datetime.now(timezone.utc).timestamp()), end
                ):
                    valid.append(due)
                due += 600
            result = retrospective(anchor=anchor["anchor"], until=end, valid_due=valid)
            result["until"] = anchor["until"]
            sys.stdout.write(json.dumps(result, sort_keys=True) + "\n")
            return 0
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return 2
    targets = tuple(args.cmux_targets) if args.cmux_targets else DEFAULT_CMUX_TARGETS
    _, payload, message = run_watchdog(
        orch_dir=args.orch_dir,
        gemini_dir=args.gemini_dir,
        receipts_path=args.receipts_path,
        cloud_path=args.cloud_path,
        snapshot_path=args.snapshot,
        cycle_dir=args.cycle_dir,
        cmux_targets=targets,
        dry_run=args.dry_run,
        notify_on_change=args.notify_on_change,
        notify_cmux_enabled=args.notify_cmux,
        fleet_target=args.fleet_target,
    )
    if args.dry_run:
        sys.stdout.write(payload.decode("utf-8") + "\n")
    if message is not None:
        sys.stdout.write(message + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
