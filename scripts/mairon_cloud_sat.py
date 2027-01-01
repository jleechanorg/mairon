#!/usr/bin/env python3
"""Headless cloud-sat worker: refresh cloud.json from live sources.

Run by launchd (`org.mairon.cloud-sat`, every 600s) and managed by mairon p1.
It shells out to the existing deterministic scripts, reads live state, and
atomically writes `~/.local/state/mairon-orch/cloud.json` (<1 KB) plus
`cloud-sat-status.json` (worker heartbeat for p1).

Never writes `gemini-agent/config.json` or any `approved_until`; never prints
secrets, tokens, or door URLs. Stdlib only.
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
DEFAULT_STATUS_PATH = "cloud-sat-status.json"
LIVE_SEATS_PATH = "cloud-seats-live.json"
LIVE_SEATS_MAX_AGE_MIN = 180
REQUESTS_DIRNAME = "cloud-sat-requests"
HANDLED_DIRNAME = "handled"
MAX_CLOUD_BYTES = 1024
MAX_STATUS_BYTES = 2048
DOT_HEARTBEAT_MAX_AGE_MIN = 90
BABYSIT_DOT_ACCOUNTS = (("worldarchitect", "jlc-wa"), ("test", "TestDot"), ("jleechan", "jlc-mini"))

# Keep this aligned with the watchdog's launchd labels (short name -> label).
LAUNCHD_LABELS = (
    ("com.jleechanorg.dot-door", "dot_door"),
    ("org.jleechan.gemini-activity", "gemini_activity"),
    ("org.prw.pr-stage5-scanner", "pr_stage5_scanner"),
)
DOT_SEAT_KEYS = (
    ("worldaidot", "jlc-wa"),
    ("testdot", "TestDot"),
    ("jlc-mini", "jlc-mini"),
    ("grokbot", "GrokMain"),
)
CHAT_RELAY_LABEL = "org.mairon.chat-relay"
CHAT_RELAY_LOG = "chat-relay.err.log"
CHAT_RELAY_MAX_AGE_MIN = 15
CHAT_RELAY_TICK_RE = re.compile(r"tick matched=(\d+)")
GEMINI_RECEIPT_MAX_AGE_MIN = 40
ALLOWED_ASKS = ("scan", "recheck")
DENIED_ASKS = ("extend_approved_until", "approve_held", "merge", "deploy", "credential")
RECHECK_SEATS = ("G1", "G2", "G3")
RECHECK_MIN_RECEIPT_AGE_MIN = 5

Runner = Callable[..., subprocess.CompletedProcess]


def parse_iso_utc(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def format_iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def read_approved_until(config_path: Path) -> str | None:
    """Read the live human approval window (read-only)."""
    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    value = data.get("approved_until") if isinstance(data, dict) else None
    return value if isinstance(value, str) and value else None


def read_receipts(path: Path) -> dict[str, dict[str, Any]]:
    """Latest readable-or-not receipt per Gemini agent, without interpreting it."""
    latest: dict[str, dict[str, Any]] = {}
    if not path.is_file():
        return latest
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return latest
    for raw in lines:
        stripped = raw.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        agent = obj.get("agent")
        if agent not in ("G1", "G2", "G3"):
            continue
        ts = parse_iso_utc(obj.get("time"))
        if ts is None:
            continue
        prev = latest.get(agent)
        prev_ts = parse_iso_utc(prev.get("time")) if isinstance(prev, dict) else None
        if prev_ts is None or ts >= prev_ts:
            latest[agent] = obj
    return latest


def read_seats(path: Path) -> dict[str, str]:
    """Map seat -> collector state (HEALTHY | DEGRADED | BUSY_BLOCKED | UNVERIFIED)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    seats = data.get("seats") if isinstance(data, dict) else None
    if not isinstance(seats, dict):
        return {}
    out: dict[str, str] = {}
    for name, rec in seats.items():
        state = rec.get("state") if isinstance(rec, dict) else None
        if isinstance(state, str) and state:
            out[name] = state
    return out


def read_live_seats(path: Path, now: datetime, verified=None) -> dict[str, str]:
    """Live-read seat evidence (dots/grok/instinct/muse) written by a manual probe pass.

    Honoured only while fresh (<= LIVE_SEATS_MAX_AGE_MIN); never overrides G1/G2/G3.
    Seats may carry an optional per-seat ``verified_at`` or ``updated_at`` ISO timestamp
    that overrides the top-level ``updated_at`` for freshness checks.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    top_ts = parse_iso_utc(data.get("updated_at"))
    max_age = timedelta(minutes=LIVE_SEATS_MAX_AGE_MIN)
    seats = data.get("seats")
    if not isinstance(seats, dict):
        return {}
    out: dict[str, str] = {}
    for name, rec in seats.items():
        if name in ("G1", "G2", "G3") or not isinstance(rec, dict):
            continue
        state = rec.get("s")
        if not (isinstance(state, str) and state):
            continue
        seat_raw = rec.get("verified_at") if rec.get("verified_at") is not None else rec.get("updated_at")
        seat_ts = parse_iso_utc(seat_raw) if seat_raw is not None else top_ts
        if seat_ts is None or not timedelta(0) <= now - seat_ts <= max_age:
            continue
        if verified is not None and seat_raw is not None:
            verified[name] = int(seat_ts.timestamp())
        out[name] = state
    return out


def _watchdog_check_tailscale(runner: Runner = subprocess.run) -> tuple[list[str], str]:
    """Delegate to mairon_watchdog.check_tailscale as single source of truth."""
    try:
        from mairon_watchdog import check_tailscale as wd_check_tailscale
    except ImportError:
        scripts_dir = str(Path(__file__).resolve().parent)
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        from mairon_watchdog import check_tailscale as wd_check_tailscale
    return wd_check_tailscale(runner=runner)


def cloud_tailscale(path: Path, now: datetime, runner: Runner) -> tuple[list[str], str]:
    """Share the watchdog sample for one Cloud-Sat interval, including negative results."""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        checked = parse_iso_utc(doc["checked_at"])
        status = doc["checks"]["tailscale"]
        codes = [a for a in doc["alerts"] if isinstance(a, str) and a.startswith("tailscale_")]
        if checked and timedelta(0) <= now - checked <= timedelta(minutes=10):
            if (status == "ok" and not codes) or (codes and status != "ok"):
                return codes, status
    except (OSError, KeyError, TypeError, ValueError):
        pass
    return _watchdog_check_tailscale(runner=runner)


def check_tailscale(runner: Runner = subprocess.run) -> bool:
    ts_alerts, _ = _watchdog_check_tailscale(runner=runner)
    return not ts_alerts


def check_launchd(runner: Runner = subprocess.run) -> dict[str, str]:
    """Return short label -> ok|missing|exit_nonzero (never prints full output)."""
    try:
        proc = runner(
            ["launchctl", "list"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return {short: "unavailable" for _, short in LAUNCHD_LABELS}
    if proc.returncode != 0:
        return {short: "error" for _, short in LAUNCHD_LABELS}
    found: dict[str, tuple[str, str]] = {}
    for line in proc.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) != 3:
            continue
        pid, status, label = parts[0].strip(), parts[1].strip(), parts[2].strip()
        found[label] = (pid, status)
    statuses: dict[str, str] = {}
    for label, short in LAUNCHD_LABELS:
        if label not in found:
            statuses[short] = "missing"
            continue
        pid, status = found[label]
        statuses[short] = "exit_nonzero" if (pid == "-" and status != "0") else "ok"
    return statuses


def dot_door_last_ok(audit_log: Path, keys: Sequence[str]) -> dict[str, datetime]:
    """Return latest auth=ok UTC timestamp per requested key from audit.log tail."""
    if not audit_log.is_file():
        return {}
    try:
        size = audit_log.stat().st_size
        with audit_log.open("rb") as fh:
            if size > 524_288:
                fh.seek(size - 524_288)
                fh.readline()
            tail = fh.read().decode("utf-8", errors="ignore")
    except OSError:
        return {}
    last_ok: dict[str, datetime] = {}
    for line in tail.splitlines():
        if '"auth"' not in line or '"ok"' not in line:
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        key = rec.get("key")
        if rec.get("auth") != "ok" or key not in keys:
            continue
        ts = parse_iso_utc(rec.get("ts"))
        if ts is not None and (key not in last_ok or ts > last_ok[key]):
            last_ok[key] = ts
    return last_ok


def dot_door_stale_alerts(
    audit_log: Path,
    now: datetime,
    *,
    keys: Sequence[str] = ("dot",),
    max_age_hours: int = 6,
) -> list[str]:
    """Alert when a Dot key has no auth=ok hit in audit.log tail within max_age_hours."""
    if not audit_log.is_file():
        return []
    last_ok = dot_door_last_ok(audit_log, keys)
    alerts: list[str] = []
    for key in keys:
        ts = last_ok.get(key)
        if ts is None:
            alerts.append(f"dot_door_stale:{key}(none)")
            continue
        age_h = (now - ts).total_seconds() / 3600.0
        if age_h > max_age_hours:
            alerts.append(f"dot_door_stale:{key}({int(age_h)}h)")
    return alerts


def _slot_instinct_route(slot: Path) -> str | None:
    """Reuse heartbeat.py's status-line classifier as single source of truth."""
    import importlib.util

    hb_path = Path(__file__).resolve().parent.parent / ".claude/skills/mairon-babysit/heartbeat.py"
    spec = importlib.util.spec_from_file_location("_mairon_babysit_hb", hb_path)
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.slot_instinct_route(slot)


def latest_instinct_route_error(babysit_dir: Path | None) -> str | None:
    """Return latest un-superseded Instinct route error from hourly babysit slots."""
    if babysit_dir is None or not babysit_dir.is_dir():
        return None
    slots = sorted(
        (p for p in babysit_dir.iterdir() if p.is_dir() and re.fullmatch(r"\d{8}T\d{2}", p.name)),
        key=lambda p: p.name,
        reverse=True,
    )
    for slot in slots:
        label = _slot_instinct_route(slot)
        if label == "verified":
            return None
        if label is not None:
            return label
    return None


def dot_heartbeats(babysit_dir: Path, now: datetime) -> dict[str, str]:
    """Return fresh hourly Dot reply slots, requiring a matching slot header and reply."""
    found: dict[str, str] = {}
    # hourly.sh runs at :47 UTC. Only the last two scheduled slots can be <90m old.
    latest = now.astimezone(timezone.utc).replace(minute=47, second=0, microsecond=0)
    if latest > now:
        latest -= timedelta(hours=1)
    for scheduled in (latest, latest - timedelta(hours=1)):
        if now - scheduled > timedelta(minutes=DOT_HEARTBEAT_MAX_AGE_MIN):
            break
        slot = scheduled.strftime("%Y%m%dT%H")
        headers = {f"MB-{slot}-{account}": seat for account, seat in BABYSIT_DOT_ACCOUNTS}
        for filename in ("follow", "receipts"):
            try:
                lines = (babysit_dir / slot / filename).read_text(encoding="utf-8").splitlines()
            except (OSError, UnicodeError):
                continue
            header = None
            for line in lines:
                if re.fullmatch(r"MB-\d{8}T\d{2}-[A-Za-z0-9_-]+", line.strip()):
                    header = line.strip()
                seat = headers.get(header)
                if not seat:
                    continue
                if re.match(
                    rf"^{re.escape(header)}\s*[|·]\s*(?:seat(?:\s*:\s*|\s+))?"
                    rf"{re.escape(seat)}(?=$|\s|[|·—])", line, re.IGNORECASE,
                ):
                    found.setdefault(seat, slot)
    return found


def derive_seat_liveness(
    audit_log: Path,
    chat_relay_log: Path,
    seats: dict[str, str],
    now: datetime,
    *,
    runner: Runner = subprocess.run,
    max_age_hours: int = 6,
    relay_max_age_min: int = CHAT_RELAY_MAX_AGE_MIN,
    babysit_dir: Path | None = None,
) -> dict[str, str]:
    """Promote only missing/UNVERIFIED non-Gemini seats backed by live local logs."""
    derived: dict[str, str] = {}
    dot_keys = tuple(k for k, _ in DOT_SEAT_KEYS)
    last_ok = dot_door_last_ok(audit_log, dot_keys)
    for key, seat in DOT_SEAT_KEYS:
        if seats.get(seat) not in (None, "UNVERIFIED"):
            continue
        ts = last_ok.get(key)
        if ts is not None and (now - ts).total_seconds() / 3600.0 <= max_age_hours:
            derived[seat] = "HEALTHY"
    if seats.get("Instinct") in (None, "UNVERIFIED") and chat_relay_log.is_file():
        try:
            age_min = (now.timestamp() - chat_relay_log.stat().st_mtime) / 60.0
            tail = chat_relay_log.read_text(encoding="utf-8", errors="ignore")[-4096:]
        except OSError:
            age_min, tail = relay_max_age_min + 1, ""
        matches = CHAT_RELAY_TICK_RE.findall(tail)
        last_matched = int(matches[-1]) if matches else 0
        # Zero-match ticks prove relay daemon liveness only, never destination ack.
        if (age_min <= relay_max_age_min and last_matched > 0
                and latest_instinct_route_error(babysit_dir) is None):
            try:
                proc = runner(
                    ["launchctl", "list"],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError):
                proc = None
            if proc is not None and proc.returncode == 0:
                for line in proc.stdout.splitlines():
                    parts = line.split("\t")
                    if len(parts) == 3 and parts[2].strip() == CHAT_RELAY_LABEL:
                        pid, status = parts[0].strip(), parts[1].strip()
                        if pid != "-" or status == "0":
                            derived["Instinct"] = "HEALTHY"
                        break
    return derived


def receipt_alerts(
    receipts: dict[str, dict[str, Any]],
    now: datetime,
    *,
    max_age_min: int = GEMINI_RECEIPT_MAX_AGE_MIN,
) -> list[str]:
    alerts: list[str] = []
    for agent in ("G1", "G2", "G3"):
        rec = receipts.get(agent)
        if rec is None:
            alerts.append(f"{agent}:no_receipt")
            continue
        ts = parse_iso_utc(rec.get("time"))
        if ts is None:
            alerts.append(f"{agent}:stale_receipt(unknown)")
        elif (now - ts) > timedelta(minutes=max_age_min):
            age_min = int((now - ts).total_seconds() // 60)
            alerts.append(f"{agent}:stale_receipt({age_min}m)")
        action = rec.get("action")
        remaining = _as_int(rec.get("needsApprovalRemaining")) or 0
        if action == "unverified":
            reason = str(rec.get("reason") or rec.get("err") or "unverified").split(" ")[0][:40]
            alerts.append(f"{agent}:unverified({reason})")
        if remaining > 0:
            held = rec.get("heldTitles") or []
            first = held[0][:32] if held else "pending"
            alerts.append(f"{agent}:approval_remaining({remaining},{first})")
    return alerts


def build_snapshot(
    *,
    now: datetime,
    tailscale_ok: bool,
    launchd: dict[str, str],
    approved_until: str | None,
    receipts: dict[str, dict[str, Any]],
    seats: dict[str, str],
    alerts: Sequence[str],
    dot_hbs: dict[str, str] | None = None,
    receipt_max_age_min: int = GEMINI_RECEIPT_MAX_AGE_MIN,
) -> dict[str, Any]:
    """Compose the cloud.json document from observed facts only."""
    seat_map: dict[str, dict[str, Any]] = {}
    fresh_gemini: dict[str, bool] = {}
    for name in ("G1", "G2", "G3"):
        rec = receipts.get(name)
        ts = parse_iso_utc(rec.get("time")) if isinstance(rec, dict) else None
        fresh_gemini[name] = ts is not None and timedelta(0) <= now - ts <= timedelta(minutes=receipt_max_age_min)
    dot_hbs = dot_hbs or {}
    seats = seats.copy()
    for alias in fresh_gemini:
        seats.setdefault(alias, "UNVERIFIED")
    for _, dot_seat in BABYSIT_DOT_ACCOUNTS:
        seats.setdefault(dot_seat, "UNVERIFIED")
    for name, state in sorted(seats.items()):
        rec = receipts.get(name) if name in ("G1", "G2", "G3") else None
        if name in fresh_gemini:
            if not fresh_gemini[name] or rec.get("action") == "unverified" or rec.get("active") is None:
                state = "UNVERIFIED"
            else:
                remaining = rec.get("needsApprovalRemaining") or 0
                progressing = rec.get("activeProgressing") or 0
                if isinstance(remaining, int) and remaining > 0:
                    state = "BUSY_BLOCKED"
                elif rec.get("approvalAction") == "unverified":
                    state = "UNVERIFIED"
                elif isinstance(progressing, int) and progressing > 0:
                    state = "HEALTHY"
                elif rec.get("action") in ("sent", "uncertain") and rec.get("active") == 0:
                    state = "PENDING" if rec["action"] == "sent" else "UNVERIFIED"
                elif rec.get("active") == 0:
                    state = "IDLE"
        seat_map[name] = {"s": state, "fb": "local"}
        if fresh_gemini.get(name) and rec.get("action") in ("observe","busy"):
            seat_map[name]["observed"] = int(parse_iso_utc(rec["time"]).timestamp())
            if (rec.get("activeProgressing") or 0) > 0:
                seat_map[name]["progressing"] = True
        if name in dot_hbs:
            seat_map[name]["hb"] = dot_hbs[name]
            if state == "UNVERIFIED":
                seat_map[name]["s"] = "HEALTHY"
    util = ",".join(
        f"{name}:{rec.get('active') if fresh_gemini.get(name, False) and rec.get('action') not in ('unverified', 'uncertain') and seat_map[name]['s'] != 'PENDING' else '?'}"
        for name, rec in sorted(receipts.items())
        if name in ("G1", "G2", "G3")
    )
    return {
        "role": "cloud-sat-orch",
        "runner": "headless",
        "updated_at": format_iso_utc(now),
        "tailscale_ok": bool(tailscale_ok),
        "dot_door_ok": launchd.get("dot_door") == "ok",
        "gemini_approved_until": approved_until or "missing",
        "seats": seat_map,
        "util": util or "no_gemini_receipts",
        "alerts": sorted(set(alerts)),
    }


def sync_orch_telemetry(
    orch_dir: Path,
    snapshot: dict[str, Any],
    *,
    _before_replace: Callable[[Path], None] | None = None,
    max_retries: int = 3,
) -> None:
    """Refresh machine-owned telemetry inside p0.json/p1.json without masking coordinator liveness.

    Preserves coordinator timestamps separately and file ``mtime`` so watchdog ``orch_age_min`` still
    detects a genuinely stalled coordinator while keeping embedded cloud/watchdog
    fields fresh on every headless cloud-sat tick. Uses bounded CAS retries so an
    intervening coordinator edit and timestamp survive intact.
    """
    ts = snapshot.get("updated_at")
    util = snapshot.get("util")
    alerts = snapshot.get("alerts") or []
    seats = snapshot.get("seats") if isinstance(snapshot.get("seats"), dict) else {}
    wd_ok: bool | None = None
    wd_alerts: list[str] | None = None
    wd_path = orch_dir / "watchdog.json"
    if wd_path.is_file():
        try:
            wd = json.loads(wd_path.read_text(encoding="utf-8"))
            if isinstance(wd, dict):
                if isinstance(wd.get("ok"), bool):
                    wd_ok = wd["ok"]
                if isinstance(wd.get("alerts"), list):
                    wd_alerts = wd["alerts"]
        except (OSError, ValueError):
            pass

    def _patch(path: Path, updater: Any) -> None:
        for _ in range(max_retries):
            if not path.is_file():
                return
            try:
                before_st = path.stat()
                before_raw = path.read_bytes()
                doc = json.loads(before_raw.decode("utf-8"))
                if not isinstance(doc, dict):
                    return
                updater(doc)
                payload = (json.dumps(doc, indent=2) + "\n").encode("utf-8")
                if _before_replace is not None:
                    _before_replace(path)
                cur_st = path.stat()
                if (
                    cur_st.st_ino != before_st.st_ino
                    or cur_st.st_size != before_st.st_size
                    or cur_st.st_mtime_ns != before_st.st_mtime_ns
                    or path.read_bytes() != before_raw
                ):
                    continue
                write_json_atomic(path, payload)
                os.utime(path, (before_st.st_atime, before_st.st_mtime))
                return
            except (OSError, ValueError):
                return

    def _update_p0(doc: dict[str, Any]) -> None:
        if doc.get("updated_at") != doc.get("cloud_sat_synced_at"):
            doc["coord_updated_at"] = doc.get("updated_at")
        if parse_iso_utc(ts) and (parse_iso_utc(doc.get("updated_at")) or datetime.min.replace(tzinfo=timezone.utc)) <= parse_iso_utc(ts):
            doc["updated_at"] = ts
        doc["cloud_sat_synced_at"] = ts
        doc["cloud_sat"] = f"{ts} util={util} alerts={alerts}" + (
            f" watchdog_ok={str(wd_ok).lower()}" if wd_ok is not None else ""
        )
        if wd_ok is not None:
            doc["watchdog_ok"] = wd_ok
        if wd_alerts is not None:
            doc["watchdog_alerts"] = wd_alerts

    def _update_p1(doc: dict[str, Any]) -> None:
        doc["cloud_synced_at"] = ts
        cloud_block = doc.get("cloud")
        if not isinstance(cloud_block, dict):
            cloud_block = {}
        cloud_block["ts"] = ts
        for seat_name, rec in seats.items():
            if isinstance(rec, dict) and isinstance(rec.get("s"), str):
                cloud_block[seat_name] = rec["s"]
        doc["cloud"] = cloud_block

    _patch(orch_dir / "p0.json", _update_p0)
    _patch(orch_dir / "p1.json", _update_p1)


def encode_snapshot(snapshot: dict[str, Any]) -> bytes:
    """Serialize compactly and guarantee <= 1024 bytes by dropping optional keys."""
    data = dict(snapshot)
    optional = ("util", "runner", "duet", "bots", "takeover_of", "next_check_pt")
    raw = json.dumps(data, separators=(",", ":")).encode("utf-8")
    while len(raw) > MAX_CLOUD_BYTES:
        dropped = False
        for key in optional:
            if key in data:
                data.pop(key, None)
                dropped = True
                break
        if not dropped:
            break
        raw = json.dumps(data, separators=(",", ":")).encode("utf-8")
    return raw


def write_json_atomic(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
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


def handle_requests(
    orch_dir: Path,
    *,
    now: datetime,
    receipts: dict[str, dict[str, Any]],
    runner: Runner = subprocess.run,
) -> list[dict[str, Any]]:
    """Execute bounded asks queued by p1. Unknown/denied asks are rejected."""
    requests_dir = orch_dir / REQUESTS_DIRNAME
    handled_dir = requests_dir / HANDLED_DIRNAME
    results: list[dict[str, Any]] = []
    if not requests_dir.is_dir():
        return results
    for path in sorted(requests_dir.glob("*.json")):
        if path.name.startswith("."):
            continue
        try:
            req = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(req, dict):
            continue
        req_id = str(req.get("id") or path.stem)
        ask = req.get("ask")
        result: dict[str, Any] = {"id": req_id, "ask": ask, "at": format_iso_utc(now)}
        if ask in DENIED_ASKS:
            result.update(status="rejected", reason="forbidden_ask")
        elif ask not in ALLOWED_ASKS:
            result.update(status="rejected", reason="unknown_ask")
        elif ask == "scan":
            result.update(status="done", reason="pass_is_the_scan")
        elif ask == "recheck":
            seat = str(req.get("seat") or "")
            if seat not in RECHECK_SEATS:
                result.update(status="rejected", reason="seat_not_recheckable")
            else:
                rec = receipts.get(seat)
                ts = parse_iso_utc(rec.get("time")) if isinstance(rec, dict) else None
                age = (now - ts).total_seconds() / 60 if ts is not None else None
                if age is not None and age < RECHECK_MIN_RECEIPT_AGE_MIN:
                    result.update(status="skipped", reason="receipt_fresh")
                else:
                    result.update(status="done", reason="recheck_dispatched")
        else:  # pragma: no cover - guarded by ALLOWED_ASKS
            result.update(status="rejected", reason="unknown_ask")

        try:
            handled_dir.mkdir(parents=True, exist_ok=True)
            result_path = handled_dir / f"{path.stem}.result.json"
            write_json_atomic(result_path, json.dumps(result, separators=(",", ":")).encode("utf-8"))
            os.replace(path, handled_dir / path.name)
        except OSError:
            pass
        results.append(result)
    return results


def count_pending_requests(orch_dir: Path) -> int:
    requests_dir = orch_dir / REQUESTS_DIRNAME
    if not requests_dir.is_dir():
        return 0
    return sum(1 for p in requests_dir.glob("*.json") if not p.name.startswith("."))


def fingerprint(alerts: Sequence[str]) -> str:
    canonical = json.dumps(sorted(set(alerts)), separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def load_previous_alerts(path: Path) -> list[str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    alerts = data.get("alerts") if isinstance(data, dict) else None
    return [a for a in alerts if isinstance(a, str)] if isinstance(alerts, list) else []


DEFAULT_CMUX_TARGET = "mairon p1"
ALERTS_NOTIFIED_PATH = "cloud-sat-alerts-notified.json"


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


def _load_notify_state(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def load_notified_alerts(path: Path) -> list[str] | None:
    alerts = _load_notify_state(path).get("alerts")
    return [a for a in alerts if isinstance(a, str)] if isinstance(alerts, list) else None


def notify_cmux_result(
    message: str,
    *,
    target: str = DEFAULT_CMUX_TARGET,
    workspace: str | None = None,
    expected_role: str | None = DEFAULT_CMUX_TARGET,
    brief_dir: Path | None = None,
    runner: Runner = subprocess.run,
    settle_seconds: float = 5.0,
):
    return _cmux_steer_module().steer(
        target, message, workspace=workspace, expected_role=expected_role,
        sender="cloud-sat", brief_dir=brief_dir, runner=runner, timeout=15, settle_seconds=settle_seconds,
    )


def notify_cmux(
    message: str,
    runner: Runner = subprocess.run,
    *,
    target: str = DEFAULT_CMUX_TARGET,
    workspace: str | None = None,
    settle_seconds: float = 5.0,
) -> int:
    result = notify_cmux_result(
        message,
        target=target,
        workspace=workspace,
        runner=runner,
        settle_seconds=settle_seconds,
    )
    return 0 if result.delivered else 1


def run_once(
    *,
    orch_dir: Path = DEFAULT_ORCH_DIR,
    gemini_dir: Path = DEFAULT_GEMINI_DIR,
    now: datetime | None = None,
    dry_run: bool = False,
    notify: bool = False,
    run_helpers: bool = True,
    runner: Runner = subprocess.run,
) -> tuple[dict[str, Any], bytes, int]:
    """One deterministic pass. Returns (snapshot, payload, exit_code)."""
    ts = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    scripts_dir = Path(__file__).resolve().parent
    watchdog = scripts_dir / "mairon_watchdog.py"
    collector = scripts_dir / "mairon_seats_collector.py"

    for helper, args in (
        (watchdog, ["--notify-on-change"]),
        (collector, []),
    ):
        if run_helpers and not dry_run and helper.is_file():
            try:
                runner(
                    [sys.executable, str(helper), *args],
                    capture_output=True,
                    text=True,
                    timeout=90,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                print(
                    f"[cloud-sat] warning: helper {helper.name} failed: {type(exc).__name__}: {exc}",
                    file=sys.stderr,
                )

    # Helper calls can span minutes. Timestamp the actual snapshot.
    if now is None:
        ts = datetime.now(timezone.utc)
    cloud_path = orch_dir / "cloud.json"
    previous_alerts = load_previous_alerts(cloud_path)
    approved_until = read_approved_until(gemini_dir / "config.json")
    receipts = read_receipts(gemini_dir / "receipts.jsonl")
    seats = read_seats(orch_dir / "seats.json")
    verified = {}
    live = read_live_seats(orch_dir / LIVE_SEATS_PATH, ts, verified)
    for name, state in live.items():
        seats[name] = state
    audit_log = Path.home() / ".local" / "state" / "dot-door" / "audit.log"
    babysit_dir = Path.home() / ".local" / "state" / "mairon-babysit"
    for name, state in derive_seat_liveness(
        audit_log, orch_dir / CHAT_RELAY_LOG, seats, ts, runner=runner, babysit_dir=babysit_dir
    ).items():
        seats[name] = state
    ts_alerts, _ = cloud_tailscale(orch_dir / "watchdog.json", ts, runner)
    tailscale_ok = not ts_alerts
    launchd = check_launchd(runner)
    alerts = receipt_alerts(receipts, ts)
    dot_hbs = dot_heartbeats(babysit_dir, ts)
    for _, dot_seat in BABYSIT_DOT_ACCOUNTS:
        if dot_seat not in dot_hbs:
            alerts.append(f"{dot_seat}:heartbeat_missing")
    for name, state in live.items():
        if state == "QUOTA_EXHAUSTED":
            alerts.append(f"{name}:quota_exhausted")
    alerts.extend(dot_door_stale_alerts(audit_log, ts))
    alerts.extend(ts_alerts)
    for short, status in launchd.items():
        if status != "ok":
            alerts.append(f"launchd_{status}:{short}")

    snapshot = build_snapshot(
        now=ts,
        tailscale_ok=tailscale_ok,
        launchd=launchd,
        approved_until=approved_until,
        receipts=receipts,
        seats=seats,
        alerts=alerts,
        dot_hbs=dot_hbs,
    )
    for name, observed in verified.items():
        if snapshot["seats"][name]["s"] == live[name] == "IDLE":
            snapshot["seats"][name]["observed"] = observed
    payload = encode_snapshot(snapshot)
    request_results = handle_requests(orch_dir, now=ts, receipts=receipts, runner=runner) if not dry_run else []

    status = {
        "updated_at": format_iso_utc(ts),
        "ok": len(alerts) == 0,
        "alerts": sorted(set(alerts)),
        "requests_pending": count_pending_requests(orch_dir),
        "requests_handled": request_results,
        "fingerprint": fingerprint(alerts),
    }
    status_payload = json.dumps(status, separators=(",", ":")).encode("utf-8")
    if len(status_payload) > MAX_STATUS_BYTES:
        status = {k: status[k] for k in ("updated_at", "ok", "alerts", "fingerprint")}
        status_payload = json.dumps(status, separators=(",", ":")).encode("utf-8")

    if not dry_run:
        write_json_atomic(cloud_path, payload)
        write_json_atomic(orch_dir / DEFAULT_STATUS_PATH, status_payload)
        sync_orch_telemetry(orch_dir, snapshot)
        if notify:
            notified_path = orch_dir / ALERTS_NOTIFIED_PATH
            state = _load_notify_state(notified_path)
            cur_alerts = sorted(set(alerts))
            uncertain = state.get("uncertain") if isinstance(state.get("uncertain"), dict) else None
            if uncertain is not None:
                cs = _cmux_steer_module()
                result = cs.reconcile(
                    uncertain.get("surface") or DEFAULT_CMUX_TARGET,
                    uncertain.get("payload") or "",
                    workspace=uncertain.get("workspace"),
                    expected_role=DEFAULT_CMUX_TARGET,
                    before_screen=uncertain.get("before_screen") or "",
                    enter_sent=int(uncertain.get("enter_sent") or 1),
                    brief_path=uncertain.get("brief_path"),
                    receipt_id=uncertain.get("receipt_id"),
                    runner=runner,
                    timeout=15,
                )
                if result.delivered:
                    rec_alerts = uncertain.get("alerts") if isinstance(uncertain.get("alerts"), list) else cur_alerts
                    write_json_atomic(notified_path, json.dumps(
                        {"alerts": sorted(set(rec_alerts)), "verified_at": format_iso_utc(ts)}, separators=(",", ":")
                    ).encode("utf-8"))
                else:
                    state["uncertain"] = {**uncertain, "enter_sent": result.enter_sent, "reason": result.reason}
                    write_json_atomic(notified_path, json.dumps(state, separators=(",", ":")).encode("utf-8"))
            else:
                baseline = state["alerts"] if isinstance(state.get("alerts"), list) else []
                if cur_alerts != sorted(set(baseline)):
                    result = notify_cmux_result(
                        f"[cloud-sat] {len(cur_alerts)} alert(s): {','.join(cur_alerts)[:400]}",
                        brief_dir=orch_dir / "cmux-steer-briefs",
                        runner=runner,
                    )
                    if result.delivered:
                        write_json_atomic(notified_path, json.dumps(
                            {"alerts": cur_alerts, "verified_at": format_iso_utc(ts)}, separators=(",", ":")
                        ).encode("utf-8"))
                    elif result.status == "uncertain":
                        state["uncertain"] = {
                            "alerts": cur_alerts, "workspace": result.workspace, "surface": result.surface,
                            "payload": result.payload, "before_screen": result.before_screen,
                            "enter_sent": result.enter_sent, "brief_path": result.brief_path, "receipt_id": result.receipt_id, "reason": result.reason,
                        }
                        write_json_atomic(notified_path, json.dumps(state, separators=(",", ":")).encode("utf-8"))
                    else:
                        print(f"[cloud-sat] warning: alert notification {result.status} ({result.reason}); keeping prior dedup state", file=sys.stderr)

    exit_code = 0 if not alerts else 1
    return snapshot, payload, exit_code


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Headless cloud-sat worker (0 LLM).")
    parser.add_argument("--once", action="store_true", help="Run one pass (default).")
    parser.add_argument("--dry-run", action="store_true", help="Print snapshot; do not write or notify.")
    parser.add_argument("--notify", action="store_true", help="Send one cmux message to mairon p1 on alert-set change.")
    parser.add_argument("--orch-dir", type=Path, default=DEFAULT_ORCH_DIR)
    parser.add_argument("--gemini-dir", type=Path, default=DEFAULT_GEMINI_DIR)
    parser.add_argument("--skip-helpers", action="store_true", help="Do not shell out to watchdog/seats collector (tests).")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    snapshot, payload, code = run_once(
        orch_dir=args.orch_dir,
        gemini_dir=args.gemini_dir,
        dry_run=args.dry_run,
        notify=args.notify,
        run_helpers=not args.skip_helpers,
    )
    if args.dry_run:
        sys.stdout.write(payload.decode("utf-8") + "\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
