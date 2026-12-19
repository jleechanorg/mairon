#!/usr/bin/env python3
"""Desktop regression: an early Instinct bootstrap must not consume a queued reply.

Build the exact desktop bundle (`npm ci && npm run build`), then pass its `dist`
path. The browser profile and loopback data are disposable. No send leaves the fixture.
"""
import argparse
import asyncio
import functools
import http.server
import json
from pathlib import Path
import threading
import urllib.parse

from playwright.async_api import async_playwright


class StaticFixture(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        self.send_error(405)


async def check(root, browser_path):
    revision = "a" * 64
    uid = "dd4bd4e8-79cf-4916-8329-78b6e2fdda11"
    quote = {"lane": "instinct", "kind": "reply_id", "id": "synthetic-parent:reply"}
    turn = {"id": uid, "lane": "instinct", "text": "queued reply check", "state": "queued",
            "revision": revision, "createdAt": 1797672675122, "replyTo": quote,
            "replyRevision": revision, "replyText": "synthetic parent text"}
    local_key = "mairon.desktop.chat.v1"
    base = {"id": "instinct", "name": "Instinct", "kind": "imessage", "revision": revision,
            "online": True, "attachments": False}
    queued_plain = {"id": "67b1311a-e15e-41ec-a587-50ea7cf4ba22", "lane": "instinct",
                    "text": "plain queued control", "state": "queued", "revision": revision,
                    "createdAt": 1797672675121}
    release = asyncio.Event()
    seen = []
    requests = []
    async with async_playwright() as p:
        browser = await p.chromium.launch(executable_path=browser_path, headless=True,
                                          args=["--disable-sync", "--disable-background-networking", "--disable-extensions"])
        context = await browser.new_context(service_workers="block")
        await context.add_init_script(f"localStorage.setItem({json.dumps(local_key)},"
                                      f"{json.dumps(json.dumps({'instinct': [queued_plain, turn]}))});")
        page = await context.new_page()

        async def route(rt):
            req = rt.request
            if not req.url.startswith(root + "/"):
                return await rt.abort()
            path = urllib.parse.urlsplit(req.url).path
            if req.method in ("GET", "HEAD"):
                return await (rt.continue_() if path == "/" or path.startswith(("/assets/", "/icons/"))
                              or path in ("/portrait.png", "/favicon.ico") else rt.fulfill(json={}))
            if req.method != "POST" or path != "/v1/chat":
                return await rt.abort()
            body = req.post_data_json
            if body == {"op": "lanes", "scope": "instinct"}:
                requests.append("scope")
                return await rt.fulfill(json={"scope": "instinct", "lanes": [{**base, "threaded_replies": True}]})
            if body == {"op": "lanes"}:
                requests.append("full")
                await release.wait()
                return await rt.fulfill(json={"lanes": [{**base, "threaded_replies": True}]})
            if body.get("op") in ("send", "app_send"):
                seen.append(body)
                return await rt.fulfill(json={"id": uid, "lane": "instinct", "text": turn["text"], "state": "pending"})
            if body.get("op") == "status" and body.get("id") == uid:
                return await rt.fulfill(json={"id": uid, "lane": "instinct", "text": turn["text"], "state": "pending"})
            if body.get("op") == "thread":
                return await rt.fulfill(status=400, json={"error": "invalid operation"})
            return await rt.abort()

        await context.route("**/*", route)
        try:
            await page.goto(root, wait_until="domcontentloaded", timeout=12000)
            await page.locator(".chat-lane").get_by_text("Available", exact=True).wait_for(timeout=10000)
            reply_box = page.locator(".chat-exchange").filter(has=page.get_by_text(turn["text"], exact=True))
            button = reply_box.get_by_role("button", name="Send now", exact=True)
            await reply_box.get_by_text("Queued", exact=True).wait_for(timeout=6000)
            assert sorted(requests) == ["full", "scope"]
            plain = page.locator(".chat-exchange").filter(has=page.get_by_text(queued_plain["text"], exact=True))
            assert await plain.get_by_role("button", name="Send now", exact=True).is_enabled()
            if await button.is_visible() and await button.is_enabled():
                await button.click()
                await reply_box.get_by_text("Not sent", exact=True).wait_for(timeout=3000)
                raise AssertionError("Partial discovery offered a reply send and converted the queued reply to Not sent")
            assert not seen and await reply_box.get_by_text(turn["replyText"], exact=True).is_visible()
            cached = await page.evaluate(f"JSON.parse(localStorage.getItem({json.dumps(local_key)})).instinct")
            assert next(row for row in cached if row["id"] == uid) == turn
            release.set()
            await button.wait_for(timeout=8000)
            assert await reply_box.get_by_text("Queued", exact=True).is_visible()
            await button.click()
            await reply_box.get_by_text("Accepted · awaiting reply", exact=True).wait_for(timeout=8000)
            assert len(seen) == 1 and seen[0] == {"op": "send", "id": uid, "text": turn["text"],
                                                  "lane": "instinct", "revision": revision, "reply_to": quote}
            print("Queued reply retained after scoped-first startup; same full revision allowed one synthetic dispatch.", flush=True)
        finally:
            release.set()
            await browser.close()


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--dist", type=Path, required=True)
    args.add_argument("--browser")
    a = args.parse_args()
    assert (a.dist / "index.html").is_file()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(StaticFixture, directory=str(a.dist)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        asyncio.run(check("http://127.0.0.1:" + str(server.server_port), a.browser))
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
