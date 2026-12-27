"""Offline stdlib unittest coverage for mairon/desktop/tests/browser_chat.py."""

import importlib.util
import json
import os
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

MODULE_PATH = (
    Path(__file__).resolve().parent.parent / "mairon" / "desktop" / "tests" / "browser_chat.py"
)


def _load_browser_chat(argv=None, env=None):
    """Import browser_chat.py offline by stubbing Playwright and import-time asyncio.run."""
    dispatched = []

    def fake_asyncio_run(coro):
        dispatched.append(coro.cr_code.co_name)
        coro.close()

    fake_playwright = types.ModuleType("playwright")
    fake_async_api = types.ModuleType("playwright.async_api")
    fake_async_api.async_playwright = lambda: None
    fake_playwright.async_api = fake_async_api

    module_name = f"_browser_chat_under_test_{len(dispatched)}_{id(argv)}"
    spec = importlib.util.spec_from_file_location(module_name, MODULE_PATH)
    module = importlib.util.module_from_spec(spec)

    patch_env = os.environ.copy()
    patch_env.pop("MAIRON_TEST_BASE", None)
    if env:
        patch_env.update(env)

    with (
        mock.patch.dict(
            sys.modules,
            {"playwright": fake_playwright, "playwright.async_api": fake_async_api},
        ),
        mock.patch.object(sys, "argv", ["browser_chat.py", *(argv or [])]),
        mock.patch.dict(os.environ, patch_env, clear=True),
        mock.patch("asyncio.run", side_effect=fake_asyncio_run),
    ):
        spec.loader.exec_module(module)

    return module, dispatched


class BrowserChatImportAndConfigTests(unittest.TestCase):
    def test_default_args_and_base_url_dispatch_both_runners(self):
        mod, dispatched = _load_browser_chat()
        self.assertEqual(mod.ARGS.port, 18799)
        self.assertIsNone(mod.ARGS.screenshot)
        self.assertIsNone(mod.ARGS.shortcut_screenshot)
        self.assertEqual(mod.ARGS.browser_channel, "chrome")
        self.assertFalse(mod.ARGS.track_caption_only)
        self.assertEqual(mod.BASE, "http://127.0.0.1:18799/")
        self.assertEqual(dispatched, ["run", "run_thread"])

    def test_track_caption_only_skips_run_and_respects_custom_port(self):
        mod, dispatched = _load_browser_chat(
            argv=["--port", "19001", "--track-caption-only", "--browser-channel", "msedge"]
        )
        self.assertEqual(mod.ARGS.port, 19001)
        self.assertEqual(mod.ARGS.browser_channel, "msedge")
        self.assertTrue(mod.ARGS.track_caption_only)
        self.assertEqual(mod.BASE, "http://127.0.0.1:19001/")
        self.assertEqual(dispatched, ["run_thread"])

    def test_mairon_test_base_env_overrides_port_url(self):
        mod, _ = _load_browser_chat(
            argv=["--port", "19001", "--track-caption-only"],
            env={"MAIRON_TEST_BASE": "http://localhost:24567/custom/"},
        )
        self.assertEqual(mod.BASE, "http://localhost:24567/custom/")

    def test_screenshot_flags_are_captured(self):
        mod, _ = _load_browser_chat(
            argv=[
                "--screenshot",
                "/tmp/thread.png",
                "--shortcut-screenshot",
                "/tmp/shortcuts.png",
                "--track-caption-only",
            ]
        )
        self.assertEqual(mod.ARGS.screenshot, "/tmp/thread.png")
        self.assertEqual(mod.ARGS.shortcut_screenshot, "/tmp/shortcuts.png")


class BrowserChatHelpersTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod, _ = _load_browser_chat(argv=["--track-caption-only"])

    def test_received_media_returns_four_lane_prefixed_entries(self):
        items = self.mod.received_media("mac", "turn-42")
        self.assertEqual(len(items), 4)
        self.assertEqual(
            [item["id"] for item in items],
            ["mac-image", "mac-video", "mac-text", "mac-binary"],
        )
        self.assertEqual(
            [item["kind"] for item in items],
            ["image", "video", "file", "file"],
        )
        self.assertEqual(items[0]["label"], "Synthetic photo")
        self.assertEqual(items[1]["label"], "Synthetic clip")
        self.assertEqual(items[2]["name"], "reply.txt")
        self.assertEqual(items[2]["mime"], "text/plain")
        self.assertEqual(items[2]["size"], len(self.mod.TEXT_REPLY.encode()))
        self.assertEqual(items[3]["name"], "opaque.bin")
        self.assertEqual(items[3]["mime"], "application/octet-stream")
        self.assertEqual(items[3]["size"], len(self.mod.OPAQUE_REPLY))

    def test_received_media_uses_distinct_lane_prefixes(self):
        instinct_ids = [item["id"] for item in self.mod.received_media("instinct", "t1")]
        mac_ids = [item["id"] for item in self.mod.received_media("mac", "t1")]
        self.assertTrue(all(item_id.startswith("instinct-") for item_id in instinct_ids))
        self.assertTrue(all(item_id.startswith("mac-") for item_id in mac_ids))
        self.assertEqual(set(instinct_ids).intersection(mac_ids), set())

    def test_thread_item_defaults_and_independent_mutable_fields(self):
        first = self.mod.thread_item("g-1", 1000, "hello")
        second = self.mod.thread_item("g-2", 2000, "world")

        self.assertEqual(
            first,
            {
                "guid": "g-1",
                "ts": 1000,
                "from_me": False,
                "text": "hello",
                "reply_to": None,
                "reactions": [],
                "attachments": [],
                "edited": False,
                "retracted": False,
                "origin": "external",
                "turn": None,
            },
        )
        first["reactions"].append("thumbs_up")
        first["attachments"].append({"id": "a1"})
        self.assertEqual(second["reactions"], [])
        self.assertEqual(second["attachments"], [])

    def test_thread_item_from_me_and_extra_overrides(self):
        item = self.mod.thread_item(
            "g-9",
            5555,
            "updated",
            from_me=True,
            reply_to="g-1",
            edited=True,
            origin="desktop",
            turn="turn-9",
        )
        self.assertTrue(item["from_me"])
        self.assertEqual(item["reply_to"], "g-1")
        self.assertTrue(item["edited"])
        self.assertEqual(item["origin"], "desktop")
        self.assertEqual(item["turn"], "turn-9")

    def test_thread_page_defaults_and_pagination_flags(self):
        items = [self.mod.thread_item("g-1", 10, "a"), self.mod.thread_item("g-2", 20, "b")]
        default_page = self.mod.thread_page(items, after="c-2")
        self.assertEqual(
            default_page,
            {
                "items": items,
                "next_after": "c-2",
                "prev_before": None,
                "has_earlier": False,
                "has_more": False,
                "epoch": self.mod.EPOCH,
                "server_time": 1765739000000,
            },
        )

        paged = self.mod.thread_page(items, after="c-9", more=True, before="c-1", earlier=True)
        self.assertTrue(paged["has_more"])
        self.assertTrue(paged["has_earlier"])
        self.assertEqual(paged["prev_before"], "c-1")
        self.assertEqual(paged["next_after"], "c-9")

    def test_fixtures_and_lanes_contract(self):
        self.assertGreater(len(self.mod.IMAGE), 0)
        self.assertTrue(self.mod.IMAGE.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertGreater(len(self.mod.VIDEO), 0)

        golden_path = self.mod.ROOT / "fixtures" / "thread_page.json"
        golden_disk = json.loads(golden_path.read_text())
        self.assertEqual(self.mod.GOLDEN, golden_disk)
        self.assertEqual(self.mod.EPOCH, golden_disk["epoch"])
        self.assertIsInstance(self.mod.GOLDEN["items"], list)
        self.assertGreater(len(self.mod.GOLDEN["items"]), 0)

        lanes_by_id = {lane["id"]: lane for lane in self.mod.LANES}
        self.assertEqual(set(lanes_by_id), {"instinct", "mac"})
        self.assertFalse(lanes_by_id["instinct"]["multiple_attachments"])
        self.assertFalse(lanes_by_id["instinct"]["threaded_replies"])
        self.assertTrue(lanes_by_id["mac"]["multiple_attachments"])
        self.assertEqual(lanes_by_id["mac"]["max_attachments"], 20)
        self.assertTrue(lanes_by_id["mac"]["threaded_replies"])


if __name__ == "__main__":
    unittest.main()
