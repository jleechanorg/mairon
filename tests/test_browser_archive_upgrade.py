"""Offline stdlib unittest coverage for mairon/desktop/tests/browser_archive_upgrade.py."""
from __future__ import annotations

import asyncio
import importlib.util
import io
import json
import os
import sys
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "mairon" / "desktop" / "tests" / "browser_archive_upgrade.py"
TINY_PNG = ROOT / "mairon" / "desktop" / "tests" / "fixtures" / "tiny.png"

IDS = {
    "active": "79e65ce5-ecb9-4e61-a467-2b8dcc611f01",
    "unavailable": "79e65ce5-ecb9-4e61-a467-2b8dcc611f02",
    "archived": "79e65ce5-ecb9-4e61-a467-2b8dcc611f03",
    "queued": "79e65ce5-ecb9-4e61-a467-2b8dcc611f04",
}
FILLER_IDS = [f"79e65ce5-ecb9-4e61-a467-2b8dcc62{i:04x}" for i in range(1, 19)]
COHORT_IDS = FILLER_IDS[-13:] + [IDS["active"], IDS["unavailable"], IDS["archived"]]
LANE = "fixture-dot"
REVISION = "a" * 64


class FakeExpectation:
    def __init__(self, target):
        self.target = target

    async def to_be_visible(self):
        return None

    async def to_have_count(self, expected):
        if expected != self.target.count:
            raise AssertionError(f"Expected count {expected}, got {self.target.count}")

    async def to_have_value(self, expected):
        if expected != self.target.value:
            raise AssertionError(f"Expected value {expected!r}, got {self.target.value!r}")

    async def to_be_disabled(self):
        if self.target.enabled:
            raise AssertionError("Expected control to be disabled")

    async def to_be_enabled(self):
        if not self.target.enabled:
            raise AssertionError("Expected control to be enabled")


class FakeControl:
    def __init__(self, page, label, *, count=1, value="", enabled=True, on_click=None):
        self.page = page
        self.label = label
        self.count = count
        self.value = value
        self.enabled = enabled
        self.on_click = on_click

    async def click(self):
        if self.on_click is not None:
            await self.on_click()

    async def press(self, key):
        assert key == "Enter"


class FakeRequest:
    def __init__(self, url, body=None):
        self.url = url
        self.post_data_json = body


class FakeRoute:
    def __init__(self, url, body=None):
        self.request = FakeRequest(url, body)
        self.aborted = False
        self.continued = False
        self.fulfilled = None

    async def abort(self):
        self.aborted = True

    async def continue_(self):
        self.continued = True

    async def fulfill(self, *, status=200, json=None, body=None, content_type=None):
        self.fulfilled = {
            "status": status,
            "json": json,
            "body": body,
            "content_type": content_type,
        }


class FakePage:
    def __init__(self, *, base="http://127.0.0.1:18799/", scenario=None):
        self.base = base.rstrip("/")
        self.scenario = scenario
        self.route_handler = None
        self.init_scripts = []
        self.page_errors = []
        self.timeout = None
        self.draft_enabled = False
        self.sent_requests = []
        self.tasks = []
        self.local_storage = {}
        self._first_cohort_sent = False

    def set_default_timeout(self, timeout):
        self.timeout = timeout

    def on(self, event, callback):
        if event == "pageerror":
            self.page_errors.append(callback)

    async def route(self, pattern, handler):
        assert pattern == "**/*"
        self.route_handler = handler

    async def add_init_script(self, script):
        self.init_scripts.append(script)

    async def goto(self, url):
        assert url == self.base + "/"

    async def reload(self):
        return None

    async def dispatch(self, path, body=None, *, base=None):
        origin = (base or self.base).rstrip("/")
        route = FakeRoute(f"{origin}{path}", body)
        await self.route_handler(route)
        return route

    def get_by_role(self, role, name=None, exact=False):
        if role == "button" and name == "Refresh destinations":
            return FakeControl(self, name, on_click=self._on_refresh)
        if role == "button" and name == "Use draft as a new message":
            async def unlock():
                self.draft_enabled = True
            return FakeControl(self, name, on_click=unlock)
        if role == "button" and name == "Send message":
            async def do_send():
                await self.dispatch(
                    "/v1/chat",
                    {"op": "send", "lane": LANE, "id": "fresh-1", "revision": REVISION, "text": "Keep this unsent draft"},
                )
                await self.dispatch(
                    "/v1/media",
                    {"op": "media", "lane": LANE, "attachment": "fresh-image", "revision": REVISION},
                )
            return FakeControl(self, name, enabled=self.draft_enabled, on_click=do_send)
        if role == "tab" and name == "Fixture Dot":
            return FakeControl(self, name, on_click=self._on_fixture_tab)
        return FakeControl(self, name)

    async def _on_fixture_tab(self):
        if self.scenario == "full" and not self._first_cohort_sent:
            self._first_cohort_sent = True
            for row_id in COHORT_IDS:
                task = asyncio.create_task(
                    self.dispatch("/v1/chat", {"op": "status", "lane": LANE, "id": row_id, "revision": REVISION})
                )
                self.tasks.append(task)

    async def _on_refresh(self):
        if self.scenario != "full":
            return
        lanes_route = await self.dispatch("/v1/chat", {"op": "lanes"})
        lane_info = next(x for x in lanes_route.fulfilled["json"]["lanes"] if x["id"] == LANE)
        if lane_info.get("external_history_verification") == "archive-aware-v1" and not getattr(self, "_rebound", False):
            for row_id in COHORT_IDS:
                await self.dispatch("/v1/chat", {"op": "status", "lane": LANE, "id": row_id, "revision": REVISION})

    def get_by_text(self, text, exact=False):
        return FakeControl(self, text, count=0)

    def locator(self, selector):
        if "textarea" in selector:
            return FakeControl(self, selector, value="Keep this unsent draft")
        if selector == ".chat-exchange .chat-reply":
            count = 1 if self._reply_visible() else 0
            return FakeControl(self, selector, count=count)
        return FakeControl(self, selector, count=0)

    def _reply_visible(self):
        return self.draft_enabled and self.scenario == "full" and not getattr(self, "_rebound", False)

    async def wait_for_function(self, expression, arg=None):
        if self.tasks:
            await asyncio.gather(*self.tasks)
            self.tasks.clear()

    async def wait_for_timeout(self, ms):
        await asyncio.sleep(0)

    async def screenshot(self, path):
        Path(path).write_bytes(b"png")


class FakeBrowser:
    def __init__(self, page):
        self.page = page
        self.closed = False

    async def new_page(self, **kwargs):
        return self.page

    async def close(self):
        self.closed = True


class FakePlaywright:
    def __init__(self, browser, launch_calls):
        self.chromium = types.SimpleNamespace(launch=self._launch)
        self._browser = browser
        self._launch_calls = launch_calls

    async def _launch(self, **kwargs):
        self._launch_calls.append(kwargs)
        return self._browser

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


def load_module(fake_playwright_factory):
    playwright_pkg = types.ModuleType("playwright")
    async_api_mod = types.ModuleType("playwright.async_api")
    async_api_mod.async_playwright = fake_playwright_factory
    async_api_mod.expect = FakeExpectation

    spec = importlib.util.spec_from_file_location("browser_archive_upgrade_under_test", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, {"playwright": playwright_pkg, "playwright.async_api": async_api_mod}):
        spec.loader.exec_module(module)
    return module


class _StopAfterCapture(Exception):
    pass


class BrowserArchiveUpgradeTests(unittest.TestCase):
    def _capture_route_handler(self, *, base="http://127.0.0.1:18799/"):
        page = FakePage(base=base)
        browser = FakeBrowser(page)
        launch_calls = []

        async def stop_at_goto(url):
            raise _StopAfterCapture()

        page.goto = stop_at_goto
        module = load_module(lambda: FakePlaywright(browser, launch_calls))
        with mock.patch.dict(os.environ, {"MAIRON_TEST_BASE": base}, clear=False):
            with self.assertRaises(_StopAfterCapture):
                asyncio.run(module.main())
        self.assertTrue(browser.closed)
        return page, browser, launch_calls

    def test_rejects_non_loopback_base_before_launching_browser(self):
        launch_calls = []
        browser = FakeBrowser(FakePage())
        module = load_module(lambda: FakePlaywright(browser, launch_calls))
        with mock.patch.dict(os.environ, {"MAIRON_TEST_BASE": "https://example.com/"}, clear=False):
            with self.assertRaises(AssertionError):
                asyncio.run(module.main())
        self.assertEqual(launch_calls, [])

    def test_route_aborts_cross_origin_and_cross_scheme_and_continues_static(self):
        page, _, _ = self._capture_route_handler()
        async def exercise():
            cross_host = await page.dispatch("/v1/chat", {"op": "lanes"}, base="http://evil.invalid:18799")
            cross_scheme = await page.dispatch("/v1/chat", {"op": "lanes"}, base="https://127.0.0.1:18799")
            static_asset = await page.dispatch("/assets/app.js", None)
            self.assertTrue(cross_host.aborted)
            self.assertTrue(cross_scheme.aborted)
            self.assertTrue(static_asset.continued)
        asyncio.run(exercise())

    def test_route_handles_cmux_work_reviews_thread_and_unknown_ops(self):
        page, _, _ = self._capture_route_handler()
        async def exercise():
            cmux = await page.dispatch("/v1/cmux", {})
            work = await page.dispatch("/v1/work", {})
            reviews = await page.dispatch("/v1/chat", {"op": "reviews"})
            thread = await page.dispatch("/v1/chat", {"op": "thread"})
            unknown = await page.dispatch("/v1/chat", {"op": "bogus"})
            self.assertEqual(cmux.fulfilled["json"], {"config_state": "unconfigured", "state": "unconfigured", "workspaces": []})
            self.assertEqual(work.fulfilled["json"], {"jobs": []})
            self.assertEqual(reviews.fulfilled["json"], {"cards": [], "history": [], "errors": []})
            self.assertEqual(thread.fulfilled["status"], 400)
            self.assertEqual(unknown.fulfilled["status"], 400)
            self.assertEqual(unknown.fulfilled["json"], {"error": "Unexpected action"})
        asyncio.run(exercise())

    def test_init_script_seeds_legacy_turns_and_unsent_composer(self):
        page, _, _ = self._capture_route_handler()
        self.assertEqual(len(page.init_scripts), 1)
        script = page.init_scripts[0]
        self.assertIn("mairon.desktop.chat.v1", script)
        self.assertIn("mairon.desktop.composer.v1", script)
        self.assertIn("Keep this unsent draft", script)
        self.assertIn("Do not send this saved reply", script)
        self.assertIn(IDS["archived"], script)

    def test_lanes_and_status_enforce_pre_upgrade_gate_and_media_serves_tiny_png(self):
        page, _, _ = self._capture_route_handler()
        async def exercise():
            lanes = await page.dispatch("/v1/chat", {"op": "lanes"})
            dot_lane = next(row for row in lanes.fulfilled["json"]["lanes"] if row["id"] == LANE)
            self.assertNotIn("external_history_verification", dot_lane)
            self.assertEqual(dot_lane["revision"], REVISION)

            active = await page.dispatch("/v1/chat", {"op": "status", "lane": LANE, "id": IDS["active"], "revision": REVISION})
            self.assertEqual(active.fulfilled["status"], 200)
            self.assertEqual(active.fulfilled["json"]["reply_id"], "stale-from-old-relay")

            send = await page.dispatch("/v1/chat", {"op": "send", "lane": LANE, "id": "s1", "revision": REVISION, "text": "Keep this unsent draft"})
            self.assertEqual(send.fulfilled["json"]["reply_id"], "authoritative-reply")

            media = await page.dispatch("/v1/media", {"op": "media", "lane": LANE, "attachment": "fresh-image", "revision": REVISION})
            self.assertEqual(media.fulfilled["content_type"], "image/png")
            self.assertEqual(media.fulfilled["body"], TINY_PNG.read_bytes())

            with self.assertRaises(AssertionError):
                await page.dispatch("/v1/chat", {"op": "status", "lane": LANE, "id": IDS["active"], "revision": "bad"})
            with self.assertRaises(AssertionError):
                await page.dispatch("/v1/chat", {"op": "send", "lane": LANE, "id": "s2", "revision": REVISION, "text": "Keep this unsent draft", "reply_to": {"id": "x"}})
        asyncio.run(exercise())

    def test_full_archive_upgrade_flow_passes_and_closes_browser(self):
        page = FakePage(scenario="full")
        original_refresh = page._on_refresh
        refresh_count = 0

        async def tracking_refresh():
            nonlocal refresh_count
            refresh_count += 1
            if refresh_count >= 2:
                page._rebound = True
            await original_refresh()

        page._on_refresh = tracking_refresh
        browser = FakeBrowser(page)
        launch_calls = []
        module = load_module(lambda: FakePlaywright(browser, launch_calls))
        buf = io.StringIO()
        with mock.patch.dict(os.environ, {"MAIRON_TEST_BASE": "http://127.0.0.1:18799/"}, clear=False):
            with redirect_stdout(buf):
                asyncio.run(module.main())
        self.assertTrue(browser.closed)
        self.assertEqual(len(launch_calls), 1)
        self.assertIn("Archive upgrade PASS: 16 durable rows", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
