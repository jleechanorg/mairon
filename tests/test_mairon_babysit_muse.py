"""Offline unit tests for .claude/skills/mairon-babysit/muse.py."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch


MUSE_PATH = Path(__file__).resolve().parent.parent / ".claude/skills/mairon-babysit/muse.py"

VALID_BINDING = {
    "url": "https://muse.ai/chat/private-thread",
    "identity": "#acct",
    "account": "alice@example.com",
    "heading": "h1.thread",
    "thread": "Private Heartbeat",
    "history": ".history",
    "composer": "textarea.composer",
    "send": "button.send",
}

CLOUD_READY_TEXT = "Muse: relevant existing tab found (tabs=1; matched)\n"


def load_muse(aside_call=None, frontmost_app=None):
    fake_cloud = types.ModuleType("cloud")
    fake_cloud.aside_call = aside_call or (lambda args, focus: (None, "unexpected call"))
    fake_cloud.frontmost_app = frontmost_app or (lambda: "Terminal")
    with patch.dict(sys.modules, {"cloud": fake_cloud}):
        spec = importlib.util.spec_from_file_location("mairon_babysit_muse", MUSE_PATH)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    return mod


class TestMuseProbe(unittest.TestCase):
    def test_probe_embeds_json_binding_tag_and_null_message(self):
        muse = load_muse()
        script = muse.probe(VALID_BINDING, "TAG-001")
        self.assertIn(f"const b={json.dumps(VALID_BINDING)}", script)
        self.assertIn('tag="TAG-001"', script)
        self.assertIn("msg=null;", script)
        self.assertIn("matches.length !== 1", script)
        self.assertIn('console.log("MUSE_RESULT=" + JSON.stringify(result));', script)

    def test_probe_embeds_escaped_message_when_provided(self):
        muse = load_muse()
        message = 'hello "world"\nline 2'
        script = muse.probe(VALID_BINDING, "TAG-002", message)
        self.assertIn(f"msg={json.dumps(message)};", script)


class TestMuseHeartbeat(unittest.TestCase):
    def setUp(self):
        self._orig_cwd = os.getcwd()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(os.chdir, self._orig_cwd)
        self.root = Path(self._tmp.name)
        self.state = self.root / "state"
        self.state.mkdir()
        self.cwd = self.root / "work"
        self.cwd.mkdir()
        os.chdir(self.cwd)

    def _write_binding(self, binding=None):
        data = VALID_BINDING if binding is None else binding
        (self.state / "muse.json").write_text(json.dumps(data))

    def _write_cloud(self, content=CLOUD_READY_TEXT):
        (self.cwd / "cloud").write_text(content)

    def test_rejects_focus_hold_marker(self):
        self._write_binding()
        (self.state / "aside-focus-changed").write_text("1")
        muse = load_muse()
        self.assertEqual(
            muse.heartbeat(self.state, "TAG-1", "hi", False),
            "UNVERIFIED focus hold or no verified Muse binding",
        )

    def test_rejects_missing_binding_file(self):
        muse = load_muse()
        self.assertEqual(
            muse.heartbeat(self.state, "TAG-1", "hi", False),
            "UNVERIFIED focus hold or no verified Muse binding",
        )

    def test_rejects_invalid_muse_urls(self):
        bad_urls = [
            "http://muse.ai/chat/private-thread",
            "https://evil.muse.ai/chat/private-thread",
            "https://muse.ai.evil/chat/private-thread",
            "https://muse.ai/chat/private-thread?x=1",
            "https://muse.ai/chat/private-thread#frag",
        ]
        muse = load_muse()
        for url in bad_urls:
            with self.subTest(url=url):
                binding = dict(VALID_BINDING, url=url)
                self._write_binding(binding)
                self.assertEqual(
                    muse.heartbeat(self.state, "TAG-1", "hi", False),
                    "UNVERIFIED Muse route",
                )

    def test_rejects_incomplete_binding(self):
        required = ("identity", "account", "heading", "thread", "history", "composer", "send")
        muse = load_muse()
        for key in required:
            with self.subTest(missing_key=key):
                binding = dict(VALID_BINDING)
                binding[key] = ""
                self._write_binding(binding)
                self.assertEqual(
                    muse.heartbeat(self.state, "TAG-1", "hi", False),
                    "UNVERIFIED incomplete binding",
                )

    def test_rejects_missing_or_aside_focus_or_missing_cloud_file(self):
        self._write_binding()
        for frontmost, create_cloud in ((None, True), ("", True), ("Aside", True), ("Terminal", False)):
            with self.subTest(frontmost=frontmost, create_cloud=create_cloud):
                cloud_path = self.cwd / "cloud"
                if cloud_path.exists():
                    cloud_path.unlink()
                if create_cloud:
                    self._write_cloud()
                muse = load_muse(frontmost_app=lambda f=frontmost: f)
                self.assertEqual(
                    muse.heartbeat(self.state, "TAG-1", "hi", False),
                    "UNVERIFIED background access",
                )

    def test_rejects_non_unique_muse_tab(self):
        self._write_binding()
        self._write_cloud("Muse: relevant existing tab found (tabs=2; ambiguous)\n")
        muse = load_muse()
        self.assertEqual(
            muse.heartbeat(self.state, "TAG-1", "hi", False),
            "UNVERIFIED no unique Muse tab",
        )

    def test_reports_aside_call_error_and_missing_result(self):
        self._write_binding()
        self._write_cloud()

        muse_err = load_muse(aside_call=lambda args, focus: (None, "boom"))
        self.assertEqual(muse_err.heartbeat(self.state, "TAG-1", "hi", False), "UNVERIFIED boom")

        muse_empty = load_muse(aside_call=lambda args, focus: ("", None))
        self.assertEqual(muse_empty.heartbeat(self.state, "TAG-1", "hi", False), "UNVERIFIED no result")

        muse_no_marker = load_muse(aside_call=lambda args, focus: ("plain output", None))
        self.assertEqual(
            muse_no_marker.heartbeat(self.state, "TAG-1", "hi", False),
            "UNVERIFIED no result",
        )

    def test_ready_without_status_writes_request_once_and_sends_text(self):
        self._write_binding()
        self._write_cloud()
        calls = []

        def fake_aside(args, focus):
            calls.append((args, focus))
            if len(calls) == 1:
                return ('log\nMUSE_RESULT="READY" trailing noise\n', None)
            return ('MUSE_RESULT="PENDING"\n', None)

        muse = load_muse(aside_call=fake_aside, frontmost_app=lambda: "Terminal")
        result = muse.heartbeat(self.state, "TAG-SEND", "heartbeat body", False)

        self.assertEqual(result, "PENDING")
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][1], "Terminal")
        self.assertEqual(calls[0][0][:4], ["aside", "repl", "--account", "u0"])
        self.assertIn("msg=null;", calls[0][0][4])
        self.assertIn('msg="heartbeat body";', calls[1][0][4])
        self.assertEqual((self.cwd / "TAG-SEND.request").read_text(), "heartbeat body")

    def test_ready_with_status_or_existing_request_does_not_resend(self):
        self._write_binding()
        self._write_cloud()

        calls_status = []
        muse_status = load_muse(
            aside_call=lambda args, focus: (calls_status.append(args) or 'MUSE_RESULT="READY"', None)
        )
        self.assertEqual(
            muse_status.heartbeat(self.state, "TAG-STATUS", "body", True),
            "UNVERIFIED no matching receipt",
        )
        self.assertEqual(len(calls_status), 1)
        self.assertFalse((self.cwd / "TAG-STATUS.request").exists())

        req_path = self.cwd / "TAG-DUP.request"
        req_path.write_text("existing")
        calls_dup = []
        muse_dup = load_muse(
            aside_call=lambda args, focus: (calls_dup.append(args) or 'MUSE_RESULT="READY"', None)
        )
        self.assertEqual(
            muse_dup.heartbeat(self.state, "TAG-DUP", "new body", False),
            "UNVERIFIED no matching receipt",
        )
        self.assertEqual(len(calls_dup), 1)
        self.assertEqual(req_path.read_text(), "existing")

    def test_existing_receipt_returns_without_writing_request(self):
        self._write_binding()
        self._write_cloud()
        calls = []
        receipt = "reply containing TAG-OK"
        muse = load_muse(
            aside_call=lambda args, focus: (
                calls.append(args) or f"MUSE_RESULT={json.dumps(receipt)}",
                None,
            )
        )
        self.assertEqual(muse.heartbeat(self.state, "TAG-OK", "body", False), receipt)
        self.assertEqual(len(calls), 1)
        self.assertFalse((self.cwd / "TAG-OK.request").exists())


if __name__ == "__main__":
    unittest.main()
