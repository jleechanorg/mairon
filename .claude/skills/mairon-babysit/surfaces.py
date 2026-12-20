#!/usr/bin/env python3
"""Read and compare terminal surfaces before the live P1 workspace marker."""

from __future__ import annotations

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


def inventory() -> tuple[int, list[dict], list[dict], int]:
    listing = json.loads(command("cmux", "--json", "workspace", "list"))
    tree = json.loads(command("cmux", "--json", "tree"))
    workspaces = listing.get("workspaces", [])
    markers = [w for w in workspaces if re.search(r"\bP1\b", str(w.get("custom_title") or w.get("title") or ""), re.I)]
    if len(markers) != 1:
        raise RuntimeError(f"expected one live P1 marker, found {len(markers)}")
    marker_index = markers[0]["index"]
    tree_workspaces = [w for window in tree.get("windows", []) for w in window.get("workspaces", [])]
    by_ref = {w.get("ref"): w for w in tree_workspaces}
    scope = sorted((w for w in workspaces if w.get("index", marker_index) < marker_index), key=lambda w: w["index"])
    surfaces = []
    other = 0
    for workspace in scope:
        ref = workspace.get("ref") or f"workspace:{workspace.get('id')}"
        node = by_ref.get(ref)
        if not node:
            surfaces.append({"index": workspace["index"], "workspace": ref, "error": "tree workspace unreadable"})
            continue
        for pane in node.get("panes", []):
            for surface in pane.get("surfaces", []):
                if surface.get("type") != "terminal":
                    other += 1
                else:
                    surfaces.append({"index": workspace["index"], "workspace": ref, "surface": surface.get("ref"), "title": surface.get("title", "")})
    return marker_index, scope, surfaces, other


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


def main() -> int:
    started = dt.datetime.now(dt.timezone.utc)
    marker, scope, surfaces, other = inventory()
    first = read_all(surfaces)
    time.sleep(22)
    second = read_all(surfaces)
    print(f"CMUX_SURFACES utc={started.isoformat()} marker=P1@index:{marker} non_terminal={other} workspaces_before={len(scope)} terminal_surfaces={len(surfaces)} sample_gap_seconds=22")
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
