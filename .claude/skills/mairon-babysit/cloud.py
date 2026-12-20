#!/usr/bin/env python3
"""Read-only inventory of configured cloud-assistant tabs in Aside u0."""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import sys


ASSISTANTS = ("Grok Main", "Gemini Agent", "Muse", "Duet")
REPL_MARKER = "MAIRON_CLOUD_INVENTORY="


def frontmost_app() -> str | None:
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
