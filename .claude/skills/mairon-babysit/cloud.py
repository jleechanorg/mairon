#!/usr/bin/env python3
"""Read-only inventory of configured cloud-assistant tabs in Aside u0."""

from __future__ import annotations

from collections import Counter
import json
from datetime import datetime, timezone
from pathlib import Path
import re
import subprocess
import sys


ASSISTANTS = ("Grok Main", "Gemini Agent", "Muse", "Duet")
REPL_MARKER = "MAIRON_CLOUD_INVENTORY="


def health_context() -> dict:
    """Summarize local evidence even when browser reads are suspended."""
    root = Path.home() / ".local/state"
    now = datetime.now(timezone.utc)

    def read(name):
        try:
            value = json.loads((root / "mairon-orch" / name).read_text())
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError):
            return {}

    def utc(value):
        try:
            stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if stamp.tzinfo and stamp <= now:
                return stamp.astimezone(timezone.utc)
        except (AttributeError, ValueError, OverflowError):
            pass
        return None

    def flag(value):
        return value if isinstance(value, bool) else None

    latest = {}
    try:
        with (root / "gemini-agent/receipts.jsonl").open("rb") as stream:
            for line in stream:
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(item, dict) or item.get("agent") not in ("G1", "G2", "G3"):
                    continue
                agent, at = item["agent"], utc(item.get("time"))
                if at and (agent not in latest or at >= latest[agent]["time"]):
                    latest[agent] = {"time": at, "age_min": int((now - at).total_seconds() // 60),
                                     **{k: v for k, v in item.items() if k in
                                        ("active", "activeProgressing", "needsApprovalRemaining")
                                        and type(v) is int and v >= 0}}
                    if item.get("action") in ("sent", "observe", "unverified", "draft or unverified"):
                        latest[agent]["action"] = item["action"]
    except OSError:
        pass

    cloud, watch = read("cloud.json"), read("watchdog.json")
    status, routine = read("cloud-sat-status.json"), read("cloud-sat-routine.json")
    dots = ("jlc-wa", "jlc-mini", "TestDot")
    agents = dots + ("G1", "G2", "G3", "GrokMain", "GrokAlerting", "Instinct", "Muse", "Duet")
    states = ("HEALTHY", "IDLE", "DEGRADED", "BUSY_BLOCKED", "UNVERIFIED", "QUOTA_EXHAUSTED")
    seats, alerts = cloud.get("seats"), cloud.get("alerts")
    checks = watch.get("checks")
    network = flag(watch.get("tailscale_ok"))
    if network is None and isinstance(checks, dict) and checks.get("tailscale") == "ok":
        network = True

    at, rows = utc(routine.get("at")), routine.get("comparisons")
    comparisons = None
    if at and isinstance(rows, list):
        proofs, actions, ages, recent = Counter(), Counter(), Counter(), Counter()
        details = []
        for index, row in enumerate(rows):
            row = row if isinstance(row, dict) else {}
            proof, action = row.get("proof"), row.get("action")
            if proof not in ("matched", "missing", "conflict", "unbound"):
                proof = "unknown"
            sent = utc(row.get("sent_at"))
            age = (at - sent).total_seconds() if sent and sent <= at else None
            if age is not None and age < 3600:
                recent[proof] += 1
            if proof == "unknown":
                ages["time_unknown" if age is None else "last_60_min" if age < 3600 else "older"] += 1
            proofs[proof] += 1
            if action in ("inspect_now", "inspect_route", "verify_outcome", "respect_hold", "wait_for_check"):
                actions[action] += 1
            else:
                action = None
            if proof != "unknown" or (age is not None and age < 3600):
                item = {"index": index, "proof": proof, "action": action}
                for key in ("id", "owner", "seat"):
                    value = row.get(key)
                    if isinstance(value, str) and len(value) <= 96 and re.fullmatch(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*", value):
                        item[key] = value
                if proof == "matched" and row.get("outcome") in ("approved", "withheld", "delivered"):
                    item["outcome"] = row["outcome"]
                if type(row.get("check")) is int and row["check"] >= 0:
                    item["check_unix_minutes"] = row["check"]
                details.append(item)
        comparisons = dict(count=len(rows), proof=proofs, actions=actions,
                           last_60_min_proof=recent, unknown_dispatch_age=ages, details=details[-20:])
    return {
        "cloud_at": utc(cloud.get("updated_at")), "tailscale_ok": flag(cloud.get("tailscale_ok")),
        "dot_door_ok": flag(cloud.get("dot_door_ok")),
        "seats": {k: v["s"] for k, v in seats.items() if k in agents and isinstance(v, dict)
                  and v.get("s") in states} if isinstance(seats, dict) else None,
        "heartbeat_missing_alerts": [d for d in dots if d + ":heartbeat_missing" in alerts]
        if isinstance(alerts, list) else None,
        "watchdog_at": utc(watch.get("checked_at") or watch.get("updated_at")),
        "watchdog_ok": flag(watch.get("ok")), "watchdog_tailscale_ok": network,
        "cloud_sat_at": utc(status.get("updated_at")), "cloud_sat_ok": flag(status.get("ok")),
        "gemini_receipts": latest, "routine_at": at, "comparisons": comparisons,
    }


def frontmost_app() -> str | None:
    try:
        result = subprocess.run(
            [
                "osascript",
                "-e",
                'tell application "System Events" to get name of first process whose frontmost is true',
            ],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return None
    if result.returncode or not result.stdout.strip():
        return None
    return result.stdout.strip()


def aside_call(args: list[str], initial_focus: str) -> tuple[str | None, str | None]:
    before = frontmost_app()
    if before is None:
        return None, "frontmost app could not be checked before Aside interaction"
    if before != initial_focus:
        return None, f"frontmost app changed before Aside interaction ({before})"
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=25, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None, "Aside CLI unavailable or timed out"
    after = frontmost_app()
    if after is None:
        return None, "frontmost app could not be checked after Aside interaction"
    if after != initial_focus:
        (Path.home() / ".local/state/mairon-babysit/aside-focus-changed").touch()
        return None, f"frontmost app changed during Aside interaction ({after})"
    if result.returncode:
        return None, "Aside CLI failed (details suppressed to avoid unrelated tab data)"
    return result.stdout, None


def inventory_script() -> str:
    # URL and title values remain inside the REPL. Only provider labels and counts
    # cross back to stdout. No tab is opened, focused, clicked, or navigated.
    # Match only configured, exact private routes. Never classify a generic provider page.
    routes = json.loads((Path.home() / ".local/state/mairon-babysit/routes.json").read_text())
    return "const routes = " + json.dumps(routes) + r""" ;
    const counts = {"Grok Main": 0, "Gemini Agent": 0, "Muse": 0, "Duet": 0};
    const tabs = await listBrowserTabs();
    for (const t of tabs) {
      for (const k of Object.keys(counts)) {
        if (routes[k] && String(t.url).split(/[?#]/)[0] === routes[k]) counts[k]++;
      }
    }
    console.log("MAIRON_CLOUD_INVENTORY=" + JSON.stringify(counts));
    """


def parse_counts(stdout: str) -> dict[str, int] | None:
    matches = re.findall(re.escape(REPL_MARKER) + r"(\{[^\r\n]*\})", stdout)
    if not matches:
        return None
    try:
        payload = json.loads(matches[-1])
    except json.JSONDecodeError:
        return None
    if set(payload) != set(ASSISTANTS) or any(
        isinstance(payload[name], bool) or not isinstance(payload[name], int)
        for name in ASSISTANTS
    ):
        return None
    return payload


def main() -> int:
    print("HEALTH_CONTEXT=" + json.dumps(health_context(), default=datetime.isoformat, sort_keys=True), flush=True)
    if (Path.home() / ".local/state/mairon-babysit/aside-focus-changed").exists():
        for name in ASSISTANTS:
            print(f"{name}: UNVERIFIED (prior focus change, browser checks suspended)")
        return 0
    initial_focus = frontmost_app()
    if initial_focus is None:
        for name in ASSISTANTS:
            print(f"{name}: UNVERIFIED (frontmost app could not be checked)")
        return 0

    print("Focus before:", initial_focus)
    if initial_focus == "Aside":
        print("Aside foreground: background inventory unverified")
        return 1
    profiles, error = aside_call(
        ["aside", "host", "profiles", "--account", "u0"], initial_focus
    )
    if error:
        for name in ASSISTANTS:
            print(f"{name}: UNVERIFIED ({error})")
        return 0
    if profiles is None or not re.search(r"(?m)\sconnected\s*$", profiles):
        for name in ASSISTANTS:
            print(f"{name}: UNVERIFIED (Aside u0 profile is not confirmed connected)")
        return 0

    stdout, error = aside_call(
        ["aside", "repl", "--account", "u0", inventory_script()], initial_focus
    )
    if error:
        for name in ASSISTANTS:
            print(f"{name}: UNVERIFIED ({error})")
        return 0
    print("Focus after:", initial_focus)
    counts = parse_counts(stdout or "")
    if counts is None:
        for name in ASSISTANTS:
            print(f"{name}: UNVERIFIED (Aside returned no valid inventory)")
        return 0
    for name in ASSISTANTS:
        count = counts[name]
        state = "relevant existing tab found" if count else "no relevant existing tab found"
        print(f"{name}: {state} (tabs={count}; page activity not inferred)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
