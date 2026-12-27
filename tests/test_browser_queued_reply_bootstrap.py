"""Offline unit tests for mairon/desktop/tests/browser_queued_reply_bootstrap.py."""

import asyncio
import importlib.util
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest import mock


MODULE_PATH = (
    Path(__file__).resolve().parents[1]
    / "mairon"
    / "desktop"
    / "tests"
    / "browser_queued_reply_bootstrap.py"
)


def _load_module():
    fake_pw = types.ModuleType("playwright")
    fake_async_api = types.ModuleType("playwright.async_api")
    fake_async_api.async_playwright = mock.MagicMock()
    fake_pw.async_api = fake_async_api

    spec = importlib.util.spec_from_file_location(
        "browser_queued_reply_bootstrap_sut", MODULE_PATH
    )
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(
        sys.modules,
        {"playwright": fake_pw, "playwright.async_api": fake_async_api},
    ):
        spec.loader.exec_module(module)
    return module


class _FakeRoute:
    def __init__(self, url, method="POST", body=None):
        self.request = types.SimpleNamespace(
            url=url, method=method, post_data_json=body
        )
        self.actions = []

    async def abort(self):
        self.actions.append(("abort",))

    async def continue_(self):
        self.actions.append(("continue_",))

    async def fulfill(self, status=200, json=None):
        self.actions.append(("fulfill", status, json))


class _FakeLocator:
    def __init__(
        self,
        *,
        visible=False,
        enabled=False,
        on_click=None,
        on_wait_for=None,
    ):
        self._visible = visible
        self._enabled = enabled
        self._on_click = on_click
        self._on_wait_for = on_wait_for
        self.clicks = 0

    def get_by_text(self, text, exact=False):
        return self

    def get_by_role(self, role, name=None, exact=False):
        return self

    def filter(self, has=None):
        return self

    async def wait_for(self, timeout=None):
        if self._on_wait_for is not None:
            await self._on_wait_for()

    async def is_visible(self):
        return self._visible() if callable(self._visible) else self._visible

    async def is_enabled(self):
        return self._enabled() if callable(self._enabled) else self._enabled

    async def click(self):
        self.clicks += 1
        if self._on_click is not None:
            await self._on_click()


class _FakePage:
    def __init__(self, state):
        self._state = state
        self.goto_calls = []

    def locator(self, selector):
        if selector == ".chat-lane":
            return self._state["lane_loc"]
        if selector == ".chat-exchange":
            return _ExchangeLocator(self._state)
        raise AssertionError(f"Unexpected selector: {selector}")

    def get_by_text(self, text, exact=False):
        return text

    async def goto(self, url, wait_until=None, timeout=None):
        self.goto_calls.append((url, wait_until, timeout))
        await self._state["on_goto"]()

    async def evaluate(self, script):
        assert "mairon.desktop.chat.v1" in script
        return self._state["cached_turns"]


class _ExchangeLocator:
    def __init__(self, state):
        self._state = state

    def filter(self, has=None):
        if has == "queued reply check":
            return self._state["reply_loc"]
        if has == "plain queued control":
            return self._state["plain_loc"]
        raise AssertionError(f"Unexpected filter target: {has}")


class _FakeContext:
    def __init__(self, page):
        self._page = page
        self.init_scripts = []
        self.route_handler = None

    async def add_init_script(self, script):
        self.init_scripts.append(script)

    async def new_page(self):
        return self._page

    async def route(self, pattern, handler):
        assert pattern == "**/*"
        self.route_handler = handler


class _FakeBrowser:
    def __init__(self, context):
        self._context = context
        self.closed = False

    async def new_context(self, service_workers=None):
        assert service_workers == "block"
        return self._context

    async def close(self):
        self.closed = True


class _FakePlaywrightCM:
    def __init__(self, browser):
        self._browser = browser
        self.launch_kwargs = None

    async def __aenter__(self):
        return types.SimpleNamespace(
            chromium=types.SimpleNamespace(launch=self._launch)
        )

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def _launch(self, **kwargs):
        self.launch_kwargs = kwargs
        return self._browser


class BrowserQueuedReplyBootstrapTests(unittest.TestCase):
    def setUp(self):
        self.mod = _load_module()

    def test_static_fixture_silences_logs_and_rejects_post(self):
        handler = object.__new__(self.mod.StaticFixture)
        handler.send_error = mock.MagicMock()

        self.assertIsNone(handler.log_message("GET %s", "/"))
        handler.do_POST()
        handler.send_error.assert_called_once_with(405)

    def test_main_requires_index_html(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(sys, "argv", ["prog", "--dist", tmp]):
                with self.assertRaises(AssertionError):
                    self.mod.main()

    def test_main_starts_loopback_server_and_cleans_up_on_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            dist = Path(tmp)
            (dist / "index.html").write_text("<html></html>", encoding="utf-8")

            fake_server = mock.MagicMock()
            fake_server.server_port = 43210
            fake_thread = mock.MagicMock()
            captured = {}

            async def fake_check(root, browser_path):
                captured["root"] = root
                captured["browser"] = browser_path
                raise RuntimeError("boom")

            with mock.patch.object(
                sys,
                "argv",
                ["prog", "--dist", str(dist), "--browser", "/opt/chrome"],
            ), mock.patch.object(
                self.mod.http.server,
                "ThreadingHTTPServer",
                return_value=fake_server,
            ) as server_cls, mock.patch.object(
                self.mod.threading, "Thread", return_value=fake_thread
            ), mock.patch.object(
                self.mod, "check", side_effect=fake_check
            ):
                with self.assertRaisesRegex(RuntimeError, "boom"):
                    self.mod.main()

            self.assertEqual(server_cls.call_args.args[0], ("127.0.0.1", 0))
            fake_thread.start.assert_called_once_with()
            self.assertEqual(captured["root"], "http://127.0.0.1:43210")
            self.assertEqual(captured["browser"], "/opt/chrome")
            fake_server.shutdown.assert_called_once_with()
            fake_server.server_close.assert_called_once_with()

    def test_check_happy_path_and_route_matrix(self):
        revision = "a" * 64
        uid = "dd4bd4e8-79cf-4916-8329-78b6e2fdda11"
        quote = {
            "lane": "instinct",
            "kind": "reply_id",
            "id": "synthetic-parent:reply",
        }
        expected_turn = {
            "id": uid,
            "lane": "instinct",
            "text": "queued reply check",
            "state": "queued",
            "revision": revision,
            "createdAt": 1797672675122,
            "replyTo": quote,
            "replyRevision": revision,
            "replyText": "synthetic parent text",
        }
        root = "http://127.0.0.1:50000"
        full_lanes_task = {}
        full_lanes_route = _FakeRoute(f"{root}/v1/chat", body={"op": "lanes"})
        route_results = {}

        async def on_goto():
            handler = context.route_handler
            ext = _FakeRoute("https://example.com/x", method="GET")
            await handler(ext)
            route_results["ext"] = ext.actions

            static_ok = _FakeRoute(f"{root}/assets/app.js", method="GET")
            await handler(static_ok)
            route_results["static_ok"] = static_ok.actions

            other_get = _FakeRoute(f"{root}/api/health", method="GET")
            await handler(other_get)
            route_results["other_get"] = other_get.actions

            bad_post = _FakeRoute(f"{root}/v1/other", method="POST", body={})
            await handler(bad_post)
            route_results["bad_post"] = bad_post.actions

            scope_route = _FakeRoute(
                f"{root}/v1/chat", body={"op": "lanes", "scope": "instinct"}
            )
            await handler(scope_route)
            route_results["scope"] = scope_route.actions

            full_lanes_task["task"] = asyncio.create_task(handler(full_lanes_route))
            await asyncio.sleep(0)

            thread_route = _FakeRoute(f"{root}/v1/chat", body={"op": "thread"})
            await handler(thread_route)
            route_results["thread"] = thread_route.actions

            status_route = _FakeRoute(
                f"{root}/v1/chat", body={"op": "status", "id": uid}
            )
            await handler(status_route)
            route_results["status"] = status_route.actions

            unknown_route = _FakeRoute(f"{root}/v1/chat", body={"op": "unknown"})
            await handler(unknown_route)
            route_results["unknown"] = unknown_route.actions

        async def on_send_click():
            send_route = _FakeRoute(
                f"{root}/v1/chat",
                body={
                    "op": "send",
                    "id": uid,
                    "text": expected_turn["text"],
                    "lane": "instinct",
                    "revision": revision,
                    "reply_to": quote,
                },
            )
            await context.route_handler(send_route)
            route_results["send"] = send_route.actions
            await full_lanes_task["task"]

        state = {
            "lane_loc": _FakeLocator(),
            "plain_loc": _FakeLocator(visible=True, enabled=True),
            "reply_loc": _FakeLocator(
                visible=True, enabled=False, on_click=on_send_click
            ),
            "cached_turns": [expected_turn],
            "on_goto": on_goto,
        }
        page = _FakePage(state)
        context = _FakeContext(page)
        browser = _FakeBrowser(context)
        pw_cm = _FakePlaywrightCM(browser)

        with mock.patch.object(self.mod, "async_playwright", return_value=pw_cm):
            asyncio.run(self.mod.check(root, "/usr/bin/chromium"))

        self.assertTrue(browser.closed)
        self.assertEqual(pw_cm.launch_kwargs["executable_path"], "/usr/bin/chromium")
        self.assertTrue(pw_cm.launch_kwargs["headless"])
        self.assertEqual(route_results["ext"], [("abort",)])
        self.assertEqual(route_results["static_ok"], [("continue_",)])
        self.assertEqual(route_results["other_get"], [("fulfill", 200, {})])
        self.assertEqual(route_results["bad_post"], [("abort",)])
        self.assertEqual(route_results["unknown"], [("abort",)])
        self.assertEqual(
            route_results["thread"],
            [("fulfill", 400, {"error": "invalid operation"})],
        )
        self.assertEqual(route_results["scope"][0][0], "fulfill")
        self.assertEqual(route_results["status"][0][1], 200)
        self.assertEqual(route_results["send"][0][2]["state"], "pending")
        self.assertEqual(len(full_lanes_route.actions), 1)
        self.assertEqual(full_lanes_route.actions[0][0], "fulfill")
        self.assertEqual(state["reply_loc"].clicks, 1)
        self.assertIn("mairon.desktop.chat.v1", context.init_scripts[0])
        self.assertIn(uid, context.init_scripts[0])

    def test_check_raises_if_partial_discovery_enables_reply_send(self):
        root = "http://127.0.0.1:50001"
        full_lanes_task = {}

        async def on_goto():
            handler = context.route_handler
            await handler(
                _FakeRoute(
                    f"{root}/v1/chat", body={"op": "lanes", "scope": "instinct"}
                )
            )
            full_lanes_task["task"] = asyncio.create_task(
                handler(_FakeRoute(f"{root}/v1/chat", body={"op": "lanes"}))
            )
            await asyncio.sleep(0)

        state = {
            "lane_loc": _FakeLocator(),
            "plain_loc": _FakeLocator(visible=True, enabled=True),
            "reply_loc": _FakeLocator(visible=True, enabled=True),
            "cached_turns": [],
            "on_goto": on_goto,
        }
        page = _FakePage(state)
        context = _FakeContext(page)
        browser = _FakeBrowser(context)
        pw_cm = _FakePlaywrightCM(browser)

        with mock.patch.object(self.mod, "async_playwright", return_value=pw_cm):
            with self.assertRaisesRegex(
                AssertionError, "Partial discovery offered a reply send"
            ):
                asyncio.run(self.mod.check(root, None))

        self.assertTrue(browser.closed)
        self.assertEqual(state["reply_loc"].clicks, 1)


if __name__ == "__main__":
    unittest.main()
