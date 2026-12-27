#!/usr/bin/env python3
"""Print repo-backed restart recovery for coord, mairon p1, and headless cloud-sat.

Read-only. Does not create surfaces, start CLIs, or write local state.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OWNERS = ROOT / "mairon" / "surface-owners.json"
ROLES = (
    ("p0-coord", "docs/operations/p0-coord-brief.md"),
    ("fleet-orchestration-p1", "docs/operations/p1-orch-brief.md"),
)
HEADLESS = (
    ("cloud-seat-health", "org.mairon.cloud-sat", "docs/operations/cloud-sat-orch-brief.md"),
)
RECOVERY_DOC = "docs/operations/orch-restart-recovery.md"


def load_areas(path: Path = OWNERS) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected JSON object at top level")
    areas = data.get("areas")
    if not isinstance(areas, dict):
        raise ValueError(f"{path}: expected 'areas' to be a JSON object")
    return areas


def live_surface_names() -> set[str] | None:
    if not shutil.which("cmux"):
        return None
    try:
        out = subprocess.check_output(["cmux", "tree", "--all"], text=True, stderr=subprocess.STDOUT)
    except (OSError, subprocess.CalledProcessError):
        return None
    names = set()
    for line in out.splitlines():
        if "[terminal]" not in line:
            continue
        parts = line.split('"', 2)
        if len(parts) < 3 or not parts[1].strip():
            continue
        names.add(parts[1])
    return names


def live_launchd_labels() -> set[str] | None:
    """Return loaded org.mairon.cloud-sat labels, or None when launchctl is unavailable."""
    try:
        proc = subprocess.run(
            ["launchctl", "list"], capture_output=True, text=True, timeout=10, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    stdout = proc.stdout if isinstance(proc.stdout, str) else ""
    labels = set()
    for line in stdout.splitlines():
        if "\t" not in line:
            continue
        label = line.split("\t")[-1].strip()
        if label:
            labels.add(label)
    return labels


def report(areas: dict | None = None, live: set[str] | None = None,
           launchd: set[str] | None = None) -> list[str]:
    areas = areas if areas is not None else load_areas()
    lines = [
        f"recovery_doc: {RECOVERY_DOC}",
        "source_of_truth: repo briefs + surface-owners.json; local state is optional scratch",
        "resolve_by: surface name, never a saved numeric id",
    ]
    missing_briefs = []
    for area, brief in ROLES:
        raw_entry = areas.get(area)
        entry = raw_entry if isinstance(raw_entry, dict) else {}
        raw_surface = entry.get("surface", "")
        surface = raw_surface if isinstance(raw_surface, str) else ""
        workspace = entry.get("workspace", "")
        brief_path = ROOT / brief
        brief_ok = brief_path.is_file()
        if not brief_ok:
            missing_briefs.append(brief)
        if live is None:
            status = "live_check_unavailable"
        elif surface.strip() and surface in live:
            status = "alive"
        else:
            status = "missing"
        lines.append(
            f"{area}: surface={surface!r} workspace={workspace!r} brief={brief} "
            f"brief_present={brief_ok} status={status}"
        )
    for area, label, brief in HEADLESS:
        raw_entry = areas.get(area)
        entry = raw_entry if isinstance(raw_entry, dict) else {}
        brief_path = ROOT / brief
        brief_ok = brief_path.is_file()
        if not brief_ok:
            missing_briefs.append(brief)
        if launchd is None:
            status = "loaded_check_unavailable"
        elif label in launchd:
            status = "loaded"
        else:
            status = "not_loaded"
        lines.append(
            f"{area}: headless_launchd={label!r} owner={entry.get('owner', '')!r} "
            f"brief={brief} brief_present={brief_ok} status={status}"
        )
    if missing_briefs:
        lines.append("missing_briefs: " + ", ".join(missing_briefs))
    lines.append("next: give each alive surface only its repo brief; ask before creating a missing tab")
    return lines


def main(argv: list[str]) -> int:
    live = None if "--no-cmux" in argv else live_surface_names()
    launchd = None if "--no-launchd" in argv else live_launchd_labels()
    lines = report(live=live, launchd=launchd)
    print("\n".join(lines))
    if any(line.startswith("missing_briefs:") for line in lines):
        return 1
    if any("status=missing" in line for line in lines):
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
