"""Collect one private, seat-bound heartbeat per UTC hour. No task dispatch."""
import datetime as dt
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid

STATUS = "--status" in sys.argv
HOME = Path.home()
SKILLS = HOME / ".claude/skills"
DOT = SKILLS / "dot/scripts/dot.sh"
CHAT = SKILLS / "mairon/scripts/chat.py"


def call(*args, message=None):
    try:
        # A hung transport would otherwise block every later hourly run (launchd serializes).
        p = subprocess.run(args, text=True, input=message, capture_output=True,
                           env=dict(os.environ, DOT_ROTATE_ON_LIMIT="0"), timeout=600)
    except subprocess.TimeoutExpired:
        raise RuntimeError("transport timeout") from None
    if p.returncode and not p.stdout.strip():
        # Omit transport banners, paths and raw page data.
        code = re.search(r'\bDOT_[A-Z_]+', p.stderr)
        raise RuntimeError(code[0] if code else f"transport exit {p.returncode}")
    return p.stdout, p.returncode


CLI_PROBES = (
    "gh auth status; "
    "gcloud auth list; "
    "bq ls --max_results=1 --project_id=worldarchitecture-ai; "
    "gcloud firestore databases list --project=worldarchitecture-ai; "
    "gcloud run services list --region=us-central1 --limit=1 --project=worldarchitecture-ai"
)


def request(tag):
    return (f"From Codex P0, Mairon hourly health only {tag}. Preserve your assignments. "
            "From your own session use your existing authorized Tailscale POST /exec Mac then "
            "Ubuntu doors serially, once each, command hostname && date -u; rc=$?; echo REMOTE_EXIT=$rc. Report remote exit, not curl status. Reply with "
            f"{tag}, seat, each host, command, exit code and returned output or exact sanitized "
            "failure. Never reveal URLs, keys or private settings. No changes, retries, "
            "new access, spend, task assignments or additional scheduling.")


def dot_request(tag):
    return (f"From Codex P0, Mairon hourly health only {tag}. Preserve your assignments. "
            "From your own session: (A) Tailscale POST /exec Mac then Ubuntu doors serially, once each, "
            "command hostname && date -u; rc=$?; echo REMOTE_EXIT=$rc. Report remote exit, not curl status. "
            f"(B) Read-only Google/GH CLI checks via your existing authorized Tailscale POST /exec Mac door (not inside your container, where gcloud/bq are absent; once each, exit code + 1-line summary only, NO secrets/tokens): {CLI_PROBES}. "
            f"Reply with {tag}, seat, each check/host, exit code and 1-line sanitized summary or failure. "
            "Never reveal URLs, tokens, keys or private settings. No changes, retries, "
            "new access, spend, task assignments or additional scheduling.")


def clean(text, limit=1500):
    text = re.sub(
        r'https?://\S+|\S+@\S+|(?:gh[opsu]|ya29)\.[A-Za-z0-9_.-]+|gh[opsu]_[A-Za-z0-9_]+|[A-Za-z0-9_+/=-]{40,}',
        '[redacted]',
        text,
    )
    text = '\n'.join(line for line in text.splitlines()
                     if not re.search(r'(?i)bearer|password|api.key|secret|cookie', line))
    return text[-limit:] if limit is not None else text


def tagged_context(text, tag, max_receipts=4, context_before=160, receipt_chars=1800):
    text = clean(text, limit=None)
    positions = [match.start() for match in re.finditer(re.escape(tag), text)][-max_receipts:]
    excerpts = []
    for index, position in enumerate(positions):
        start = max(0, position - context_before)
        if index:
            start = max(start, positions[index - 1] + len(tag))
        end = min(len(text), position + receipt_chars)
        if index + 1 < len(positions):
            end = min(end, positions[index + 1])
        excerpts.append(text[start:end])
    return '\n[receipt context]\n'.join(excerpts)


def dot(account, expected, tag, path):
    if not re.fullmatch(r'[a-zA-Z0-9_-]+', account) or not expected:
        raise RuntimeError("missing private seat binding")

    def read():
        page, rc = call(DOT, "--account", account, "read", "10000")
        lines = [line.strip() for line in page.splitlines() if line.strip()]
        if rc or expected not in lines[-6:]:
            raise RuntimeError("unverified Dot identity or read failure")
        return page

    try:
        page = read()
    except RuntimeError as exc:
        if str(exc) != "DOT_CHROME_UNAVAILABLE":
            raise
        time.sleep(15)
        page = read()
    print("Prior activity:", clean(page)[-420:], flush=True)
    if not STATUS and tag not in page and not path.exists():
        with path.open("x") as f:
            f.write(dot_request(tag))
        _, rc = call(DOT, "--account", account, "send-once", path.resolve())
        print("send-once exit", rc, flush=True)
        page = read()
    if tag not in page:
        return "UNVERIFIED request missing, no resend"
    context = tagged_context(page, tag)
    return context or "UNVERIFIED request context missing"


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
    reply, rc = call(sys.executable, CHAT, "status", ident, "--wait", *relay)
    if rc:
        return f"UNVERIFIED status exit {rc}"
    try:
        payload = json.loads(reply)
    except ValueError:
        return "UNVERIFIED invalid status JSON"
    if not isinstance(payload, dict) or payload.get("id") != ident:
        return "UNVERIFIED request ID mismatch"
    return clean(reply)


def main():
    os.umask(0o077)
    state = HOME / ".local/state/mairon-babysit"
    if STATUS:
        slot = Path.cwd().resolve()
        try:
            hour = slot.relative_to(state.resolve()).as_posix()
        except ValueError:
            sys.exit("Status requires an existing private hourly slot")
        info = slot.stat()
        started = slot / "started"
        if (not re.fullmatch(r"\d{8}T\d{2}", hour)
                or not slot.is_dir()
                or info.st_mode & 0o077
                or started.is_symlink()
                or not started.is_file()
                or not started.stat().st_size):
            sys.exit("Status requires an existing private hourly slot with a start marker")
    else:
        hour = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H")
        if Path.cwd().resolve() != (state / hour).resolve():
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
