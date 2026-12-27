"""Offline stdlib unit tests for .claude/skills/mairon-babysit/muse.py."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SKILL_DIR = Path(__file__).resolve().parents[1] / ".claude" / "skills" / "mairon-babysit"
if str(SKILL_DIR) not in sys.path:
    sys.path.insert(0, str(SKILL_DIR))

import muse  # noqa: E402


VALID_BINDING = {
    "url": "https://muse.ai/threads/private-123",
    "identity": "#account-name",
    "account": "jleechan",
    "heading": "#thread-title",
    "thread": "Private Heartbeat",
    "history": "#messages",
    "composer": "textarea.composer",
    "send": "button.send",
}

UNIQUE_TAB_CLOUD = "Muse: relevant existing tab found (tabs=1; id=tab-1)\n"


class MuseProbeTests(unittest.TestCase):
    def test_probe_defaults_message_to_null_and_includes_guards(self):
        script = muse.probe(VALID_BINDING, "hb-001")
        self.assertIn("const b=" + json.dumps(VALID_BINDING), script)
        self.assertIn('tag="hb-001"', script)
        self.assertIn("msg=null;", script)
        for marker in (
            'throw Error("ambiguous tab")',
            'return "UNVERIFIED identity"',
            'return "UNVERIFIED history"',
            'return "UNVERIFIED unavailable or occupied composer"',
            'return "READY"',
            'return "UNVERIFIED draft"',
            'return "PENDING"',
            'console.log("MUSE_RESULT=" + JSON.stringify(result));',
        ):
            self.assertIn(marker, script)

    def test_probe_escapes_special_characters_in_message(self):
        message = 'hello "world"\nline2 — ✓'
        script = muse.probe(VALID_BINDING, "hb-002", message=message)
        self.assertIn("msg=" + json.dumps(message) + ";", script)


class MuseHeartbeatTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.prev_cwd = os.getcwd()
        self.addCleanup(os.chdir, self.prev_cwd)
        self.workdir = Path(self.tmp.name)
        self.state = self.workdir / "state"
        self.state.mkdir()
        os.chdir(self.workdir)

    def _write_binding(self, binding=None):
        data = dict(VALID_BINDING if binding is None else binding)
        (self.state / "muse.json").write_text(json.dumps(data), encoding="utf-8")

    def _write_cloud(self, content=UNIQUE_TAB_CLOUD):
        (self.workdir / "cloud").write_text(content, encoding="utf-8")

    def test_missing_binding_or_focus_hold_stops_early(self):
        self.assertEqual(
            muse.heartbeat(self.state, "hb-1", "ping", None),
            "UNVERIFIED focus hold or no verified Muse binding",
        )
        self._write_binding()
        (self.state / "aside-focus-changed").write_text("1", encoding="utf-8")
        self.assertEqual(
            muse.heartbeat(self.state, "hb-1", "ping", None),
            "UNVERIFIED focus hold or no verified Muse binding",
        )

    def test_rejects_invalid_muse_routes(self):
        bad_urls = (
            "http://muse.ai/threads/private-123",
            "https://example.com/threads/private-123",
            "https://muse.ai/threads/private-123?tab=1",
            "https://muse.ai/threads/private-123#latest",
        )
        for bad_url in bad_urls:
            with self.subTest(url=bad_url):
                binding = dict(VALID_BINDING, url=bad_url)
                self._write_binding(binding)
                self.assertEqual(
                    muse.heartbeat(self.state, "hb-route", "ping", None),
                    "UNVERIFIED Muse route",
                )

    def test_rejects_incomplete_binding_keys(self):
        required = (
            "identity",
            "account",
            "heading",
            "thread",
            "history",
            "composer",
            "send",
        )
        for key in required:
            with self.subTest(missing=key):
                binding = dict(VALID_BINDING)
                binding[key] = ""
                self._write_binding(binding)
                self.assertEqual(
                    muse.heartbeat(self.state, "hb-inc", "ping", None),
                    "UNVERIFIED incomplete binding",
                )

    def test_rejects_unsafe_background_access(self):
        self._write_binding()
        self._write_cloud()
        for app in ("", None, "Aside"):
            with self.subTest(frontmost=app):
                with mock.patch.object(muse, "frontmost_app", return_value=app):
                    self.assertEqual(
                        muse.heartbeat(self.state, "hb-bg", "ping", None),
                        "UNVERIFIED background access",
                    )
        (self.workdir / "cloud").unlink()
        with mock.patch.object(muse, "frontmost_app", return_value="Terminal"):
            self.assertEqual(
                muse.heartbeat(self.state, "hb-bg", "ping", None),
                "UNVERIFIED background access",
            )

    def test_rejects_missing_unique_muse_tab_marker(self):
        self._write_binding()
        self._write_cloud("Muse: multiple tabs found (tabs=2;)\n")
        with mock.patch.object(muse, "frontmost_app", return_value="Terminal"):
            self.assertEqual(
                muse.heartbeat(self.state, "hb-tab", "ping", None),
                "UNVERIFIED no unique Muse tab",
            )

    def test_handles_aside_call_errors_and_missing_marker(self):
        self._write_binding()
        self._write_cloud()
        cases = (
            ((None, "timeout"), "UNVERIFIED timeout"),
            (("", None), "UNVERIFIED no result"),
            (("no marker here", None), "UNVERIFIED no result"),
        )
        for return_val, expected in cases:
            with self.subTest(return_val=return_val):
                with (
                    mock.patch.object(muse, "frontmost_app", return_value="Terminal"),
                    mock.patch.object(muse, "aside_call", return_value=return_val),
                ):
                    self.assertEqual(
                        muse.heartbeat(self.state, "hb-err", "ping", None),
                        expected,
                    )

    def test_parses_result_with_trailing_output_without_sending(self):
        self._write_binding()
        self._write_cloud()
        payload = 'log prefix\nMUSE_RESULT="seen hb-ok reply"\nextra trailing text'
        with (
            mock.patch.object(muse, "frontmost_app", return_value="Terminal"),
            mock.patch.object(muse, "aside_call", return_value=(payload, None)) as aside,
        ):
            result = muse.heartbeat(self.state, "hb-ok", "ping", None)
        self.assertEqual(result, "seen hb-ok reply")
        self.assertEqual(aside.call_count, 1)
        self.assertFalse((self.workdir / "hb-ok.request").exists())

    def test_ready_writes_request_file_and_dispatches_message(self):
        self._write_binding()
        self._write_cloud()
        responses = [
            ('MUSE_RESULT="READY"\n', None),
            ('MUSE_RESULT="PENDING"\n', None),
        ]
        with (
            mock.patch.object(muse, "frontmost_app", return_value="iTerm2"),
            mock.patch.object(muse, "aside_call", side_effect=responses) as aside,
        ):
            result = muse.heartbeat(self.state, "hb-send", "hello muse", None)

        self.assertEqual(result, "PENDING")
        self.assertEqual(aside.call_count, 2)
        first_cmd, first_focus = aside.call_args_list[0].args
        second_cmd, second_focus = aside.call_args_list[1].args
        self.assertEqual(first_focus, "iTerm2")
        self.assertEqual(second_focus, "iTerm2")
        self.assertEqual(first_cmd[:4], ["aside", "repl", "--account", "u0"])
        self.assertIn("msg=null;", first_cmd[4])
        self.assertIn('msg="hello muse";', second_cmd[4])
        self.assertEqual((self.workdir / "hb-send.request").read_text(), "hello muse")

    def test_ready_with_status_or_existing_request_does_not_resend(self):
        self._write_binding()
        self._write_cloud()
        with (
            mock.patch.object(muse, "frontmost_app", return_value="Terminal"),
            mock.patch.object(
                muse, "aside_call", return_value=('MUSE_RESULT="READY"', None)
            ) as aside,
        ):
            self.assertEqual(
                muse.heartbeat(self.state, "hb-status", "hello", status="sent"),
                "UNVERIFIED no matching receipt",
            )
            self.assertEqual(aside.call_count, 1)
            self.assertFalse((self.workdir / "hb-status.request").exists())

        (self.workdir / "hb-existing.request").write_text("prior", encoding="utf-8")
        with (
            mock.patch.object(muse, "frontmost_app", return_value="Terminal"),
            mock.patch.object(
                muse, "aside_call", return_value=('MUSE_RESULT="READY"', None)
            ) as aside,
        ):
            self.assertEqual(
                muse.heartbeat(self.state, "hb-existing", "new text", status=None),
                "UNVERIFIED no matching receipt",
            )
            self.assertEqual(aside.call_count, 1)
            self.assertEqual(
                (self.workdir / "hb-existing.request").read_text(), "prior"
            )

    def test_second_invoke_still_ready_returns_unverified_receipt(self):
        self._write_binding()
        self._write_cloud()
        with (
            mock.patch.object(muse, "frontmost_app", return_value="Terminal"),
            mock.patch.object(
                muse,
                "aside_call",
                side_effect=[
                    ('MUSE_RESULT="READY"', None),
                    ('MUSE_RESULT="READY"', None),
                ],
            ) as aside,
        ):
            result = muse.heartbeat(self.state, "hb-retry", "hello", status=None)
        self.assertEqual(result, "UNVERIFIED no matching receipt")
        self.assertEqual(aside.call_count, 2)
        self.assertEqual((self.workdir / "hb-retry.request").read_text(), "hello")


if __name__ == "__main__":
    unittest.main()
