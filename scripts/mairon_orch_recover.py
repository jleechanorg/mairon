#!/usr/bin/env python3
"""Print repo-backed restart recovery for coord, mairon p1, and cloud sat.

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
    ("cloud-seat-health", "docs/operations/cloud-sat-orch-brief.md"),
)
RECOVERY_DOC = "docs/operations/orch-restart-recovery.md"


def load_areas(path: Path = OWNERS) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))["areas"]


def live_surface_names() -> set[str] | None:
    if not shutil.which("cmux"):
        return None
    try:
        out = subprocess.check_output(["cmux", "tree", "--all"], text=True, stderr=subprocess.STDOUT)
    except (OSError, subprocess.CalledProcessError):
        return None
    names = set()
    for line in out.splitlines():
        if "[terminal]" not in line or '"' not in line:
            continue
        names.add(line.split('"', 2)[1])
    return names


def report(areas: dict | None = None, live: set[str] | None = None) -> list[str]:
    areas = areas if areas is not None else load_areas()
    lines = [
        f"recovery_doc: {RECOVERY_DOC}",
        "source_of_truth: repo briefs + surface-owners.json; local state is optional scratch",
        "resolve_by: surface name, never a saved numeric id",
    ]
    missing_briefs = []
    for area, brief in ROLES:
        entry = areas.get(area) or {}
        surface = entry.get("surface", "")
        workspace = entry.get("workspace", "")
        brief_path = ROOT / brief
        brief_ok = brief_path.is_file()
        if not brief_ok:
            missing_briefs.append(brief)
        if live is None:
            status = "live_check_unavailable"
        elif surface in live:
            status = "alive"
        else:
            status = "missing"
        lines.append(
            f"{area}: surface={surface!r} workspace={workspace!r} brief={brief} "
            f"brief_present={brief_ok} status={status}"
        )
    if missing_briefs:
        lines.append("missing_briefs: " + ", ".join(missing_briefs))
    lines.append("next: give each alive surface only its repo brief; ask before creating a missing tab")
    return lines


def main(argv: list[str]) -> int:
    live = None if "--no-cmux" in argv else live_surface_names()
    lines = report(live=live)
    print("\n".join(lines))
    if any(line.startswith("missing_briefs:") for line in lines):
        return 1
    if any("status=missing" in line for line in lines):
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
