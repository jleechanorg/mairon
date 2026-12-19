"""Synthetic same-view overlap: an earlier reply must not discard a new send receipt."""
import argparse
import asyncio
from contextlib import contextmanager
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

from playwright.async_api import async_playwright

REVISION = "synthetic-paired-revision"
PENDING_KEY = "mairon.desktop.app-history.pending.v1"


@contextmanager
def static_site(directory):
    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *_):
            pass

    listener = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=directory))
    thread = Thread(target=listener.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{listener.server_port}/"
    finally:
        listener.shutdown()
        listener.server_close()
        thread.join()


async def exercise(browser, site, failed, evidence):
    context = await browser.new_context(service_workers="block", viewport={"width": 890, "height": 760})
    page = await context.new_page()
    page.set_default_timeout(6000)
    first_started, second_started, first_replied, second_finished = (asyncio.Event() for _ in range(4))
    sends, entries = [], []
    earlier = "Earlier accepted fixture draft"
    later = "Newer fixture draft"
    answer = "Earlier fixture reply arrived during the second send"

    def entry(request, sequence):
        return {"id": request["id"], "accepted_at": sequence, "parent_id": None,
                "parent_kind": None, "state": "accepted", "text": request["text"], "answer": None}

    async def fixture(route):
        body = route.request.post_data_json or {} if route.request.method == "POST" else {}
        operation = body.get("op")
        if operation == "lanes":
            result = {"lanes": [{"id": "instinct", "name": "Instinct", "kind": "imessage",
                                "online": True, "app_history": True, "revision": REVISION}]}
        elif operation == "app_history":
            result = {"revision": REVISION, "snapshot": "fixture", "entries": entries, "next": None}
        elif operation == "app_send":
            sends.append(body)
            result = {"id": body["id"], "lane": "instinct", "revision": REVISION, "state": "pending"}
            assert body["revision"] == REVISION
            if len(sends) == 1:
                assert body["text"] == earlier
                entries.append(entry(body, 1))
            else:
                assert len(sends) == 2 and body["text"] == later
                second_started.set()
                await second_finished.wait()
                if failed:
                    result.update(state="failed", delivery_failure={"kind": "chat_target", "exit": 7})
                else:
                    entries.append(entry(body, 2))
        elif operation == "status":
            if body["id"] == sends[0]["id"]:
                assert body["wait_ms"] == 6000
                first_started.set()
                await first_replied.wait()
                entries[0]["answer"] = answer
                result = {"id": body["id"], "lane": "instinct", "revision": REVISION, "state": "replied"}
            else:
                assert not failed and body["id"] == sends[1]["id"] and body["wait_ms"] == 6000
                result = {"id": body["id"], "lane": "instinct", "revision": REVISION, "state": "replied"}
        else:
            result = {}
        await route.fulfill(json=result)

    await page.route("**/v1/**", fixture)
    try:
        await page.goto(site)
        await page.get_by_role("button", name="Chat", exact=True).click()
        await page.get_by_role("button", name="Mairon", exact=True).click()
        await page.get_by_text("No saved Mairon messages yet.", exact=True).wait_for()
        draft = page.get_by_role("textbox", name="Write in Mairon")
        submit = page.get_by_role("button", name="Send in Mairon")
        await draft.fill(earlier)
        await submit.click()
        await asyncio.wait_for(first_started.wait(), 6)
        await page.get_by_test_id("app-history-turn").filter(has_text=earlier).wait_for()
        await draft.fill(later)
        await submit.click()
        await asyncio.wait_for(second_started.wait(), 6)
        assert await page.evaluate("key => JSON.parse(localStorage.getItem(key)).id", PENDING_KEY) == sends[1]["id"]
        async with page.expect_request_finished(lambda req: req.url.endswith("/v1/chat") and
                (req.post_data_json or {}).get("id") == sends[0]["id"] and
                (req.post_data_json or {}).get("op") == "status"):
            first_replied.set()
        # Finish the already-delivered status promise and browser rendering
        # while the second send's HTTP response is still held by the fixture.
        await page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
        assert not second_finished.is_set()
        second_finished.set()
        await page.get_by_test_id("app-history-turn").filter(has_text=answer).wait_for()
        if failed:
            await page.get_by_text("Not sent. Messages could not find the configured conversation. Exit 7.", exact=True).wait_for()
            assert await draft.input_value() == later
            assert await submit.is_enabled()
        else:
            await page.get_by_test_id("app-history-turn").filter(has_text=later).wait_for()
            assert await draft.input_value() == ""
        assert await page.evaluate("key => localStorage.getItem(key)", PENDING_KEY) is None
        assert len(sends) == 2 and sends[0]["id"] != sends[1]["id"]
        if evidence:
            await page.screenshot(path=evidence / ("definite-failure.png" if failed else "accepted.png"))
        print(f"Earlier reply during later send: {'definite failure kept draft' if failed else 'acceptance cleared draft'}; two distinct sends and no held ID")
    finally:
        first_replied.set()
        second_finished.set()
        await context.close()


async def main(args):
    with static_site(args.dist) as site:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(channel="chrome", headless=True, args=["--disable-gpu"])
            try:
                for failed in ((False, True) if args.outcome == "both" else (args.outcome == "failed",)):
                    await exercise(browser, site, failed, args.evidence)
            finally:
                await browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--dist", type=Path, default=Path(__file__).resolve().parents[1] / "dist")
    parser.add_argument("--evidence", type=Path)
    parser.add_argument("--outcome", choices=("both", "accepted", "failed"), default="both")
    arguments = parser.parse_args()
    if arguments.evidence:
        arguments.evidence.mkdir(parents=True, exist_ok=True)
    asyncio.run(main(arguments))
