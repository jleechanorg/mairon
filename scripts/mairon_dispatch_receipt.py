#!/usr/bin/env python3
"""Dispatch receipt CLI for p1-orch seat assignments (stdlib only).

Subcommands:
  write:
      Write ``~/.local/state/mairon-orch/dispatches/<seat>-<UTC timestamp>.json``
      with ``{seat, task, backlog_id, expected_artifact, dispatched_at, deadline,
      class, owner: 'p1-orch'}``.
      Refuses if:
        - ``deadline`` is later than ``2026-12-24T23:06:11Z`` (unless overridden
          via ``--window-end``), OR
        - ``--backlog-id`` already has an open (not past-deadline, not completed)
          receipt in the dispatches directory.

  list-overdue:
      Print dispatches past their class timeout (``dot``: 90m, ``gemini``: 240m,
      ``instinct``: 240m) with no verified post-dispatch artifact in ``seats.json``.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from mairon_seat_metrics import parse_iso_utc  # noqa: E402
from mairon_seats_collector import (  # noqa: E402
    CLASS_TIMEOUT_MINUTES,
    DEFAULT_DISPATCHES_DIR,
    DEFAULT_SEATS_PATH,
    seat_class_for,
)

DEFAULT_WINDOW_END = "2026-12-24T23:06:11Z"
DEFAULT_OWNER = "p1-orch"
COMPLETED_STATUSES = frozenset({"completed", "closed", "done"})


def _is_non_empty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _safe_filename_part(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", value.strip()) or "seat"


def _is_completed(receipt: dict[str, Any]) -> bool:
    if receipt.get("completed") is True or _is_non_empty_str(receipt.get("completed_at")):
        return True
    status = receipt.get("status")
    return isinstance(status, str) and status.strip().lower() in COMPLETED_STATUSES


def _iter_dispatches(dispatches_dir: Path) -> list[tuple[Path, dict[str, Any]]]:
    if not dispatches_dir.is_dir():
        return []
    items: list[tuple[Path, dict[str, Any]]] = []
    for path in sorted(dispatches_dir.glob("*.json")):
        if path.name.startswith("."):
            continue
        try:
            obj = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(obj, dict):
            items.append((path, obj))
    return items


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = (json.dumps(payload, indent=2, sort_keys=False) + "\n").encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=".dispatch.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def write_dispatch_receipt(
    *,
    seat: str,
    task: str,
    expected_artifact: str,
    deadline: str,
    backlog_id: str | None = None,
    seat_class: str | None = None,
    window_end: str = DEFAULT_WINDOW_END,
    dispatches_dir: Path = DEFAULT_DISPATCHES_DIR,
    now: datetime | str | None = None,
    owner: str = DEFAULT_OWNER,
) -> Path:
    """Validate and atomically write a dispatch receipt JSON file."""
    if not _is_non_empty_str(seat):
        raise ValueError("Invalid --seat: must be a non-empty string")
    if not _is_non_empty_str(task):
        raise ValueError("Invalid --task: must be a non-empty string")
    if not _is_non_empty_str(expected_artifact):
        raise ValueError("Invalid --expected-artifact: must be a non-empty string")

    now_dt = parse_iso_utc(now) if now is not None else datetime.now(timezone.utc)
    if now_dt is None:
        raise ValueError(f"Invalid --now timestamp: {now!r}")

    deadline_dt = parse_iso_utc(deadline)
    if deadline_dt is None:
        raise ValueError(f"Invalid --deadline ISO timestamp: {deadline!r}")

    window_end_dt = parse_iso_utc(window_end)
    if window_end_dt is None:
        raise ValueError(f"Invalid --window-end ISO timestamp: {window_end!r}")

    if deadline_dt > window_end_dt:
        raise ValueError(
            f"Deadline {deadline_dt.strftime('%Y-%m-%dT%H:%M:%SZ')} exceeds "
            f"window end {window_end_dt.strftime('%Y-%m-%dT%H:%M:%SZ')}"
        )

    cleaned_backlog = backlog_id.strip() if isinstance(backlog_id, str) and backlog_id.strip() else None
    if cleaned_backlog is not None:
        for existing_path, existing in _iter_dispatches(dispatches_dir):
            existing_backlog = existing.get("backlog_id")
            if not isinstance(existing_backlog, str) or existing_backlog.strip() != cleaned_backlog:
                continue
            if _is_completed(existing):
                continue
            existing_deadline = parse_iso_utc(existing.get("deadline"))
            if existing_deadline is not None and now_dt <= existing_deadline:
                raise ValueError(
                    f"Backlog ID {cleaned_backlog!r} already has an open dispatch receipt: {existing_path.name}"
                )

    resolved_class = (seat_class or seat_class_for(seat)).strip().lower()
    if resolved_class not in CLASS_TIMEOUT_MINUTES:
        raise ValueError(f"Unsupported dispatch class: {resolved_class!r}")

    ts_slug = now_dt.strftime("%Y%m%dT%H%M%SZ")
    safe_seat = _safe_filename_part(seat)
    target = dispatches_dir / f"{safe_seat}-{ts_slug}.json"
    if target.exists():
        suffix = 1
        while (dispatches_dir / f"{safe_seat}-{ts_slug}-{suffix}.json").exists():
            suffix += 1
        target = dispatches_dir / f"{safe_seat}-{ts_slug}-{suffix}.json"

    receipt: dict[str, Any] = {
        "seat": seat.strip(),
        "task": task.strip(),
        "backlog_id": cleaned_backlog,
        "expected_artifact": expected_artifact.strip(),
        "dispatched_at": now_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "deadline": deadline_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "class": resolved_class,
        "owner": owner,
    }
    _write_json_atomic(target, receipt)
    return target


def list_overdue_dispatches(
    *,
    dispatches_dir: Path = DEFAULT_DISPATCHES_DIR,
    seats_path: Path = DEFAULT_SEATS_PATH,
    now: datetime | str | None = None,
) -> list[dict[str, Any]]:
    """Return dispatches past their class timeout with no post-dispatch artifact in seats.json."""
    now_dt = parse_iso_utc(now) if now is not None else datetime.now(timezone.utc)
    if now_dt is None:
        raise ValueError(f"Invalid --now timestamp: {now!r}")

    seats_map: dict[str, Any] = {}
    if seats_path.is_file():
        try:
            loaded = json.loads(seats_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("seats"), dict):
                seats_map = loaded["seats"]
        except (OSError, ValueError):
            seats_map = {}

    overdue: list[dict[str, Any]] = []
    for path, disp in _iter_dispatches(dispatches_dir):
        if _is_completed(disp):
            continue
        raw_seat = disp.get("seat")
        dispatched_dt = parse_iso_utc(disp.get("dispatched_at"))
        if not _is_non_empty_str(raw_seat) or dispatched_dt is None:
            continue
        seat = raw_seat.strip()

        raw_cls = disp.get("class")
        cls = raw_cls.strip().lower() if _is_non_empty_str(raw_cls) else seat_class_for(seat)
        timeout_min = CLASS_TIMEOUT_MINUTES.get(cls, 90)
        elapsed_min = (now_dt - dispatched_dt).total_seconds() / 60.0
        if elapsed_min <= timeout_min:
            continue

        seat_record = seats_map.get(seat) if isinstance(seats_map, dict) else None
        last_art = seat_record.get("last_artifact") if isinstance(seat_record, dict) else None
        has_recent_artifact = False
        if (
            isinstance(last_art, dict)
            and _is_non_empty_str(last_art.get("kind"))
            and _is_non_empty_str(last_art.get("ref"))
        ):
            art_age = last_art.get("age_min")
            if isinstance(art_age, (int, float)) and not isinstance(art_age, bool):
                has_recent_artifact = math.isfinite(art_age) and 0 <= art_age <= elapsed_min

        if has_recent_artifact:
            continue

        overdue.append(
            {
                "file": path.name,
                "seat": seat,
                "task": disp.get("task") or "",
                "backlog_id": disp.get("backlog_id"),
                "expected_artifact": disp.get("expected_artifact") or "",
                "class": cls,
                "timeout_min": timeout_min,
                "elapsed_min": round(elapsed_min, 1),
                "dispatched_at": disp.get("dispatched_at"),
                "deadline": disp.get("deadline"),
            }
        )

    return overdue


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Manage p1-orch dispatch receipts and list overdue dispatches."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_write = sub.add_parser("write", help="Write a new dispatch receipt JSON file.")
    p_write.add_argument("--seat", required=True)
    p_write.add_argument("--task", required=True)
    p_write.add_argument("--expected-artifact", required=True)
    p_write.add_argument("--deadline", required=True)
    p_write.add_argument("--backlog-id", default=None)
    p_write.add_argument("--class", dest="seat_class", choices=("dot", "gemini", "instinct"), default=None)
    p_write.add_argument("--window-end", default=DEFAULT_WINDOW_END)
    p_write.add_argument("--dispatches-dir", type=Path, default=DEFAULT_DISPATCHES_DIR)
    p_write.add_argument("--now", default=None)

    p_list = sub.add_parser("list-overdue", help="List overdue dispatches missing artifacts in seats.json.")
    p_list.add_argument("--dispatches-dir", type=Path, default=DEFAULT_DISPATCHES_DIR)
    p_list.add_argument("--seats-path", type=Path, default=DEFAULT_SEATS_PATH)
    p_list.add_argument("--now", default=None)
    p_list.add_argument("--json", action="store_true")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "write":
        try:
            path = write_dispatch_receipt(
                seat=args.seat,
                task=args.task,
                expected_artifact=args.expected_artifact,
                deadline=args.deadline,
                backlog_id=args.backlog_id,
                seat_class=args.seat_class,
                window_end=args.window_end,
                dispatches_dir=args.dispatches_dir,
                now=args.now,
            )
        except ValueError as exc:
            sys.stderr.write(f"ERROR: {exc}\n")
            return 1
        sys.stdout.write(f"{path}\n")
        return 0

    if args.command == "list-overdue":
        try:
            overdue = list_overdue_dispatches(
                dispatches_dir=args.dispatches_dir,
                seats_path=args.seats_path,
                now=args.now,
            )
        except ValueError as exc:
            sys.stderr.write(f"ERROR: {exc}\n")
            return 1
        if args.json:
            sys.stdout.write(json.dumps(overdue, indent=2) + "\n")
        else:
            for item in overdue:
                sys.stdout.write(
                    f"OVERDUE {item['seat']} [{item['class']}] "
                    f"elapsed={item['elapsed_min']}m>{item['timeout_min']}m "
                    f"backlog={item['backlog_id'] or '-'} "
                    f"expected={item['expected_artifact']} ({item['file']})\n"
                )
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
