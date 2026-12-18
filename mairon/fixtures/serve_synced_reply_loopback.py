#!/usr/bin/env python3
"""Offline native UI fixture. The real relay generated the captured fixture pages.

This listener is intentionally loopback-only and cannot send. It does not open
Messages or access a paired device, the user's accounts, or the network.
"""
import argparse
from collections import Counter
from copy import deepcopy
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
    parser.add_argument("--hold-old", choices=("clean", "stale", "reset"),
                        help="Allow a synthetic test to hold one after result while the binding rotates")
    parser.add_argument("--stale-burst", action="store_true", help="Replay one same-epoch stale page before a 130-row burst")
    args = parser.parse_args()
    if (args.hold_old or args.stale_burst) and args.mode != "verified":
        parser.error("race fixtures require verified mode")
    if args.hold_old and args.stale_burst:
        parser.error("select one race fixture")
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
    # A replacement newest offers a deliberately different cursor. A healthy
    # after stream may use its original cursor; a late old reset must not erase it.
    original_cursor = fixture["legacy"]["next_after"]
    replacement_cursor = "v3:1337:eeeeeeeeeeeeeeee"
    poison_cursor = "v3:2666:aaaaaaaaaaaaaaaa"
    rotated_lanes = deepcopy(fixture["rotated"]["lanes"]) if args.hold_old else None
    if rotated_lanes:
        # A display-only marker lets XCUITest wait until the new binding is visible in the app.
        rotated_lanes["lanes"][0]["name"] = "Messages (fixture rotated)"
    rotated_page = fixture["rotated"]["verified"] if args.hold_old else None
    race = {"armed": False, "held": False, "rotated": False, "released": False,
            "newest": 0, "verified": 0, "first_after_preserved": None}
    release = threading.Event()
    burst_state = {"armed": False, "stale": False, "newest": False,
                   "first_after_preserved": None, "rows_served": 0}
    burst_cursor_100 = "v3:106:bbbbbbbbbbbbbbbb"
    burst_cursor_end = "v3:136:cccccccccccccccc"
    sample = fixture["legacy"]["items"][-1]
    burst = [{**sample, "guid": f"fixture-burst-{index:03}", "text": f"Synthetic burst row {index}",
              "ts": sample["ts"] + index, "reply_to": None} for index in range(1, 131)]
    if args.stale_burst:
        quote = {**sample, "guid": "fixture-flat-quote", "text": "Flat quote fixture",
                 "ts": sample["ts"] + 500, "reply_to": {"guid": "fixture-child", "excerpt": "Synthetic linked child"}}
        for mode in ("legacy", "verified"):
            fixture[mode]["items"].append(quote)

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
            if self.path not in ("/v1/chat", "/fixture/timeline"):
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
            if self.path == "/fixture/timeline":
                if args.stale_burst:
                    with lock:
                        if op == "arm" and not burst_state["armed"]:
                            burst_state["armed"] = True
                        elif op != "status":
                            return self.respond(409, {"error": "invalid burst transition"})
                        return self.respond(200, {**burst_state, "send_attempts": counts["send_attempt"]})
                if not args.hold_old:
                    return self.respond(404, {"error": "race fixture disabled"})
                with lock:
                    if op == "arm" and not race["armed"]:
                        race["armed"] = True
                    elif op == "rotate" and race["held"]:
                        race["rotated"] = True
                    elif op == "release" and race["rotated"]:
                        race["released"] = True
                        release.set()
                    elif op != "status":
                        return self.respond(409, {"error": "invalid race fixture transition"})
                    return self.respond(200, dict(race))
            if op == "ping":
                return self.respond(200, {"ok": True})
            if op == "lanes":
                with lock:
                    advertised = rotated_lanes if race["rotated"] else lanes
                return self.respond(200, advertised)
            if op == "thread" and body.get("lane") == "instinct":
                contract = body.get("transcript_contract")
                cursor = body.get("after")
                if contract == CONTRACT and cursor is None and "before" not in body:
                    label = "negotiated" if args.mode == "verified" else "denied_proof"
                    with lock:
                        counts[label] += 1
                        print(json.dumps({"event": label, "count": counts[label]}), flush=True)
                        if race["rotated"]:
                            race["verified"] += int(race["released"] and race["newest"] > 0)
                            view = rotated_page
                        else:
                            view = fixture["verified" if args.mode == "verified" else "legacy"]
                    return self.respond(200, view)
                if contract is None and "before" not in body:
                    with lock:
                        if args.stale_burst and burst_state["armed"]:
                            legacy = fixture["legacy"]
                            if cursor == original_cursor and not burst_state["stale"]:
                                burst_state["stale"] = True
                                return self.respond(200, {**legacy, "items": [], "stale": True})
                            if burst_state["stale"]:
                                if cursor is None:
                                    burst_state["newest"] = True
                                    return self.respond(200, {**legacy, "items": burst[-100:], "next_after": burst_cursor_end})
                                if burst_state["newest"] and burst_state["first_after_preserved"] is None:
                                    burst_state["first_after_preserved"] = cursor == original_cursor
                                if cursor == original_cursor:
                                    burst_state["rows_served"] += 100
                                    return self.respond(200, {**legacy, "items": burst[:100], "next_after": burst_cursor_100, "has_more": True})
                                if cursor == burst_cursor_100:
                                    burst_state["rows_served"] += 30
                                    return self.respond(200, {**legacy, "items": burst[100:], "next_after": burst_cursor_end})
                        if cursor is None:
                            if race["rotated"]:
                                race["newest"] += 1
                                return self.respond(200, {**fixture["legacy"], "next_after": replacement_cursor})
                            return self.respond(200, fixture["legacy"])
                        held = race["armed"] and not race["held"] and cursor == original_cursor
                        if held:
                            race["held"] = True
                        elif race["rotated"] and race["newest"] and race["first_after_preserved"] is None:
                            race["first_after_preserved"] = cursor == original_cursor
                    if held:
                        if not release.wait(timeout=25):
                            return self.respond(503, {"error": "race fixture release timed out"})
                        bad = {**fixture["legacy"]["items"][-1], "guid": "fixture-late-old-binding",
                               "text": "Old binding row must stay out"}
                        return self.respond(200, {**fixture["legacy"], "items": [bad], "next_after": poison_cursor,
                                                  "stale": args.hold_old == "stale", "reset": args.hold_old == "reset"})
                    if cursor in (original_cursor, replacement_cursor, poison_cursor) or (args.stale_burst and cursor == burst_cursor_end):
                        time.sleep(0.2)
                        return self.respond(200, {**fixture["legacy"], "items": [], "next_after": cursor,
                                                  "stale": False, "reset": False})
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
