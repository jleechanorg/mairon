#!/usr/bin/env python3
"""Read and compare terminal surfaces before the live P1 workspace marker."""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import json
import re
import subprocess
import sys
import time

LINES = 1500
MAX_CHARS = 1400


def command(*args: str, timeout: int = 15) -> str:
    result = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError((result.stderr or result.stdout or f"exit {result.returncode}").strip())
    return result.stdout


def sanitize(value: str) -> str:
    value = re.sub(r"https?://\S+", "[link omitted]", value)
    value = re.sub(r"(?i)\b(?:token|secret|password|api[_ -]?key)\s*[:=]\s*\S+", "[sensitive value omitted]", value)
    value = re.sub(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", "[account omitted]", value)
    return re.sub(r'(?i)bearer +\S+|[A-Za-z0-9_/+=-]{42,}', '[omitted]', value)


def inventory(include_all: bool = False) -> tuple[str, int, int, list[dict], list[dict], int]:
    listing = json.loads(command("cmux", "--json", "workspace", "list"))
    tree = json.loads(command("cmux", "--json", "tree"))
    workspaces = list(listing.get("workspaces", []))
    tree_workspaces = [w for window in tree.get("windows", []) for w in window.get("workspaces", [])]
    by_ref = {w.get("ref"): w for w in tree_workspaces if w.get("ref")}
    if include_all:
        seen = {w.get("ref") for w in workspaces if w.get("ref")}
        for idx_offset, tw in enumerate(tree_workspaces):
            ref = tw.get("ref")
            if ref and ref not in seen:
                workspaces.append({"ref": ref, "index": len(workspaces) + idx_offset, "title": tw.get("title", "")})
                seen.add(ref)
    markers = [w for w in workspaces if re.search(r"\bP1\b", str(w.get("custom_title") or w.get("title") or ""), re.I)]
    if not include_all and len(markers) != 1:
        raise RuntimeError(f"expected one live P1 marker, found {len(markers)}")
    marker_label = f"P1@index:{markers[0]['index']}" if len(markers) == 1 else ("none" if not markers else f"ambiguous:{len(markers)}")
    if include_all:
        scope = sorted(workspaces, key=lambda w: w.get("index", 10**9))
    else:
        marker_index = markers[0]["index"]
        scope = sorted((w for w in workspaces if w.get("index", marker_index) < marker_index), key=lambda w: w["index"])
    surfaces = []
    other = 0
    for workspace in scope:
        ref = workspace.get("ref") or f"workspace:{workspace.get('id')}"
        node = by_ref.get(ref)
        if not node:
            surfaces.append({"index": workspace.get("index", -1), "workspace": ref, "error": "tree workspace unreadable"})
            continue
        for pane in node.get("panes", []):
            for surface in pane.get("surfaces", []):
                if surface.get("type") != "terminal":
                    other += 1
                else:
                    surfaces.append({"index": workspace.get("index", -1), "workspace": ref, "surface": surface.get("ref"), "title": surface.get("title", "")})
    return marker_label, len(workspaces), len(scope), scope, surfaces, other


def capture(surface: dict) -> tuple[str, str]:
    if surface.get("error"):
        raise RuntimeError(surface["error"])
    return command("cmux", "capture-pane", "--workspace", surface["workspace"], "--surface", surface["surface"], "--scrollback", "--lines", str(LINES), timeout=20), ""


def read_all(surfaces: list[dict]) -> dict[str, tuple[str, str]]:
    result = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(12, max(1, len(surfaces)))) as pool:
        jobs = {pool.submit(capture, s): s for s in surfaces if not s.get("error")}
        for job, surface in jobs.items():
            key = surface["surface"]
            try:
                result[key] = job.result()
            except Exception as exc:  # one unreadable surface must not hide the rest
                result[key] = ("", sanitize(str(exc)))
    return result


def excerpts(text: str) -> tuple[list[str], list[str]]:
    lines = [sanitize(line.strip()) for line in text.splitlines() if line.strip()]
    # Capture an early user/task goal and meaningful progress from history.
    history = []
    for line in lines:
        if line.startswith(("› ", "> ", "• ", "● ")) and not re.match(r"(?:•|●) Ran ", line):
            if any(word in line.lower() for word in ("working", "completed", "goal", "pass", "fail", "block", "pr #", "merged", "active")) or line.startswith(("› ", "> ")):
                history.append(line)
    tail = lines[-15:]
    return history[-5:], tail


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read and compare cmux terminal surfaces.")
    parser.add_argument("--all", action="store_true", help="Include all workspaces (not only before the P1 marker).")
    args = parser.parse_args(argv)
    started = dt.datetime.now(dt.timezone.utc)
    marker_label, total_ws, included_ws, scope, surfaces, other = inventory(include_all=args.all)
    first = read_all(surfaces)
    time.sleep(22)
    second = read_all(surfaces)
    mode = "all" if args.all else "before_p1"
    print(f"CMUX_SURFACES utc={started.isoformat()} scope={mode} marker={marker_label} non_terminal={other} workspaces_total={total_ws} workspaces_before={included_ws} workspaces_included={included_ws} terminal_surfaces={len(surfaces)} sample_gap_seconds=22")
    for surface in surfaces:
        ref = surface.get("surface", "unresolved")
        a, aerr = first.get(ref, ("", surface.get("error", "unreadable")))
        b, berr = second.get(ref, ("", surface.get("error", "unreadable")))
        if aerr or berr:
            state = "UNVERIFIED"
        elif a == b:
            state = "unchanged in two samples; activity status unverified"
        else:
            state = "CHANGED between samples"
        lines = a.splitlines()
        history, tail = excerpts(a)
        excerpt = "\n".join(history)[-480:] + "\nTAIL\n" + "\n".join(excerpts(b)[1] or tail)[-760:]
        record = f"[{surface['index']} {surface.get('workspace')} {ref} readable_lines={len(lines)} {state}]\n{excerpt}"
        if aerr or berr:
            record += f"\nread_error={aerr or berr}"
        print(sanitize(record[:MAX_CHARS]))
    print(f"CMUX_SURFACES_END utc={dt.datetime.now(dt.timezone.utc).isoformat()}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"CMUX_SURFACES_ERROR {sanitize(str(exc))}", file=sys.stderr)
        sys.exit(1)
