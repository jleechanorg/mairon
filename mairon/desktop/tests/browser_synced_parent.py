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

from playwright.async_api import async_playwright, expect

CONTRACT = "scope-receipts-v1"
PARENT_TEXT = "Synthetic duplicated parent"
CHILD_TEXT = "Synthetic linked child after refresh"
GRANDCHILD_TEXT = "Synthetic nested descendant"


def loopback_fixture(repo, nested=False, incoming=False, rotated_capture=None):
    sys.path.insert(0, str(repo / "tests"))
    from test_mairon_thread import Fixture
    from test_mairon_thread_provenance import ProviderFixture
    from mairon_thread_provenance import ProofScope, ProviderAssociation, ledger_digest

    parent_a = "00000000-0000-4000-8000-000000000001"
    parent_b = "00000000-0000-4000-8000-000000000002"
    child = "00000000-0000-4000-8000-000000000003"
    grandchild = "00000000-0000-4000-8000-000000000004"
    fixture = Fixture()
    fixture.setUp()
    try:
        provider = ProviderFixture()
        fixture.serve(thread_provenance_source=provider)
        messages = [(parent_a, PARENT_TEXT, "fixture-parent-a"),
                    (parent_b, PARENT_TEXT, "fixture-parent-b"),
                    (child, CHILD_TEXT, "fixture-child")]
        if nested:
            messages.append((grandchild, GRANDCHILD_TEXT, "fixture-grandchild"))
        chain = {child: (parent_b, "reply_id" if incoming else "message_id"),
                 **({grandchild: (child, "message_id")} if nested else {})}
        answers = []
        for logical, text, guid in messages:
            body = {"op": "send", "id": logical, "text": text}
            if target := chain.get(logical):
                parent, kind = target
                body["reply_to"] = {"lane": "instinct", "kind": kind,
                                    "id": parent + ":reply" if kind == "reply_id" else parent}
            status, accepted = fixture.post(body)
            assert (status, accepted["message_id"]) == (200, logical)
            fixture.header_row(logical, text, guid=guid)
            if incoming and logical in (parent_a, parent_b):
                incoming_guid = "fixture-answer-" + guid[-1]
                answer_text = "Synthetic duplicated answer"
                fixture.chat.msg(f"MAIRON {logical} | {answer_text}", guid=incoming_guid)
                cache = fixture.state / "chat-ledger.json"
                served_ledger = json.loads(cache.read_text())
                served_ledger["instinct:" + logical].update(state="replied", reply=answer_text)
                cache.write_text(json.dumps(served_ledger))
                answers.append((logical, incoming_guid))
        if incoming:
            fixture.chat.msg("Synthetic duplicated answer", guid="fixture-generic-incoming")
        legacy = fixture.thread()
        raw_scope = fixture.thread(transcript_contract=CONTRACT)["transcript_proof"]["scope"]
        scope = ProofScope(raw_scope["binding"], raw_scope["epoch"])
        ledger = json.loads((fixture.state / "chat-ledger.json").read_text())
        provider.events = [ProviderAssociation(scope, "out", logical, guid, "event-" + guid,
                                                ledger_digest(ledger["instinct:" + logical]))
                           for logical, _, guid in messages] + [
            ProviderAssociation(scope, "in", logical, guid, "event-" + guid) for logical, guid in answers
        ]
        verified = fixture.thread(transcript_contract=CONTRACT)
        assert { (e["child_id"], e["parent_id"], e["parent_kind"])
                 for e in verified["app_reply_links"]["edges"] } == {
            (child_id, parent_id, kind) for child_id, (parent_id, kind) in chain.items()
        }
        receipts = verified["transcript_proof"]["same_row_receipts"]
        assert {(r["logical_id"], r["canonical_guid"], r["direction"]) for r in receipts} == ({
            (logical, guid, "out") for logical, _, guid in messages} | {
            (logical, guid, "in") for logical, guid in answers})
        for logical, guid in answers:
            row = next(r for r in verified["items"] if r["guid"] == guid)
            assert row["origin"] == "external" and not row["from_me"]
            assert row["turn"] == {"id": None, "answers": logical, "state": "replied"}
        assert "transcript_proof" not in legacy and legacy["app_reply_links"] == verified["app_reply_links"]
        assert all(row["reply_to"] is None for row in legacy["items"])
        assert fixture.runner.calls.count("send") == len(messages)
        status, forbidden = fixture.post({"op": "thread", "transcript_contract": CONTRACT}, token="unpaired")
        assert status == 401 and "transcript_proof" not in forbidden
        _, lanes = fixture.post({"op": "lanes"})
        if rotated_capture is not None:
            assert incoming
            from dataclasses import replace
            provider.verified_account = "synthetic-rotated-account"
            _, rotated_lanes = fixture.post({"op": "lanes"})
            old = lanes["lanes"][0]["transcript_scope"]
            new = rotated_lanes["lanes"][0]["transcript_scope"]
            assert old["revision"] == new["revision"] and old["epoch"] == new["epoch"]
            assert old["provenanceBinding"] != new["provenanceBinding"]
            new_scope = ProofScope(new["provenanceBinding"], new["epoch"])
            provider.events = [replace(event, scope=new_scope) for event in provider.events]
            rotated_page = fixture.thread(transcript_contract=CONTRACT)
            rotated_proof = rotated_page["transcript_proof"]
            assert rotated_proof["scope"]["binding"] == new["provenanceBinding"]
            assert {(r["logical_id"], r["canonical_guid"], r["direction"]) for r in rotated_proof["same_row_receipts"]} == {
                (r["logical_id"], r["canonical_guid"], r["direction"]) for r in receipts}
            assert {r["receipt"] for r in receipts}.isdisjoint(r["receipt"] for r in rotated_proof["same_row_receipts"])
            rotated_capture.update({"lanes": rotated_lanes, "verified": rotated_page})
        return legacy, verified, lanes
    finally:
        fixture.doCleanups()
        fixture.chat.db.close()


class QuietStatic(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


async def browser_case(browser, base, mode, fixture_pages, screenshot_dir):
    legacy, verified, lanes = fixture_pages
    if mode == "quote-jump":
        quote_row = {**legacy["items"][-1], "guid": "fixture-flat-quote", "text": "Flat quote fixture",
                     "ts": legacy["items"][-1]["ts"] + 500, "origin": "external", "turn": None,
                     "reply_to": {"guid": "fixture-grandchild", "excerpt": "Synthetic grandchild"}}
        legacy, verified = ({**view, "items": [*view["items"], quote_row]} for view in (legacy, verified))
    requests = []
    browser_sends = []
    browser_decisions = []
    review_media = []
    review_reads = []
    review_drawer_phase = "ready"
    drawer_card = {"repository": "example/repo", "number": 7, "head": "a" * 40,
                   "workflow": "review", "title": "Original review revision", "url": "https://github.com/example/repo/pull/7",
                   "decisions": True, "needsDecision": True, "decision": " ",
                   "evidence": ["Synthetic old receipt"],
                   "media": [{"lane": "instinct", "turnID": "synthetic-review-turn",
                              "attachments": [{"kind": "image", "id": "old-proof", "label": "Synthetic old proof"}]}]}
    held_drawer = asyncio.Event()
    release_drawer_old = asyncio.Event()
    old_drawer_sent = asyncio.Event()
    fresh_drawer = asyncio.Event()
    release_drawer_new = asyncio.Event()
    if mode == "review-drawer-resume":
        drawer_card["decision"] = None
    external = []
    errors = []
    served_verified = []
    withdrawn = False
    lane_reads = 0
    refresh_started = asyncio.Event()
    release_refresh = asyncio.Event()
    burst_released = False
    stale_burst_issued = False
    burst_recovery = []
    burst = [{**legacy["items"][-1], "guid": f"fixture-burst-{i:03}",
              "text": f"Synthetic burst row {i}", "ts": legacy["items"][-1]["ts"] + i,
              "turn": None, "origin": "external"} for i in range(1, 131)]
    context = await browser.new_context(service_workers="block", viewport={"width": 1200, "height": 900})
    page = await context.new_page()
    page.set_default_timeout(6000)
    page.on("pageerror", lambda error: errors.append(str(error)))

    timeline_fault = asyncio.Event()
    first_bad_cursor = asyncio.Event()
    held_proof = asyncio.Event()
    release_old_proof = asyncio.Event()
    allow_fresh_timeline = asyncio.Event()
    allow_fresh_proof = asyncio.Event()
    accepted_fresh_timeline = asyncio.Event()
    recovery_modes = []
    visibility_phase = "initial"
    old_timeline_held = asyncio.Event()
    old_proof_held = asyncio.Event()
    fresh_visibility_read = asyncio.Event()
    release_visibility_old = asyncio.Event()
    release_visibility_new = asyncio.Event()
    visibility_reads = []
    if mode == "review-visibility":
        # Inject only typed synthetic review facts into the genuine loopback
        # transcript/proof; this tests browser lifecycle, not relay production.
        scope = next(lane["transcript_scope"] for lane in lanes["lanes"] if lane.get("transcript_scope"))
        identity = {"repository": "example/repo", "number": 7, "head": "a" * 40, "workflow": "review"}
        def with_review(title, verdict):
            return {**verified, "review_links": {
                "scope": {**scope, "contract": CONTRACT}, "complete": True,
                "links": [{"row_guid": "fixture-generic-incoming", **identity}],
                "cards": [{**identity, "title": title, "url": "https://github.com/example/repo/pull/7",
                           "decisions": False, "needsDecision": False, "verdict": verdict, "evidence": []}],
            }}
        old_visibility_page = with_review("Old review fixture", "APPROVED")
        new_visibility_page = with_review("Fresh review fixture", "WITHHELD")

    async def route(request):
        nonlocal lane_reads, stale_burst_issued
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
            lane_reads += 1
            response_lanes = lanes
            if mode == "scope-rotation" and lane_reads >= 2:
                response_lanes = {**lanes, "lanes": [
                    {**lane, "transcript_scope": {**lane["transcript_scope"], "pairingGeneration": "f" * 64,
                                                   "provenanceBinding": "e" * 64}}
                    if lane.get("transcript_scope") else lane for lane in lanes["lanes"]
                ]}
            await request.fulfill(json=response_lanes)
            if lane_reads == 2:
                refresh_started.set()
        elif op == "reviews":
            if mode in ("review-drawer", "review-drawer-resume"):
                phase = review_drawer_phase
                review_reads.append(phase)
                if phase == "hold-old":
                    held_drawer.set()
                    await release_drawer_old.wait()
                if phase == "resume-failure":
                    fresh_drawer.set()
                    await release_drawer_new.wait()
                if phase in ("stale", "resume-failure"):
                    await request.fulfill(status=503, json={"error": "synthetic review refresh unavailable"})
                else:
                    cards = [drawer_card]
                    if phase == "replaced":
                        cards = [{**drawer_card, "head": "b" * 40, "title": "Replacement review revision",
                                  "evidence": ["Synthetic replacement receipt"], "media": []}]
                    await request.fulfill(json={"cards": cards, "history": [], "errors": []})
                    if phase == "hold-old":
                        old_drawer_sent.set()
            else:
                await request.fulfill(json={"cards": [], "history": [], "errors": []})
        elif op == "media" and mode in ("review-drawer", "review-drawer-resume"):
            review_media.append(body)
            await request.fulfill(status=503, json={"error": "synthetic media unavailable"})
        elif op == "decide":
            browser_decisions.append(body)
            await request.fulfill(status=409, json={"error": "this fixture cannot decide"})
        elif op == "thread":
            requests.append(body.get("transcript_contract"))
            if mode == "review-visibility":
                read_phase = visibility_phase
                read_mode = "after" if "after" in body else "newest"
                visibility_reads.append((read_phase, read_mode))
                if body.get("transcript_contract") != CONTRACT:
                    await request.fulfill(json=legacy)
                    return
                if read_phase == "hold-old":
                    (old_timeline_held if read_mode == "after" else old_proof_held).set()
                    await release_visibility_old.wait()
                elif read_phase == "resuming":
                    fresh_visibility_read.set()
                    await release_visibility_new.wait()
                try:
                    if read_mode == "after":
                        await asyncio.sleep(0.2)
                    await request.fulfill(json=new_visibility_page if read_phase == "resuming" else old_visibility_page)
                except Exception:
                    if read_phase not in ("hold-old", "resuming") and not page.is_closed():
                        raise
                return
            allowed = not withdrawn and (
                mode == "inject-verified" or (mode in ("negotiate", "revoked", "stale", "nested", "quote-jump", "same-scope-refresh", "scope-rotation", "burst", "stale-burst", "cursor-stale", "cursor-reset", "incoming")
                                               and body.get("transcript_contract") == CONTRACT)
            )
            served_verified.append(allowed)
            if mode in ("cursor-stale", "cursor-reset") and timeline_fault.is_set():
                if body.get("transcript_contract") == CONTRACT:
                    if not held_proof.is_set():
                        held_proof.set()
                        await release_old_proof.wait()
                    else:
                        await allow_fresh_proof.wait()
                    try:
                        await request.fulfill(json=verified)
                    except Exception:
                        pass  # A denied generation's request can be aborted.
                    return
                if not first_bad_cursor.is_set() and "after" in body:
                    await held_proof.wait()
                    await request.fulfill(json={**legacy, "stale": mode == "cursor-stale", "reset": mode == "cursor-reset",
                        "next_after": "invalidated-cursor", "items": [{**legacy["items"][-1], "text": "FAULT PAGE MUST STAY OUT"}]})
                    first_bad_cursor.set()
                    return
                await allow_fresh_timeline.wait()
                recovery_modes.append("after" if "after" in body else "newest")
                await asyncio.sleep(0.15)
                await request.fulfill(json=legacy)
                accepted_fresh_timeline.set()
                return
            if withdrawn and mode == "stale":
                await request.fulfill(status=503, json={"error": "chat unavailable"})
                return
            if mode in ("burst", "stale-burst") and burst_released:
                if body.get("transcript_contract") == CONTRACT:
                    await request.fulfill(json=verified)
                    return
                cursor = body.get("after")
                if mode == "stale-burst" and not stale_burst_issued and cursor == legacy["next_after"]:
                    stale_burst_issued = True
                    await request.fulfill(json={**legacy, "stale": True, "items": []})
                    return
                if stale_burst_issued:
                    burst_recovery.append("newest" if cursor is None else cursor)
                # Real newest is bounded at 100; only a chain of after reads can
                # fetch the entire previously unseen interior range.
                if cursor == legacy["next_after"]:
                    rows, next_after = burst[:100], "fixture-burst-cursor-100"
                elif cursor == "fixture-burst-cursor-100":
                    rows, next_after = burst[100:], "fixture-burst-cursor-130"
                elif cursor == "fixture-burst-cursor-130":
                    rows, next_after = [], cursor
                else:
                    rows, next_after = burst[-100:], "fixture-burst-cursor-130"
                await asyncio.sleep(0.15)
                await request.fulfill(json={**legacy, "items": rows, "next_after": next_after})
                return
            if mode == "same-scope-refresh" and refresh_started.is_set():
                await release_refresh.wait()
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
        async def render(trigger="visible"):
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
                if trigger == "visible":
                    await reply_b.click()
                else:
                    if trigger == "keyboard":
                        await reply_b.focus()
                        await reply_b.press("Shift+F10")
                        menu = page.get_by_role("menu", name="Message actions")
                        await menu.wait_for(state="visible")
                        await menu.get_by_role("menuitem", name="Reply").press("Escape")
                        await menu.wait_for(state="hidden")
                        assert await reply_b.evaluate("button => button === document.activeElement")
                        await reply_b.press("Shift+F10")
                    else:
                        await b.click(button="right")
                    menu = page.get_by_role("menu", name="Message actions")
                    await menu.wait_for(state="visible")
                    await menu.get_by_role("menuitem", name="Reply", exact=True).click()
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

        if mode in ("review-visibility", "review-drawer-resume"):
            # Headless Chromium's tab remains foreground: synthetic visibility
            # transitions deterministically exercise the real DOM event handlers.
            await page.add_init_script("""
                window.testVisibility = false;
                Object.defineProperty(document, 'hidden', {configurable: true, get: () => window.testVisibility});
                Object.defineProperty(document, 'visibilityState', {configurable: true,
                    get: () => window.testVisibility ? 'hidden' : 'visible'});
                window.setTestVisibility = hidden => {
                    window.testVisibility = hidden;
                    document.dispatchEvent(new Event('visibilitychange'));
                };
            """)
        if mode in ("review-drawer", "review-drawer-resume"):
            await page.clock.install()
        await page.goto(base)
        if mode == "review-drawer-resume":
            await page.get_by_role("button", name="Cards", exact=True).click()
            await page.get_by_role("button", name=re.compile("Original review revision")).click()
            drawer = page.get_by_role("dialog")
            await expect(drawer.get_by_text("Synthetic old receipt", exact=True)).to_be_visible()
            await expect(drawer.get_by_role("button", name="Approve", exact=True)).to_be_visible()
            await expect(drawer.get_by_role("button", name="Media unavailable · Retry")).to_be_visible()
            assert len(review_media) == 1
            async def historical():
                await expect(drawer).to_contain_text("Historical / unverified review context")
                await expect(drawer).to_contain_text("Proof: unknown")
                await expect(drawer.get_by_text("Synthetic old receipt", exact=True)).to_have_count(0)
                await expect(drawer.get_by_role("button", name="Media unavailable · Retry")).to_have_count(0)
                await expect(drawer.get_by_role("button", name="Approve", exact=True)).to_have_count(0)
                await expect(drawer.get_by_role("button", name="Request changes", exact=True)).to_have_count(0)
            review_drawer_phase = "hold-old"
            try:
                await page.clock.fast_forward(45000)
                await asyncio.wait_for(held_drawer.wait(), timeout=6)
                await page.evaluate("window.setTestVisibility(true)")
                await historical()
                before = len(review_reads)
                await page.clock.fast_forward(90000)
                assert len(review_reads) == before, "unexpected hidden work review reads"
                review_drawer_phase = "resume-failure"
                await page.evaluate("window.setTestVisibility(false)")
                await asyncio.wait_for(fresh_drawer.wait(), timeout=6)
                await historical()
                release_drawer_old.set()
                await asyncio.wait_for(old_drawer_sent.wait(), timeout=6)
                await page.wait_for_timeout(300)
                await historical()
                release_drawer_new.set()
                await expect(page.get_by_text("Reviews are unavailable.", exact=True)).to_be_visible()
                await historical()
                await page.evaluate("window.setTestVisibility(true)")
                review_drawer_phase = "replaced"
                await page.evaluate("window.setTestVisibility(false)")
                await expect(page.get_by_text("Replacement review revision", exact=True)).to_be_visible()
                await historical()
                assert len(review_media) == 1
                assert review_reads == ["ready", "hold-old", "resume-failure", "replaced"], review_reads
                assert not browser_sends and not browser_decisions and not external and not errors, (browser_sends, browser_decisions, external, errors)
                print(json.dumps({"case": mode, "pass": True, "old_proof_fenced": True,
                                  "hidden_reads": 0, "resume_reads": 2,
                                  "browser_send_calls": len(browser_sends), "browser_decide_calls": len(browser_decisions)}), flush=True)
                return True
            finally:
                release_drawer_old.set()
                release_drawer_new.set()
        if mode == "review-drawer":
            await page.get_by_role("button", name="Cards", exact=True).click()
            await page.get_by_role("button", name=re.compile("Original review revision")).click()
            drawer = page.get_by_role("dialog")
            await expect(drawer).to_contain_text("Decision: Decision unavailable")
            await expect(drawer).to_contain_text("Proof: Evidence supplied")
            await expect(drawer.get_by_text("Synthetic old receipt", exact=True)).to_be_visible()
            await expect(drawer.get_by_role("button", name="Media unavailable · Retry")).to_be_visible()
            await expect(drawer.get_by_role("button", name="Approve", exact=True)).to_have_count(0)
            await expect(drawer.get_by_role("button", name="Request changes", exact=True)).to_have_count(0)
            assert len(review_media) == 1 and review_media[0]["attachment"] == "old-proof"
            if screenshot_dir:
                await page.screenshot(path=screenshot_dir / "review-drawer-current.png")

            # The real periodic refresh fires while its detail drawer is open.
            # Advance the browser clock deterministically, no external requests.
            review_drawer_phase = "stale"
            await page.clock.fast_forward(45000)
            await expect(drawer).to_contain_text("Historical / unverified review context")
            await expect(drawer).to_contain_text("Proof: unknown")
            await expect(drawer.get_by_text("Synthetic old receipt", exact=True)).to_have_count(0)
            await expect(drawer.get_by_role("button", name="Media unavailable · Retry")).to_have_count(0)
            await expect(drawer.get_by_role("button", name="Approve", exact=True)).to_have_count(0)
            assert review_reads[-1] == "stale" and len(review_media) == 1

            review_drawer_phase = "replaced"
            await page.clock.fast_forward(45000)
            await expect(page.get_by_text("Replacement review revision", exact=True)).to_be_visible()
            await expect(drawer).to_contain_text("Original review revision")
            await expect(drawer.get_by_text("a" * 40, exact=True)).to_be_visible()
            await expect(drawer).to_contain_text("Historical / unverified review context")
            await expect(drawer).to_contain_text("Decision: Decision unavailable")
            await expect(drawer).to_contain_text("Proof: unknown")
            await expect(drawer.get_by_text("Synthetic old receipt", exact=True)).to_have_count(0)
            await expect(drawer.get_by_text("Synthetic replacement receipt", exact=True)).to_have_count(0)
            await expect(drawer.get_by_role("button", name="Media unavailable · Retry")).to_have_count(0)
            await expect(drawer.get_by_role("button", name="Request changes", exact=True)).to_have_count(0)
            assert review_reads[-1] == "replaced" and len(review_media) == 1
            if screenshot_dir:
                await page.screenshot(path=screenshot_dir / "review-drawer-historical.png")
            assert not browser_sends and not browser_decisions and not external and not errors, (browser_sends, browser_decisions, external, errors)
            print(json.dumps({"case": mode, "pass": True, "blank_decision_unavailable": True,
                              "stale_proof_removed": True, "replacement_identity_not_adopted": True,
                              "media_calls_before_stale": 1, "media_calls_total": len(review_media),
                              "browser_send_calls": len(browser_sends), "browser_decide_calls": len(browser_decisions)}), flush=True)
            return True
        if mode == "review-visibility":
            await page.get_by_role("button", name="Chat", exact=True).click()
            row = page.locator('[data-guid="fixture-generic-incoming"]')
            inline = row.get_by_test_id("inline-review-card")
            await expect(inline).to_contain_text("Old review fixture")
            await expect(row.get_by_text("Synthetic duplicated answer", exact=True)).to_be_visible()
            await expect(inline).to_contain_text("Decision: Read only")
            await expect(inline).to_contain_text("Reported verdict: APPROVED")
            await expect(inline).to_contain_text("Proof: unknown")
            reply_action = page.locator('[data-guid="fixture-parent-b"]').get_by_role("button", name=re.compile(r"^Reply\b", re.I))
            await expect(reply_action).to_be_visible()
            draft = page.get_by_role("textbox", name="Write a message")
            await draft.fill("Keep this draft while hidden")
            visibility_phase = "hold-old"
            try:
                await asyncio.wait_for(asyncio.gather(old_timeline_held.wait(), old_proof_held.wait()), timeout=9)
                await page.evaluate("window.setTestVisibility(true)")
                await expect(inline).to_have_count(0)
                await expect(reply_action).to_have_count(0)
                await expect(row).to_be_visible()
                await expect(row.get_by_text("Synthetic duplicated answer", exact=True)).to_be_visible()
                before = len(visibility_reads)
                await page.wait_for_timeout(200)
                assert len(visibility_reads) == before, "unexpected hidden transcript reads"
                visibility_phase = "resuming"
                await page.evaluate("window.setTestVisibility(false)")
                await asyncio.wait_for(fresh_visibility_read.wait(), timeout=6)
                # Old replies are intentionally released only after resume;
                # they must not restore stale facts or reply authority.
                release_visibility_old.set()
                await page.wait_for_timeout(300)
                await expect(inline).to_have_count(0)
                await expect(reply_action).to_have_count(0)
                await expect(draft).to_have_value("Keep this draft while hidden")
                release_visibility_new.set()
                await expect(inline).to_contain_text("Fresh review fixture")
                await expect(row.get_by_text("Synthetic duplicated answer", exact=True)).to_be_visible()
                await expect(inline).to_contain_text("Decision: Read only")
                await expect(inline).to_contain_text("Reported verdict: WITHHELD")
                await expect(inline).not_to_contain_text("Reported verdict: APPROVED")
                await expect(inline).to_contain_text("Proof: unknown")
                await expect(reply_action).to_be_visible(timeout=6500)
                await expect(draft).to_have_value("Keep this draft while hidden")
                assert not browser_sends and not external and not errors, (browser_sends, external, errors)
                assert next(read_mode for phase, read_mode in visibility_reads if phase == "resuming") == "newest"
                print(json.dumps({"case": mode, "pass": True, "injected_review_snapshot": True,
                                  "hidden_card_cleared": True, "old_timeline_and_proof_fenced": True,
                                  "fresh_card_and_reply_restored": True, "reported_verdict_read_only": True, "draft_retained": True,
                                  "browser_send_calls": len(browser_sends)}), flush=True)
                return True
            finally:
                release_visibility_old.set()
                release_visibility_new.set()
        if mode in ("incoming", "incoming-fallback"):
            results = []
            for turn in range(2):
                if turn:
                    await page.reload()
                await page.get_by_role("button", name="Chat", exact=True).click()
                b = page.locator('[data-guid="fixture-answer-b"]')
                await b.wait_for()
                if mode == "incoming":
                    # The verified outgoing action distinguishes failed proof from incoming-row rejection.
                    await page.locator('[data-guid="fixture-parent-b"]').get_by_role("button", name=re.compile(r"^Reply\b", re.I)).wait_for()
                generic = page.locator('[data-guid="fixture-generic-incoming"]')
                action = b.get_by_role("button", name=re.compile(r"^Reply\b", re.I))
                action_count = await action.count()
                if action_count:
                    await action.click()
                dialog = page.get_by_role("dialog")
                results.append({"b_action": action_count, "b_selected": await dialog.locator('[data-guid="fixture-answer-b"]').count(),
                                "a_selected": await dialog.locator('[data-guid="fixture-answer-a"]').count(),
                                "child_in_panel": await dialog.locator('[data-guid="fixture-child"]').count(),
                                "generic_action": await generic.get_by_role("button", name=re.compile(r"^Reply\b", re.I)).count()})
            assert not browser_sends and not external and not errors
            expected = 1 if mode == "incoming" else 0
            passed = all(result == {"b_action": expected, "b_selected": expected, "a_selected": 0,
                                    "child_in_panel": expected, "generic_action": 0} for result in results)
            print(json.dumps({"case": mode, "pass": passed, "first_and_reopen": results, "browser_send_calls": len(browser_sends)}), flush=True)
            return passed
        if mode in ("burst", "stale-burst"):
            await page.get_by_role("button", name="Chat", exact=True).click()
            await page.locator('[data-guid="fixture-parent-b"]').wait_for()
            burst_released = True
            await page.locator('[data-guid="fixture-burst-130"]').wait_for(timeout=14000)
            await page.wait_for_timeout(400)
            ids = await page.locator('[data-guid^="fixture-burst-"]').evaluate_all(
                "rows => rows.map(row => row.dataset.guid)"
            )
            passed = set(ids) == {row["guid"] for row in burst} and len(ids) == len(burst)
            resumed = burst_recovery[:2] == ["newest", legacy["next_after"]]
            if mode == "stale-burst":
                passed &= stale_burst_issued and resumed
            assert not browser_sends and not external and not errors, (browser_sends, external, errors)
            print(json.dumps({"case": mode, "pass": passed, "seen": len(ids), "expected": len(burst),
                              "seen_first": "fixture-burst-001" in ids, "original_cursor_resumed":
                              resumed if mode == "stale-burst" else None,
                              "browser_send_calls": len(browser_sends)}), flush=True)
            return passed
        if mode == "quote-jump":
            await page.get_by_role("button", name="Chat", exact=True).click()
            await page.locator('[data-guid="fixture-parent-b"]').get_by_role("button", name=re.compile(r"^Reply\b", re.I)).wait_for()
            quote = page.locator('[data-guid="fixture-flat-quote"]').get_by_test_id("thread-quote")
            assert not await page.locator('[data-guid="fixture-grandchild"]').count()
            enabled = await quote.is_enabled()
            if enabled:
                await quote.click()
            dialog = page.get_by_role("dialog")
            target = dialog.locator('[data-guid="fixture-grandchild"]')
            passed = enabled and await target.count() == 1 and await target.get_attribute("tabindex") == "-1"
            if passed:
                await expect(target).to_be_focused()
            assert not browser_sends and not external and not errors
            print(json.dumps({"case": mode, "pass": passed, "quote_enabled": enabled,
                              "target_in_dialog": await target.count(), "browser_send_calls": len(browser_sends)}), flush=True)
            return passed
        results.append(await render())
        if mode == "nested":
            row = page.locator('[data-guid="fixture-grandchild"]')
            panel = page.get_by_role("dialog")
            total = await row.count()
            inside = await panel.locator('[data-guid="fixture-grandchild"]').count()
            await page.reload()
            again = await render("right-click")
            reopened = await page.get_by_role("dialog").locator('[data-guid="fixture-grandchild"]').count()
            correct_depth = await page.get_by_role("dialog").locator(
                '[data-thread-depth="2"] [data-guid="fixture-grandchild"]'
            ).count()
            if screenshot_dir:
                await page.screenshot(path=screenshot_dir / (mode + ".png"))
            passed = total == inside == reopened == correct_depth == 1 and again["top_level_child"] == 0
            print(json.dumps({"case": mode, "pass": passed, "nested_total": total,
                              "inside_panel": inside, "on_reopen": reopened, "browser_send_calls": len(browser_sends)}), flush=True)
            return passed
        if mode in ("cursor-stale", "cursor-reset"):
            draft = page.get_by_role("textbox", name="Thread draft")
            await draft.fill("Keep this during cursor recovery")
            timeline_fault.set()
            try:
                await asyncio.wait_for(first_bad_cursor.wait(), timeout=10)
                await page.wait_for_timeout(300)
                readonly_after_fault = await draft.evaluate("field => field.readOnly")
                child = page.locator('[data-guid="fixture-child"]')
                child_retained_flat = await child.count() == 1 and await page.get_by_role("dialog").locator('[data-guid="fixture-child"]').count() == 0
                release_old_proof.set()
                await page.wait_for_timeout(300)
                readonly_after_old = await draft.evaluate("field => field.readOnly")
                readonly_after_fresh_timeline = False
                if readonly_after_fault:
                    allow_fresh_timeline.set()
                    await asyncio.wait_for(accepted_fresh_timeline.wait(), timeout=6)
                    await page.wait_for_timeout(450)
                    readonly_after_fresh_timeline = await draft.evaluate("field => field.readOnly")
                    allow_fresh_proof.set()
                    await expect(draft).to_be_editable(timeout=6500)
                same_draft = await draft.input_value() == "Keep this during cursor recovery"
                fault_rows_rejected = await page.get_by_text("FAULT PAGE MUST STAY OUT", exact=True).count() == 0
                no_send = await page.get_by_role("dialog").get_by_role("button", name=re.compile(r"Send", re.I)).count() == 0
                assert not browser_sends and not external and not errors, (browser_sends, external, errors)
                passed = readonly_after_fault and child_retained_flat and readonly_after_old and readonly_after_fresh_timeline and same_draft and fault_rows_rejected and no_send and recovery_modes[:1] == ["newest"]
                print(json.dumps({"case": mode, "pass": passed, "readonly_after_fault": readonly_after_fault,
                                  "child_retained_flat": child_retained_flat, "readonly_after_old_proof": readonly_after_old,
                                  "readonly_after_fresh_timeline_only": readonly_after_fresh_timeline,
                                  "draft_retained": same_draft, "fault_rows_rejected": fault_rows_rejected,
                                  "first_recovery_mode": recovery_modes[:1], "send_action_present": not no_send,
                                  "browser_send_calls": len(browser_sends)}), flush=True)
                return passed
            finally:
                release_old_proof.set()
                allow_fresh_timeline.set()
                allow_fresh_proof.set()
        if mode == "scope-rotation":
            draft = page.get_by_role("textbox", name="Thread draft")
            await draft.fill("Keep this after pairing rotation")
            await asyncio.wait_for(refresh_started.wait(), timeout=18)
            await page.get_by_role("status").get_by_text("The reply target is no longer verified.", exact=False).wait_for()
            after = await draft.input_value()
            readonly = await draft.evaluate("field => field.readOnly")
            assert not browser_sends and not external and not errors, (browser_sends, external, errors)
            passed = after == "Keep this after pairing rotation" and readonly
            print(json.dumps({"case": mode, "pass": passed, "draft_readonly": readonly,
                              "browser_send_calls": len(browser_sends)}), flush=True)
            return passed
        if mode == "same-scope-refresh":
            draft = page.get_by_role("textbox", name="Thread draft")
            await draft.fill("Keep editing with identical scope")
            try:
                await asyncio.wait_for(refresh_started.wait(), timeout=18)
                await page.wait_for_timeout(500)
                readonly = await draft.evaluate("field => field.readOnly")
                remained = await draft.input_value() == "Keep editing with identical scope"
                passed = not readonly and remained
                print(json.dumps({"case": mode, "pass": passed, "lane_reads": lane_reads,
                                  "draft_became_readonly": readonly, "draft_retained": remained,
                                  "browser_send_calls": len(browser_sends)}), flush=True)
                return passed
            finally:
                release_refresh.set()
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
        results.append(await render("right-click" if mode == "negotiate" else "visible"))
        if mode == "negotiate":
            await page.reload()
            results.append(await render("keyboard"))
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
                          "browser_send_calls": len(browser_sends), "first_and_reopen": results,
                          "open_actions": ["visible", "right-click", "keyboard"] if mode == "negotiate" else ["visible"]}), flush=True)
        return passed
    finally:
        await context.close()


async def run(args):
    fixture_pages = loopback_fixture(args.repo)
    nested_pages = loopback_fixture(args.repo, nested=True) if not args.case or any(mode in args.case for mode in ("nested", "quote-jump")) else None
    rotated_capture = {} if args.incoming_fixture_out else None
    incoming_pages = loopback_fixture(args.repo, incoming=True, rotated_capture=rotated_capture) if (
        not args.case or any(m.startswith("incoming") or m == "review-visibility" for m in args.case)) else None
    if args.incoming_fixture_out:
        assert incoming_pages is not None and rotated_capture
        legacy, verified, lanes = incoming_pages
        args.incoming_fixture_out.write_text(json.dumps({"legacy": legacy, "verified": verified,
                                                        "lanes": lanes, "rotated": rotated_capture}, indent=2) + "\n")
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
                    for mode in (args.case or ("fallback", "negotiate", "inject-verified", "revoked",
                                               "stale", "nested", "quote-jump", "same-scope-refresh", "scope-rotation", "burst", "stale-burst", "cursor-stale", "cursor-reset", "incoming", "incoming-fallback", "review-visibility", "review-drawer", "review-drawer-resume")):
                        results.append(await browser_case(browser, url, mode,
                                                          nested_pages if mode in ("nested", "quote-jump") else (incoming_pages if mode.startswith("incoming") or mode == "review-visibility" else fixture_pages),
                                                          args.screenshot_dir))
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
    p.add_argument("--case", action="append")
    p.add_argument("--incoming-fixture-out", type=Path)
    raise SystemExit(asyncio.run(run(p.parse_args())))
