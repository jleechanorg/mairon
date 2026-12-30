"""Collect one private, seat-bound heartbeat per UTC hour. No task dispatch."""
from concurrent.futures import ThreadPoolExecutor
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
            "failure. Never reveal URLs, keys or private settings. For this probe only, no changes, retries, "
            "new access, spend, task assignments or additional scheduling. Continue authorized work independently.")


def dot_request(tag):
    return (f"From Codex P0, Mairon hourly health only {tag}. Preserve your assignments. "
            "From your own session: (A) Tailscale POST /exec Mac then Ubuntu doors serially, once each, "
            "command hostname && date -u; rc=$?; echo REMOTE_EXIT=$rc. Report remote exit, not curl status. "
            f"(B) Read-only Google/GH CLI checks via your existing authorized Tailscale POST /exec Mac door (not inside your container, where gcloud/bq are absent; once each, exit code + 1-line summary only, NO secrets/tokens): {CLI_PROBES}. "
            f"Reply with {tag}, seat, each check/host, exit code and 1-line sanitized summary or failure. "
            "Never reveal URLs, tokens, keys or private settings. For this probe only, no changes, retries, "
            "new access, spend, task assignments or additional scheduling. Continue authorized work independently.")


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


def dot(account, expected, tag, path, notes):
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
    notes.append("Prior activity: " + clean(page)[-420:])
    if not STATUS and tag not in page and not path.exists():
        with path.open("x") as f:
            f.write(dot_request(tag))
        _, rc = call(DOT, "--account", account, "send-once", path.resolve())
        notes.append(f"send-once exit {rc}")
        page = read()
    if tag not in page:
        return "UNVERIFIED request missing, no resend"
    context = tagged_context(page, tag)
    return context or "UNVERIFIED request context missing"


INSTINCT_TAG_RE = re.compile(r"MB-\d{8}T\d{2}-Instinct\b")


def instinct_route_label(line):
    """Classify a single Instinct status line; VERIFIED takes precedence over body text."""
    if re.match(r"^VERIFIED\b.*\back=replied\b", line):
        return "verified"
    if re.search(r"http=404|\"http\"\s*:\s*404", line):
        return "http_404"
    if re.search(r"\bUNVERIFIED\b|\"delivery\"\s*:\s*\"unverified\"", line):
        return "unverified"
    return None


def classify_instinct_receipt(reply, rc, ident, *, send_error=None):
    """Separate relay HTTP liveness from Instinct destination acknowledgment."""
    suffix = f" send_error={clean(str(send_error), 200)}" if send_error else ""
    try:
        data = json.loads(reply)
    except (TypeError, ValueError):
        return f"UNVERIFIED relay=unknown delivery=unverified rc={rc}{suffix}"
    if not isinstance(data, dict):
        return f"UNVERIFIED relay=unknown delivery=unverified rc={rc}{suffix}"
    if data.get("id") != ident or data.get("lane") != "instinct":
        return f"UNVERIFIED relay=reachable delivery=unverified reason=mismatched_receipt{suffix}"
    http = data.get("http")
    http_int = http if isinstance(http, int) and not isinstance(http, bool) else None
    err = clean(str(data.get("error") or ""), 200).replace("\n", " ").strip()
    delivery = str(data.get("delivery") or "unverified")
    state = str(data.get("state") or "unknown")
    replies = data.get("replies") if isinstance(data.get("replies"), list) else []
    if http_int == 404:
        return f"UNVERIFIED relay=reachable_404 delivery=unverified http=404 error={err or 'message not found'}{suffix}"
    if rc or err:
        relay = f"http_{http_int}" if http_int is not None else "unreachable"
        return f"UNVERIFIED relay={relay} delivery=unverified error={err or f'exit_{rc}'}{suffix}"
    valid_replies = [str(item) for item in replies if isinstance(item, str) and item.strip()]
    if valid_replies:
        return f"VERIFIED relay=reachable delivery={delivery} ack=replied{suffix}\n" + clean("\n".join(valid_replies))
    if delivery == "confirmed":
        return f"UNVERIFIED relay=reachable delivery=confirmed ack=pending state={state}{suffix}"
    return f"UNVERIFIED relay=reachable delivery=unverified state={state}{suffix}"


def slot_instinct_route(slot_dir):
    for name in ("follow", "receipts"):
        path = Path(slot_dir) / name
        if not path.is_file():
            continue
        try:
            lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            continue
        for idx in range(len(lines) - 1, -1, -1):
            if INSTINCT_TAG_RE.match(lines[idx]):
                status_line = lines[idx + 1] if idx + 1 < len(lines) else ""
                label = instinct_route_label(status_line) or instinct_route_label(lines[idx])
                if label:
                    return label
    return None


def account_hourly_slots(state_dir, expected_hours):
    """Classify each expected UTC slot using job marker files only."""
    state = Path(state_dir)
    slots, counts = [], {"completed": 0, "absent": 0, "failed": 0, "unresolved": 0}
    by_status = {"absent": [], "failed": [], "unresolved": []}
    for hour in expected_hours:
        slot = state / hour
        if not slot.is_dir():
            status, route = "absent", None
        elif ((slot / "completed").is_file() and (slot / "completed").stat().st_size > 0
              and (slot / "report.md").is_file() and (slot / "report.md").stat().st_size > 0):
            status, route = "completed", slot_instinct_route(slot)
        elif (slot / "failed").is_file() and (slot / "failed").stat().st_size > 0:
            status, route = "failed", slot_instinct_route(slot)
        else:
            status, route = "unresolved", slot_instinct_route(slot)
        counts[status] += 1
        if status in by_status:
            by_status[status].append(hour)
        slots.append({"hour": hour, "status": status, "instinct_route": route})
    return {
        "expected": len(expected_hours), **counts,
        "absent_hours": by_status["absent"], "failed_hours": by_status["failed"],
        "unresolved_hours": by_status["unresolved"], "slots": slots,
    }


def instinct(tag, path):
    relay = ["--relay-dir", HOME / ".local/share/mairon/chat"]
    if STATUS and not path.exists():
        return "UNVERIFIED no request ID"
    send_error = None
    if not path.exists():
        with path.open("x") as f:
            ident = str(uuid.uuid4())
            f.write(ident)
        send_reply, send_rc = call(sys.executable, CHAT, "send", ident, *relay, message=request(tag))
        if send_rc:
            try:
                sdata = json.loads(send_reply)
                if not isinstance(sdata, dict):
                    raise ValueError("non-dict send receipt")
                s_http = sdata.get("http")
                parts = [f"http={s_http}" if isinstance(s_http, int) and not isinstance(s_http, bool) else "", str(sdata.get("error") or "")]
                send_error = " ".join(p for p in parts if p) or f"exit_{send_rc}"
            except (TypeError, ValueError):
                send_error = f"exit_{send_rc}"
    ident = str(uuid.UUID(path.read_text()))
    reply, rc = call(sys.executable, CHAT, "status", ident, "--wait", *relay)
    return classify_instinct_receipt(reply, rc, ident, send_error=send_error)


def collect_seats(state, hour, accounts, bindings):
    def collect(account):
        tag = f"MB-{hour}-{account or 'Instinct'}"
        notes = [tag]
        try:
            path = Path(tag + ".request")
            if account == "jleechan":
                # Respect the coordinator's explicit jlc-mini profile hold.
                ledger = state.parent / "mairon-orch/p1.json"
                holds = json.loads(ledger.read_text()).get("holds", []) if ledger.exists() else []
                if "jlc-mini:DOT_STORE_REBUILD" in holds:
                    raise RuntimeError("DOT_STORE_REBUILD hold")
            notes.append(dot(account, bindings.get(account), tag, path, notes) if account else
                         instinct(tag, path))
        except (KeyError, TypeError, ValueError, OSError, RuntimeError) as exc:
            notes.append("UNVERIFIED " + (str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__))
        return "\n".join(notes)

    # Serialize Dot profiles: concurrent dot.sh Chrome launches collide
    # (DOT_CHROME_UNAVAILABLE), so run Dot accounts one at a time. Instinct is a
    # separate relay and can run alongside the serial Dot loop.
    with ThreadPoolExecutor(max_workers=1) as pool:
        instinct_future = pool.submit(collect, None)
        for account in accounts:
            if account:
                print(collect(account), flush=True)
        print(instinct_future.result(), flush=True)


def main():
    os.umask(0o077)
    state = HOME / ".local/state/mairon-babysit"
    if len(sys.argv) >= 2 and sys.argv[1] == "slots":
        hours = sys.argv[2:] or (
            sorted(p.name for p in state.iterdir() if p.is_dir() and re.fullmatch(r"\d{8}T\d{2}", p.name))
            if state.is_dir() else []
        )
        print(json.dumps(account_hourly_slots(state, hours), indent=2))
        return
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
    collect_seats(state, hour, accounts, bindings)

    from muse import heartbeat
    tag = f"MB-{hour}-Muse"
    print(tag, clean(heartbeat(state, tag, request(tag), STATUS)))


if __name__ == "__main__":
    main()
