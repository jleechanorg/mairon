"""Synthetic standalone desktop acceptance. Does not touch external endpoints.

Build mairon/desktop first; then run with Python 3.12 + Playwright and Chrome:
  python mairon_synced_parent_acceptance.py --repo /path/to/mairon
The normal verified mode expects a real browser negotiation. The injected control
puts an otherwise genuine loopback response in the browser to isolate rendering.
"""
import argparse
import asyncio
import functools
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import sys
import threading

from playwright.async_api import async_playwright

CONTRACT = "scope-receipts-v1"
PARENT_TEXT = "Synthetic duplicated parent"
CHILD_TEXT = "Synthetic linked child after refresh"


def loopback_fixture(repo):
    sys.path.insert(0, str(repo / "tests"))
    from test_mairon_thread import Fixture
    from test_mairon_thread_provenance import ProviderFixture
    from mairon_thread_provenance import ProofScope, ProviderAssociation, ledger_digest

    parent_a = "00000000-0000-4000-8000-000000000001"
    parent_b = "00000000-0000-4000-8000-000000000002"
    child = "00000000-0000-4000-8000-000000000003"
    fixture = Fixture()
    fixture.setUp()
    try:
        provider = ProviderFixture()
        fixture.serve(thread_provenance_source=provider)
        messages = [(parent_a, PARENT_TEXT, "fixture-parent-a"),
                    (parent_b, PARENT_TEXT, "fixture-parent-b"),
                    (child, CHILD_TEXT, "fixture-child")]
        for logical, text, guid in messages:
            body = {"op": "send", "id": logical, "text": text}
            if logical == child:
                body["reply_to"] = {"lane": "instinct", "kind": "message_id", "id": parent_b}
            status, accepted = fixture.post(body)
            assert (status, accepted["message_id"]) == (200, logical)
            fixture.header_row(logical, text, guid=guid)
        legacy = fixture.thread()
        raw_scope = fixture.thread(transcript_contract=CONTRACT)["transcript_proof"]["scope"]
        scope = ProofScope(raw_scope["binding"], raw_scope["epoch"])
        ledger = json.loads((fixture.state / "chat-ledger.json").read_text())
        provider.events = [ProviderAssociation(scope, "out", logical, guid, "event-" + guid,
                                                ledger_digest(ledger["instinct:" + logical]))
                           for logical, _, guid in messages]
        verified = fixture.thread(transcript_contract=CONTRACT)
        assert verified["app_reply_links"]["edges"] == [
            {"child_id": child, "parent_id": parent_b, "parent_kind": "message_id"}
        ]
        receipts = verified["transcript_proof"]["same_row_receipts"]
        assert {(r["logical_id"], r["canonical_guid"]) for r in receipts} == {
            (logical, guid) for logical, _, guid in messages}
        assert "transcript_proof" not in legacy and legacy["app_reply_links"] == verified["app_reply_links"]
        assert all(row["reply_to"] is None for row in legacy["items"])
        assert fixture.runner.calls.count("send") == 3
        status, forbidden = fixture.post({"op": "thread", "transcript_contract": CONTRACT}, token="unpaired")
        assert status == 401 and "transcript_proof" not in forbidden
        _, lanes = fixture.post({"op": "lanes"})
        return legacy, verified, lanes
    finally:
        fixture.doCleanups()
        fixture.chat.db.close()


class QuietStatic(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


async def browser_case(browser, base, mode, fixture_pages, screenshot_dir):
    legacy, verified, lanes = fixture_pages
    requests = []
    browser_sends = []
    external = []
    errors = []
    served_verified = []
    withdrawn = False
    context = await browser.new_context(service_workers="block", viewport={"width": 1200, "height": 900})
    page = await context.new_page()
    page.set_default_timeout(6000)
    page.on("pageerror", lambda error: errors.append(str(error)))

    async def route(request):
        url = request.request.url
        if not url.startswith(base):
            external.append(url)
            await request.abort()
            return
        path = url.removeprefix(base).split("?", 1)[0]
        if path == "v1/cmux":
            await request.fulfill(json={"state": "unconfigured", "config_state": "unconfigured",
                                        "config_revision": 0, "observed_at": 100, "workspaces": []})
            return
        if path == "v1/work":
            await request.fulfill(json={"jobs": []})
            return
        if path != "v1/chat":
            await request.continue_()
            return
        body = request.request.post_data_json or {}
        op = body.get("op")
        if op == "lanes":
            await request.fulfill(json=lanes)
        elif op == "reviews":
            await request.fulfill(json={"cards": [], "history": [], "errors": []})
        elif op == "thread":
            requests.append(body.get("transcript_contract"))
            allowed = not withdrawn and (
                mode == "inject-verified" or (mode in ("negotiate", "revoked", "stale")
                                               and body.get("transcript_contract") == CONTRACT)
            )
            served_verified.append(allowed)
            if withdrawn and mode == "stale":
                await request.fulfill(status=503, json={"error": "chat unavailable"})
                return
            if "after" in body:
                await asyncio.sleep(0.2)
            try:
                await request.fulfill(json=verified if allowed else legacy)
            except Exception:
                if not page.is_closed():
                    raise
        elif op == "send":
            browser_sends.append(body)
            await request.fulfill(status=409, json={"error": "this fixture cannot send", "not_sent": True})
        else:
            await request.fulfill(status=400, json={"error": "unsupported fixture op"})

    await context.route("**/*", route)
    results = []
    try:
        async def render():
            await page.get_by_role("button", name="Chat", exact=True).click()
            a = page.locator('[data-guid="fixture-parent-a"]')
            b = page.locator('[data-guid="fixture-parent-b"]')
            child_row = page.locator('[data-guid="fixture-child"]')
            await a.wait_for()
            await b.wait_for()
            assert await a.get_by_text(PARENT_TEXT, exact=True).count() == 1
            assert await b.get_by_text(PARENT_TEXT, exact=True).count() == 1
            reply_b = b.get_by_role("button", name=re.compile(r"^Reply\b", re.I))
            if mode != "fallback":
                await reply_b.wait_for(state="visible")
                await reply_b.click()
            view = page.get_by_role("dialog")
            if mode != "fallback":
                await view.wait_for(state="visible")
            exact_parent = await view.locator('[data-guid="fixture-parent-b"]').count()
            wrong_parent = await view.locator('[data-guid="fixture-parent-a"]').count()
            nested = await view.locator('[data-guid="fixture-child"]').count()
            child_exists = await child_row.count()
            return {"exact_parent": exact_parent, "wrong_parent": wrong_parent,
                    "nested_child": nested, "top_level_child": child_exists - nested,
                    "reply_action": await reply_b.count()}

        await page.goto(base)
        results.append(await render())
        if mode in ("revoked", "stale"):
            draft = page.get_by_role("textbox", name="Thread draft")
            await draft.fill("Keep this unsent draft")
            withdrawn = True
            await page.get_by_role("status").get_by_text("The reply target is no longer verified.", exact=False).wait_for()
            assert await draft.input_value() == "Keep this unsent draft"
            assert await draft.evaluate("field => field.readOnly")
            assert await page.get_by_role("dialog").locator('[data-guid="fixture-child"]').count() == 0
            assert not browser_sends and not external and not errors, (browser_sends, external, errors)
            if screenshot_dir:
                await page.screenshot(path=screenshot_dir / (mode + ".png"))
            print(json.dumps({"case": mode, "pass": True, "draft_retained_read_only": True,
                              "associated_child_removed": True, "browser_send_calls": len(browser_sends)}), flush=True)
            return True
        if screenshot_dir:
            await page.screenshot(path=screenshot_dir / (mode + ".png"))
        await page.reload()
        results.append(await render())
        assert not browser_sends and not external and not errors, (browser_sends, external, errors)
        if mode == "fallback":
            passed = all(r["top_level_child"] == 1 and r["nested_child"] == 0
                         and r["reply_action"] == 0 for r in results)
        else:
            passed = any(served_verified) and all(
                r == {"exact_parent": 1, "wrong_parent": 0, "nested_child": 1,
                      "top_level_child": 0, "reply_action": 1} for r in results)
        print(json.dumps({"case": mode, "pass": passed, "verified_response_served": any(served_verified),
                          "requested_contracts": sorted({str(x) for x in requests}),
                          "browser_send_calls": len(browser_sends), "first_and_reopen": results}), flush=True)
        return passed
    finally:
        await context.close()


async def run(args):
    fixture_pages = loopback_fixture(args.repo)
    root = args.repo / "mairon/desktop/dist"
    assert (root / "index.html").is_file(), "Build desktop before running"
    with ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(QuietStatic, directory=str(root))) as http:
        serving = threading.Thread(target=http.serve_forever, daemon=True)
        serving.start()
        url = f"http://127.0.0.1:{http.server_port}/"
        results = []
        try:
            async with async_playwright() as tooling:
                browser = await tooling.chromium.launch(channel="chrome", headless=True)
                try:
                    for mode in ("fallback", "negotiate", "inject-verified", "revoked", "stale"):
                        results.append(await browser_case(browser, url, mode, fixture_pages, args.screenshot_dir))
                finally:
                    await browser.close()
        finally:
            http.shutdown()
            serving.join(2)
    return 0 if all(results) else 1


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--repo", type=Path, required=True)
    p.add_argument("--screenshot-dir", type=Path)
    raise SystemExit(asyncio.run(run(p.parse_args())))
