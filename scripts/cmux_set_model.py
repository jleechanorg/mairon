#!/usr/bin/env python3
"""Switch a Claude Code cmux surface's model and ALWAYS confirm the 'Switch model?' dialog.

Usage: cmux_set_model.py <surface:ID|name-id> <model>   e.g. surface:1000500233 sonnet
Sends `/model <model>`, presses Enter, and if the 'Switch model?' dialog appears presses Enter again
(option 1 = Yes). Prints the final 'Set model to ...' line, or exits 1 if it was not confirmed.
"""
import re
import subprocess
import sys
import time

CONFIRM_RE = re.compile(r"Switch model\?")
DONE_RE = re.compile(r"Set model to ([^\n]+?)(?: and saved| \(|$)", re.M)


def since_command(screen, model):
    """Text after the last echo of our command, so an earlier switch never counts as this one."""
    matches = list(re.finditer(rf"/model {re.escape(model)}(?=\s|$)", screen))
    return screen[matches[-1].end():] if matches else ""


def needs_confirm(screen):
    return bool(CONFIRM_RE.search(screen)) and "Yes, switch" in screen


def done_model(screen):
    m = DONE_RE.search(screen)
    return m.group(1).strip() if m else None


def _cmux(*args):
    result = subprocess.run(["cmux", *args], capture_output=True, text=True, timeout=20)
    if result.returncode:
        sys.exit(f"cmux {args[0]} failed: {result.stderr.strip() or result.returncode}")
    return result.stdout


def main(argv):
    if len(argv) != 3:
        print(__doc__)
        return 2
    surface, model = argv[1], argv[2]
    _cmux("send", "--force", "--surface", surface, f"/model {model}")
    _cmux("send-key", "--force", "--surface", surface, "Return")
    for _ in range(8):
        time.sleep(2)
        screen = since_command(_cmux("read-screen", "--surface", surface, "--lines", "30"), model)
        if needs_confirm(screen):
            _cmux("send-key", "--force", "--surface", surface, "Return")
            continue
        got = done_model(screen)
        if got:
            print(f"{surface}: Set model to {got}")
            return 0
    print(f"{surface}: model switch NOT confirmed", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
