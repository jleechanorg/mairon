"""Offline unit tests for mairon/desktop/tests/browser_draft_recovery.py."""

import asyncio
import contextlib
import importlib.util
import io
import os
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

MODULE_PATH = (
    Path(__file__).resolve().parents[1]
    / "mairon"
    / "desktop"
    / "tests"
    / "browser_draft_recovery.py"
)


class _FakeRequest:
    def __init__(self, url, method="GET", post_data_json=None):
        self.url = url
        self.method = method
        self.post_data_json = post_data_json


class _FakeRoute:
    def __init__(self, url, method="GET", post_data_json=None):
        self.request = _FakeRequest(url, method=method, post_data_json=post_data_json)
        self.aborted = False
        self.continued = False
        self.fulfilled = None

    async def abort(self):
        self.aborted = True

    async def continue_(self):
        self.continued = True

    async def fulfill(self, status=200, json=None):
        self.fulfilled = {"status": status, "json": json}


class _FakeLocator:
    def __init__(self, name=""):
        self.name = name

    async def click(self):
        return None

    async def fill(self, value):
        return None


class _FakePage:
    def __init__(self, route_probes=None, trigger_pageerror=None, fail_on_goto=None):
        self.route_probes = list(route_probes or [])
        self.trigger_pageerror = trigger_pageerror
        self.fail_on_goto = fail_on_goto
        self.default_timeout = None
        self.listeners = {}
        self.route_handler = None
        self.route_pattern = None
        self.init_scripts = []
        self.visited_urls = []
        self.evaluated = []
        self.wait_calls = []

    def set_default_timeout(self, timeout_ms):
        self.default_timeout = timeout_ms

    def on(self, event, callback):
        self.listeners[event] = callback

    async def route(self, pattern, handler):
        self.route_pattern = pattern
        self.route_handler = handler

    async def add_init_script(self, script):
        self.init_scripts.append(script)

    async def goto(self, url):
        self.visited_urls.append(url)
        if self.fail_on_goto is not None:
            raise self.fail_on_goto
        if self.route_handler is not None:
            for probe in self.route_probes:
                await self.route_handler(probe)
        if self.trigger_pageerror and "pageerror" in self.listeners:
            self.listeners["pageerror"](self.trigger_pageerror)

    async def reload(self):
        return None

    def get_by_role(self, role, name=None, exact=None):
        return _FakeLocator(f"role:{role}:{name}")

    def get_by_text(self, text, exact=None):
        return _FakeLocator(f"text:{text}")

    def locator(self, selector):
        return _FakeLocator(f"selector:{selector}")

    async def wait_for_function(self, expression, arg=None):
        self.wait_calls.append((expression, arg))

    async def evaluate(self, expression):
        self.evaluated.append(expression)


class _FakeBrowser:
    def __init__(self, page):
        self.page = page
        self.new_page_kwargs = None
        self.closed = False

    async def new_page(self, **kwargs):
        self.new_page_kwargs = kwargs
        return self.page

    async def close(self):
        self.closed = True


class _FakeChromium:
    def __init__(self, browser):
        self.browser = browser
        self.launch_kwargs = None

    async def launch(self, **kwargs):
        self.launch_kwargs = kwargs
        return self.browser


class _FakePlaywright:
    def __init__(self, browser):
        self.chromium = _FakeChromium(browser)


class _FakePlaywrightCM:
    def __init__(self, playwright):
        self.playwright = playwright

    async def __aenter__(self):
        return self.playwright

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _FakeExpectTarget:
    async def to_be_visible(self):
        return None

    async def to_have_value(self, value, timeout=None):
        return None

    async def to_have_count(self, count):
        return None


def _load_module(fake_playwright):
    fake_pw_pkg = types.ModuleType("playwright")
    fake_async_api = types.ModuleType("playwright.async_api")
    fake_async_api.async_playwright = lambda: _FakePlaywrightCM(fake_playwright)
    fake_async_api.expect = lambda target: _FakeExpectTarget()
    fake_pw_pkg.async_api = fake_async_api

    spec = importlib.util.spec_from_file_location("browser_draft_recovery_under_test", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(
        sys.modules,
        {
            "playwright": fake_pw_pkg,
            "playwright.async_api": fake_async_api,
        },
    ):
        spec.loader.exec_module(module)
    return module


def _standard_probes(base="http://127.0.0.1:18799/"):
    return [
        _FakeRoute(base + "assets/app.js", method="GET"),
        _FakeRoute(base + "v1/cmux", method="GET"),
        _FakeRoute(base + "v1/work", method="POST", post_data_json={"op": "list"}),
        _FakeRoute(base + "v1/chat", method="POST", post_data_json={"op": "reviews"}),
        _FakeRoute(
            base + "v1/chat",
            method="POST",
            post_data_json={"op": "thread", "lane": "instinct"},
        ),
        _FakeRoute(base + "v1/chat", method="POST", post_data_json={"op": "lanes"}),
        _FakeRoute(
            base + "v1/chat",
            method="POST",
            post_data_json={"op": "send", "id": "t1", "lane": "fixture-a", "text": "hello"},
        ),
    ]


class BrowserDraftRecoveryTests(unittest.TestCase):
    def _run_with(self, env, page):
        browser = _FakeBrowser(page)
        pw = _FakePlaywright(browser)
        module = _load_module(pw)
        stdout = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(stdout):
            asyncio.run(module.main())
        return pw, browser, stdout.getvalue()

    def test_happy_path_routes_and_chromium_channel_default(self):
        probes = _standard_probes()
        page = _FakePage(route_probes=probes)
        pw, browser, out = self._run_with({}, page)

        self.assertEqual(pw.chromium.launch_kwargs, {"channel": "chrome", "args": ["--disable-gpu"]})
        self.assertEqual(browser.new_page_kwargs, {"service_workers": "block"})
        self.assertTrue(browser.closed)
        self.assertEqual(page.default_timeout, 5000)
        self.assertEqual(page.route_pattern, "**/*")
        self.assertEqual(page.visited_urls, ["http://127.0.0.1:18799/"])
        self.assertEqual(len(page.init_scripts), 1)
        self.assertIn("mairon.desktop.composer.v1", page.init_scripts[0])
        self.assertIn("mairon.desktop.chat.v1", page.init_scripts[0])
        self.assertIn("PASS: accepted A did not reappear", out)

        static_route, cmux, work, reviews, instinct, lanes, send = probes
        self.assertTrue(static_route.continued)
        self.assertEqual(cmux.fulfilled["status"], 200)
        self.assertEqual(cmux.fulfilled["json"]["config_state"], "unconfigured")
        self.assertEqual(cmux.fulfilled["json"]["observed_at"], 100)
        self.assertEqual(work.fulfilled, {"status": 200, "json": {"jobs": []}})
        self.assertEqual(
            reviews.fulfilled,
            {"status": 200, "json": {"cards": [], "history": [], "errors": []}},
        )
        self.assertEqual(
            instinct.fulfilled,
            {"status": 400, "json": {"error": "invalid operation"}},
        )
        self.assertEqual([lane["id"] for lane in lanes.fulfilled["json"]["lanes"]], ["fixture-a", "fixture-b"])
        self.assertEqual(send.fulfilled["json"]["state"], "replied")
        self.assertEqual(send.fulfilled["json"]["id"], "t1")
        self.assertEqual(send.fulfilled["json"]["lane"], "fixture-a")
        self.assertEqual(send.fulfilled["json"]["text"], "hello")

    def test_custom_chromium_executable_path(self):
        probes = _standard_probes("http://localhost:19000/")
        page = _FakePage(route_probes=probes)
        pw, browser, _ = self._run_with(
            {
                "MAIRON_TEST_BASE": "http://localhost:19000/",
                "MAIRON_TEST_CHROMIUM": "/usr/bin/custom-chromium",
            },
            page,
        )
        self.assertEqual(
            pw.chromium.launch_kwargs,
            {"executable_path": "/usr/bin/custom-chromium", "args": ["--disable-gpu"]},
        )
        self.assertEqual(page.visited_urls, ["http://localhost:19000/"])
        self.assertTrue(browser.closed)

    def test_ipv6_loopback_base_accepted(self):
        base = "http://[::1]:18799/"
        page = _FakePage(route_probes=_standard_probes(base))
        _, browser, _ = self._run_with({"MAIRON_TEST_BASE": base}, page)
        self.assertEqual(page.visited_urls, [base])
        self.assertTrue(browser.closed)

    def test_non_loopback_base_rejected_before_launch(self):
        page = _FakePage()
        browser = _FakeBrowser(page)
        pw = _FakePlaywright(browser)
        module = _load_module(pw)
        with mock.patch.dict(os.environ, {"MAIRON_TEST_BASE": "https://example.com/"}, clear=True):
            with self.assertRaises(AssertionError):
                asyncio.run(module.main())
        self.assertIsNone(pw.chromium.launch_kwargs)
        self.assertFalse(browser.closed)

    def test_external_request_is_aborted_and_fails(self):
        ext = _FakeRoute("https://evil.example/v1/chat", method="POST", post_data_json={"op": "lanes"})
        page = _FakePage(route_probes=_standard_probes() + [ext])
        browser = _FakeBrowser(page)
        pw = _FakePlaywright(browser)
        module = _load_module(pw)
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(AssertionError) as ctx:
                asyncio.run(module.main())
        self.assertTrue(ext.aborted)
        self.assertIn("external request", str(ctx.exception))
        self.assertTrue(browser.closed)

    def test_unexpected_v1_operation_returns_400_and_fails(self):
        bad = _FakeRoute("http://127.0.0.1:18799/v1/chat", method="POST", post_data_json={"op": "delete"})
        page = _FakePage(route_probes=_standard_probes() + [bad])
        browser = _FakeBrowser(page)
        pw = _FakePlaywright(browser)
        module = _load_module(pw)
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(AssertionError) as ctx:
                asyncio.run(module.main())
        self.assertEqual(bad.fulfilled, {"status": 400, "json": {"error": "unexpected fixture operation"}})
        self.assertIn("('/v1/chat', 'delete')", str(ctx.exception))
        self.assertTrue(browser.closed)

    def test_pageerror_causes_failure_and_closes_browser(self):
        page = _FakePage(route_probes=_standard_probes(), trigger_pageerror=RuntimeError("boom"))
        browser = _FakeBrowser(page)
        pw = _FakePlaywright(browser)
        module = _load_module(pw)
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(AssertionError) as ctx:
                asyncio.run(module.main())
        self.assertIn("boom", str(ctx.exception))
        self.assertTrue(browser.closed)

    def test_goto_exception_still_closes_browser(self):
        page = _FakePage(fail_on_goto=RuntimeError("nav failed"))
        browser = _FakeBrowser(page)
        pw = _FakePlaywright(browser)
        module = _load_module(pw)
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(RuntimeError) as ctx:
                asyncio.run(module.main())
        self.assertIn("nav failed", str(ctx.exception))
        self.assertTrue(browser.closed)


if __name__ == "__main__":
    unittest.main()
