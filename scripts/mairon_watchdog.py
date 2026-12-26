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

DEFAULT_ORCH_DIR = Path.home() / ".local" / "state" / "mairon-orch"
DEFAULT_GEMINI_DIR = Path.home() / ".local" / "state" / "gemini-agent"
DEFAULT_CYCLE_DIR = Path.home() / ".local" / "state" / "mairon-cycle"
DEFAULT_ORCH_NAMES = ("p0", "p1", "cloud")
CYCLE_WINDOWS = ("4h", "12h")
CYCLE_QUOTA_RE = re.compile(
    r"(?:you(?:'|’)?ve hit your limit|usage limit|quota (?:exceeded|exhausted|reached)"
    r"|rate limit|limit reached|try again at|resource_exhausted)",
    re.IGNORECASE,
)
CYCLE_DONE_RE = re.compile(r"CYCLE_DONE\s+(\S+)(?:\s+(\S+))?")
CYCLE_RESET_RE = re.compile(
    r"(?:resets?|try again)(?:\s+at|\s+on)?\s+"
    r"([A-Z][a-z]{2}\s+\d{1,2}(?:,?\s+\d{4})?\s+(?:at\s+)?\d{1,2}(?::\d{2})?\s*(?:[ap]m\s*)?(?:PT|PST|PDT|UTC|Z)?)",
    re.IGNORECASE,
)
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
    ts = parse_iso_utc(data.get("updated_at"))
    if ts is None:
        if "updated_at" in data:
            return [f"orch_invalid:{name}"], None
        try:
            ts = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
        except OSError:
            return [f"orch_invalid:{name}"], None
    age_min = max(0, int((now - ts).total_seconds() // 60))
    if now - ts > timedelta(minutes=max_age_minutes):
        return [f"orch_stale:{name}"], age_min
    return [], age_min


def check_tailscale(runner: Runner = subprocess.run) -> tuple[list[str], str]:
    """Inspect only BackendState, Self.Online, and Health count from tailscale."""
    proc = None
    for timeout_s in (max(SUBPROCESS_TIMEOUT_S, 15), max(SUBPROCESS_TIMEOUT_S, 25)):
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



def _read_text_safe(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
    except OSError:
        return ""


def _normalize_reset_hint(raw: str | None) -> str | None:
    if not raw or not isinstance(raw, str):
        return None
    cleaned = re.sub(r"\s+", " ", raw).strip(" .,:;")
    cleaned = re.sub(r"\bat\s+", "", cleaned, flags=re.IGNORECASE)
    return cleaned or None


def classify_cycle_run(run_dir: Path, *, window: str | None = None) -> dict[str, Any]:
    """Classify one mairon cycle run into collection/analysis/publication/delivery phases."""
    win = window or run_dir.parent.name
    skipped = (run_dir / "skipped").is_file()
    completed = (run_dir / "completed").is_file()
    failed = (run_dir / "failed").is_file()
    audit_text = _read_text_safe(run_dir / "audit.md")
    surfaces_text = _read_text_safe(run_dir / "surfaces")
    out_text = _read_text_safe(run_dir / "cycle.out")
    err_text = _read_text_safe(run_dir / "cycle.err")
    combined = f"{out_text}\n{err_text}"

    if not audit_text.strip():
        collection = "missing"
    elif "UNVERIFIED" in audit_text or (surfaces_text and "UNVERIFIED" in surfaces_text):
        collection = "degraded"
    else:
        collection = "ok"

    done_match = CYCLE_DONE_RE.search(out_text)
    report_path = done_match.group(1) if done_match else None
    commit_url = done_match.group(2) if done_match else None
    quota_hit = bool(CYCLE_QUOTA_RE.search(combined)) and not done_match
    reset_match = CYCLE_RESET_RE.search(combined)
    reset_hint = _normalize_reset_hint(reset_match.group(1)) if reset_match else None

    if skipped:
        analysis = publication = delivery = "skipped"
    else:
        if done_match or (completed and not failed and not quota_hit):
            analysis = "ok"
        elif quota_hit:
            analysis = "failed_quota"
        elif failed or out_text.strip() or err_text.strip():
            analysis = "failed"
        else:
            analysis = "pending"
        publication = "ok" if done_match and report_path else "missing"
        delivery = "ok" if done_match and completed else "missing"

    return {
        "run": run_dir.name,
        "window": win,
        "phases": {
            "collection": collection,
            "analysis": analysis,
            "publication": publication,
            "delivery": delivery,
        },
        "failed": failed or analysis in ("failed", "failed_quota"),
        "skipped": skipped,
        "quota_failure": analysis == "failed_quota",
        "reset_hint": reset_hint,
        "report_path": report_path,
        "commit_url": commit_url,
        "score_pending": (not skipped) and analysis != "ok",
    }


def collapse_cycle_runs(
    runs: Sequence[dict[str, Any]],
    *,
    last_verified_report: str | None = None,
    provider_reset: str | None = None,
) -> tuple[list[str], dict[str, Any]]:
    """Collapse unrecovered analyst quota failures into a single incident."""
    ordered = sorted(runs, key=lambda r: (str(r.get("run", "")), str(r.get("window", ""))))
    last_verified = last_verified_report
    last_verified_idx = -1
    for idx, rec in enumerate(ordered):
        phases = rec.get("phases") or {}
        if phases.get("delivery") == "ok" and rec.get("report_path"):
            last_verified = rec["report_path"]
            last_verified_idx = idx

    trailing = ordered[last_verified_idx + 1 :]
    quota_runs = [r for r in trailing if r.get("quota_failure")]
    if not quota_runs:
        return [], {}

    reset_hint = provider_reset
    if not reset_hint:
        for rec in reversed(quota_runs):
            if rec.get("reset_hint"):
                reset_hint = rec["reset_hint"]
                break

    outstanding_scores = sum(1 for r in trailing if r.get("score_pending"))
    incident: dict[str, Any] = {
        "count": len(quota_runs),
        "failed_phase": "analysis",
        "windows": sorted({str(r.get("window", "unknown")) for r in quota_runs}),
        "failed_runs": [f"{r.get('window', '?')}/{r.get('run', '?')}" for r in quota_runs],
        "last_verified_report": last_verified,
        "provider_reset": reset_hint,
        "outstanding_scores": outstanding_scores,
    }
    return ["cycle_analyst_quota_exhausted"], incident


def check_cycle_health(
    cycle_dir: Path,
    *,
    windows: Sequence[str] = CYCLE_WINDOWS,
    last_verified_report: str | None = None,
    provider_reset: str | None = None,
) -> tuple[list[str], dict[str, Any]]:
    """Scan mairon-cycle state dirs and collapse active analyst quota failures."""
    if not cycle_dir.is_dir():
        return [], {}
    runs: list[dict[str, Any]] = []
    for win in windows:
        win_dir = cycle_dir / win
        if not win_dir.is_dir():
            continue
        for entry in sorted(win_dir.iterdir()):
            if entry.is_dir():
                runs.append(classify_cycle_run(entry, window=win))
    return collapse_cycle_runs(
        runs,
        last_verified_report=last_verified_report,
        provider_reset=provider_reset,
    )


def replay_cycle_records(
    paths: Sequence[Path],
    *,
    last_verified_report: str | None = None,
    provider_reset: str | None = None,
) -> dict[str, Any]:
    """Replay cycle run dirs or raw cycle.out files into phase rows and 1 collapsed incident."""
    records: list[dict[str, Any]] = []
    for raw_path in paths:
        if raw_path.is_dir():
            records.append(classify_cycle_run(raw_path))
        elif raw_path.is_file():
            out_text = _read_text_safe(raw_path)
            done_match = CYCLE_DONE_RE.search(out_text)
            quota_hit = bool(CYCLE_QUOTA_RE.search(out_text)) and not done_match
            reset_match = CYCLE_RESET_RE.search(out_text)
            records.append({
                "run": raw_path.parent.name or raw_path.stem,
                "window": raw_path.parent.parent.name if raw_path.parent.parent.name in CYCLE_WINDOWS else "unknown",
                "phases": {
                    "collection": "unknown",
                    "analysis": "ok" if done_match else ("failed_quota" if quota_hit else "failed"),
                    "publication": "ok" if done_match else "missing",
                    "delivery": "ok" if done_match else "missing",
                },
                "failed": not bool(done_match),
                "skipped": False,
                "quota_failure": quota_hit,
                "reset_hint": _normalize_reset_hint(reset_match.group(1)) if reset_match else None,
                "report_path": done_match.group(1) if done_match else None,
                "commit_url": done_match.group(2) if done_match else None,
                "score_pending": not bool(done_match),
            })
    alerts, incident = collapse_cycle_runs(
        records,
        last_verified_report=last_verified_report,
        provider_reset=provider_reset,
    )
    return {"alerts": alerts, "incident": incident, "runs": records}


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
    incident = (snapshot.get("checks") or {}).get("cycle_incident")
    if isinstance(incident, dict) and incident.get("count"):
        last_rpt = incident.get("last_verified_report") or "none"
        reset = incident.get("provider_reset") or "unknown"
        scores = incident.get("outstanding_scores", 0)
        return (
            f"[mairon-watchdog] ALERT (fp={fp_short}): {joined} "
            f"(incident={incident['count']} quota failure(s), phase=analysis, "
            f"last_verified={last_rpt}, reset={reset}, outstanding_scores={scores}). "
            f"Snapshot: {snapshot_path}"
        )
    return (
        f"[mairon-watchdog] ALERT (fp={fp_short}): "
        f"{joined}. Snapshot: {snapshot_path}"
    )


def notify_cmux(
    targets: Sequence[str], message: str, runner: Runner = subprocess.run
) -> int:
    failures = 0
    for target in targets:
        try:
            proc = runner(
                ["cmux", "agent", "message", target, "--from", "mairon-watchdog", message],
                capture_output=True,
                text=True,
                timeout=SUBPROCESS_TIMEOUT_S,
                check=False,
            )
            if proc.returncode != 0:
                failures += 1
        except (OSError, subprocess.SubprocessError):
            failures += 1
    return failures


def run_watchdog(
    *,
    orch_dir: Path = DEFAULT_ORCH_DIR,
    gemini_dir: Path = DEFAULT_GEMINI_DIR,
    receipts_path: Path | None = None,
    cloud_path: Path | None = None,
    cycle_dir: Path | None = None,
    snapshot_path: Path | None = None,
    launchd_labels: Sequence[str] = DEFAULT_LAUNCHD_LABELS,
    cmux_targets: Sequence[str] = DEFAULT_CMUX_TARGETS,
    now: datetime | None = None,
    dry_run: bool = False,
    notify_on_change: bool = False,
    notify_cmux_enabled: bool = False,
    runner: Runner = subprocess.run,
) -> tuple[dict[str, Any], bytes, str | None]:
    ts = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    snap_path = snapshot_path or (orch_dir / "watchdog.json")
    resolved_receipts_path = resolve_receipts_path(gemini_dir, receipts_path)
    resolved_cloud_path = cloud_path or (orch_dir / "cloud.json")
    effective_notify = notify_on_change or notify_cmux_enabled

    alerts: list[str] = []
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

    cycle_alerts: list[str] = []
    cycle_incident: dict[str, Any] = {}
    if cycle_dir is not None:
        cycle_alerts, cycle_incident = check_cycle_health(cycle_dir)
        alerts.extend(cycle_alerts)

    sorted_alerts = sorted(set(alerts))
    fingerprint = compute_fingerprint(sorted_alerts)
    prev_fp = load_previous_fingerprint(snap_path)

    snapshot: dict[str, Any] = {
        "checked_at": format_iso_utc(ts),
        "ok": len(sorted_alerts) == 0,
        "alerts": sorted_alerts,
        "fingerprint": fingerprint,
        "checks": {
            "approved_until_min": approved_min,
            "receipt_age_min": receipt_age_min,
            "needs_approval_stuck": stuck_detail,
            "gemini_flatline": flatline_detail,
            "cloud_unverified": cloud_unverified_detail,
            "orch_age_min": orch_age_min,
            "tailscale": ts_status,
            "launchd": ld_status,
            **({"cycle_incident": cycle_incident} if cycle_incident else {}),
        },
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
            message = format_nudger_message(snapshot, snap_path, recovered=recovered)

    if not dry_run:
        write_snapshot_atomic(snap_path, payload)
        if notify_cmux_enabled and message is not None:
            failures = notify_cmux(cmux_targets, message, runner=runner)
            if failures:
                print(
                    f"[mairon-watchdog] warning: {failures} cmux notification(s) failed",
                    file=sys.stderr,
                )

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
        "--cycle-dir",
        type=Path,
        default=None,
        help="Optional directory holding mairon-cycle/{4h,12h} run records.",
    )
    parser.add_argument(
        "--classify-run",
        type=Path,
        default=None,
        help="Classify one cycle run directory into phases JSON and exit.",
    )
    parser.add_argument(
        "--replay",
        type=Path,
        nargs="+",
        default=None,
        help="Replay cycle run directories or cycle.out files into 1 collapsed incident JSON.",
    )
    parser.add_argument(
        "--last-verified-report",
        default=None,
        help="Override last verified cycle report path when replaying logs.",
    )
    parser.add_argument(
        "--provider-reset",
        default=None,
        help="Override provider reset time (e.g. 'Dec 28 19:00 PT') when replaying logs.",
    )
    parser.add_argument(
        "--snapshot",
        type=Path,
        default=None,
        help="Override snapshot output path (default: <orch-dir>/watchdog.json).",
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
    if args.classify_run is not None:
        sys.stdout.write(json.dumps(classify_cycle_run(args.classify_run), sort_keys=True) + "\n")
        return 0
    if args.replay is not None:
        result = replay_cycle_records(
            args.replay,
            last_verified_report=args.last_verified_report,
            provider_reset=args.provider_reset,
        )
        sys.stdout.write(json.dumps(result, sort_keys=True) + "\n")
        return 0
    targets = tuple(args.cmux_targets) if args.cmux_targets else DEFAULT_CMUX_TARGETS
    _, payload, message = run_watchdog(
        orch_dir=args.orch_dir,
        gemini_dir=args.gemini_dir,
        receipts_path=args.receipts_path,
        cloud_path=args.cloud_path,
        cycle_dir=args.cycle_dir,
        snapshot_path=args.snapshot,
        cmux_targets=targets,
        dry_run=args.dry_run,
        notify_on_change=args.notify_on_change,
        notify_cmux_enabled=args.notify_cmux,
    )
    if args.dry_run:
        sys.stdout.write(payload.decode("utf-8") + "\n")
    if message is not None:
        sys.stdout.write(message + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
