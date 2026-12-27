#!/usr/bin/env python3
"""Offline stdlib unit tests for scripts/mairon_chat_replay.py."""

import io
import json
import sys
import unittest
import urllib.error
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import mairon_chat_replay as replay_mod


class _StubRelay:
    def __init__(self, states=None):
        self.states = list(states or [])
        self.posts = []

    def post(self, body):
        self.posts.append(body)
        if body["op"] == "send":
            return 200, {"state": "waiting"}, "application/json"
        state = self.states.pop(0) if self.states else "waiting"
        return 200, {"state": state}, "application/json"


class _FakeModule:
    def __init__(self, accept_root=True):
        self.received_kwargs = None
        self.accept_root = accept_root

    def _make_handler(self, state_dir, token, peer, imsg, **kwargs):
        self.received_kwargs = kwargs

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length) or b"{}")
                if payload.get("op") == "fail":
                    body = json.dumps({"error": "bad"}).encode()
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                raw = payload.get("op") == "raw"
                body = b"raw-bytes" if raw else json.dumps({"auth": self.headers.get("Authorization"), "echo": payload}).encode()
                ctype = "application/octet-stream" if raw else "application/json"
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, _fmt, *_args):
                pass

        return Handler

    @property
    def create_handler(self):
        if self.accept_root:
            def factory(state_dir, token, peer, imsg, attachment_root=None, **extra):
                kwargs = dict(extra)
                if attachment_root is not None:
                    kwargs["attachment_root"] = attachment_root
                return self._make_handler(state_dir, token, peer, imsg, **kwargs)
            return factory

        def factory(state_dir, token, peer, imsg, **extra):
            return self._make_handler(state_dir, token, peer, imsg, **extra)
        return factory


class TestFakeImsg(unittest.TestCase):
    def test_chats_and_send(self):
        imsg = replay_mod.FakeImsg()
        res = imsg(["imsg", "chats"])
        self.assertEqual(res.returncode, 0)
        data = json.loads(res.stdout)
        self.assertEqual(data["id"], 7)
        self.assertEqual(data["identifier"], replay_mod.PEER)

        send_cmd = ["imsg", "send", "--to", replay_mod.PEER, "--text", "hi"]
        res_send = imsg(send_cmd)
        self.assertEqual(res_send.returncode, 0)
        self.assertEqual(imsg.sent, [send_cmd])

    def test_history_respects_reply_at_and_ids(self):
        clock = replay_mod.Clock()
        clock.now = 2.0
        atts = [{"guid": "att-1", "filename": "/tmp/a.png", "mime_type": "image/png"}]
        imsg = replay_mod.FakeImsg(reply_at=5.0, clock=clock, attachments=atts)
        imsg.ids.extend(["id-1", "id-2"])

        self.assertEqual(imsg(["imsg", "history"]).stdout, "")
        clock.now = 5.0
        lines = imsg(["imsg", "history"]).stdout.splitlines()
        self.assertEqual(len(lines), 2)
        first = json.loads(lines[0])
        self.assertEqual(first["sender"], replay_mod.PEER)
        self.assertFalse(first["is_from_me"])
        self.assertIn("MAIRON id-1 | synthetic answer", first["text"])
        self.assertEqual(first["attachments"], atts)

    def test_unknown_verb_raises(self):
        with self.assertRaises(AssertionError):
            replay_mod.FakeImsg()(["imsg", "unknown"])


class TestPoliciesAndRunClient(unittest.TestCase):
    def test_policy_definitions(self):
        self.assertEqual(set(replay_mod.POLICIES), {"pre-tab", "build7", "candidate"})
        self.assertTrue(replay_mod.POLICIES["pre-tab"].stop_on_error)
        self.assertTrue(replay_mod.POLICIES["build7"].uncertain_overrides)
        self.assertIsNone(replay_mod.POLICIES["candidate"].polls)
        self.assertEqual(replay_mod.POLICIES["candidate"].backoff, 8.0)

    def test_run_client_returns_reply_time(self):
        clock = replay_mod.Clock()
        imsg = replay_mod.FakeImsg(clock=clock)
        relay = _StubRelay(["waiting", "replied"])
        policy = replay_mod.Policy(polls=5, delay=2.0, stop_on_error=True, uncertain_overrides=False)
        shown, state = replay_mod.run_client(policy, relay, "req-1", clock, imsg, error_polls=set())
        self.assertEqual((shown, state), (4.0, "replied"))
        self.assertEqual(imsg.ids, ["req-1"])

    def test_run_client_stop_on_error(self):
        clock = replay_mod.Clock()
        imsg = replay_mod.FakeImsg(clock=clock)
        relay = _StubRelay(["waiting", "replied"])
        policy = replay_mod.Policy(polls=5, delay=1.0, stop_on_error=True, uncertain_overrides=False)
        shown, state = replay_mod.run_client(policy, relay, "req-2", clock, imsg, error_polls={1})
        self.assertEqual((shown, state), (None, "waiting"))

    def test_run_client_backoff_and_recovery(self):
        clock = replay_mod.Clock()
        imsg = replay_mod.FakeImsg(clock=clock)
        relay = _StubRelay(["replied"])
        policy = replay_mod.Policy(polls=None, delay=0.5, stop_on_error=False, uncertain_overrides=False, backoff=1.0)
        shown, state = replay_mod.run_client(policy, relay, "req-3", clock, imsg, error_polls={1, 2})
        # poll 1: +0.5 (error -> delay=1.0), poll 2: +1.0 (error -> delay=1.0 cap), poll 3: +1.0 (replied)
        self.assertEqual((shown, state), (2.5, "replied"))

    def test_run_client_uncertain_override_flag(self):
        for overrides, expected in ((True, "uncertain"), (False, "waiting")):
            clock = replay_mod.Clock()
            imsg = replay_mod.FakeImsg(clock=clock)
            relay = _StubRelay(["uncertain"])
            policy = replay_mod.Policy(polls=1, delay=1.0, stop_on_error=False, uncertain_overrides=overrides, backoff=2.0)
            shown, state = replay_mod.run_client(policy, relay, "req-u", clock, imsg, error_polls=set())
            self.assertEqual((shown, state), (None, expected))


class TestRelayLoadAndCli(unittest.TestCase):
    def test_relay_post_raw_and_http_error(self):
        mod = _FakeModule(accept_root=True)
        relay = replay_mod.Relay(mod, replay_mod.FakeImsg(), attachment_root="/tmp/fake-root")
        try:
            self.assertEqual(mod.received_kwargs, {"attachment_root": "/tmp/fake-root"})
            code, data, ctype = relay.post({"op": "ping"})
            self.assertEqual((code, ctype), (200, "application/json"))
            self.assertEqual(data["auth"], "Bearer " + replay_mod.TOKEN)

            code, raw_body, ctype = relay.post({"op": "raw"}, raw=True)
            self.assertEqual((code, raw_body, ctype), (200, b"raw-bytes", "application/octet-stream"))

            code, err, ctype = relay.post({"op": "fail"})
            self.assertEqual((code, err, ctype), (400, {"error": "bad"}, None))
        finally:
            relay.close()

    def test_relay_skips_attachment_root_if_unsupported(self):
        mod = _FakeModule(accept_root=False)
        relay = replay_mod.Relay(mod, replay_mod.FakeImsg(), attachment_root="/tmp/fake-root")
        try:
            self.assertEqual(mod.received_kwargs, {})
        finally:
            relay.close()

    def test_load_restores_sys_path(self):
        before = list(sys.path)
        module = replay_mod.load(SCRIPTS_DIR)
        self.assertTrue(hasattr(module, "create_handler"))
        self.assertEqual(sys.path, before)

    def test_fixtures_and_scenarios(self):
        self.assertEqual(set(replay_mod.FIXTURES), {"image", "video", "file"})
        for _name, payload, mime in replay_mod.FIXTURES.values():
            self.assertTrue(payload)
            self.assertIn("/", mime)
        self.assertGreaterEqual(len(replay_mod.SCENARIOS), 4)

    def test_main_dispatches_subcommands(self):
        buf = io.StringIO()
        with mock.patch.object(sys, "argv", ["mairon_chat_replay.py", "replay", "--rev", "candidate=/tmp/s"]), \
                mock.patch.object(replay_mod, "replay", return_value=[{"ok": True}]) as mocked, \
                redirect_stdout(buf):
            replay_mod.main()
        mocked.assert_called_once_with([("candidate", "/tmp/s")])
        self.assertEqual(json.loads(buf.getvalue()), [{"ok": True}])

        for cmd in ("latency", "media"):
            buf = io.StringIO()
            with mock.patch.object(sys, "argv", ["mairon_chat_replay.py", cmd, "--scripts", str(SCRIPTS_DIR)]), \
                    mock.patch.object(replay_mod, "load", return_value=object()), \
                    mock.patch.object(replay_mod, cmd, return_value={cmd: 1}), \
                    redirect_stdout(buf):
                replay_mod.main()
            self.assertEqual(json.loads(buf.getvalue()), {cmd: 1})


if __name__ == "__main__":
    unittest.main()
