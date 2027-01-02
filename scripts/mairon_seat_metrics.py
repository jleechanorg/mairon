#!/usr/bin/env python3
"""Cloud seat classification and productive-output-per-slot-hour metrics (stdlib only).

Provides deterministic, 0-LLM health classification and throughput metrics for
Gemini and cloud agent seats using receipt JSONL logs.

Seat Classification (`classify_seat(last_receipt, now)`):
    Returns one of:
      - ``UNVERIFIED``: missing receipt, unverified action or approval scan, ``active is None``,
        or invalid/missing ``time``.
      - ``DEGRADED``: latest verified read is stale (``now - time > 90 min``) or
        carries an ``err`` field.
      - ``BUSY_BLOCKED``: blocked by approval (``needsApprovalRemaining > 0`` and
        ``needsApproval == active``), ``active > 0 and activeProgressing == 0``,
        or a non-empty ``blocker`` label.
      - ``IDLE``: ``active == 0``, or ``idle_minutes >= 20``, or ``last_artifact_at``
        is ``>= 20 min`` old with no current verified artifact or blocker.
      - ``HEALTHY``: verified, fresh (``<= 90 min``), active, and unblocked.

    Rule: unverified, null active, blocked-by-approval, or stale (> 90 min) can
    NEVER return ``HEALTHY``.

Throughput (`output_per_slot_hour(receipts, slot_hours, ...)`):
    Counts unique verified artifacts (``{kind: "pr"|"commit"|"finding", ref: str}``)
    produced on non-unverified receipts, computes ``artifacts / slot_hours``, and
    detects idle slots (no verified artifact and no blocker label for >= 20 min).

CLI Usage:
    python3 scripts/mairon_seat_metrics.py --receipts ~/.local/state/gemini-agent/receipts.jsonl --slot-hours 4 --json
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Sequence

VALID_ARTIFACT_KINDS = frozenset({"pr", "commit", "finding"})
STALE_READ_MAX_MINUTES = 90
IDLE_SLOT_MIN_MINUTES = 20
SEAT_STATES = ("HEALTHY", "BUSY_BLOCKED", "IDLE", "UNVERIFIED", "DEGRADED")


def parse_iso_utc(value: Any) -> datetime | None:
    """Parse an ISO-8601 timestamp string into a UTC-aware datetime."""
    if isinstance(value, datetime):
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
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


def _as_non_bool_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _normalize_slot_hours(slot_hours: float) -> float:
    if isinstance(slot_hours, bool) or not isinstance(slot_hours, (int, float)):
        raise ValueError(f"slot_hours must be a finite number, got {slot_hours!r}")
    value = float(slot_hours)
    if not math.isfinite(value):
        raise ValueError(f"slot_hours must be a finite number, got {slot_hours!r}")
    return value


def _resolve_now(now: datetime | str | None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    parsed = parse_iso_utc(now)
    if parsed is None:
        raise ValueError(f"Invalid timestamp for now: {now!r}")
    return parsed


def _is_blocked_receipt(receipt: dict[str, Any], active_val: int) -> bool:
    blocker = receipt.get("blocker")
    if isinstance(blocker, str) and blocker.strip():
        return True
    remaining = _as_non_bool_int(receipt.get("needsApprovalRemaining"))
    needs_approval = _as_non_bool_int(receipt.get("needsApproval"))
    if (
        remaining is not None
        and needs_approval is not None
        and remaining > 0
        and needs_approval == active_val
    ):
        return True
    progressing = _as_non_bool_int(receipt.get("activeProgressing"))
    if active_val > 0 and progressing == 0:
        return True
    return False


def _has_blocker_label(receipt: dict[str, Any], active_val: int) -> bool:
    return _is_blocked_receipt(receipt, active_val)


def _extract_valid_artifacts(receipt: dict[str, Any]) -> list[tuple[str, str]]:
    raw = receipt.get("artifacts")
    if not isinstance(raw, list):
        return []
    found: list[tuple[str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        raw_kind = item.get("kind")
        raw_ref = item.get("ref")
        if not isinstance(raw_kind, str) or not isinstance(raw_ref, str):
            continue
        kind = raw_kind.strip().lower()
        ref = raw_ref.strip()
        if kind in VALID_ARTIFACT_KINDS and ref:
            found.append((kind, ref))
    return found


def _has_unverified_action(receipt: dict[str, Any]) -> bool:
    return "unverified" in (receipt.get("action"), receipt.get("approvalAction"))


def classify_seat(
    last_receipt: dict[str, Any] | None,
    now: datetime | str | None = None,
) -> str:
    """Classify a single seat from its latest receipt into one of 5 states."""
    if not isinstance(last_receipt, dict) or not last_receipt:
        return "UNVERIFIED"
    if _has_unverified_action(last_receipt):
        return "UNVERIFIED"

    active_val = _as_non_bool_int(last_receipt.get("active"))
    if active_val is None or active_val < 0:
        return "UNVERIFIED"

    ts = parse_iso_utc(last_receipt.get("time"))
    if ts is None:
        return "UNVERIFIED"

    now_dt = _resolve_now(now)
    if now_dt - ts > timedelta(minutes=STALE_READ_MAX_MINUTES):
        return "DEGRADED"

    err = last_receipt.get("err")
    if isinstance(err, str) and err.strip():
        return "DEGRADED"
    if err is not None and not isinstance(err, str) and bool(err):
        return "DEGRADED"

    if _is_blocked_receipt(last_receipt, active_val):
        return "BUSY_BLOCKED"

    if active_val == 0:
        return "IDLE"

    idle_min = _as_non_bool_int(last_receipt.get("idle_minutes"))
    if idle_min is not None and idle_min >= IDLE_SLOT_MIN_MINUTES and not _extract_valid_artifacts(last_receipt):
        return "IDLE"

    last_art_ts = parse_iso_utc(last_receipt.get("last_artifact_at"))
    if (
        last_art_ts is not None
        and not _extract_valid_artifacts(last_receipt)
        and (now_dt - last_art_ts) >= timedelta(minutes=IDLE_SLOT_MIN_MINUTES)
    ):
        return "IDLE"

    return "HEALTHY"


def output_per_slot_hour(
    receipts: Sequence[dict[str, Any]],
    slot_hours: float,
    *,
    now: datetime | str | None = None,
    idle_threshold_minutes: int = IDLE_SLOT_MIN_MINUTES,
) -> dict[str, Any]:
    """Compute verified artifacts per slot-hour and idle/unverified/blocked slot status."""
    slot_hours_val = _normalize_slot_hours(slot_hours)
    chronological: list[tuple[datetime, int, dict[str, Any]]] = []
    for idx, entry in enumerate(receipts):
        if not isinstance(entry, dict):
            continue
        ts = parse_iso_utc(entry.get("time"))
        if ts is None:
            continue
        chronological.append((ts, idx, entry))
    chronological.sort(key=lambda item: (item[0], item[1]))

    unique_artifacts: set[tuple[str, str]] = set()
    verified_entries: list[tuple[datetime, dict[str, Any], int]] = []
    unverified_count = 0
    last_activity_ts: datetime | None = None

    for ts, _, entry in chronological:
        active_val = _as_non_bool_int(entry.get("active"))
        err = entry.get("err")
        has_err = bool(err.strip()) if isinstance(err, str) else bool(err)
        if _has_unverified_action(entry) or active_val is None or active_val < 0 or has_err:
            unverified_count += 1
            continue

        verified_entries.append((ts, entry, active_val))
        arts = _extract_valid_artifacts(entry)
        for art in arts:
            unique_artifacts.add(art)
        if arts or _has_blocker_label(entry, active_val):
            last_activity_ts = ts

    rate = round(len(unique_artifacts) / slot_hours_val, 4) if slot_hours_val > 0 else 0.0
    ref_now = _resolve_now(now) if now is not None else (
        chronological[-1][0] if chronological else datetime.now(timezone.utc)
    )

    is_idle = False
    idle_minutes: int | None = None

    if not chronological:
        status = "UNVERIFIED"
    else:
        latest_ts, _, latest_entry = chronological[-1]
        seat_class = classify_seat(latest_entry, now=ref_now)
        if seat_class == "UNVERIFIED":
            status = "UNVERIFIED"
        elif seat_class == "BUSY_BLOCKED":
            status = "BLOCKED"
        elif seat_class == "DEGRADED":
            status = "DEGRADED"
        else:
            latest_active = _as_non_bool_int(latest_entry.get("active")) or 0
            if last_activity_ts is not None:
                idle_minutes = max(0, int((ref_now - last_activity_ts).total_seconds() // 60))
            elif verified_entries:
                idle_minutes = max(0, int((ref_now - verified_entries[0][0]).total_seconds() // 60))
            else:
                idle_minutes = 0

            if seat_class == "IDLE" or latest_active == 0 or idle_minutes >= idle_threshold_minutes:
                is_idle = True
                status = "IDLE"
            else:
                status = "HEALTHY"

    return {
        "artifacts_count": len(unique_artifacts),
        "artifacts": [{"kind": kind, "ref": ref} for kind, ref in sorted(unique_artifacts)],
        "slot_hours": slot_hours_val,
        "artifacts_per_slot_hour": rate,
        "status": status,
        "idle": is_idle,
        "idle_minutes": idle_minutes,
        "verified_receipts": len(verified_entries),
        "unverified_receipts": unverified_count,
    }


def load_receipts_jsonl(path: Path, agent: str | None = None) -> list[dict[str, Any]]:
    """Read a receipts.jsonl file, optionally filtered to one agent."""
    if not path.is_file():
        return []
    out: list[dict[str, Any]] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        if agent and obj.get("agent") != agent:
            continue
        out.append(obj)
    return out


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Compute cloud seat classification and artifacts-per-slot-hour metrics."
    )
    parser.add_argument("--receipts", type=Path, required=True, help="Path to receipts.jsonl")
    parser.add_argument("--agent", type=str, default=None, help="Filter to a single agent (e.g. G1)")
    parser.add_argument("--slot-hours", type=float, default=1.0, help="Slot-hours denominator")
    parser.add_argument("--now", type=str, default=None, help="Optional UTC ISO-8601 reference time")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    return parser


def _latest_receipt(receipts: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    chronological: list[tuple[datetime, int, dict[str, Any]]] = []
    for idx, entry in enumerate(receipts):
        if not isinstance(entry, dict):
            continue
        ts = parse_iso_utc(entry.get("time"))
        if ts is None:
            continue
        chronological.append((ts, idx, entry))
    if not chronological:
        return receipts[-1] if receipts else None
    chronological.sort(key=lambda item: (item[0], item[1]))
    return chronological[-1][2]


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    receipts = load_receipts_jsonl(args.receipts, agent=args.agent)
    try:
        metrics = output_per_slot_hour(receipts, args.slot_hours, now=args.now)
        last_receipt = _latest_receipt(receipts)
        metrics["seat_class"] = classify_seat(last_receipt, now=args.now)
    except ValueError as exc:
        sys.stderr.write(f"ERROR: {exc}\n")
        return 1
    if args.json:
        sys.stdout.write(json.dumps(metrics, indent=2) + "\n")
    else:
        sys.stdout.write(
            f"status={metrics['status']} seat_class={metrics['seat_class']} "
            f"artifacts={metrics['artifacts_count']} "
            f"rate={metrics['artifacts_per_slot_hour']}/slot-hr "
            f"idle={metrics['idle']}\n"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
