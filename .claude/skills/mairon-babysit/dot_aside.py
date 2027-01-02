#!/usr/bin/env python3
"""Account-bound Dot CLI for Mairon heartbeats and one-shot worker dispatch."""
import argparse
import base64
import fcntl
import hashlib
import json
import mimetypes
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from cloud import frontmost_app
from dot_aside_attachments import (MIN_SIGNED_URL_REMAINING_SECONDS, AttachmentError,
                                   resolve_attachment_plan)

STATE = Path.home() / ".local/state/mairon-babysit"


def require(condition, code):
    if not condition:
        raise SystemExit("DOT_ASIDE_" + code)


def aside(*args, script=None):
    try:
        result = subprocess.run(["aside", *args], input=script, capture_output=True,
                                text=True, timeout=90, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise SystemExit("DOT_ASIDE_CLI_UNAVAILABLE") from None
    require(not result.returncode, "CLI_FAILED")
    return result.stdout


def binding(account):
    config = json.loads((Path.home()/".config/dot/config.json").read_text())
    expected = json.loads((STATE/"identities.json").read_text()).get(account)
    url = config["accounts"].get(account, {}).get("url", "")
    require(expected and re.fullmatch(r"https://chatgpt\.com/dots/(?:home|[a-fA-F0-9-]{36})", url),
            "MISSING_BINDING")
    aliases = [a for a, key in config["aliases"].items() if key == account and "@" in a]
    require(len(aliases) == 1, "ACCOUNT_AMBIGUOUS")
    # Resolve live account numbers instead of assuming u0 or the CLI default.
    accounts = re.findall(r"(?m)^\s*\*?\s*(u\d+)\s+" + re.escape(aliases[0]) +
                          r"\s+signed in\b", aside("account", "list"))
    require(len(accounts) == 1, "ACCOUNT_UNAVAILABLE")
    profiles = json.loads(aside("host", "profiles", "--account", accounts[0], "--json"))
    live = [p["profileId"] for p in profiles["profiles"] if p["connected"] is True]
    require(len(live) == 1, "PROFILE_AMBIGUOUS" if live else "PROFILE_DISCONNECTED")
    return accounts[0], live[0], expected, url


def _load_attachment_plan(attachment_path=None, signed_url_file=None, *, now=None):
    signed_url = None
    if signed_url_file is not None:
        url_path = Path(signed_url_file).expanduser()
        require(url_path.is_file(), "SIGNED_URL_FILE_MISSING")
        signed_url = url_path.read_text(encoding="utf-8").strip()
        require(signed_url, "SIGNED_URL_INVALID")
    try:
        return resolve_attachment_plan(attachment_path, signed_url, now=now)
    except AttachmentError as exc:
        raise SystemExit("DOT_ASIDE_" + exc.code) from None


def invoke(account, message, limit, attachment_path=None, signed_url_file=None, *, now=None):
    plan = None
    if attachment_path is not None or signed_url_file is not None:
        require(message is not None, "ATTACHMENT_REQUIRES_SEND")
        plan = _load_attachment_plan(attachment_path, signed_url_file, now=now)
    user, profile, expected, url = binding(account)
    require(re.fullmatch(r"[a-zA-Z0-9_-]+", profile), "PROFILE_INVALID")
    # One writer per profile across scheduled and manual dispatch (mairon-steer step 3).
    with (STATE / f"aside-{profile}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        front = frontmost_app()
        require(front, "FOCUS_UNVERIFIED")
        code = Path(__file__).with_suffix(".js").read_text()
        # Bind redirects on a read of the configured route, never on a send.
        key = hashlib.sha256(json.dumps([account, profile, expected, url]).encode()).hexdigest()
        binding_file = STATE / f"dot-route-{key}"
        pinned = binding_file.read_text() if binding_file.exists() else None
        if pinned is not None:
            require(pinned == url or re.fullmatch(r"https://chatgpt\.com/dots/[a-f0-9-]{36}~[a-f0-9]{32}", pinned),
                    "DESTINATION")
        js_attachment = None
        intent_suffix = ""
        if plan is not None:
            js_attachment = {"fallbackText": plan["fallbackText"]}
            if plan.get("signedMeta"):
                # Recheck after waiting for the lock; leave the reader time to open the link.
                left = plan["signedMeta"]["expires_at"] - (time.time() if now is None else now)
                require(left >= MIN_SIGNED_URL_REMAINING_SECONDS, "SIGNED_URL_EXPIRED")
                js_attachment["fallbackMs"] = int((left - MIN_SIGNED_URL_REMAINING_SECONDS) * 1000)
            if plan["path"]:
                # Bytes are injected in the page: Aside setInputFiles rejects outside paths (orch-ff24).
                js_attachment.update(
                    name=plan["name"],
                    type=mimetypes.guess_type(plan["name"])[0] or "application/octet-stream",
                    base64=base64.b64encode(plan["data"]).decode("ascii"))
            intent_suffix = json.dumps([plan["mode"], plan.get("sha256"), plan.get("signedMeta", {}).get("path") if plan.get("signedMeta") else None])
        params_dict = dict(front=front, expected=expected, url=url, pinned=pinned, message=message, limit=limit)
        if js_attachment is not None:
            params_dict["attachment"] = js_attachment
        params = json.dumps(params_dict)
        # The CLI accepts one REPL statement per line. Keep message contents off argv.
        script = "await (" + " ".join(code.splitlines()) + ")(" + params + ")\n"
        if message is not None:
            # A lost response after submission is ambiguous. Reconcile instead of replaying.
            require(pinned, "READ_FIRST")
            intent = STATE / ("dot-request-" + hashlib.sha256((key + message + intent_suffix).encode()).hexdigest())
            with intent.open("a+") as file:
                file.seek(0)
                prior = file.read()
                require(not prior or prior.endswith("unsent\n"), "ALREADY_ATTEMPTED")
                file.write("pending\n")
                file.flush()
                os.fsync(file.fileno())
        out = aside("repl", "--account", user, "--profile", profile, script=script)
        require(frontmost_app() == front, "FOCUS_CHANGED")
        require("MAIRON_DOT=" in out, "NO_RECEIPT")
        result = json.JSONDecoder().raw_decode(out.split("MAIRON_DOT=", 1)[1])[0]
        if "error" in result:
            if message is not None:
                if result.get("draftSubmitted") is True:
                    with intent.open("a") as file:
                        file.write("draft_sent\n")
                elif result.get("unsent") is True:
                    with intent.open("a") as file:
                        file.write("unsent\n")
            require(False, result["error"])
        if message is not None:
            require(result.get("sent") is True, "SEND_UNVERIFIED")
            if result.get("attachmentMode") == "upload":
                # No sent-attachment markup has been verified yet, so delivery is never claimed.
                with intent.open("a") as file:
                    file.write("text_sent_attachment_unverified\n")
                require(False, "ATTACHMENT_UNVERIFIED")
            with intent.open("a") as file:
                file.write("verified\n")
            return "DOT_SENT_VERIFIED"
        if pinned is None:
            with open(binding_file, "x", opener=lambda path, flags: os.open(path, flags, 0o600)) as file:
                file.write(result["destination"])
        return result["text"]


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account", required=True)
    parser.add_argument("--attachment", default=None, help="Optional local attachment file (<= 20 MB)")
    parser.add_argument(
        "--signed-url-file",
        default=None,
        help="Optional file containing a private HTTPS signed GCS URL fallback",
    )
    parser.add_argument("operation", choices=("read", "send-once"))
    parser.add_argument("value")
    args = parser.parse_args()
    try:
        if args.operation == "read":
            require(args.attachment is None and args.signed_url_file is None, "ATTACHMENT_REQUIRES_SEND")
            n = int(args.value)
            require(n > 0, "INVALID_LIMIT")
            print(invoke(args.account, None, n))
        else:
            text = Path(args.value).read_text().strip()
            require(text, "EMPTY_MESSAGE")
            print(invoke(args.account, text, 0, args.attachment, args.signed_url_file))
    except (KeyError, TypeError, ValueError, OSError, subprocess.TimeoutExpired):
        sys.exit("DOT_ASIDE_CONFIG_OR_RESULT_INVALID")


if __name__ == "__main__":
    main()
