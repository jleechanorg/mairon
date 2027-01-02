#!/usr/bin/env python3
"""Zero-LLM pre-tick cloud seat collector (stdlib only).

Reads Gemini/agent probe receipts (``~/.local/state/gemini-agent/receipts.jsonl``),
optional dispatch receipts (``~/.local/state/mairon-orch/dispatches/*.json``),
an optional seat->gh-login/branch-prefix map file, and optional previous
``seats.json``, then atomically writes ``~/.local/state/mairon-orch/seats.json``
(<= 4 KB).

Optional ``--live`` mode queries GitHub via at most one ``gh api graphql`` call
per repository using ``GH_PROMPT_DISABLED=1 GH_NO_UPDATE_NOTIFIER=1 GH_PAGER=""``
and ``timeout 60s``, aborting immediately with ``RATE_LIMITED`` on HTTP 403.

HEALTHY invariant:
    A seat is ``HEALTHY`` ONLY when:
      1. ``classify_seat`` classifies the latest receipt as ``HEALTHY``,
      2. the latest probe is readable and fresh (``<= 45 min``),
      3. stuck approvals == 0 (``needsApprovalRemaining == 0`` or all remaining
         approvals are accounted for by ``held_payment``),
      4. it is not flatlined (``< 6`` identical consecutive active reads or
         span ``< 60 min``), and
      5. it has a verified artifact within its class timeout
         (Dots one-shot: ``90 min``; Instinct/Gemini end-to-end: ``240 min``).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from mairon_seat_metrics import (  # noqa: E402
    VALID_ARTIFACT_KINDS,
    _as_non_bool_int,
    _has_unverified_action,
    classify_seat,
    parse_iso_utc,
)

DEFAULT_ORCH_DIR = Path.home() / ".local" / "state" / "mairon-orch"
DEFAULT_RECEIPTS_PATH = Path.home() / ".local" / "state" / "gemini-agent" / "receipts.jsonl"
DEFAULT_DISPATCHES_DIR = DEFAULT_ORCH_DIR / "dispatches"
DEFAULT_SEATS_PATH = DEFAULT_ORCH_DIR / "seats.json"
DEFAULT_SEAT_MAP_PATH = DEFAULT_ORCH_DIR / "seat-map.json"

SEATS = (
    "jlc-wa",
    "jlc-mini",
    "G1",
    "G2",
    "G3",
    "Muse",
    "TestDot",
    "Instinct",
    "GrokMain",
    "GrokAlerting",
    "Duet",
)

SEAT_ALIASES: dict[str, str] = {
    "grok main": "GrokMain",
    "grokmain": "GrokMain",
    "grok alerting": "GrokAlerting",
    "grokalerting": "GrokAlerting",
    "testdot(dot-secondary)": "TestDot",
    "testdot": "TestDot",
}

SEAT_CLASSES: dict[str, str] = {
    "jlc-wa": "dot",
    "jlc-mini": "dot",
    "TestDot": "dot",
    "Muse": "dot",
    "G1": "gemini",
    "G2": "gemini",
    "G3": "gemini",
    "Duet": "duet",
    "Instinct": "instinct",
    "GrokMain": "instinct",
    "GrokAlerting": "instinct",
}

CLASS_TIMEOUT_MINUTES: dict[str, int] = {
    "dot": 90,
    "gemini": 240,
    "duet": 240,
    "instinct": 240,
}

PROBE_MAX_AGE_MINUTES = 45
FLATLINE_MIN_COUNT = 6
FLATLINE_MIN_SPAN_MINUTES = 60
IDLE_MIN_MINUTES = 20
MAX_SEATS_JSON_BYTES = 4096
GH_TIMEOUT_SECONDS = 60

LIVE_SEAT_QUERY = """
query($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) {
    pullRequests(states: [OPEN, MERGED], first: 30, orderBy: {field: UPDATED_AT, direction: DESC}) {
      nodes {
        number
        state
        updatedAt
        headRefName
        author { login }
      }
    }
  }
}
""".strip()

Runner = Callable[..., subprocess.CompletedProcess]


def normalize_seat_name(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    if cleaned in SEATS:
        return cleaned
    return SEAT_ALIASES.get(cleaned.lower())


def seat_class_for(seat: str, seat_map: dict[str, Any] | None = None) -> str:
    if seat_map and isinstance(seat_map.get(seat), dict):
        cls = str(seat_map[seat].get("class") or "").strip().lower()
        if cls in CLASS_TIMEOUT_MINUTES:
            return cls
    return SEAT_CLASSES.get(seat, "dot")


def _extract_held_payment(entry: dict[str, Any]) -> int:
    for key in ("held_payment", "heldPayment", "payment_held", "paymentHeld"):
        val = _as_non_bool_int(entry.get(key))
        if val is not None and val >= 0:
            return val
    held_list = entry.get("heldApprovals")
    if isinstance(held_list, list):
        count = 0
        for item in held_list:
            if isinstance(item, dict) and str(item.get("reason") or "").lower() in (
                "payment",
                "payment_hold",
                "billing",
            ):
                count += 1
        return count
    if entry.get("paymentHold") is True or str(entry.get("approvalHoldReason") or "").lower() in (
        "payment",
        "payment_hold",
    ):
        rem = _as_non_bool_int(entry.get("needsApprovalRemaining"))
        return max(0, rem or 0)
    return 0


def _is_readable_entry(entry: dict[str, Any]) -> bool:
    if _has_unverified_action(entry):
        return False
    if _as_non_bool_int(entry.get("active")) is None:
        return False
    err = entry.get("err")
    if isinstance(err, str) and err.strip():
        return False
    if err is not None and not isinstance(err, str) and bool(err):
        return False
    return True


def _is_blocked_entry(entry: dict[str, Any], held_payment: int) -> bool:
    blocker = entry.get("blocker")
    if isinstance(blocker, str) and blocker.strip():
        return True
    active_val = _as_non_bool_int(entry.get("active"))
    if active_val is None:
        return False
    remaining = _as_non_bool_int(entry.get("needsApprovalRemaining")) or 0
    stuck = max(0, remaining - held_payment)
    needs_approval = _as_non_bool_int(entry.get("needsApproval"))
    if stuck > 0 and needs_approval is not None and needs_approval == active_val:
        return True
    progressing = _as_non_bool_int(entry.get("activeProgressing"))
    if active_val > 0 and progressing == 0 and stuck > 0:
        return True
    return False


def _extract_artifacts_with_ts(
    entry: dict[str, Any], ts: datetime
) -> list[tuple[datetime, str, str]]:
    raw = entry.get("artifacts")
    if not isinstance(raw, list):
        return []
    found: list[tuple[datetime, str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "").strip().lower()
        ref = str(item.get("ref") or "").strip()
        if kind in VALID_ARTIFACT_KINDS and ref:
            art_ts = parse_iso_utc(item.get("time")) or ts
            found.append((art_ts, kind, ref))
    return found


def _load_receipts_by_seat(
    receipts_path: Path,
) -> dict[str, list[tuple[datetime, int, dict[str, Any]]]]:
    if not receipts_path.is_file():
        return {}
    try:
        lines = receipts_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    by_seat: dict[str, list[tuple[datetime, int, dict[str, Any]]]] = {}
    for idx, raw in enumerate(lines):
        stripped = raw.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        seat = normalize_seat_name(obj.get("seat") or obj.get("agent"))
        if seat is None:
            continue
        ts = parse_iso_utc(obj.get("time"))
        if ts is None:
            continue
        by_seat.setdefault(seat, []).append((ts, idx, obj))
    for entries in by_seat.values():
        entries.sort(key=lambda item: (item[0], item[1]))
    return by_seat


def _load_dispatches(dispatches_dir: Path | None) -> dict[str, list[dict[str, Any]]]:
    if dispatches_dir is None or not dispatches_dir.is_dir():
        return {}
    out: dict[str, list[dict[str, Any]]] = {}
    for path in sorted(dispatches_dir.glob("*.json")):
        if path.name.startswith("."):
            continue
        try:
            obj = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(obj, dict):
            continue
        seat = normalize_seat_name(obj.get("seat"))
        if seat is None:
            continue
        out.setdefault(seat, []).append(obj)
    return out


def _load_json_dict(path: Path | None) -> dict[str, Any]:
    if path is None or not path.is_file():
        return {}
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return obj if isinstance(obj, dict) else {}


def _flatline_span(entries: list[tuple[datetime, int, dict[str, Any]]]) -> tuple[int, int]:
    """Return (trailing_identical_active_count, span_min)."""
    readable = [
        (ts, _as_non_bool_int(entry.get("active")))
        for ts, _, entry in entries
        if _is_readable_entry(entry)
    ]
    readable = [(ts, act) for ts, act in readable if act is not None]
    if not readable:
        return 0, 0
    target_active = readable[-1][1]
    streak_start = readable[-1][0]
    count = 0
    for ts, act in reversed(readable):
        if act != target_active:
            break
        streak_start = ts
        count += 1
    span_min = max(0, int((readable[-1][0] - streak_start).total_seconds() // 60)) if count >= 2 else 0
    return count, span_min


def _blocked_minutes(
    entries: list[tuple[datetime, int, dict[str, Any]]],
    now: datetime,
) -> int:
    readable = [(ts, entry) for ts, _, entry in entries if _is_readable_entry(entry)]
    if not readable:
        return 0
    last_ts, last_entry = readable[-1]
    if not _is_blocked_entry(last_entry, _extract_held_payment(last_entry)):
        return 0
    streak_start = last_ts
    for ts, entry in reversed(readable):
        if not _is_blocked_entry(entry, _extract_held_payment(entry)):
            break
        streak_start = ts
    return max(0, int((now - streak_start).total_seconds() // 60))


def _is_rate_limited(stderr: str, stdout: str = "") -> bool:
    text = f"{stderr}\n{stdout}".lower()
    return (
        "http 403" in text
        or "403 forbidden" in text
        or "rate limit" in text
        or "api rate limit exceeded" in text
    )


def fetch_live_seat_artifacts(
    repos: Sequence[str],
    seat_map: dict[str, Any],
    *,
    runner: Runner = subprocess.run,
) -> tuple[dict[str, list[tuple[datetime, str, str]]] | None, bool]:
    """Fetch PR artifacts per seat using at most 1 gh call per repo; abort on HTTP 403."""
    env = dict(os.environ)
    env["GH_PROMPT_DISABLED"] = "1"
    env["GH_NO_UPDATE_NOTIFIER"] = "1"
    env["GH_PAGER"] = ""

    timeout_bin = shutil.which("timeout")
    gh_prefix = [timeout_bin, f"{GH_TIMEOUT_SECONDS}s", "gh"] if timeout_bin else ["gh"]

    artifacts_by_seat: dict[str, list[tuple[datetime, str, str]]] = {}
    for repo in repos:
        if "/" not in repo:
            continue
        owner, name = repo.split("/", 1)
        cmd = gh_prefix + [
            "api",
            "graphql",
            "-f",
            f"query={LIVE_SEAT_QUERY}",
            "-f",
            f"owner={owner}",
            "-f",
            f"name={name}",
        ]
        proc = runner(
            cmd,
            capture_output=True,
            text=True,
            timeout=GH_TIMEOUT_SECONDS,
            env=env,
            check=False,
        )
        if proc.returncode != 0:
            if _is_rate_limited(proc.stderr or "", proc.stdout or ""):
                return None, True
            raise RuntimeError(
                f"gh api graphql failed for {repo} (rc={proc.returncode}): {(proc.stderr or '').strip()}"
            )
        payload = json.loads(proc.stdout)
        nodes = (
            (((payload.get("data") or {}).get("repository") or {}).get("pullRequests") or {}).get("nodes")
            or []
        )
        repo_short = name.lower()
        for pr in nodes:
            updated_at = parse_iso_utc(pr.get("updatedAt"))
            number = pr.get("number")
            if updated_at is None or not isinstance(number, int):
                continue
            login = str(((pr.get("author") or {}).get("login")) or "").strip().lower()
            branch = str(pr.get("headRefName") or "").strip().lower()
            ref = f"{repo_short}#{number}"
            for seat in SEATS:
                cfg = seat_map.get(seat)
                if not isinstance(cfg, dict):
                    continue
                cfg_login = str(cfg.get("gh_login") or "").strip().lower()
                cfg_prefix = str(cfg.get("branch_prefix") or "").strip().lower()
                if (cfg_login and login == cfg_login) or (cfg_prefix and branch.startswith(cfg_prefix)):
                    artifacts_by_seat.setdefault(seat, []).append((updated_at, "pr", ref))

    return artifacts_by_seat, False


def _collect_seat_record(
    seat: str,
    entries: list[tuple[datetime, int, dict[str, Any]]],
    dispatches: list[dict[str, Any]],
    live_artifacts: list[tuple[datetime, str, str]],
    prev_seat_record: dict[str, Any] | None,
    seat_map: dict[str, Any],
    now: datetime,
) -> dict[str, Any]:
    seat_cls = seat_class_for(seat, seat_map)
    timeout_min = CLASS_TIMEOUT_MINUTES[seat_cls]

    latest_ts: datetime | None = None
    latest_entry: dict[str, Any] | None = None
    if entries:
        latest_ts, _, latest_entry = entries[-1]

    readable = bool(latest_entry is not None and _is_readable_entry(latest_entry))
    last_probe_age_min = (
        max(0, int((now - latest_ts).total_seconds() // 60))
        if latest_ts is not None
        else None
    )

    held_payment = _extract_held_payment(latest_entry) if latest_entry else 0
    # Keep the legacy integer schema; readable=False means this count is unknown.
    raw_remaining = (
        _as_non_bool_int(latest_entry.get("needsApprovalRemaining")) or 0
        if latest_entry
        else 0
    )
    stuck_approvals = max(0, raw_remaining - held_payment)

    # Collect verified artifacts from receipts, completed dispatches, and live GitHub map
    candidates: list[tuple[datetime, str, str]] = []
    first_verified_ts: datetime | None = None
    last_activity_ts: datetime | None = None

    for ts, _, entry in entries:
        if not _is_readable_entry(entry):
            continue
        if first_verified_ts is None:
            first_verified_ts = ts
        arts = _extract_artifacts_with_ts(entry, ts)
        candidates.extend(arts)
        if arts or _is_blocked_entry(entry, _extract_held_payment(entry)):
            last_activity_ts = ts

    for disp in dispatches:
        art = disp.get("completed_artifact") or disp.get("artifact")
        art_ts = parse_iso_utc(disp.get("completed_at") or disp.get("dispatched_at"))
        if isinstance(art, dict) and art_ts is not None:
            kind = str(art.get("kind") or "").strip().lower()
            ref = str(art.get("ref") or "").strip()
            if kind in VALID_ARTIFACT_KINDS and ref:
                candidates.append((art_ts, kind, ref))

    candidates.extend(live_artifacts)

    last_artifact: dict[str, Any] | None = None
    if candidates:
        candidates.sort(key=lambda item: item[0])
        art_ts, kind, ref = candidates[-1]
        art_age_min = max(0, int((now - art_ts).total_seconds() // 60))
        last_artifact = {"kind": kind, "ref": ref, "age_min": art_age_min}
        if last_activity_ts is None or art_ts > last_activity_ts:
            last_activity_ts = art_ts

    # Progressing: new artifact since previous seats.json
    prev_art = (
        prev_seat_record.get("last_artifact")
        if isinstance(prev_seat_record, dict)
        else None
    )
    if last_artifact is None:
        progressing = False
    elif not isinstance(prev_art, dict):
        progressing = True
    else:
        progressing = (last_artifact["kind"], last_artifact["ref"]) != (
            prev_art.get("kind"),
            prev_art.get("ref"),
        )

    flatline_count, flatline_span_min = _flatline_span(entries)
    blocked_min = _blocked_minutes(entries, now)

    if last_activity_ts is not None:
        idle_min = max(0, int((now - last_activity_ts).total_seconds() // 60))
    elif first_verified_ts is not None:
        idle_min = max(0, int((now - first_verified_ts).total_seconds() // 60))
    else:
        idle_min = 0

    # Reuse classify_seat with payment-held approvals subtracted so payment holds are not flagged stuck
    adjusted_entry: dict[str, Any] | None = None
    if latest_entry is not None:
        adjusted_entry = dict(latest_entry)
        if held_payment > 0:
            adjusted_entry["needsApprovalRemaining"] = stuck_approvals
            na = _as_non_bool_int(latest_entry.get("needsApproval"))
            if na is not None:
                adjusted_entry["needsApproval"] = max(0, na - held_payment)

    state = classify_seat(adjusted_entry, now=now)

    # Enforce strict HEALTHY gate
    if state == "HEALTHY":
        if not readable or last_probe_age_min is None:
            state = "UNVERIFIED"
        elif last_probe_age_min > PROBE_MAX_AGE_MINUTES:
            state = "DEGRADED"
        elif stuck_approvals > 0:
            state = "BUSY_BLOCKED"
        elif flatline_count >= FLATLINE_MIN_COUNT and flatline_span_min >= FLATLINE_MIN_SPAN_MINUTES:
            state = "DEGRADED"
        elif last_artifact is None:
            state = "IDLE" if idle_min >= IDLE_MIN_MINUTES else "DEGRADED"
        elif last_artifact["age_min"] > timeout_min:
            state = "DEGRADED"

    return {
        "state": state,
        "readable": readable,
        "last_probe_age_min": last_probe_age_min,
        "needs_approval": raw_remaining,
        "held_payment": held_payment,
        "progressing": progressing,
        "flatline_span_min": flatline_span_min,
        "last_artifact": last_artifact,
        "idle_min": idle_min,
        "blocked_min": blocked_min,
    }


def encode_seats_payload(payload: dict[str, Any]) -> bytes:
    """Compact JSON serialization guaranteed <= 4096 bytes."""
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    if len(raw) <= MAX_SEATS_JSON_BYTES:
        return raw
    # Trim artifact refs if needed to stay strictly within 4KB
    trimmed = json.loads(raw.decode("utf-8"))
    for record in (trimmed.get("seats") or {}).values():
        art = record.get("last_artifact")
        if isinstance(art, dict) and isinstance(art.get("ref"), str) and len(art["ref"]) > 24:
            art["ref"] = art["ref"][:24]
    raw = json.dumps(trimmed, separators=(",", ":"), sort_keys=True).encode("utf-8")
    if len(raw) <= MAX_SEATS_JSON_BYTES:
        return raw
    # Final fallback: drop last_artifact refs only if still over 4KB
    for record in (trimmed.get("seats") or {}).values():
        if isinstance(record.get("last_artifact"), dict):
            record["last_artifact"] = {"kind": record["last_artifact"].get("kind", ""), "age_min": record["last_artifact"].get("age_min")}
    return json.dumps(trimmed, separators=(",", ":"), sort_keys=True).encode("utf-8")


def write_json_atomic(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".seats.", suffix=".tmp", dir=str(path.parent))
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


def collect_seats(
    *,
    receipts_path: Path = DEFAULT_RECEIPTS_PATH,
    dispatches_dir: Path | None = DEFAULT_DISPATCHES_DIR,
    seat_map_path: Path | None = DEFAULT_SEAT_MAP_PATH,
    output_path: Path = DEFAULT_SEATS_PATH,
    previous_seats_path: Path | None = None,
    now: datetime | str | None = None,
    live: bool = False,
    repos: Sequence[str] = (),
    dry_run: bool = False,
    runner: Runner = subprocess.run,
) -> tuple[dict[str, Any] | None, bytes, bool]:
    """Collect seat states and write seats.json atomically.

    Returns ``(snapshot_dict, encoded_bytes, rate_limited)``.
    """
    now_dt = parse_iso_utc(now) if now is not None else datetime.now(timezone.utc)
    if now_dt is None:
        raise ValueError(f"Invalid timestamp: {now!r}")

    seat_map = _load_json_dict(seat_map_path)
    live_artifacts: dict[str, list[tuple[datetime, str, str]]] = {}
    if live:
        target_repos = list(repos) or ["jleechanorg/worldarchitect.ai", "jleechanorg/worldai_frontend"]
        fetched, rate_limited = fetch_live_seat_artifacts(
            target_repos, seat_map, runner=runner
        )
        if rate_limited or fetched is None:
            return None, b"", True
        live_artifacts = fetched

    by_seat = _load_receipts_by_seat(receipts_path)
    dispatches_by_seat = _load_dispatches(dispatches_dir)
    prev_data = _load_json_dict(previous_seats_path or output_path)
    prev_seats = prev_data.get("seats") if isinstance(prev_data.get("seats"), dict) else {}

    seats_out: dict[str, dict[str, Any]] = {}
    for seat in SEATS:
        seats_out[seat] = _collect_seat_record(
            seat,
            by_seat.get(seat, []),
            dispatches_by_seat.get(seat, []),
            live_artifacts.get(seat, []),
            prev_seats.get(seat) if isinstance(prev_seats, dict) else None,
            seat_map,
            now_dt,
        )

    snapshot = {
        "updated_at": now_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "seats": seats_out,
    }
    encoded = encode_seats_payload(snapshot)
    if not dry_run:
        write_json_atomic(output_path, encoded)
    return snapshot, encoded, False


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Zero-LLM pre-tick collector for ~/.local/state/mairon-orch/seats.json."
    )
    parser.add_argument("--receipts-path", type=Path, default=DEFAULT_RECEIPTS_PATH)
    parser.add_argument("--dispatches-dir", type=Path, default=DEFAULT_DISPATCHES_DIR)
    parser.add_argument("--seat-map", type=Path, default=DEFAULT_SEAT_MAP_PATH)
    parser.add_argument("--output", type=Path, default=DEFAULT_SEATS_PATH)
    parser.add_argument("--now", type=str, default=None)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--repo", action="append", dest="repos", default=None)
    parser.add_argument("--dry-run", action="store_true")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    runner: Runner = subprocess.run,
) -> int:
    args = build_parser().parse_args(argv)
    snapshot, encoded, rate_limited = collect_seats(
        receipts_path=args.receipts_path,
        dispatches_dir=args.dispatches_dir,
        seat_map_path=args.seat_map,
        output_path=args.output,
        now=args.now,
        live=args.live,
        repos=tuple(args.repos or ()),
        dry_run=args.dry_run,
        runner=runner,
    )
    if rate_limited or snapshot is None:
        sys.stdout.write("RATE_LIMITED\n")
        return 1
    if args.dry_run:
        sys.stdout.write(encoded.decode("utf-8") + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
