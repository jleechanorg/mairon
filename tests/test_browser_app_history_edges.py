"""Offline stdlib unit tests for mairon/desktop/tests/browser_app_history_edges.py."""

import asyncio
import importlib.util
import io
import sys
import types
import unittest
import uuid
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

MODULE_PATH = (
    Path(__file__).resolve().parent.parent
    / "mairon"
    / "desktop"
    / "tests"
    / "browser_app_history_edges.py"
)


def _load_module():
    fake_playwright = types.ModuleType("playwright")
    fake_async_api = types.ModuleType("playwright.async_api")
    fake_async_api.Error = RuntimeError
    fake_async_api.async_playwright = lambda: None
    fake_playwright.async_api = fake_async_api

    spec = importlib.util.spec_from_file_location("browser_app_history_edges", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(
        sys.modules,
        {"playwright": fake_playwright, "playwright.async_api": fake_async_api},
    ):
        spec.loader.exec_module(module)
    return module


bhe = _load_module()


class _FakeLocator:
    def __init__(self, name, events):
        self._name = name
        self._events = events

    async def click(self):
        self._events.append(("click", self._name))


class _FakePage:
    def __init__(self):
        self.events = []

    async def goto(self, url):
        self.events.append(("goto", url))

    def get_by_role(self, role, name, exact=False):
        self.events.append(("role", role, name, exact))
        return _FakeLocator(name, self.events)


class BrowserAppHistoryEdgesTests(unittest.TestCase):
    def test_make_id_returns_deterministic_uuid_string(self):
        self.assertEqual(bhe.make_id(0), str(uuid.UUID(int=0)))
        self.assertEqual(bhe.make_id(1), "00000000-0000-0000-0000-000000000001")
        self.assertEqual(bhe.make_id(42), str(uuid.UUID(int=42)))

    def test_row_root_turn_includes_exact_answer_only_for_id_1(self):
        root = bhe.row(1, "Parent prompt")
        self.assertEqual(
            root,
            {
                "id": bhe.make_id(1),
                "accepted_at": 1,
                "parent_id": None,
                "parent_kind": None,
                "state": "accepted",
                "text": "Parent prompt",
                "answer": "Exact visible answer",
            },
        )

        later = bhe.row(7, "Standalone later")
        self.assertIsNone(later["parent_id"])
        self.assertIsNone(later["parent_kind"])
        self.assertIsNone(later["answer"])

    def test_row_with_parent_sets_reply_id_parent_kind(self):
        child = bhe.row(3, "Follow-up", parent=2)
        self.assertEqual(child["id"], bhe.make_id(3))
        self.assertEqual(child["accepted_at"], 3)
        self.assertEqual(child["parent_id"], bhe.make_id(2))
        self.assertEqual(child["parent_kind"], "reply_id")
        self.assertEqual(child["state"], "accepted")
        self.assertEqual(child["text"], "Follow-up")
        self.assertIsNone(child["answer"])

    def test_enter_navigates_when_url_given_and_clicks_chat_then_mairon(self):
        page = _FakePage()
        asyncio.run(bhe.enter(page, "http://127.0.0.1:18765/"))
        self.assertEqual(
            page.events,
            [
                ("goto", "http://127.0.0.1:18765/"),
                ("role", "button", "Chat", True),
                ("click", "Chat"),
                ("role", "button", "Mairon", True),
                ("click", "Mairon"),
            ],
        )

    def test_enter_skips_goto_when_url_omitted(self):
        page = _FakePage()
        asyncio.run(bhe.enter(page))
        self.assertEqual(
            page.events,
            [
                ("role", "button", "Chat", True),
                ("click", "Chat"),
                ("role", "button", "Mairon", True),
                ("click", "Mairon"),
            ],
        )

    def test_main_rejects_out_of_range_ports(self):
        for bad_port in ("1024", "65536", "0"):
            with self.subTest(port=bad_port):
                err = io.StringIO()
                with (
                    mock.patch.object(sys, "argv", ["prog", bad_port, "pairing"]),
                    redirect_stderr(err),
                ):
                    with self.assertRaises(SystemExit) as ctx:
                        bhe.main()
                self.assertEqual(ctx.exception.code, 2)
                self.assertIn("Expected a local fixture port and target", err.getvalue())

    def test_main_requires_retired_for_assembly_mode(self):
        err = io.StringIO()
        with (
            mock.patch.object(sys, "argv", ["prog", "18000", "assembly"]),
            redirect_stderr(err),
        ):
            with self.assertRaises(SystemExit) as ctx:
                bhe.main()
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("Expected a local fixture port and target", err.getvalue())

    def test_main_dispatches_valid_pairing_and_assembly_args(self):
        calls = []

        async def fake_exercise(url, mode, retired, evidence):
            calls.append((url, mode, retired, evidence))

        out = io.StringIO()
        with (
            mock.patch.object(bhe, "exercise", side_effect=fake_exercise),
            mock.patch.object(
                sys,
                "argv",
                ["prog", "18001", "pairing", "--evidence", "/tmp/shot.png"],
            ),
            redirect_stdout(out),
        ):
            bhe.main()
        self.assertEqual(
            calls,
            [("http://127.0.0.1:18001/", "pairing", None, "/tmp/shot.png")],
        )
        self.assertIn("running pairing against loopback", out.getvalue())

        calls.clear()
        with (
            mock.patch.object(bhe, "exercise", side_effect=fake_exercise),
            mock.patch.object(
                sys,
                "argv",
                ["prog", "18002", "assembly", "--retired", "old-id"],
            ),
            redirect_stdout(io.StringIO()),
        ):
            bhe.main()
        self.assertEqual(
            calls,
            [("http://127.0.0.1:18002/", "assembly", "old-id", None)],
        )

    def test_exercise_routes_pairing_and_assembly_to_browser_cases(self):
        browser = mock.Mock()
        browser.close = mock.AsyncMock()
        chromium = mock.Mock()
        chromium.launch = mock.AsyncMock(return_value=browser)
        pw = mock.Mock(chromium=chromium)

        class _FakePWCM:
            async def __aenter__(self):
                return pw

            async def __aexit__(self, *_):
                return False

        pairing_mock = mock.AsyncMock()
        assembly_mock = mock.AsyncMock()
        with (
            mock.patch.object(bhe, "async_playwright", return_value=_FakePWCM()),
            mock.patch.object(bhe, "pairing_case", pairing_mock),
            mock.patch.object(bhe, "assembly_case", assembly_mock),
        ):
            asyncio.run(bhe.exercise("http://127.0.0.1:19000/", "pairing", None, "ev.png"))
            asyncio.run(bhe.exercise("http://127.0.0.1:19000/", "assembly", "ret-1", None))

        pairing_mock.assert_awaited_once_with(browser, "http://127.0.0.1:19000/", "ev.png")
        assembly_mock.assert_awaited_once_with(browser, "http://127.0.0.1:19000/", "ret-1")
        self.assertEqual(browser.close.await_count, 2)

    def test_exercise_receipt_mode_reopens_persistent_context_twice(self):
        ctx1 = mock.Mock()
        ctx1.close = mock.AsyncMock()
        ctx2 = mock.Mock()
        chromium = mock.Mock()
        chromium.launch_persistent_context = mock.AsyncMock(side_effect=[ctx1, ctx2])
        pw = mock.Mock(chromium=chromium)

        class _FakePWCM:
            async def __aenter__(self):
                return pw

            async def __aexit__(self, *_):
                return False

        receipt_mock = mock.AsyncMock(return_value=("hello text", 1))
        recover_mock = mock.AsyncMock()
        with (
            mock.patch.object(bhe, "async_playwright", return_value=_FakePWCM()),
            mock.patch.object(bhe, "receipt_case", receipt_mock),
            mock.patch.object(bhe, "recover_receipt", recover_mock),
        ):
            asyncio.run(bhe.exercise("http://127.0.0.1:19001/", "receipt", None, None))

        self.assertEqual(chromium.launch_persistent_context.await_count, 2)
        first_profile = chromium.launch_persistent_context.await_args_list[0].args[0]
        second_profile = chromium.launch_persistent_context.await_args_list[1].args[0]
        self.assertEqual(first_profile, second_profile)
        receipt_mock.assert_awaited_once_with(ctx1, "http://127.0.0.1:19001/")
        ctx1.close.assert_awaited_once()
        recover_mock.assert_awaited_once_with(ctx2, "http://127.0.0.1:19001/", "hello text")


if __name__ == "__main__":
    unittest.main()
