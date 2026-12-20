#!/usr/bin/env python3
"""Loopback-only HTTPS relay for the Mairon cold-launch XCUITest."""

import argparse
import base64
import json
import secrets
import ssl
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PHASES = ("seed", "same", "changed", "mutable-seed", "mutable-failure", "mutable-recovery", "mutable-repaired", "media-seed", "media-held", "media-repaired",
          "discovery-offline", "discovery-stale", "discovery-recovered", "tail-seed", "tail-relaunch", "scope-fast", "scope-warm")
ROWS = {
    "seed": ("cold-a", "Cold launch seed row", 1_800_000_000_000, 1),
    "same": ("cold-b", "Same revision appended row", 1_800_000_001_000, 2),
    "changed": ("cold-c", "Changed revision fresh row", 1_800_000_002_000, 3),
    "discovery-recovered": ("recovered-relay-row", "Fresh row after automatic recovery", 1_800_000_003_000, 2),
}


def cursor(sequence):
    return f"v3:{sequence}:0000000000000000"


def row(name):
    if name.startswith("media-"):
        return {"guid": "fixture-media-same-row", "text": "Cached attachment fixture row",
                "ts": ROWS["seed"][2], "attachments": [{"id": "fixture-media-id", "kind": "image",
                    "mime": "image/png", "name": "synthetic-green.png", "size": 79}]}
    guid, text, ts, _seq = ROWS["seed" if name.startswith("mutable-") or name in ("discovery-offline", "discovery-stale") else name]
    return {"guid": guid, "text": text, "ts": ts}


def write_json(path, value):
    tmp = path.with_suffix(".working")
    with open(tmp, "x", encoding="utf-8", opener=private_open) as output:
        json.dump(value, output)
    tmp.replace(path)


def private_open(path, flags):
    import os

    return os.open(path, flags, 0o600)


def make_handler(root, bearer, replacement):
    class Relay(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def send_json(self, status, payload):
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                return False
            return True

        def do_POST(self):
            auth = self.headers.get("Authorization", "")
            original = secrets.compare_digest(auth, f"Bearer {bearer}")
            repaired = secrets.compare_digest(auth, f"Bearer {replacement}")
            if self.path != "/v1/chat" or not (original or repaired):
                self.send_json(403, {"error": "not a fixture request"})
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 8192:
                    raise ValueError("invalid fixture request length")
                req = json.loads(self.rfile.read(size))
                op = req["op"]
                phase = (root / "phase").read_text().strip()
                if phase not in PHASES:
                    raise ValueError("unknown fixture phase")
            except (OSError, ValueError, KeyError, TypeError):
                self.send_json(400, {"error": "invalid fixture request"})
                return
            if phase == "mutable-repaired" and repaired:
                (root / f"mutable-new-pair-{op if op in ('lanes', 'status', 'send', 'thread') else 'unexpected'}").touch()
            if op == "ping":
                self.send_json(200, {"ok": True})
            elif op == "lanes":
                if req.get("scope") is not None:
                    if phase != "scope-fast" or req != {"op": "lanes", "scope": "instinct"}:
                        if phase == "scope-warm":
                            (root / "scope-request-during-warm-cache").touch()
                        self.send_json(400, {"error": "scoped discovery unsupported in this phase"})
                        return
                    (root / "scope-lane-requested").touch()
                    if (root / "scope-page-serving").exists():
                        (root / "scope-lane-revalidated").touch()
                    self.send_json(200, {"scope": "instinct", "lanes": [
                        {"id": "instinct", "name": "Instinct", "kind": "imessage", "online": True, "revision": "a" * 64},
                    ]})
                    return
                (root / f"lanes-held-{phase}").touch()
                deadline = time.monotonic() + 18
                while not (root / f"release-{phase}").exists():
                    if time.monotonic() >= deadline:
                        (root / f"lanes-timeout-{phase}").touch()
                        self.send_json(503, {"error": "fixture gate timed out"})
                        return
                    time.sleep(0.04)
                if phase == "discovery-stale":
                    (root / "lanes-served-discovery-stale").touch()
                    self.send_json(503, {"error": "deliberate discovery failure"})
                    return
                if phase == "mutable-failure":
                    (root / "mutable-failure-returned").touch()
                    self.send_json(503, {"error": "deliberate destination failure"})
                    return
                reply = {"lanes": [{"id": "instinct", "name": "Instinct", "kind": "assistant",
                                    "online": phase not in ("mutable-seed", "mutable-recovery", "discovery-offline"),
                                    "revision": ("b" if phase == "changed" else "a") * 64}]}
                if self.send_json(200, reply):
                    (root / f"lanes-served-{phase}").touch()
            elif op == "thread" and req.get("lane") == "instinct":
                if phase in ("scope-fast", "scope-warm"):
                    held = not (root / f"release-{phase}").exists()
                    if held and (phase != "scope-fast" or not (root / "scope-lane-requested").exists()
                                 or req.get("after") or req.get("before") or req.get("wait_ms")):
                        (root / "unexpected-operation").touch()
                        self.send_json(409, {"error": "test expected a bounded, scoped startup read"})
                        return
                    phase_row = {"guid": "scope-first", "ts": 1_800_000_000_000,
                                 "text": "First verified Instinct fixture row"}
                    seq = 1 if phase == "scope-fast" else 2
                    items = [] if req.get("after") else [phase_row]
                    if phase == "scope-warm" and req.get("after") == cursor(1):
                        items.append({"guid": "scope-second", "ts": 1_800_000_001_000,
                                      "text": "Background refreshed Instinct fixture row"})
                        (root / "scope-warm-cursor-resumed").touch()
                    if not items:
                        time.sleep(0.15)
                    if held:
                        (root / "scope-page-serving").touch()
                    self.send_json(200, {"items": items, "next_after": cursor(seq), "epoch": "scope-latency-fixture"})
                    return
                if not (root / f"release-{phase}").exists():
                    (root / f"thread-while-held-{phase}").touch()
                    self.send_json(409, {"error": "thread requested before validation"})
                    return
                (root / f"thread-requested-{phase}").touch()
                if phase in ("tail-seed", "tail-relaunch"):
                    n = 40 if phase == "tail-seed" else 52
                    if phase == "tail-relaunch":
                        (root / "tail-thread-started").touch()
                        deadline = time.monotonic() + 12
                        while not (root / "release-tail-thread").exists():
                            if time.monotonic() >= deadline:
                                self.send_json(503, {"error": "fixture tail timed out"})
                                return
                            time.sleep(0.04)
                    after = req.get("after")
                    start = 41 if after == cursor(40) else 1 if not after else n + 1
                    replies = [{"guid": f"tail-{i}", "ts": 1_800_000_000_000 + i * 1000,
                                "text": ("Cached startup tail 40" if i == 40 else "Authoritative startup tail 52" if i == 52
                                         else f"Synthetic startup history {i}. " + "Line of deterministic test history. " * (1 + i % 5))}
                               for i in range(start, n + 1)]
                    if self.send_json(200, {"items": replies, "next_after": cursor(n), "epoch": "cold-tail"}):
                        if phase == "tail-relaunch" and replies:
                            (root / "tail-authoritative-served").touch()
                        if not replies:
                            time.sleep(0.15)
                    return
                latest = cursor(ROWS["seed" if phase.startswith(("mutable-", "media-"))
                                     or phase in ("discovery-offline", "discovery-stale") else phase][3])
                after = req.get("after")
                if phase == "discovery-recovered" and after == cursor(1):
                    items = [row(phase)]
                elif phase == "same" and after == cursor(1):
                    (root / "same-cursor-verified").touch()
                    items = [row("same")]
                elif phase == "same" and not after:
                    items = [row("seed"), row("same")]
                elif not after:
                    items = [row(phase)]
                else:
                    items = []
                    time.sleep(0.15)
                self.send_json(200, {"items": items, "next_after": latest,
                                     "epoch": "cold-b" if phase == "changed" else "cold-a"})
            elif op == "media" and phase.startswith("media-"):
                if req.get("guid") != "fixture-media-same-row" or req.get("attachment") != "fixture-media-id":
                    (root / "unexpected-operation").touch()
                    self.send_json(404, {"error": "unexpected image"})
                    return
                if not (root / f"release-{phase}").exists():
                    (root / f"media-before-discovery-{phase}").touch()
                    self.send_json(409, {"error": "attachment dispatched before discovery"})
                    return
                side = "new" if repaired else "old"
                (root / f"media-request-{phase}-{side}").touch()
                deadline = time.monotonic() + 15
                while not (root / f"release-bytes-{phase}-{side}").exists():
                    if time.monotonic() >= deadline:
                        self.send_json(503, {"error": "test attachment gate timed out"})
                        return
                    time.sleep(0.04)
                image = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAwAAAAMCAIAAADZF8uwAAAAF0lEQVR4nGPUO5XJQAgwEVQxqmgAFAEAd+kBedDEe8sAAAAASUVORK5CYII=")
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(image)))
                self.end_headers()
                try:
                    self.wfile.write(image)
                except (BrokenPipeError, ConnectionResetError):
                    pass
                finally:
                    (root / f"media-response-attempted-{phase}-{side}").touch()
            elif op == "status" and original and phase in ("mutable-seed", "mutable-recovery"):
                # Keep the seeded uncertain record unchanged while the test audits its storage.
                (root / f"mutable-original-status-{phase}").touch()
                time.sleep(20)
                self.send_json(503, {"error": "test status remained unconfirmed"})
            else:
                (root / "unexpected-operation").touch()
                self.send_json(405, {"error": "fixture does not send or mutate"})

    return Relay


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--cert", required=True, type=Path)
    parser.add_argument("--key", required=True, type=Path)
    args = parser.parse_args()
    root = args.root.resolve()
    if not root.is_dir() or any(root.glob("lanes-*")) or (root / "pairing-transfer.json").exists():
        parser.error("use a fresh private scratch directory")
    bearer, replacement = secrets.token_hex(32), secrets.token_hex(32)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(args.cert, args.key)
    with ThreadingHTTPServer(("127.0.0.1", 0), make_handler(root, bearer, replacement)) as server:
        server.socket = context.wrap_socket(server.socket, server_side=True)
        (root / "phase").write_text("seed", encoding="utf-8")
        for name, credential in (("pairing-transfer", bearer), ("replacement-pairing", replacement)):
            write_json(root / f"{name}.json", {
                "endpoint": f"https://127.0.0.1:{server.server_port}",
                "nonce": str(uuid.uuid4()), "contact": "cold-start-fixture@example.invalid",
                "bearer": credential, "expires": time.time() + 270,
            })
        server.serve_forever(poll_interval=0.1)


if __name__ == "__main__":
    main()
