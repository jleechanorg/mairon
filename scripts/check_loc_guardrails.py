#!/usr/bin/env python3
"""Fail when a mairon area exceeds its max-LOC budget (stdlib only).

Authority: Jeffrey, 2026-12-25 1:43 PM PT, "instrument some max loc guarcrails
per area agents md". Budgets are listed in AGENTS.md, section
"Max-LOC guardrails per area"; tests/test_loc_guardrails.py checks that the
table and BUDGETS below agree.

Usage: python3 scripts/check_loc_guardrails.py [--root DIR]
Exit 0: every area is within budget. 1: a budget is exceeded, a capped file is
over its cap, or a tracked text file belongs to no area.
Counts lines in tracked files only (git ls-files), skipping symlinks, binaries,
and lockfiles. Generated extension copies are their own area so a hand edit to
one copy cannot hide inside the source budget.
"""
import argparse
from pathlib import Path
import subprocess
import sys

# area: (max total lines, max lines in any one file)
BUDGETS = {
    "scripts": (13990, 2300),
    "tests": (14405, 2600),
    "skills": (1500, 350),
    "docs": (2900, 1900),
    "extensions": (12600, 1750),
    "extensions-generated": (9400, 1270),
    "rust-runtime": (27500, 2100),
    "desktop": (16600, 2250),
    "apple-app": (16500, 3500),
    "mairon-docs-config": (3800, 770),
    "launchd-ci-root": (400, 120),
}

# Existing caps: AGENTS.md scope split (<= 200 lines, < 24,000 bytes) and
# mairon/SOUL.md (<= 200 lines).
FILE_CAPS = {
    "AGENTS.md": (200, 24000),
    "mairon/SOUL.md": (200, None),
}

BINARY_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".webm", ".pdf", ".zip"}
LOCKFILES = {"package-lock.json", "Cargo.lock"}
GENERATED_COPIES = {"nudge.js", "approval-runtime.js", "payment-hold.js"}


def area_of(path):
    parts = path.split("/")
    top = parts[0]
    if top == "extensions":
        if len(parts) > 2 and parts[1] != "shared" and parts[-1] in GENERATED_COPIES:
            return "extensions-generated"
        return "extensions"
    if top in ("scripts", "tests", "docs"):
        return top
    if top == ".claude":
        return "skills"
    if top == "mairon":
        if len(parts) > 2 and parts[1] in ("runtime", "bus"):
            return "rust-runtime"
        if len(parts) > 1 and parts[1] == "desktop":
            return "desktop"
        if len(parts) > 2 and parts[1] in ("Sources", "Tests", "UITests", "Mairon.xcodeproj", "Assets.xcassets"):
            return "apple-app"
        return "mairon-docs-config"
    if top in ("launchd", ".github") or "/" not in path:
        return "launchd-ci-root"
    return None


def tracked_files(root):
    out = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], check=True,
                         capture_output=True).stdout.decode("utf-8")
    return [p for p in out.split("\0") if p]


def measure(root):
    totals = {a: 0 for a in BUDGETS}
    largest = {a: (0, "") for a in BUDGETS}
    files = {a: 0 for a in BUDGETS}
    problems = []
    for rel in tracked_files(root):
        full = root / rel
        if full.is_symlink() or not full.is_file():
            continue
        if full.suffix.lower() in BINARY_SUFFIXES or full.name in LOCKFILES:
            continue
        data = full.read_bytes()
        if b"\0" in data[:8000]:
            continue
        lines = len(data.splitlines())
        area = area_of(rel)
        if area is None:
            problems.append(f"{rel}: not in any budgeted area; add it to an area in scripts/check_loc_guardrails.py and AGENTS.md")
            continue
        totals[area] += lines
        files[area] += 1
        if lines > largest[area][0]:
            largest[area] = (lines, rel)
        if rel in FILE_CAPS:
            max_lines, max_bytes = FILE_CAPS[rel]
            if lines > max_lines:
                problems.append(f"{rel}: {lines} lines > cap {max_lines}")
            if max_bytes is not None and len(data) >= max_bytes:
                problems.append(f"{rel}: {len(data)} bytes >= cap {max_bytes}")
    return totals, largest, files, problems


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", default=str(Path(__file__).resolve().parents[1]))
    args = parser.parse_args(argv)
    root = Path(args.root)
    totals, largest, files, problems = measure(root)
    print(f"{'area':22s} {'lines':>7s} {'budget':>7s} {'files':>5s}  largest file")
    for area, (max_total, max_file) in BUDGETS.items():
        n, name = largest[area]
        flag = ""
        if totals[area] > max_total:
            problems.append(f"{area}: {totals[area]} lines > area budget {max_total}")
            flag = "  OVER"
        if n > max_file:
            problems.append(f"{area}: {name} has {n} lines > per-file budget {max_file}")
            flag = "  OVER"
        print(f"{area:22s} {totals[area]:7d} {max_total:7d} {files[area]:5d}  {n} {name} (file budget {max_file}){flag}")
    if problems:
        print("LOC guardrail FAILED:")
        for p in problems:
            print("  " + p)
        print("Split or trim the area, or change the budget in scripts/check_loc_guardrails.py and AGENTS.md together with a stated reason.")
        return 1
    print("LOC guardrail OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
