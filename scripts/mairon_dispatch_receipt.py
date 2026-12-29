#!/usr/bin/env python3
"""Dispatch receipt CLI for p1-orch seat assignments (stdlib only).

Subcommands:
  compare-work:
      Compare a single normalized observation from stdin. This read-only
      recommendation assumes the caller checked evidence at its source.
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
import fcntl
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
    PROBE_MAX_AGE_MINUTES,
    seat_class_for,
)

DEFAULT_WINDOW_END = "2026-12-24T23:06:11Z"
DEFAULT_OWNER = "p1-orch"
COMPLETED_STATUSES = frozenset({"completed", "closed", "done"})


def compare_work(sample: dict[str, Any]) -> dict[str, Any]:
    """Compare one frozen assignment with source-verified, normalized events."""
    def require_keys(value: Any, keys: set[str], field: str) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise ValueError(f"{field}: expected object")
        missing, extra = keys - value.keys(), value.keys() - keys
        if missing or extra:
            detail = f"missing {sorted(missing)}" if missing else f"extra {sorted(extra)}"
            raise ValueError(f"{field}: {detail}")
        return value

    def require_minute(value: Any, field: str) -> None:
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ValueError(f"{field}: expected non-negative integer")

    def require_text(value: Any, field: str) -> None:
        if not _is_non_empty_str(value):
            raise ValueError(f"{field}: expected non-empty string")

    sample = require_keys(sample, {"now", "work", "probe", "hold", "events"}, "sample")
    now = sample["now"]
    require_minute(now, "now")
    work = sample["work"]
    identity_keys = ("id", "attempt_id", "seat", "repo", "head", "finding_ref")
    work = require_keys(work, {*identity_keys, "owner", "sent", "check", "expected"}, "work")

    def identity(record: dict, field: str) -> tuple:
        for key in identity_keys:
            if record[key] is not None:
                require_text(record[key], f"{field}.{key}")
        if record["repo"] is not None and not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", record["repo"]):
            raise ValueError(f"{field}.repo: expected owner/name")
        if record["head"] is not None and not re.fullmatch(r"[0-9a-f]{40}", record["head"]):
            raise ValueError(f"{field}.head: expected full lowercase Git SHA")
        return tuple(record[key] for key in identity_keys)

    target = identity(work, "work")
    require_text(work["owner"], "work.owner")
    require_minute(work["sent"], "work.sent")
    require_minute(work["check"], "work.check")
    if work["sent"] > now or work["sent"] > work["check"]:
        raise ValueError("work.sent: cannot exceed now or work.check")
    expected = work["expected"]
    if expected not in ("review", "finding"):
        raise ValueError("work.expected: expected review or finding")
    # A code review has no finding reference. A research finding has no Git identity.
    required = {"id", "attempt_id", "seat"}
    required.update(("repo", "head") if expected == "review" else ("finding_ref",))
    complete = {key for key in identity_keys if work[key] is not None} == required

    probe = sample["probe"]
    if probe is not None:
        probe = require_keys(probe, {"at", "status"}, "probe")
        require_minute(probe["at"], "probe.at")
        if probe["status"] not in ("ok", "failed"):
            raise ValueError("probe.status: expected ok or failed")
    hold = sample["hold"]
    if hold is not None:
        hold = require_keys(hold, {"reason", "release_condition"}, "hold")
        require_text(hold["reason"], "hold.reason")
        require_text(hold["release_condition"], "hold.release_condition")
    events = sample["events"]
    if not isinstance(events, list):
        raise ValueError("events: expected array")
    eligible_by_ref: dict[str, dict[str, Any]] = {}
    ambiguous_refs: set[str] = set()
    for i, event in enumerate(events):
        field = f"events[{i}]"
        event = require_keys(event, {*identity_keys, "at", "kind", "ev_ref", "verified_by", "outcome"}, field)
        require_minute(event["at"], field + ".at")
        if event["kind"] not in ("ack", "started", "review", "finding"):
            raise ValueError(field + ".kind: invalid enum")
        if event["verified_by"] not in (None, "coordinator", "artifact_verifier"):
            raise ValueError(field + ".verified_by: invalid enum")
        if event["outcome"] not in (None, "approved", "withheld", "delivered"):
            raise ValueError(field + ".outcome: invalid enum")
        if event["ev_ref"] is not None and not _is_non_empty_str(event["ev_ref"]):
            raise ValueError(field + ".ev_ref: expected string or null")
        if identity(event, field) != target or not complete:
            continue
        if not work["sent"] <= event["at"] <= now:
            continue
        if event["ev_ref"] is None:
            continue
        if event["kind"] in ("ack", "started"):
            valid = event["verified_by"] == "coordinator" and event["outcome"] is None
        else:
            allowed = ("approved", "withheld") if expected == "review" else ("delivered",)
            valid = event["kind"] == expected and event["verified_by"] == "artifact_verifier" and event["outcome"] in allowed
        if not valid:
            continue
        previous = eligible_by_ref.get(event["ev_ref"])
        if previous is not None and previous != event:
            ambiguous_refs.add(event["ev_ref"])
        else:
            eligible_by_ref[event["ev_ref"]] = event
    eligible = [e for ref, e in eligible_by_ref.items() if ref not in ambiguous_refs]
    results = {e["outcome"] for e in eligible if e["kind"] == expected}
    steps = {e["kind"] for e in eligible}
    last = "started" if "started" in steps else "ack" if "ack" in steps else "sent"
    outcome = None
    if not complete:
        proof = "unbound"
    elif ambiguous_refs or len(results) > 1:
        proof = "conflict"
    elif results:
        proof, last, outcome = "matched", expected, results.pop()
    else:
        proof = "missing"

    reach = "unknown"
    if probe and probe["at"] <= now:
        if now - probe["at"] > PROBE_MAX_AGE_MINUTES:
            reach = "stale"
        else:
            reach = "observed" if probe["status"] == "ok" else "failed"
    if hold:
        action = "respect_hold"
    elif proof in ("unbound", "conflict"):
        action = "inspect_now"
    elif proof == "matched":
        action = "verify_outcome"
    elif now < work["check"]:
        action = "wait_for_check"
    elif reach == "failed":
        action = "inspect_route"
    else:
        action = "inspect_now"
    return {"id": work["id"], "attempt_id": work["attempt_id"], "reachability": reach,
            "last_step": last, "proof": proof, "outcome": outcome, "owner": work["owner"],
            "check": work["check"], "hold": hold, "action": action}


def _unique_json(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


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
    tracking: dict | None = None,
    source_file: str | None = None,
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
    # One directory-wide lock protects both backlog uniqueness and attempt IDs.
    dispatches_dir.mkdir(parents=True, exist_ok=True)
    with (dispatches_dir / ".write.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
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
        suffix = 0
        while target.exists():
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
        if source_file is not None:
            receipt["source_file"] = source_file
        if tracking is not None:
            if not isinstance(tracking, dict) or tracking.keys() != {
                "expected", "repo", "head", "finding_ref", "check", "hold"
            }:
                raise ValueError("tracking needs expected, repo, head, finding_ref, check and hold")
            sent = int(now_dt.timestamp() // 60)
            work = {k: v for k, v in tracking.items() if k != "hold"}
            work.update(id=cleaned_backlog, attempt_id=target.name, owner=owner, seat=receipt["seat"], sent=sent)
            sample = dict(work=work, now=sent, hold=tracking["hold"], events=[], probe=None)
            if compare_work(sample)["proof"] == "unbound":
                raise ValueError("tracking requires backlog ID and exact artifact identity")
            receipt["comparison"] = sample
        _write_json_atomic(target, receipt)
        return target


def observe_work(path: Path, update: dict) -> Path:
    """Append coordinator-verified evidence without rewriting dispatch state."""
    if path.suffix != ".json" or path.is_symlink() or not path.is_file():
        raise ValueError("expected a dispatch receipt JSON file")
    if not isinstance(update, dict) or update.keys() != {"revision", "events", "now", "probe", "hold"}:
        raise ValueError("expected revision, events, now, probe and hold")
    update = update.copy()
    revision = update.pop("revision")
    if type(revision) is not int or revision < 1:
        raise ValueError("revision must be a positive integer")
    target = path.parent / "observations" / path.name
    with path.open() as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        receipt = json.load(stream, object_pairs_hook=_unique_json)
        if not isinstance(receipt, dict) or _is_completed(receipt):
            raise ValueError("expected an open tracked receipt")
        initial = receipt.get("comparison")
        compare_work(initial)
        work = initial["work"]
        if work["attempt_id"] != path.name:
            raise ValueError("attempt does not match receipt")
        previous, prior = 0, initial
        if target.exists():
            previous, prior = read_observation(target)
        sample = dict(update, work=work)
        compare_work(sample)
        now = int(datetime.now(timezone.utc).timestamp() // 60)
        if prior["work"] != work or not prior["now"] <= sample["now"] <= now:
            raise ValueError("mismatched work or out-of-order observation")
        if sample["probe"] and sample["probe"]["at"] > sample["now"]:
            raise ValueError("future probe")
        events = list(prior["events"])
        for event in update["events"]:
            if event["at"] > sample["now"] or any(event[k] != work[k] for k in
                    ("id", "attempt_id", "seat", "repo", "head", "finding_ref")):
                raise ValueError("future or mismatched event")
            if event not in events:
                events.append(event)
        sample["events"] = events
        if revision == previous and sample == prior:
            return target
        if revision != previous + 1:
            raise ValueError(f"expected observation revision {previous + 1}")
        _write_json_atomic(target, dict(sample, revision=revision))
    return target


def read_observation(target: Path) -> tuple[int, dict]:
    sample = json.loads(target.read_text(), object_pairs_hook=_unique_json)
    revision = sample.pop("revision", None) if isinstance(sample, dict) else None
    if type(revision) is not int or revision < 1:
        raise ValueError("invalid stored revision")
    compare_work(sample)
    return revision, sample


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
    p_write.add_argument("--owner", default=DEFAULT_OWNER)
    p_write.add_argument("--source-file")
    p_write.add_argument("--track", action="store_true", help="Read comparison metadata from stdin")
    observe = sub.add_parser("observe-work", help="Record verified assignment observations from stdin")
    observe.add_argument("receipt", type=Path)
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

    sub.add_parser("compare-work", help="Compare one normalized assignment with verified evidence on stdin.")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "compare-work":
        try:
            result = compare_work(json.load(sys.stdin, object_pairs_hook=_unique_json))
        except ValueError as exc:
            sys.stderr.write(f"ERROR: invalid compare-work JSON: {exc}\n")
            return 2
        sys.stdout.write(json.dumps(result, separators=(",", ":")) + "\n")
        return 0
    if args.command == "observe-work":
        try:
            print(observe_work(args.receipt, json.load(sys.stdin, object_pairs_hook=_unique_json)))
        except (ValueError, OSError) as exc:
            sys.stderr.write(f"ERROR: {exc}\n")
            return 2
        return 0
    if args.command == "write":
        try:
            tracking = json.load(sys.stdin, object_pairs_hook=_unique_json) if args.track else None
            if args.track and tracking is None:
                raise ValueError("missing tracking metadata")
            path = write_dispatch_receipt(
                tracking=tracking, owner=args.owner, source_file=args.source_file,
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
