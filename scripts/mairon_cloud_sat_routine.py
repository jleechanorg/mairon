#!/usr/bin/env python3
"""10-minute Cloud Sat routine: capture cloud seat state and alert coord on problems."""
from __future__ import annotations
import json, os, subprocess, sys, datetime as dt
from pathlib import Path

ORCH = Path(os.path.expanduser("~/.local/state/mairon-orch"))
COORD = "surface:1000510275"
STAMP = ORCH / "cloud-sat-routine.json"


def _load(p: Path):
    try:
        return json.loads(p.read_text())
    except Exception:
        return {}


def _cmux(*args, timeout=20):
    try:
        return subprocess.run(
            ["/Applications/cmux.app/Contents/Resources/bin/cmux", *args],
            capture_output=True, text=True, timeout=timeout,
        )
    except Exception as exc:  # noqa: BLE001
        return subprocess.CompletedProcess(args, 1, "", str(exc))


def _coord_window(now_iso: str) -> tuple[bool, str]:
    """True when coord surface has a live/idle window we can message."""
    res = _cmux("capture-pane", "--workspace", "workspace:1000510002",
                "--surface", COORD, "--lines", "12")
    text = (res.stdout or "").strip()
    if res.returncode != 0 or not text:
        return False, "coord_unreadable"
    return True, "ok"


def main() -> int:
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    cloud = _load(ORCH / "cloud.json")
    watchdog = _load(ORCH / "watchdog.json")
    status = _load(ORCH / "cloud-sat-status.json")
    alarms = []
    if not cloud:
        alarms.append("cloud_missing")
    else:
        util = cloud.get("util", "")
        for seat in cloud.get("seats", {}).values():
            pass
        for alert in cloud.get("alerts", []):
            alarms.append(alert)
    w_alerts = watchdog.get("alerts", [])
    for alert in w_alerts:
        if alert.startswith(("ORCH_STALE", "TAILSCALE", "gemini_", "orch_")):
            alarms.append(f"wd:{alert}")
    alarms = sorted(set(alarms))
    prev = _load(STAMP)
    prev_alarms = prev.get("alarms", [])
    changed = alarms != prev_alarms
    if alarms and (changed or prev.get("last_alert") != now[:16]):
        ok, why = _coord_window(now)
        msg = f"CloudSat routine {now}: alerts={alarms} util={cloud.get('util')} seats={ {k: v.get('s') for k, v in cloud.get('seats', {}).items()} }"
        if ok:
            _cmux("agent", "message", COORD, "--from", "Cloud Sat routine", msg)
        else:
            print("coord unreadable:", why, msg)
    STAMP.write_text(json.dumps({"at": now, "alarms": alarms, "last_alert": now[:16],
                                 "util": cloud.get("util")}, indent=1))
    print(json.dumps({"at": now, "alarms": alarms, "changed": changed,
                      "util": cloud.get("util")}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
