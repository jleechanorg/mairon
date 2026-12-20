"""Collect one private, seat-bound heartbeat per UTC hour. No task dispatch."""
import datetime as dt
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid

STATUS = "--status" in sys.argv
HOME = Path.home()
SKILLS = HOME / ".claude/skills"
DOT = SKILLS / "dot/scripts/dot.sh"
CHAT = SKILLS / "mairon/scripts/chat.py"


def call(*args, message=None):
    p = subprocess.run(args, text=True, input=message, capture_output=True,
                       env=dict(os.environ, DOT_ROTATE_ON_LIMIT="0"))
    if p.returncode and not p.stdout.strip():
        # Omit transport banners, paths and raw page data.
        code = re.search(r'\bDOT_[A-Z_]+', p.stderr)
        raise RuntimeError(code[0] if code else f"transport exit {p.returncode}")
    return p.stdout, p.returncode


def request(tag):
    return (f"From Codex P0, Mairon hourly health only {tag}. Preserve your assignments. "
            "From your own session use your existing authorized Tailscale POST /exec Mac then "
            "Ubuntu doors serially, once each, command hostname && date -u; rc=$?; echo REMOTE_EXIT=$rc. Report remote exit, not curl status. Reply with "
            f"{tag}, seat, each host, command, exit code and returned output or exact sanitized "
            "failure. Never reveal URLs, keys or private settings. No changes, retries, "
            "new access, spend, task assignments or additional scheduling.")


def clean(text):
    text = re.sub(r'https?://\S+|\S+@\S+|[A-Za-z0-9_+/=-]{40,}', '[redacted]', text)
    return '\n'.join(line for line in text.splitlines()
                     if not re.search(r'(?i)bearer|password|api.key|secret|cookie', line))[-1500:]


def dot(account, expected, tag, path):
    if not re.fullmatch(r'[a-zA-Z0-9_-]+', account) or not expected:
        raise RuntimeError("missing private seat binding")

    def read():
        page, rc = call(DOT, "--account", account, "read", "5500")
        lines = [line.strip() for line in page.splitlines() if line.strip()]
        if rc or expected not in lines[-6:]:
            raise RuntimeError("unverified Dot identity or read failure")
        return page

    page = read()
    print("Prior activity:", clean(page)[-420:], flush=True)
    if not STATUS and tag not in page and not path.exists():
        with path.open("x") as f:
            f.write(request(tag))
        _, rc = call(DOT, "--account", account, "send-once", path.resolve())
        print("send-once exit", rc, flush=True)
        page = read()
    if tag not in page:
        return "UNVERIFIED request missing, no resend"
    return clean(page[page.find(tag):])


def instinct(tag, path):
    relay = ["--relay-dir", HOME / ".local/share/mairon/chat"]
    if STATUS and not path.exists():
        return "UNVERIFIED no request ID"
    if not path.exists():
        with path.open("x") as f:
            ident = str(uuid.uuid4())
            f.write(ident)
        call(sys.executable, CHAT, "send", ident, *relay, message=request(tag))
    ident = str(uuid.UUID(path.read_text()))
    reply, _ = call(sys.executable, CHAT, "status", ident, "--wait", *relay)
    return clean(reply)


def main():
    os.umask(0o077)
    hour = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H")
    state = HOME / ".local/state/mairon-babysit"
    if Path.cwd() != state / hour:
        sys.exit("Run via hourly.sh in current private UTC slot")
    bindings = json.loads((state / "identities.json").read_text()) if (state / "identities.json").exists() else {}
    try:
        accounts = json.loads((HOME / ".config/dot/config.json").read_text())["accounts"]
    except (OSError, ValueError, KeyError):
        print("Dots UNVERIFIED missing account configuration")
        accounts = {}
    for account in [*accounts, None]:
        seat = account or "Instinct"
        tag = f"MB-{hour}-{seat}"
        print(tag, flush=True)
        try:
            path = Path(tag + ".request")
            print(dot(account, bindings.get(account), tag, path) if account else
                  instinct(tag, path), flush=True)
        except (ValueError, OSError, RuntimeError) as exc:
            print("UNVERIFIED", str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__)


    from muse import heartbeat
    tag = f"MB-{hour}-Muse"
    print(tag, clean(heartbeat(state, tag, request(tag), STATUS)))


if __name__ == "__main__":
    main()
