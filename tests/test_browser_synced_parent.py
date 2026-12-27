"""Offline stdlib unittest coverage for mairon/desktop/tests/browser_synced_parent.py."""

import argparse
import asyncio
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = REPO_ROOT / "mairon" / "desktop" / "tests" / "browser_synced_parent.py"


def _load_module():
    playwright_mod = types.ModuleType("playwright")
    async_api_mod = types.ModuleType("playwright.async_api")
    async_api_mod.async_playwright = mock.MagicMock(name="async_playwright")
    async_api_mod.expect = mock.MagicMock(name="expect")
    playwright_mod.async_api = async_api_mod

    spec = importlib.util.spec_from_file_location("browser_synced_parent_under_test", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(
        sys.modules,
        {
            "playwright": playwright_mod,
            "playwright.async_api": async_api_mod,
        },
    ):
        spec.loader.exec_module(module)
    return module


MOD = _load_module()


class BrowserSyncedParentTests(unittest.TestCase):
    def test_constants_match_contract(self):
        self.assertEqual(MOD.CONTRACT, "scope-receipts-v1")
        self.assertTrue(MOD.PARENT_TEXT)
        self.assertTrue(MOD.CHILD_TEXT)
        self.assertTrue(MOD.GRANDCHILD_TEXT)

    def test_quiet_static_suppresses_log_message(self):
        handler = MOD.QuietStatic.__new__(MOD.QuietStatic)
        self.assertIsNone(handler.log_message("GET %s %s", "/", 200))

    def test_loopback_fixture_default_outgoing_chain(self):
        legacy, verified, lanes = MOD.loopback_fixture(REPO_ROOT)

        self.assertNotIn("transcript_proof", legacy)
        self.assertIn("transcript_proof", verified)
        self.assertEqual(legacy["app_reply_links"], verified["app_reply_links"])
        self.assertTrue(all(row["reply_to"] is None for row in legacy["items"]))

        edges = {
            (e["child_id"], e["parent_id"], e["parent_kind"])
            for e in verified["app_reply_links"]["edges"]
        }
        self.assertEqual(
            edges,
            {
                (
                    "00000000-0000-4000-8000-000000000003",
                    "00000000-0000-4000-8000-000000000002",
                    "message_id",
                )
            },
        )
        receipts = verified["transcript_proof"]["same_row_receipts"]
        self.assertEqual(len(receipts), 3)
        self.assertTrue(all(r["direction"] == "out" for r in receipts))
        self.assertIn("lanes", lanes)
        self.assertTrue(lanes["lanes"])

    def test_loopback_fixture_nested_adds_grandchild_edge(self):
        _, verified, _ = MOD.loopback_fixture(REPO_ROOT, nested=True)

        edges = {
            (e["child_id"], e["parent_id"], e["parent_kind"])
            for e in verified["app_reply_links"]["edges"]
        }
        self.assertEqual(
            edges,
            {
                (
                    "00000000-0000-4000-8000-000000000003",
                    "00000000-0000-4000-8000-000000000002",
                    "message_id",
                ),
                (
                    "00000000-0000-4000-8000-000000000004",
                    "00000000-0000-4000-8000-000000000003",
                    "message_id",
                ),
            },
        )
        receipts = verified["transcript_proof"]["same_row_receipts"]
        self.assertEqual(len(receipts), 4)
        self.assertIn(
            "fixture-grandchild",
            {r["canonical_guid"] for r in receipts},
        )

    def test_loopback_fixture_incoming_pairs_answers_and_keeps_generic_row(self):
        _, verified, _ = MOD.loopback_fixture(REPO_ROOT, incoming=True)

        edges = {
            (e["child_id"], e["parent_id"], e["parent_kind"])
            for e in verified["app_reply_links"]["edges"]
        }
        self.assertEqual(
            edges,
            {
                (
                    "00000000-0000-4000-8000-000000000003",
                    "00000000-0000-4000-8000-000000000002",
                    "reply_id",
                )
            },
        )
        receipts = verified["transcript_proof"]["same_row_receipts"]
        self.assertEqual(len(receipts), 5)
        self.assertEqual(
            sum(1 for r in receipts if r["direction"] == "in"),
            2,
        )
        self.assertEqual(
            sum(1 for r in receipts if r["direction"] == "out"),
            3,
        )
        guids = {row["guid"] for row in verified["items"]}
        self.assertIn("fixture-generic-incoming", guids)

    def test_loopback_fixture_rotated_capture_changes_binding_and_receipts(self):
        rotated = {}
        _, verified, lanes = MOD.loopback_fixture(
            REPO_ROOT,
            incoming=True,
            rotated_capture=rotated,
        )

        self.assertEqual(set(rotated.keys()), {"lanes", "verified"})
        old_scope = lanes["lanes"][0]["transcript_scope"]
        new_scope = rotated["lanes"]["lanes"][0]["transcript_scope"]
        self.assertEqual(old_scope["revision"], new_scope["revision"])
        self.assertEqual(old_scope["epoch"], new_scope["epoch"])
        self.assertNotEqual(
            old_scope["provenanceBinding"],
            new_scope["provenanceBinding"],
        )

        old_receipts = verified["transcript_proof"]["same_row_receipts"]
        new_receipts = rotated["verified"]["transcript_proof"]["same_row_receipts"]
        self.assertTrue(
            {r["receipt"] for r in old_receipts}.isdisjoint(
                r["receipt"] for r in new_receipts
            )
        )

    def test_loopback_fixture_rotated_capture_requires_incoming(self):
        with self.assertRaises(AssertionError):
            MOD.loopback_fixture(REPO_ROOT, incoming=False, rotated_capture={})

    def test_run_writes_incoming_fixture_then_requires_built_desktop(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "incoming.json"
            args = argparse.Namespace(
                repo=REPO_ROOT,
                case=["incoming"],
                screenshot_dir=None,
                incoming_fixture_out=out_path,
            )
            with self.assertRaisesRegex(AssertionError, "Build desktop before running"):
                asyncio.run(MOD.run(args))

            self.assertTrue(out_path.is_file())
            payload = json.loads(out_path.read_text())
            self.assertEqual(
                set(payload.keys()),
                {"legacy", "verified", "lanes", "rotated"},
            )


if __name__ == "__main__":
    unittest.main()
