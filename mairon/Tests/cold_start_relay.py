#!/usr/bin/env python3
"""Loopback-only HTTPS relay for the Mairon cold-launch XCUITest."""

import argparse
import json
import secrets
import ssl
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PHASES = ("seed", "same", "changed")
ROWS = {
    "seed": ("cold-a", "Cold launch seed row", 1_800_000_000_000, 1),
    "same": ("cold-b", "Same revision appended row", 1_800_000_001_000, 2),
    "changed": ("cold-c", "Changed revision fresh row", 1_800_000_002_000, 3),
}


def cursor(sequence):
    return f"v3:{sequence}:0000000000000000"


def row(name):
    guid, text, ts, _seq = ROWS[name]
    return {"guid": guid, "text": text, "ts": ts}


def write_json(path, value):
    tmp = path.with_suffix(".working")
    with open(tmp, "x", encoding="utf-8", opener=private_open) as output:
        json.dump(value, output)
    tmp.replace(path)


def private_open(path, flags):
    import os

    return os.open(path, flags, 0o600)


def make_handler(root, bearer):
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
            if self.path != "/v1/chat" or not secrets.compare_digest(
                self.headers.get("Authorization", ""), f"Bearer {bearer}"
            ):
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
            if op == "ping":
                self.send_json(200, {"ok": True})
            elif op == "lanes":
                (root / f"lanes-held-{phase}").touch()
                deadline = time.monotonic() + 18
                while not (root / f"release-{phase}").exists():
                    if time.monotonic() >= deadline:
                        (root / f"lanes-timeout-{phase}").touch()
                        self.send_json(503, {"error": "fixture gate timed out"})
                        return
                    time.sleep(0.04)
                reply = {"lanes": [{"id": "instinct", "name": "Instinct", "kind": "assistant",
                                    "online": True, "revision": ("b" if phase == "changed" else "a") * 64}]}
                if self.send_json(200, reply):
                    (root / f"lanes-served-{phase}").touch()
            elif op == "thread" and req.get("lane") == "instinct":
                if not (root / f"release-{phase}").exists():
                    (root / f"thread-while-held-{phase}").touch()
                    self.send_json(409, {"error": "thread requested before validation"})
                    return
                (root / f"thread-requested-{phase}").touch()
                latest = cursor(ROWS[phase][3])
                after = req.get("after")
                if phase == "same" and after == cursor(1):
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
    bearer = secrets.token_hex(32)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(args.cert, args.key)
    with ThreadingHTTPServer(("127.0.0.1", 0), make_handler(root, bearer)) as server:
        server.socket = context.wrap_socket(server.socket, server_side=True)
        (root / "phase").write_text("seed", encoding="utf-8")
        write_json(root / "pairing-transfer.json", {
            "endpoint": f"https://127.0.0.1:{server.server_port}",
            "nonce": str(uuid.uuid4()), "contact": "cold-start-fixture@example.invalid",
            "bearer": bearer, "expires": time.time() + 270,
        })
        server.serve_forever(poll_interval=0.1)


if __name__ == "__main__":
    main()
