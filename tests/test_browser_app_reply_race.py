"""Offline stdlib unit tests for mairon/desktop/tests/browser_app_reply_race.py."""

import argparse
import asyncio
import importlib.util
import io
import sys
import tempfile
import types
import unittest
from contextlib import asynccontextmanager, contextmanager, redirect_stdout
from pathlib import Path
from unittest import mock
from urllib.request import urlopen

MODULE_PATH = (
    Path(__file__).resolve().parents[1]
    / "mairon"
    / "desktop"
    / "tests"
    / "browser_app_reply_race.py"
)


def _load_module():
    playwright_mod = types.ModuleType("playwright")
    async_api_mod = types.ModuleType("playwright.async_api")
    async_api_mod.async_playwright = mock.MagicMock()
    playwright_mod.async_api = async_api_mod
    with mock.patch.dict(
        sys.modules,
        {"playwright": playwright_mod, "playwright.async_api": async_api_mod},
    ):
        spec = importlib.util.spec_from_file_location("browser_app_reply_race", MODULE_PATH)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


class _FakeRequest:
    def __init__(self, method="POST", url="http://127.0.0.1/v1/chat", payload=None):
        self.method = method
        self.url = url
        self.post_data_json = payload


class _FakeRoute:
    def __init__(self, request):
        self.request = request
        self.fulfilled = None

    async def fulfill(self, *, json=None):
        self.fulfilled = json


class _FakeLocator:
    def __init__(self, page, label):
        self._page = page
        self._label = label

    async def click(self):
        self._page.clicks.append(self._label)
        if self._label == "Send in Mairon":
            text = self._page.draft_value
            send_id = f"send-{len(self._page.sent_ids) + 1}"
            self._page.sent_ids.append(send_id)
            self._page.pending_id = send_id
            payload = {
                "op": "app_send",
                "id": send_id,
                "revision": self._page.revision,
                "text": text,
            }
            if len(self._page.sent_ids) == 1:
                resp = await self._page.call_route("POST", "http://127.0.0.1/v1/chat", payload)
                self._page.responses.append(resp)
                self._page.pending_id = None
                self._page.first_status_task = asyncio.create_task(
                    self._page.call_route(
                        "POST",
                        "http://127.0.0.1/v1/chat",
                        {"op": "status", "id": send_id, "wait_ms": 6000},
                    )
                )
            else:
                self._page.second_send_task = asyncio.create_task(
                    self._page.call_route("POST", "http://127.0.0.1/v1/chat", payload)
                )

    async def fill(self, value):
        self._page.draft_value = value

    async def wait_for(self):
        self._page.waits.append(self._label)
        if self._page.second_send_task is not None and self._page.second_send_task.done():
            await self._page._finish_second_send()

    def filter(self, *, has_text):
        return _FakeLocator(self._page, f"{self._label}[{has_text}]")

    async def input_value(self):
        await self._page._finish_second_send()
        return self._page.draft_value

    async def is_enabled(self):
        return True


class _FakePage:
    def __init__(self, revision):
        self.revision = revision
        self.timeout = None
        self.route_pattern = None
        self.route_handler = None
        self.visited = None
        self.clicks = []
        self.waits = []
        self.draft_value = ""
        self.sent_ids = []
        self.pending_id = None
        self.responses = []
        self.first_status_task = None
        self.second_send_task = None
        self.screenshots = []

    def set_default_timeout(self, ms):
        self.timeout = ms

    async def route(self, pattern, handler):
        self.route_pattern = pattern
        self.route_handler = handler

    async def call_route(self, method, url, payload):
        route = _FakeRoute(_FakeRequest(method=method, url=url, payload=payload))
        await self.route_handler(route)
        return route.fulfilled

    async def goto(self, url):
        self.visited = url
        self.lanes_response = await self.call_route(
            "POST", "http://127.0.0.1/v1/chat", {"op": "lanes"}
        )
        self.history_response = await self.call_route(
            "POST", "http://127.0.0.1/v1/chat", {"op": "app_history"}
        )
        self.get_response = await self.call_route(
            "GET", "http://127.0.0.1/v1/health", None
        )

    def get_by_role(self, role, *, name, exact=False):
        return _FakeLocator(self, name)

    def get_by_text(self, text, *, exact=False):
        return _FakeLocator(self, text)

    def get_by_test_id(self, test_id):
        return _FakeLocator(self, test_id)

    async def _finish_second_send(self):
        if self.second_send_task is None:
            return
        resp = await self.second_send_task
        self.responses.append(resp)
        self.second_send_task = None
        self.pending_id = None
        if resp.get("state") != "failed":
            self.draft_value = ""
            status_resp = await self.call_route(
                "POST",
                "http://127.0.0.1/v1/chat",
                {"op": "status", "id": resp["id"], "wait_ms": 6000},
            )
            self.responses.append(status_resp)

    async def evaluate(self, script, arg=None):
        if "localStorage.getItem(key)).id" in script:
            return self.pending_id
        if "localStorage.getItem(key)" in script:
            await self._finish_second_send()
            return self.pending_id
        return None

    @asynccontextmanager
    async def expect_request_finished(self, predicate):
        yield
        if self.first_status_task is not None:
            resp = await self.first_status_task
            self.responses.append(resp)
            self.first_status_task = None
            req = _FakeRequest(
                method="POST",
                url="http://127.0.0.1/v1/chat",
                payload={"op": "status", "id": self.sent_ids[0], "wait_ms": 6000},
            )
            if not predicate(req):
                raise AssertionError("predicate did not match finished status request")

    async def screenshot(self, *, path):
        self.screenshots.append(Path(path))


class _FakeContext:
    def __init__(self, page):
        self.page = page
        self.closed = False

    async def new_page(self):
        return self.page

    async def close(self):
        self.closed = True


class _FakeBrowser:
    def __init__(self, context):
        self.context = context
        self.context_kwargs = None
        self.closed = False

    async def new_context(self, **kwargs):
        self.context_kwargs = kwargs
        return self.context

    async def close(self):
        self.closed = True


class BrowserAppReplyRaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load_module()

    def test_constants_match_contract(self):
        self.assertEqual(self.mod.REVISION, "synthetic-paired-revision")
        self.assertEqual(self.mod.PENDING_KEY, "mairon.desktop.app-history.pending.v1")

    def test_static_site_serves_files_and_shuts_down(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            index = Path(tmpdir) / "index.html"
            index.write_text("ok-reply-race", encoding="utf-8")
            with self.mod.static_site(tmpdir) as url:
                self.assertTrue(url.startswith("http://127.0.0.1:"))
                self.assertTrue(url.endswith("/"))
                with urlopen(f"{url}index.html", timeout=2) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(resp.read().decode("utf-8"), "ok-reply-race")

    def test_exercise_accepted_clears_draft_and_saves_screenshot(self):
        page = _FakePage(self.mod.REVISION)
        context = _FakeContext(page)
        browser = _FakeBrowser(context)
        buf = io.StringIO()
        with tempfile.TemporaryDirectory() as tmpdir:
            evidence = Path(tmpdir)
            with redirect_stdout(buf):
                asyncio.run(self.mod.exercise(browser, "http://127.0.0.1:1/", False, evidence))
            self.assertTrue(context.closed)
            self.assertEqual(browser.context_kwargs["service_workers"], "block")
            self.assertEqual(page.route_pattern, "**/v1/**")
            self.assertEqual(page.timeout, 6000)
            self.assertEqual(page.draft_value, "")
            self.assertEqual(page.get_response, {})
            self.assertEqual(page.lanes_response["lanes"][0]["revision"], self.mod.REVISION)
            self.assertEqual(len(page.history_response["entries"]), 2)
            self.assertEqual(page.screenshots, [evidence / "accepted.png"])
            self.assertIn("acceptance cleared draft", buf.getvalue())

    def test_exercise_definite_failure_keeps_draft_and_saves_screenshot(self):
        page = _FakePage(self.mod.REVISION)
        context = _FakeContext(page)
        browser = _FakeBrowser(context)
        buf = io.StringIO()
        with tempfile.TemporaryDirectory() as tmpdir:
            evidence = Path(tmpdir)
            with redirect_stdout(buf):
                asyncio.run(self.mod.exercise(browser, "http://127.0.0.1:1/", True, evidence))
            self.assertTrue(context.closed)
            self.assertEqual(page.draft_value, "Newer fixture draft")
            self.assertEqual(len(page.history_response["entries"]), 1)
            self.assertEqual(page.screenshots, [evidence / "definite-failure.png"])
            second_resp = next(r for r in page.responses if r.get("id") == "send-2")
            self.assertEqual(second_resp["state"], "failed")
            self.assertEqual(
                second_resp["delivery_failure"], {"kind": "chat_target", "exit": 7}
            )
            self.assertIn("definite failure kept draft", buf.getvalue())

    def test_exercise_closes_context_when_goto_fails(self):
        page = _FakePage(self.mod.REVISION)
        context = _FakeContext(page)
        browser = _FakeBrowser(context)

        async def boom(_url):
            raise RuntimeError("navigation failed")

        page.goto = boom
        with self.assertRaisesRegex(RuntimeError, "navigation failed"):
            asyncio.run(self.mod.exercise(browser, "http://127.0.0.1:1/", False, None))
        self.assertTrue(context.closed)

    def test_main_dispatches_outcomes_and_closes_browser(self):
        for outcome, expected in (
            ("both", [False, True]),
            ("accepted", [False]),
            ("failed", [True]),
        ):
            with self.subTest(outcome=outcome):
                seen = []
                browser = _FakeBrowser(_FakeContext(_FakePage(self.mod.REVISION)))
                playwright = mock.MagicMock()
                playwright.chromium.launch = mock.AsyncMock(return_value=browser)

                @asynccontextmanager
                async def fake_async_playwright():
                    yield playwright

                @contextmanager
                def fake_site(_directory):
                    yield "http://127.0.0.1:9999/"

                async def fake_exercise(b, site, failed, evidence):
                    self.assertIs(b, browser)
                    self.assertEqual(site, "http://127.0.0.1:9999/")
                    self.assertIsNone(evidence)
                    seen.append(failed)

                args = argparse.Namespace(dist=Path("unused"), evidence=None, outcome=outcome)
                with (
                    mock.patch.object(self.mod, "static_site", fake_site),
                    mock.patch.object(self.mod, "async_playwright", fake_async_playwright),
                    mock.patch.object(self.mod, "exercise", fake_exercise),
                ):
                    asyncio.run(self.mod.main(args))

                self.assertEqual(seen, expected)
                self.assertTrue(browser.closed)


if __name__ == "__main__":
    unittest.main()
