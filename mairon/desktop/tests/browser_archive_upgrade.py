"""Exercise an old desktop cache against synthetic archive and active receipts."""
import asyncio
import json
import os
from urllib.parse import urlsplit

from playwright.async_api import async_playwright, expect


async def main():
    base = os.environ.get("MAIRON_TEST_BASE", "http://127.0.0.1:18799/")
    origin = urlsplit(base).netloc
    assert urlsplit(base).hostname in {"localhost", "127.0.0.1", "::1"}
    lane, revision = "fixture-dot", "fixture-r2"
    ids = dict(active="79e65ce5-ecb9-4e61-a467-2b8dcc611f01",
               unavailable="79e65ce5-ecb9-4e61-a467-2b8dcc611f02",
               archived="79e65ce5-ecb9-4e61-a467-2b8dcc611f03",
               queued="79e65ce5-ecb9-4e61-a467-2b8dcc611f04")
    labels = {ids[k]: f"Old draft {k}" for k in ("active", "unavailable", "archived")}
    first_status, release_archive = asyncio.Event(), asyncio.Event()
    requests, page_errors = [], []
    quote = {"lane": lane, "kind": "reply_id", "id": "stale-reply-archived",
             "text": "Old quote", "revision": revision}
    turns = [
        {"id": ids[k], "lane": lane, "state": "replied", "text": labels[ids[k]],
         "reply": f"Old saved {k}", "messageId": f"stale-msg-{k}", "replyId": f"stale-reply-{k}",
         "media": [{"id": f"stale-media-{k}", "kind": "image"}], "createdAt": 10 + i}
        for i, k in enumerate(("active", "unavailable", "archived"))
    ]
    turns.append({"id": ids["queued"], "lane": lane, "state": "queued", "text": "Do not send this saved reply",
                  "replyTo": {k: quote[k] for k in ("lane", "kind", "id")}, "replyRevision": revision,
                  "replyText": "Old quote", "createdAt": 20})
    composer = {"drafts": {lane: {"text": "Keep this unsent draft", "replyTo": quote}},
                "quotes": {lane: quote}}

    async def route(route):
        request = route.request
        url = urlsplit(request.url)
        if url.netloc != origin or url.scheme != urlsplit(base).scheme:
            return await route.abort()
        if not url.path.startswith("/v1/"):
            return await route.continue_()
        body = request.post_data_json or {}
        op = body.get("op")
        requests.append((url.path, body))
        if url.path == "/v1/cmux":
            return await route.fulfill(json={"config_state": "unconfigured", "state": "unconfigured", "workspaces": []})
        if url.path == "/v1/work":
            return await route.fulfill(json={"jobs": []})
        if op == "reviews":
            return await route.fulfill(json={"cards": [], "history": [], "errors": []})
        if op == "thread":
            return await route.fulfill(status=400, json={"error": "not implemented in this fixture"})
        if op == "lanes":
            return await route.fulfill(json={"lanes": [
                {"id": "instinct", "name": "Instinct", "kind": "imessage", "online": True},
                {"id": lane, "name": "Fixture Dot", "kind": "https", "online": True, "revision": revision,
                 "attachments": True, "threaded_replies": True},
            ]})
        if op == "status":
            row_id = body["id"]
            assert set(body) == {"op", "lane", "id", "revision"}, body
            assert body["revision"] == revision and body["lane"] == lane and row_id in labels, body
            core = {"id": row_id, "lane": lane, "text": labels[row_id], "state": "replied", "media": []}
            if row_id == ids["archived"]:
                first_status.set()
                await release_archive.wait()
                return await route.fulfill(json={**core, "reply": "Archived verified reply", "verification": "archived"})
            if row_id == ids["active"]:
                return await route.fulfill(json={**core, "reply": "Fresh active reply", "reply_id": "authoritative-reply"})
            return await route.fulfill(status=409, json={"error": "Cannot verify this saved reply"})
        return await route.fulfill(status=400, json={"error": "Unexpected action"})

    async with async_playwright() as playwright:
        executable = os.environ.get("MAIRON_TEST_CHROMIUM", "/usr/bin/google-chrome")
        browser = await playwright.chromium.launch(executable_path=executable, args=["--disable-gpu", "--no-sandbox"])
        try:
            page = await browser.new_page(service_workers="block", viewport={"width": 1150, "height": 800})
            page.set_default_timeout(7000)
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            await page.route("**/*", route)
            await page.add_init_script(f'''(() => {{
                if (localStorage.getItem("fixture-external-upgrade")) return;
                localStorage.setItem("fixture-external-upgrade", "1");
                localStorage.setItem("mairon.desktop.chat.v1", JSON.stringify({json.dumps({lane: turns})}));
                localStorage.setItem("mairon.desktop.composer.v1", JSON.stringify({json.dumps(composer)}));
            }})();''')
            await page.goto(base)
            await page.get_by_role("button", name="Chat", exact=True).click()
            await page.get_by_role("tab", name="Fixture Dot").click()
            await asyncio.wait_for(first_status.wait(), timeout=6)
            await expect(page.get_by_text("Old saved archived", exact=True)).to_be_visible()
            await expect(page.locator(".chat-exchange .chat-reply, .chat-quote")).to_have_count(0)
            await expect(page.locator("textarea.chat-composer__input")).to_have_value("Keep this unsent draft")
            assert not any(x.get("op") in {"media", "send"} for _, x in requests), requests
            release_archive.set()
            await expect(page.get_by_text("Archived verified reply", exact=True)).to_be_visible()
            await expect(page.get_by_text("Fresh active reply", exact=True)).to_be_visible()
            await expect(page.get_by_text("Saved reply. Reply targets and attachments are not verified.", exact=True)).to_have_count(1)
            await expect(page.locator(".chat-exchange .chat-reply")).to_have_count(1)
            await expect(page.get_by_text("The saved reply target is unavailable. Nothing was sent.", exact=True)).to_be_visible()
            await page.wait_for_function("""({lane, ids}) => {
                const rows = JSON.parse(localStorage.getItem('mairon.desktop.chat.v1'))[lane];
                const archived = rows.find(row => row.id === ids.archived);
                const active = rows.find(row => row.id === ids.active);
                return archived.archived && !archived.messageId && !archived.replyId && !archived.media &&
                    active.externalHistory === 'verified' && active.replyId === 'authoritative-reply' &&
                    !active.messageId && active.media.length === 0;
            }""", arg={"lane": lane, "ids": ids})
            screenshot = os.environ.get("MAIRON_ARCHIVE_UPGRADE_SCREENSHOT")
            if screenshot:
                await page.screenshot(path=screenshot)
            await page.reload()
            await page.get_by_role("button", name="Chat", exact=True).click()
            await page.get_by_role("tab", name="Fixture Dot").click()
            await expect(page.get_by_text("Archived verified reply", exact=True)).to_be_visible()
            await expect(page.get_by_text("Fresh active reply", exact=True)).to_be_visible()
            await page.wait_for_timeout(1400)
            assert [x["id"] for _, x in requests if x.get("op") == "status"] == [ids[k] for k in ("archived", "unavailable", "active")], requests
            assert not any(x.get("op") in {"media", "send"} for _, x in requests), requests
            assert not page_errors, page_errors
            print("Archive upgrade PASS: no stale media/Reply/send; active receipt restores only fresh targets; draft retained; archived/failure persist without repeat polls")
        finally:
            release_archive.set()
            await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
