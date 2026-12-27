"""Offline edge-case unit tests for scripts/mairon_chat_replay.py."""
from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import mairon_chat_replay as replay_mod  # noqa: E402


class _FakeRelay:
    """In-memory relay stub recording every POST body and returning scripted states."""

    def __init__(self, states):
        self.states = list(states)
        self.posts = []

    def post(self, body, raw=False):
        self.posts.append(body)
        if body["op"] == "send":
            return 200, {"state": "pending"}, "application/json"
        if not self.states:
            raise AssertionError("unexpected extra status poll")
        state = self.states.pop(0)
        return 200, {"state": state}, "application/json"


class FakeImsgEdgeTests(unittest.TestCase):
    def test_chats_verb_returns_synthetic_peer_metadata(self):
        imsg = replay_mod.FakeImsg()
        proc = imsg(["imsg", "chats"])
        self.assertEqual(proc.returncode, 0)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["id"], 7)
        self.assertEqual(payload["identifier"], replay_mod.PEER)
        self.assertEqual(payload["service"], "iMessage")

    def test_send_verb_records_command_and_returns_empty_json(self):
        imsg = replay_mod.FakeImsg(send_delay=0.0)
        cmd = ["imsg", "send", "--to", replay_mod.PEER, "--text", "hi"]
        proc = imsg(cmd)
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout, "{}")
        self.assertEqual(imsg.sent, [cmd])

    def test_history_verb_respects_reply_at_threshold_and_none(self):
        clock = replay_mod.Clock()
        clock.now = 5.0
        never = replay_mod.FakeImsg(reply_at=None, clock=clock)
        never.ids.append("id-1")
        self.assertEqual(never(["imsg", "history"]).stdout, "")

        att = [{"guid": "att-1", "filename": "/tmp/a.txt", "mime_type": "text/plain"}]
        delayed = replay_mod.FakeImsg(reply_at=10.0, clock=clock, attachments=att)
        delayed.ids.extend(["id-1", "id-2"])
        self.assertEqual(delayed(["imsg", "history"]).stdout, "")

        clock.now = 10.0
        proc = delayed(["imsg", "history"])
        rows = [json.loads(line) for line in proc.stdout.splitlines()]
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["text"], "MAIRON id-1 | synthetic answer")
        self.assertEqual(rows[1]["text"], "MAIRON id-2 | synthetic answer")
        self.assertTrue(all(not r["is_from_me"] and r["attachments"] == att for r in rows))

    def test_unknown_verb_raises_assertion_error(self):
        imsg = replay_mod.FakeImsg()
        with self.assertRaisesRegex(AssertionError, "bogus"):
            imsg(["imsg", "bogus"])


class RunClientEdgeTests(unittest.TestCase):
    def test_stop_on_error_aborts_immediately_and_preserves_waiting_state(self):
        clock = replay_mod.Clock()
        imsg = replay_mod.FakeImsg(clock=clock)
        relay = _FakeRelay(["pending", "replied"])
        shown, state = replay_mod.run_client(
            replay_mod.POLICIES["pre-tab"], relay, "turn-1", clock, imsg, error_polls={2}
        )
        self.assertIsNone(shown)
        self.assertEqual(state, "waiting")
        self.assertEqual(imsg.ids, ["turn-1"])
        # send + poll 1 only; poll 2 errored and stopped polling.
        self.assertEqual([p["op"] for p in relay.posts], ["send", "status"])
        self.assertEqual(clock.now, 6.0)

    def test_uncertain_override_differs_between_build7_and_pre_tab(self):
        for policy_name, expected in (("build7", "uncertain"), ("pre-tab", "waiting")):
            with self.subTest(policy=policy_name):
                clock = replay_mod.Clock()
                imsg = replay_mod.FakeImsg(clock=clock)
                policy = replay_mod.POLICIES[policy_name]
                relay = _FakeRelay(["uncertain"] * policy.polls)
                shown, state = replay_mod.run_client(
                    policy, relay, "turn-u", clock, imsg, error_polls=set(), horizon=200.0
                )
                self.assertIsNone(shown)
                self.assertEqual(state, expected)

    def test_candidate_exponential_backoff_caps_and_resets_after_success(self):
        clock = replay_mod.Clock()
        imsg = replay_mod.FakeImsg(clock=clock)
        policy = replay_mod.POLICIES["candidate"]
        # Polls 1..6 error: +0.5, +1.0, +2.0, +4.0, +8.0, +8.0 => 23.5s (delay stays capped at 8.0s).
        # Poll 7 succeeds with "pending": +8.0 -> 31.5s, resets delay to 0.5s.
        # Poll 8 errors: +0.5 -> 32.0s, doubles delay to 1.0s.
        # Poll 9 succeeds with "replied": +1.0 -> 33.0s.
        relay = _FakeRelay(["pending", "replied"])
        shown, state = replay_mod.run_client(
            policy, relay, "turn-b", clock, imsg, error_polls={1, 2, 3, 4, 5, 6, 8}
        )
        self.assertEqual(state, "replied")
        self.assertEqual(shown, 33.0)
        self.assertEqual(len([p for p in relay.posts if p["op"] == "status"]), 2)

    def test_candidate_stops_at_horizon_when_polls_is_none(self):
        clock = replay_mod.Clock()
        imsg = replay_mod.FakeImsg(clock=clock)
        policy = replay_mod.Policy(polls=None, delay=2.5, stop_on_error=False, uncertain_overrides=False, backoff=8.0)
        relay = _FakeRelay(["pending"] * 4)
        shown, state = replay_mod.run_client(
            policy, relay, "turn-h", clock, imsg, error_polls=set(), horizon=10.0
        )
        self.assertIsNone(shown)
        self.assertEqual(state, "waiting")
        self.assertEqual(clock.now, 10.0)


class LoadAndMainEdgeTests(unittest.TestCase):
    def test_load_restores_sys_path_when_module_exec_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "mairon_chat.py"
            bad.write_text("raise RuntimeError('boom')\n", encoding="utf-8")
            resolved = str(Path(tmp).resolve())
            with self.assertRaisesRegex(RuntimeError, "boom"):
                replay_mod.load(tmp)
            self.assertNotIn(resolved, sys.path)

    def test_load_clears_cached_sibling_modules(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "mairon_chat.py"
            marker.write_text("VALUE = 42\n", encoding="utf-8")
            sentinel = object()
            sys.modules["mairon_poll"] = sentinel
            try:
                loaded = replay_mod.load(tmp)
                self.assertEqual(loaded.VALUE, 42)
                self.assertNotIn("mairon_poll", sys.modules)
            finally:
                sys.modules.pop("mairon_poll", None)

    def test_main_replay_preserves_equals_in_scripts_path(self):
        captured = {}

        def fake_replay(revs):
            captured["revs"] = revs
            return [{"ok": True}]

        buf = io.StringIO()
        with (
            mock.patch.object(sys, "argv", ["mairon_chat_replay.py", "replay", "--rev", "candidate=/tmp/a=b/scripts"]),
            mock.patch.object(replay_mod, "replay", side_effect=fake_replay),
            redirect_stdout(buf),
        ):
            replay_mod.main()

        self.assertEqual(captured["revs"], [("candidate", "/tmp/a=b/scripts")])
        self.assertEqual(json.loads(buf.getvalue()), [{"ok": True}])

    def test_main_requires_subcommand(self):
        with mock.patch.object(sys, "argv", ["mairon_chat_replay.py"]), self.assertRaises(SystemExit) as ctx:
            replay_mod.main()
        self.assertNotEqual(ctx.exception.code, 0)


class MediaLoopbackEdgeTests(unittest.TestCase):
    def test_media_fixtures_round_trip_through_local_relay(self):
        module = replay_mod.load(SCRIPTS_DIR)
        result = replay_mod.media(module)
        self.assertEqual(set(result.keys()), {"image", "video", "file"})
        for kind, row in result.items():
            with self.subTest(kind=kind):
                self.assertEqual(row["outbound_http"], 200)
                self.assertTrue(row["send_has_file_flag"])
                self.assertEqual(row["inline_state"], "replied")
                self.assertEqual(row["inline_media_kind"], kind)
                self.assertEqual(row["media_http"], 200)
                self.assertTrue(row["media_bytes_equal"])


if __name__ == "__main__":
    unittest.main()
