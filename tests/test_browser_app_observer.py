"""Offline stdlib unit tests for mairon/desktop/tests/browser_app_observer.py."""

import asyncio
import base64
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import sys
import types
import unittest


MODULE_PATH = (
    Path(__file__).resolve().parents[1]
    / "mairon"
    / "desktop"
    / "tests"
    / "browser_app_observer.py"
)


class FakeLocator:
    """Minimal async Playwright locator stub for offline tests."""

    def __init__(self, page, kind, **kwargs):
        self.page = page
        self.kind = kind
        self.kwargs = kwargs
        self.first = self

    def filter(self, has_text=None):
        return FakeLocator(self.page, f"{self.kind}:filter", has_text=has_text, **self.kwargs)

    async def click(self):
        self.page.events.append(("click", self.kind, self.kwargs.get("name")))

    async def wait_for(self, state=None):
        self.page.events.append(("wait_for", self.kind, self.kwargs.get("has_text") or self.kwargs.get("text"), state))

    async def get_attribute(self, name):
        if name == "data-depth":
            return self.page.child_depth
        return None

    def get_by_text(self, text, exact=False):
        return FakeLocator(self.page, "child_text", text=text, exact=exact)

    async def count(self):
        if self.kind == "child_text" and self.kwargs.get("text") == "Reply to your message":
            return self.page.reply_label_count
        if self.kind == "text" and self.kwargs.get("text") == "Synthetic parent to remove":
            return self.page.parent_count
        if self.kind == "text" and self.kwargs.get("text") == "Message removed":
            return self.page.removed_count
        if self.kind == "test_id" and self.kwargs.get("test_id") == "app-history-turn":
            return self.page.turn_count
        if self.kind == "test_id:filter" and self.kwargs.get("has_text") == "Bulk final entry":
            return self.page.bulk_final_count
        return 0


class FakePage:
    """Minimal async Playwright page stub recording observer calls."""

    def __init__(
        self,
        *,
        child_depth="1",
        reply_label_count=1,
        parent_count=0,
        removed_count=1,
        turn_count=102,
        bulk_final_count=0,
        local_storage="{}",
        screenshot_bytes=b"fake-png",
    ):
        self.child_depth = child_depth
        self.reply_label_count = reply_label_count
        self.parent_count = parent_count
        self.removed_count = removed_count
        self.turn_count = turn_count
        self.bulk_final_count = bulk_final_count
        self.local_storage = local_storage
        self.screenshot_bytes = screenshot_bytes
        self.events = []
        self.timeout = None
        self.goto_url = None
        self.screenshot_calls = 0

    def set_default_timeout(self, ms):
        self.timeout = ms

    async def goto(self, url):
        self.goto_url = url
        self.events.append(("goto", url))

    def get_by_role(self, role, name=None, exact=False):
        return FakeLocator(self, "role", role=role, name=name, exact=exact)

    def get_by_test_id(self, test_id):
        return FakeLocator(self, "test_id", test_id=test_id)

    def get_by_text(self, text, exact=False):
        return FakeLocator(self, "text", text=text, exact=exact)

    async def screenshot(self):
        self.screenshot_calls += 1
        return self.screenshot_bytes

    async def evaluate(self, expr):
        self.events.append(("evaluate", expr))
        return self.local_storage


class FakeBrowser:
    def __init__(self, page):
        self.page = page
        self.closed = False
        self.new_page_kwargs = None

    async def new_page(self, **kwargs):
        self.new_page_kwargs = kwargs
        return self.page

    async def close(self):
        self.closed = True


class FakeChromium:
    def __init__(self, browser):
        self.browser = browser
        self.launch_kwargs = None

    async def launch(self, **kwargs):
        self.launch_kwargs = kwargs
        return self.browser


class FakePlaywrightCM:
    def __init__(self, browser):
        self.chromium = FakeChromium(browser)

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


def _load_observer(fake_cm):
    fake_pw = types.ModuleType("playwright")
    fake_async_api = types.ModuleType("playwright.async_api")
    fake_async_api.async_playwright = lambda: fake_cm

    saved = {
        name: sys.modules.get(name)
        for name in ("playwright", "playwright.async_api", "browser_app_observer_under_test")
    }
    try:
        sys.modules["playwright"] = fake_pw
        sys.modules["playwright.async_api"] = fake_async_api
        spec = importlib.util.spec_from_file_location("browser_app_observer_under_test", MODULE_PATH)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        for name, value in saved.items():
            if value is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = value


class BrowserAppObserverTests(unittest.TestCase):
    def _run_read(self, page, port, mode):
        browser = FakeBrowser(page)
        fake_cm = FakePlaywrightCM(browser)
        mod = _load_observer(fake_cm)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            asyncio.run(mod.read(port, mode))
        return json.loads(buf.getvalue().strip()), browser, fake_cm

    def test_before_mode_emits_base64_screenshot_and_uses_loopback(self):
        page = FakePage(parent_count=1, removed_count=0, screenshot_bytes=b"png-before")
        payload, browser, fake_cm = self._run_read(page, 4321, "before")

        self.assertEqual(payload["mode"], "before")
        self.assertEqual(payload["image"], base64.b64encode(b"png-before").decode())
        self.assertEqual(page.goto_url, "http://127.0.0.1:4321/")
        self.assertEqual(page.timeout, 24000)
        self.assertEqual(page.screenshot_calls, 1)
        self.assertTrue(browser.closed)
        self.assertEqual(browser.new_page_kwargs["service_workers"], "block")
        self.assertEqual(fake_cm.chromium.launch_kwargs["channel"], "chrome")
        self.assertTrue(fake_cm.chromium.launch_kwargs["headless"])
        self.assertIn(("click", "role", "Chat"), page.events)
        self.assertIn(("click", "role", "Mairon"), page.events)

    def test_after_mode_waits_for_message_removed_and_captures_screenshot(self):
        page = FakePage(parent_count=0, removed_count=1, screenshot_bytes=b"png-after")
        payload, browser, _ = self._run_read(page, 5123, "after")

        self.assertEqual(payload["mode"], "after")
        self.assertEqual(payload["image"], base64.b64encode(b"png-after").decode())
        self.assertTrue(browser.closed)
        self.assertIn(("wait_for", "text", "Message removed", None), page.events)

    def test_large_mode_checks_attached_bulk_entry_without_screenshot(self):
        page = FakePage(parent_count=0, removed_count=1, turn_count=105)
        payload, browser, _ = self._run_read(page, 6000, "large")

        self.assertEqual(payload, {"mode": "large", "image": None})
        self.assertEqual(page.screenshot_calls, 0)
        self.assertTrue(browser.closed)
        self.assertIn(
            ("wait_for", "test_id:filter", "Bulk final entry", "attached"),
            page.events,
        )

    def test_large_after_mode_verifies_two_removed_markers_and_no_bulk_entry(self):
        page = FakePage(parent_count=0, removed_count=2, bulk_final_count=0)
        payload, browser, _ = self._run_read(page, 6001, "large-after")

        self.assertEqual(payload, {"mode": "large-after", "image": None})
        self.assertEqual(page.screenshot_calls, 0)
        self.assertTrue(browser.closed)

    def test_rejects_wrong_child_depth(self):
        page = FakePage(child_depth="2", parent_count=1)
        with self.assertRaises(AssertionError):
            self._run_read(page, 7000, "before")

    def test_rejects_missing_reply_label(self):
        page = FakePage(reply_label_count=0, parent_count=1)
        with self.assertRaises(AssertionError):
            self._run_read(page, 7001, "before")

    def test_before_mode_rejects_missing_parent_text(self):
        page = FakePage(parent_count=0)
        with self.assertRaises(AssertionError):
            self._run_read(page, 7002, "before")

    def test_after_mode_rejects_lingering_parent_text(self):
        page = FakePage(parent_count=1)
        with self.assertRaises(AssertionError):
            self._run_read(page, 7003, "after")

    def test_large_mode_rejects_fewer_than_102_turns(self):
        page = FakePage(parent_count=0, removed_count=1, turn_count=101)
        with self.assertRaises(AssertionError):
            self._run_read(page, 7004, "large")

    def test_large_after_rejects_unexpected_removed_count(self):
        page = FakePage(parent_count=0, removed_count=1, bulk_final_count=0)
        with self.assertRaises(AssertionError):
            self._run_read(page, 7005, "large-after")

    def test_rejects_local_storage_leak(self):
        page = FakePage(
            parent_count=0,
            removed_count=1,
            local_storage='{"draft":"Synthetic child remains"}',
        )
        with self.assertRaises(AssertionError):
            self._run_read(page, 7006, "after")


if __name__ == "__main__":
    unittest.main()
