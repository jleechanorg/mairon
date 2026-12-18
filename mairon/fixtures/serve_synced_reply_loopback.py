#!/usr/bin/env python3
"""Offline native UI fixture. The real relay generated the captured fixture pages.

This listener is intentionally loopback-only and cannot send. It does not open
Messages or access a paired device, the user's accounts, or the network.
"""
import argparse
from collections import Counter
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import ssl
import threading
import time

CONTRACT = "scope-receipts-v1"
FIXTURE = Path(__file__).with_name("synced-reply-incoming.json")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cert", type=Path, required=True)
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--token-file", type=Path, required=True, help="Fresh local synthetic token, not a real pairing")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--mode", choices=("verified", "legacy"), required=True)
    args = parser.parse_args()
    token = args.token_file.read_text().strip()
    if len(token) < 32 or not token.isascii() or any(not 33 <= ord(char) <= 126 for char in token):
        parser.error("Use a fresh synthetic token of at least 32 printable ASCII characters")
    fixture = json.loads(FIXTURE.read_text())
    lanes = fixture["lanes"] if args.mode == "verified" else {"lanes": [
        {key: value for key, value in lane.items() if key != "transcript_scope"}
        for lane in fixture["lanes"]["lanes"]
    ]}
    counts = Counter()
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass  # Never log headers, body text or bearer values.

        def respond(self, status, body):
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            if self.path != "/v1/chat":
                return self.respond(404, {"error": "not a fixture route"})
            supplied = self.headers.get("Authorization", "").encode("utf-8")
            if not compare_digest(supplied, ("Bearer " + token).encode("ascii")):
                return self.respond(401, {"error": "unpaired fixture client"})
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 1 <= size <= 16 * 1024:
                    raise ValueError()
                body = json.loads(self.rfile.read(size))
                if not isinstance(body, dict):
                    raise ValueError()
            except (ValueError, UnicodeError):
                return self.respond(400, {"error": "invalid fixture request"})
            op = body.get("op")
            if op == "ping":
                return self.respond(200, {"ok": True})
            if op == "lanes":
                return self.respond(200, lanes)
            if op == "thread" and body.get("lane") == "instinct":
                contract = body.get("transcript_contract")
                cursor = body.get("after")
                if contract == CONTRACT and cursor is None and "before" not in body:
                    label = "negotiated" if args.mode == "verified" else "denied_proof"
                    with lock:
                        counts[label] += 1
                        print(json.dumps({"event": label, "count": counts[label]}), flush=True)
                    return self.respond(200, fixture["verified" if args.mode == "verified" else "legacy"])
                if contract is None and "before" not in body:
                    if cursor is None:
                        return self.respond(200, fixture["legacy"])
                    if cursor == fixture["legacy"]["next_after"]:
                        time.sleep(0.2)
                        return self.respond(200, {**fixture["legacy"], "items": [], "stale": False, "reset": False})
                return self.respond(400, {"error": "invalid fixture thread", "code": "thread_invalid"})
            if op == "send":
                with lock:
                    counts["send_attempt"] += 1
                    print(json.dumps({"event": "send_attempt", "count": counts["send_attempt"]}), flush=True)
                return self.respond(409, {"error": "fixture cannot send", "not_sent": True})
            return self.respond(400, {"error": "invalid operation"})

    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(args.cert, args.key)
    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        print(json.dumps({"event": "ready", "origin": f"https://127.0.0.1:{server.server_port}", "mode": args.mode}), flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 1 if counts["send_attempt"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
