#!/usr/bin/env python3
"""Offline edge-case unit tests for scripts/mairon_chat_replay.py."""
from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import mairon_chat_replay as mod


class FakeRelay:
    """In-memory stand-in for Relay supporting scripted status responses."""

    def __init__(self, states=None):
        self.states = list(states or [])
        self.posts = []

    def post(self, body, raw=False):
        self.posts.append((body, raw))
        if body["op"] == "send":
            return 200, {"state": "pending", "id": body["id"]}, "application/json"
        if body["op"] == "status":
            state = self.states.pop(0) if self.states else "waiting"
            return 200, {"state": state, "id": body["id"]}, "application/json"
        raise AssertionError(f"Unexpected op: {body['op']}")


class TestFakeImsg(unittest.TestCase):
    def test_chats_returns_synthetic_peer_metadata(self):
        imsg = mod.FakeImsg()
        result = imsg(["imsg", "chats"])
        self.assertEqual(result.returncode, 0)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["id"], 7)
        self.assertEqual(payload["identifier"], mod.PEER)
        self.assertEqual(payload["service"], "iMessage")

    def test_send_records_command_and_returns_empty_json(self):
        imsg = mod.FakeImsg(send_delay=0.0)
        cmd = ["imsg", "send", "--to", mod.PEER, "--text", "hi"]
        result = imsg(cmd)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout), {})
        self.assertEqual(imsg.sent, [cmd])

    def test_history_respects_reply_at_threshold_and_attachments(self):
        clock = mod.Clock()
        clock.now = 3.9
        attachments = [{"guid": "att-1", "filename": "/tmp/a.png", "mime_type": "image/png"}]
        imsg = mod.FakeImsg(reply_at=4.0, clock=clock, attachments=attachments)
        imsg.ids.extend(["id-1", "id-2"])

        before = imsg(["imsg", "history"])
        self.assertEqual(before.stdout, "")

        clock.now = 4.0
        at_threshold = imsg(["imsg", "history"])
        rows = [json.loads(line) for line in at_threshold.stdout.splitlines()]
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["sender"], mod.PEER)
        self.assertFalse(rows[0]["is_from_me"])
        self.assertIn("MAIRON id-1 |", rows[0]["text"])
        self.assertIn("MAIRON id-2 |", rows[1]["text"])
        self.assertEqual(rows[0]["attachments"], attachments)

    def test_history_returns_empty_when_reply_at_is_none(self):
        clock = mod.Clock()
        clock.now = 999.0
        imsg = mod.FakeImsg(reply_at=None, clock=clock)
        imsg.ids.append("id-1")
        self.assertEqual(imsg(["imsg", "history"]).stdout, "")

    def test_unknown_verb_raises_assertion_error(self):
        imsg = mod.FakeImsg()
        with self.assertRaises(AssertionError) as ctx:
            imsg(["imsg", "unknown-verb"])
        self.assertIn("unknown-verb", str(ctx.exception))


class TestRunClientPolicies(unittest.TestCase):
    def test_policies_match_expected_shapes(self):
        self.assertTrue(mod.POLICIES["pre-tab"].stop_on_error)
        self.assertFalse(mod.POLICIES["pre-tab"].uncertain_overrides)
        self.assertTrue(mod.POLICIES["build7"].stop_on_error)
        self.assertTrue(mod.POLICIES["build7"].uncertain_overrides)
        self.assertIsNone(mod.POLICIES["candidate"].polls)
        self.assertFalse(mod.POLICIES["candidate"].stop_on_error)
        self.assertEqual(mod.POLICIES["candidate"].backoff, 8.0)

    def test_stop_on_error_aborts_on_error_poll(self):
        clock = mod.Clock()
        imsg = mod.FakeImsg(clock=clock)
        relay = FakeRelay(["waiting", "replied"])
        shown, final = mod.run_client(
            mod.POLICIES["pre-tab"], relay, "req-1", clock, imsg, error_polls={2}
        )
        self.assertIsNone(shown)
        self.assertEqual(final, "waiting")
        self.assertEqual(imsg.ids, ["req-1"])
        # 1 send + 1 successful status poll before error on poll 2
        self.assertEqual([p[0]["op"] for p in relay.posts], ["send", "status"])

    def test_exponential_backoff_caps_and_resets_after_success(self):
        policy = mod.Policy(polls=None, delay=0.5, stop_on_error=False, uncertain_overrides=False, backoff=2.0)
        clock = mod.Clock()
        imsg = mod.FakeImsg(clock=clock)
        relay = FakeRelay(["waiting", "replied"])
        # Poll 1: +0.5 (error -> next delay 1.0)
        # Poll 2: +1.0 (error -> next delay 2.0)
        # Poll 3: +2.0 (error -> capped at 2.0)
        # Poll 4: +2.0 (ok, waiting -> reset delay to 0.5)
        # Poll 5: +0.5 (ok, replied -> total 6.0)
        shown, final = mod.run_client(
            policy, relay, "req-backoff", clock, imsg, error_polls={1, 2, 3}, horizon=20.0
        )
        self.assertEqual(shown, 6.0)
        self.assertEqual(final, "replied")

    def test_uncertain_overrides_only_when_policy_enables_it(self):
        clock_a = mod.Clock()
        relay_a = FakeRelay(["uncertain", "waiting"])
        shown_a, state_a = mod.run_client(
            mod.Policy(2, 1.0, True, True), relay_a, "id-a", clock_a, mod.FakeImsg(clock=clock_a), set()
        )
        self.assertIsNone(shown_a)
        self.assertEqual(state_a, "uncertain")

        clock_b = mod.Clock()
        relay_b = FakeRelay(["uncertain", "waiting"])
        shown_b, state_b = mod.run_client(
            mod.Policy(2, 1.0, True, False), relay_b, "id-b", clock_b, mod.FakeImsg(clock=clock_b), set()
        )
        self.assertIsNone(shown_b)
        self.assertEqual(state_b, "waiting")

    def test_horizon_stops_unbounded_policy(self):
        clock = mod.Clock()
        relay = FakeRelay([])
        shown, state = mod.run_client(
            mod.POLICIES["candidate"], relay, "id-h", clock, mod.FakeImsg(clock=clock), set(), horizon=2.0
        )
        self.assertIsNone(shown)
        self.assertEqual(state, "waiting")
        self.assertGreaterEqual(clock.now, 2.0)


class TestLoadAndRelayEdges(unittest.TestCase):
    def test_load_cleans_sys_path_on_import_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad_file = Path(tmp) / "mairon_chat.py"
            bad_file.write_text("raise RuntimeError('boom')\n", encoding="utf-8")
            resolved = str(Path(tmp).resolve())
            before = list(sys.path)
            with self.assertRaises(RuntimeError):
                mod.load(tmp)
            self.assertEqual(sys.path, before)
            self.assertNotIn(resolved, sys.path)

    def test_relay_post_decodes_http_error_json(self):
        relay = object.__new__(mod.Relay)
        relay.url = "http://127.0.0.1:1/v1/chat"
        err = urllib.error.HTTPError(
            relay.url, 409, "Conflict", None, io.BytesIO(b'{"error":"duplicate"}')
        )
        with mock.patch("urllib.request.urlopen", side_effect=err):
            code, payload, content_type = relay.post({"op": "send"})
        self.assertEqual(code, 409)
        self.assertEqual(payload, {"error": "duplicate"})
        self.assertIsNone(content_type)

    def test_relay_only_passes_attachment_root_when_supported(self):
        seen_kwargs = {}

        class DummyModule:
            @staticmethod
            def create_handler(state_dir, token, peer, imsg, **options):
                seen_kwargs.update(options)
                raise RuntimeError("stop-before-bind")

        with self.assertRaises(RuntimeError):
            mod.Relay(DummyModule, mod.FakeImsg(), attachment_root="/tmp/att")
        self.assertNotIn("attachment_root", seen_kwargs)


class TestMediaAndCli(unittest.TestCase):
    def test_media_fixtures_have_expected_keys(self):
        self.assertEqual(set(mod.FIXTURES.keys()), {"image", "video", "file"})
        for name, data, mime in mod.FIXTURES.values():
            self.assertTrue(name)
            self.assertIsInstance(data, bytes)
            self.assertIn("/", mime)

    def test_cli_replay_dispatches_revision_pairs(self):
        fake_rows = [{"revision": "candidate", "scenario": "S1", "final_app_state": "replied"}]
        buf = io.StringIO()
        with mock.patch.object(sys, "argv", ["mairon_chat_replay.py", "replay", "--rev", "candidate=/tmp/s"]), \
             mock.patch.object(mod, "replay", return_value=fake_rows) as mock_replay, \
             redirect_stdout(buf):
            mod.main()
        mock_replay.assert_called_once_with([("candidate", "/tmp/s")])
        self.assertEqual(json.loads(buf.getvalue()), fake_rows)

    def test_cli_media_dispatches_and_prints_json(self):
        fake_out = {"image": {"media_bytes_equal": True}}
        buf = io.StringIO()
        with mock.patch.object(sys, "argv", ["mairon_chat_replay.py", "media", "--scripts", str(SCRIPTS_DIR)]), \
             mock.patch.object(mod, "load", return_value=object()) as mock_load, \
             mock.patch.object(mod, "media", return_value=fake_out) as mock_media, \
             redirect_stdout(buf):
            mod.main()
        mock_load.assert_called_once_with(str(SCRIPTS_DIR))
        mock_media.assert_called_once()
        self.assertEqual(json.loads(buf.getvalue()), fake_out)

    def test_cli_latency_dispatches_and_prints_json(self):
        fake_out = {"poll_0.5s": {"requests_per_turn": 3.0}}
        buf = io.StringIO()
        with mock.patch.object(sys, "argv", ["mairon_chat_replay.py", "latency", "--scripts", str(SCRIPTS_DIR)]), \
             mock.patch.object(mod, "load", return_value=object()) as mock_load, \
             mock.patch.object(mod, "latency", return_value=fake_out) as mock_latency, \
             redirect_stdout(buf):
            mod.main()
        mock_load.assert_called_once_with(str(SCRIPTS_DIR))
        mock_latency.assert_called_once()
        self.assertEqual(json.loads(buf.getvalue()), fake_out)

    def test_cli_requires_subcommand(self):
        with mock.patch.object(sys, "argv", ["mairon_chat_replay.py"]), \
             mock.patch("sys.stderr", new_callable=io.StringIO):
            with self.assertRaises(SystemExit) as ctx:
                mod.main()
        self.assertEqual(ctx.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
