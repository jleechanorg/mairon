"""Offline stdlib unit tests for mairon/desktop/tests/browser_queue.py."""
import asyncio
import importlib.util
import os
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = REPO_ROOT / "mairon" / "desktop" / "tests" / "browser_queue.py"


def load_browser_queue(env=None, argv=None):
    """Load browser_queue.py offline with stubbed playwright and skipped asyncio.run."""
    playwright_pkg = types.ModuleType("playwright")
    async_api_mod = types.ModuleType("playwright.async_api")
    async_api_mod.async_playwright = mock.MagicMock()

    spec = importlib.util.spec_from_file_location("mairon_browser_queue_under_test", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    env_patch = {} if env is None else env
    argv_patch = ["browser_queue.py"] if argv is None else argv

    def _close_coro(coro):
        coro.close()

    with mock.patch.dict(
        sys.modules,
        {"playwright": playwright_pkg, "playwright.async_api": async_api_mod},
    ), mock.patch.dict(os.environ, env_patch, clear=False), mock.patch.object(
        sys, "argv", argv_patch
    ), mock.patch.object(asyncio, "run", side_effect=_close_coro):
        if env is None and "MAIRON_TEST_BASE" in os.environ:
            os.environ.pop("MAIRON_TEST_BASE")
        spec.loader.exec_module(module)
    return module


class _FakeRequest:
    def __init__(self, url, method="POST", post_data_json=None):
        self.url = url
        self.method = method
        self.post_data_json = post_data_json


class _FakeRoute:
    def __init__(self, url, method="POST", post_data_json=None):
        self.request = _FakeRequest(url, method=method, post_data_json=post_data_json)
        self.fulfilled = []
        self.aborted = False

    async def fulfill(self, *, status=200, json=None):
        self.fulfilled.append({"status": status, "json": json})

    async def abort(self):
        self.aborted = True


class _FakePage:
    def __init__(self):
        self.routes = {}
        self.default_timeout = None

    async def route(self, pattern, handler):
        self.routes[pattern] = handler

    def set_default_timeout(self, ms):
        self.default_timeout = ms


class _FakeContext:
    def __init__(self, page):
        self._page = page

    async def new_page(self):
        return self._page


class _FakeBrowser:
    def __init__(self, context):
        self._context = context
        self.calls = []

    async def new_context(self, **kwargs):
        self.calls.append(kwargs)
        return self._context


class TestBrowserQueueOffline(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.mod = load_browser_queue(env=None, argv=["browser_queue.py", "--port", "19001"])

    def test_base_url_uses_port_flag_and_env_override(self):
        self.assertEqual(self.mod.BASE, "http://127.0.0.1:19001/")
        overridden = load_browser_queue(
            env={"MAIRON_TEST_BASE": "http://127.0.0.1:22222/custom/"},
            argv=["browser_queue.py", "--port", "19001"],
        )
        self.assertEqual(overridden.BASE, "http://127.0.0.1:22222/custom/")

    def test_card_defaults_and_overrides(self):
        default_card = self.mod.card("Routine review")
        self.assertEqual(default_card["repository"], "synthetic/repo")
        self.assertEqual(default_card["title"], "Routine review")
        self.assertEqual(default_card["head"], self.mod.HEAD)
        self.assertEqual(len(default_card["head"]), 40)
        self.assertTrue(default_card["decisions"])
        self.assertFalse(default_card["needsDecision"])
        self.assertIsNone(default_card["decision"])
        self.assertFalse(default_card["draft"])
        self.assertEqual(default_card["evidence"], [])

        custom_card = self.mod.card(
            "Needs owner sign-off",
            needs=True,
            decisions=False,
            decision="approved",
            draft=True,
        )
        self.assertTrue(custom_card["needsDecision"])
        self.assertFalse(custom_card["decisions"])
        self.assertEqual(custom_card["decision"], "approved")
        self.assertTrue(custom_card["draft"])

    async def test_new_page_blocks_service_workers_and_sets_timeout(self):
        page = _FakePage()
        context = _FakeContext(page)
        browser = _FakeBrowser(context)
        got_ctx, got_page = await self.mod.new_page(browser)
        self.assertIs(got_ctx, context)
        self.assertIs(got_page, page)
        self.assertEqual(browser.calls, [{"service_workers": "block"}])
        self.assertEqual(page.default_timeout, 5000)

    async def test_cmux_get_states_and_failures(self):
        page = _FakePage()
        cmux_cfg = {
            "config_state": "ready",
            "config_revision": 2,
            "workspaces": [{"id": "ws-1", "label": "Build", "status": "ok"}],
            "fail_get_calls": [2],
            "conflict_get_calls": [3],
            "refresh_status_on_second_get": True,
        }
        state = await self.mod.install_routes(page, cmux=cmux_cfg)
        handler = page.routes["**/v1/**"]

        r1 = _FakeRoute("http://127.0.0.1:19001/v1/cmux?check=1", method="GET")
        await handler(r1)
        self.assertEqual(r1.fulfilled[0]["status"], 200)
        self.assertEqual(r1.fulfilled[0]["json"]["state"], "partial")
        self.assertEqual(r1.fulfilled[0]["json"]["config_revision"], 2)

        r2 = _FakeRoute("http://127.0.0.1:19001/v1/cmux", method="GET")
        await handler(r2)
        self.assertEqual(r2.fulfilled[0]["status"], 503)

        r3 = _FakeRoute("http://127.0.0.1:19001/v1/cmux", method="GET")
        await handler(r3)
        self.assertEqual(r3.fulfilled[0]["json"]["state"], "authorization_changed")
        self.assertEqual(r3.fulfilled[0]["json"]["config_revision"], 3)

        r4 = _FakeRoute("http://127.0.0.1:19001/v1/cmux", method="GET")
        await handler(r4)
        self.assertEqual(r4.fulfilled[0]["json"]["workspaces"][0]["status_state"], "fresh")
        self.assertIn("status_observed_at", r4.fulfilled[0]["json"]["workspaces"][0])
        self.assertEqual(state["cmux_get_calls"], 4)

    async def test_cmux_authorize_updates_revision_and_rejects_stale_revision(self):
        page = _FakePage()
        state = await self.mod.install_routes(page)
        handler = page.routes["**/v1/**"]

        get_initial = _FakeRoute("http://127.0.0.1:19001/v1/cmux", method="GET")
        await handler(get_initial)
        self.assertEqual(get_initial.fulfilled[0]["json"]["state"], "unconfigured")

        stale = _FakeRoute(
            "http://127.0.0.1:19001/v1/cmux",
            method="POST",
            post_data_json={"op": "authorize", "expected_revision": 99, "workspaces": []},
        )
        await handler(stale)
        self.assertEqual(stale.fulfilled[0]["status"], 409)

        ws = [{"id": "00000000-0000-4000-8000-000000000002", "label": "Linux"}]
        ok = _FakeRoute(
            "http://127.0.0.1:19001/v1/cmux",
            method="POST",
            post_data_json={"op": "authorize", "expected_revision": 0, "workspaces": ws},
        )
        await handler(ok)
        self.assertEqual(ok.fulfilled[0]["status"], 200)
        self.assertEqual(ok.fulfilled[0]["json"]["config_revision"], 1)
        self.assertEqual(ok.fulfilled[0]["json"]["config_state"], "ready")
        self.assertEqual(len(state["cmux_saves"]), 2)

        clear = _FakeRoute(
            "http://127.0.0.1:19001/v1/cmux",
            method="POST",
            post_data_json={"op": "authorize", "expected_revision": 1, "workspaces": []},
        )
        await handler(clear)
        get_empty = _FakeRoute("http://127.0.0.1:19001/v1/cmux", method="GET")
        await handler(get_empty)
        self.assertEqual(get_empty.fulfilled[0]["json"]["state"], "empty")

    async def test_work_list_modes_and_unknown_operation(self):
        jobs = [{"id": "job-1", "status": "running"}]
        modes = {1: "ok", 2: "offline", 3: "hold"}
        page = _FakePage()
        state = await self.mod.install_routes(page, jobs=jobs, list_mode=lambda n: modes[n])
        handler = page.routes["**/v1/**"]

        r_ok = _FakeRoute("http://127.0.0.1:19001/v1/work", post_data_json={"op": "list"})
        await handler(r_ok)
        self.assertEqual(r_ok.fulfilled[0]["json"], {"jobs": jobs})

        r_off = _FakeRoute("http://127.0.0.1:19001/v1/work", post_data_json={"op": "list"})
        await handler(r_off)
        self.assertEqual(r_off.fulfilled[0]["status"], 503)

        r_hold = _FakeRoute("http://127.0.0.1:19001/v1/work", post_data_json={"op": "list"})
        await handler(r_hold)
        self.assertTrue(r_hold.aborted)
        self.assertEqual(state["list_calls"], 3)

        r_bad = _FakeRoute("http://127.0.0.1:19001/v1/work", post_data_json={"op": "bogus"})
        await handler(r_bad)
        self.assertEqual(r_bad.fulfilled[0]["status"], 400)

    async def test_work_submit_default_and_custom_uncertain_retry(self):
        page_default = _FakePage()
        state_default = await self.mod.install_routes(page_default)
        handler_default = page_default.routes["**/v1/**"]
        req = {
            "op": "submit",
            "id": "req-1",
            "host": "mac",
            "kind": "check",
            "payload": "run checks",
        }
        r = _FakeRoute("http://127.0.0.1:19001/v1/work", post_data_json=req)
        await handler_default(r)
        self.assertEqual(r.fulfilled[0]["status"], 200)
        self.assertEqual(r.fulfilled[0]["json"]["job"]["status"], "queued")
        self.assertEqual(state_default["accepted_job"]["id"], "req-1")

        def submit_fn(count, body):
            if count == 1:
                return "uncertain"
            return {"id": body["id"], "status": "queued", "host": body["host"]}

        page_retry = _FakePage()
        state_retry = await self.mod.install_routes(page_retry, submit=submit_fn)
        handler_retry = page_retry.routes["**/v1/**"]

        r1 = _FakeRoute("http://127.0.0.1:19001/v1/work", post_data_json=req)
        await handler_retry(r1)
        self.assertEqual(r1.fulfilled[0]["status"], 502)

        r2 = _FakeRoute("http://127.0.0.1:19001/v1/work", post_data_json=req)
        await handler_retry(r2)
        self.assertEqual(r2.fulfilled[0]["status"], 200)
        self.assertEqual(state_retry["submissions"][0]["id"], state_retry["submissions"][1]["id"])
        self.assertEqual(state_retry["accepted_job"]["host"], "mac")

    async def test_chat_reviews_lanes_and_unknown_operation(self):
        cards = [self.mod.card("PR #1", needs=True)]
        page = _FakePage()
        await self.mod.install_routes(page, cards=cards)
        handler = page.routes["**/v1/**"]

        r_reviews = _FakeRoute("http://127.0.0.1:19001/v1/chat", post_data_json={"op": "reviews"})
        await handler(r_reviews)
        self.assertEqual(r_reviews.fulfilled[0]["json"], {"cards": cards, "history": [], "errors": []})

        r_lanes = _FakeRoute("http://127.0.0.1:19001/v1/chat", post_data_json={"op": "lanes"})
        await handler(r_lanes)
        lane_ids = [lane["id"] for lane in r_lanes.fulfilled[0]["json"]["lanes"]]
        self.assertEqual(lane_ids, ["instinct", "mac"])

        r_unknown = _FakeRoute("http://127.0.0.1:19001/v1/chat", post_data_json={"op": "unknown"})
        await handler(r_unknown)
        self.assertEqual(r_unknown.fulfilled[0]["status"], 400)


if __name__ == "__main__":
    unittest.main()
