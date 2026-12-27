"""Offline unit tests for .claude/skills/mairon/scripts/chat.py CLI edge cases."""

import http.client
import importlib.util
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

CHAT_CLI_PATH = (
    Path(__file__).resolve().parents[1] / ".claude/skills/mairon/scripts/chat.py"
)
SPEC = importlib.util.spec_from_file_location("mairon_chat_cli_unit", CHAT_CLI_PATH)
chat_cli = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(chat_cli)

MESSAGE_ID = "f0a1640d-9c12-41ba-884c-2b3d591b0241"
PEER = "+12025550103"
TOKEN = "unit-test-bearer-token-32-chars-minimum"


class _FakeResponse:
    def __init__(self, status, payload):
        self.status = status
        self._raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()

    def read(self):
        return self._raw


class _FakeHTTPConnection:
    def __init__(self, response=None, error=None):
        self._response = response
        self._error = error
        self.requests = []
        self.closed = False

    def __call__(self, host, port, timeout=None):
        self.init_args = (host, port, timeout)
        return self

    def request(self, method, path, body=None, headers=None):
        self.requests.append(
            {
                "method": method,
                "path": path,
                "body": json.loads(body) if body else None,
                "headers": headers or {},
            }
        )
        if self._error is not None:
            raise self._error

    def getresponse(self):
        return self._response

    def close(self):
        self.closed = True


def _create_chat_db(db_path):
    with closing(sqlite3.connect(db_path)) as db:
        db.executescript(
            """
            CREATE TABLE chat(chat_identifier, style);
            CREATE TABLE handle(id);
            CREATE TABLE chat_message_join(chat_id, message_id);
            CREATE TABLE message(
                is_from_me, is_delivered, text, attributedBody, handle_id, service
            );
            """
        )
        db.commit()


class MaironChatCLITests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)
        (self.state / "bearer").write_text(TOKEN)
        self.db_path = self.state / "missing.sqlite"
        self.addCleanup(setattr, chat_cli, "STATE", chat_cli.STATE)
        self.addCleanup(setattr, chat_cli, "DB", chat_cli.DB)
        self.addCleanup(setattr, chat_cli, "PORT", chat_cli.PORT)
        chat_cli.STATE = self.state
        chat_cli.DB = self.db_path
        chat_cli.PORT = 18796

    def _run_cli(self, op, stdin_text="", extra_args=(), fake_conn=None, msg_id=MESSAGE_ID):
        stdout = io.StringIO()
        stderr = io.StringIO()
        conn_patch = (
            mock.patch.object(chat_cli.http.client, "HTTPConnection", fake_conn)
            if fake_conn is not None
            else mock.patch.object(chat_cli.http.client, "HTTPConnection")
        )
        with (
            mock.patch.object(sys, "argv", [str(CHAT_CLI_PATH), op, msg_id, *extra_args]),
            mock.patch.object(sys, "stdin", io.StringIO(stdin_text)),
            mock.patch("sys.stdout", stdout),
            mock.patch("sys.stderr", stderr),
            conn_patch as mocked_conn,
        ):
            code = chat_cli.main()
        raw_out = stdout.getvalue().strip()
        report = json.loads(raw_out) if raw_out else None
        return code, report, mocked_conn

    def test_missing_bearer_returns_pairing_unavailable(self):
        (self.state / "bearer").unlink()
        code, report, mocked_conn = self._run_cli("send", "hello")
        self.assertEqual(code, 1)
        self.assertEqual(report["error"], "Mairon pairing unavailable")
        self.assertEqual(report["delivery"], "unverified")
        mocked_conn.assert_not_called()

    def test_send_rejects_empty_stdin_and_wait_flag(self):
        with self.assertRaises(SystemExit) as ctx_empty:
            self._run_cli("send", "   \n")
        self.assertEqual(ctx_empty.exception.code, 2)

        with self.assertRaises(SystemExit) as ctx_wait:
            self._run_cli("send", "hello", extra_args=["--wait"])
        self.assertEqual(ctx_wait.exception.code, 2)

    def test_status_wait_sends_long_poll_wait_ms(self):
        conn = _FakeHTTPConnection(
            _FakeResponse(
                200,
                {
                    "id": MESSAGE_ID,
                    "lane": "instinct",
                    "state": "pending",
                },
            )
        )
        code, report, _ = self._run_cli("status", extra_args=["--wait"], fake_conn=conn)
        self.assertEqual(code, 0)
        self.assertEqual(conn.requests[0]["body"]["wait_ms"], 10000)
        self.assertEqual(
            conn.requests[0]["headers"]["Authorization"], f"Bearer {TOKEN}"
        )
        self.assertEqual(report["history"], "unavailable, relay only")
        self.assertTrue(conn.closed)

    def test_http_error_with_not_sent_marks_dispatch_not_sent(self):
        conn = _FakeHTTPConnection(
            _FakeResponse(503, {"error": "bridge offline", "not_sent": True})
        )
        code, report, _ = self._run_cli("send", "ping", fake_conn=conn)
        self.assertEqual(code, 1)
        self.assertEqual(report["http"], 503)
        self.assertEqual(report["error"], "bridge offline")
        self.assertEqual(report["dispatch"], "not sent")

    def test_http_error_without_error_field_uses_default_message(self):
        conn = _FakeHTTPConnection(_FakeResponse(502, {}))
        code, report, _ = self._run_cli("status", fake_conn=conn)
        self.assertEqual(code, 1)
        self.assertEqual(report["http"], 502)
        self.assertEqual(report["error"], "relay error")
        self.assertNotIn("dispatch", report)

    def test_unexpected_relay_receipts_are_rejected(self):
        bad_payloads = [
            ("status", "", {"id": "wrong", "lane": "instinct", "state": "pending"}),
            ("status", "", {"id": MESSAGE_ID, "lane": "other", "state": "pending"}),
            ("status", "", {"id": MESSAGE_ID, "lane": "instinct", "state": "unknown"}),
            (
                "send",
                "expected text",
                {
                    "id": MESSAGE_ID,
                    "lane": "instinct",
                    "state": "pending",
                    "text": "mutated text",
                },
            ),
        ]
        for op, text, payload in bad_payloads:
            with self.subTest(op=op, payload=payload):
                conn = _FakeHTTPConnection(_FakeResponse(200, payload))
                code, report, _ = self._run_cli(op, text, fake_conn=conn)
                self.assertEqual(code, 1)
                self.assertEqual(report["error"], "Unexpected relay receipt")

    def test_uncertain_state_exit_code_depends_on_replies(self):
        conn_no_reply = _FakeHTTPConnection(
            _FakeResponse(
                200,
                {
                    "id": MESSAGE_ID,
                    "lane": "instinct",
                    "state": "uncertain",
                    "track": "bd-1234",
                },
            )
        )
        code, report, _ = self._run_cli("status", fake_conn=conn_no_reply)
        self.assertEqual(code, 1)
        self.assertEqual(report["state"], "uncertain")
        self.assertEqual(report["track"], "bd-1234")
        self.assertEqual(report["replies"], [])

        conn_with_reply = _FakeHTTPConnection(
            _FakeResponse(
                200,
                {
                    "id": MESSAGE_ID,
                    "lane": "instinct",
                    "state": "uncertain",
                    "reply": "Recovered answer",
                    "track": 999,
                },
            )
        )
        code, report, _ = self._run_cli("status", fake_conn=conn_with_reply)
        self.assertEqual(code, 0)
        self.assertEqual(report["delivery"], "evidenced by reply")
        self.assertEqual(report["replies"], ["Recovered answer"])
        self.assertNotIn("track", report)

    def test_transport_and_json_errors_report_exception_name(self):
        conn_refused = _FakeHTTPConnection(error=ConnectionRefusedError("down"))
        code, report, _ = self._run_cli("status", fake_conn=conn_refused)
        self.assertEqual(code, 1)
        self.assertEqual(report["error"], "ConnectionRefusedError")

        conn_bad_json = _FakeHTTPConnection(_FakeResponse(200, b"not-json"))
        code, report, _ = self._run_cli("status", fake_conn=conn_bad_json)
        self.assertEqual(code, 1)
        self.assertEqual(report["error"], "JSONDecodeError")

        conn_http_err = _FakeHTTPConnection(error=http.client.RemoteDisconnected("bye"))
        code, report, _ = self._run_cli("status", fake_conn=conn_http_err)
        self.assertEqual(code, 1)
        self.assertEqual(report["error"], "RemoteDisconnected")

    def test_receipts_ignores_undelivered_non_imessage_wrong_style_and_blank_replies(self):
        (self.state / "peer").write_text(PEER)
        _create_chat_db(self.db_path)
        prefix = f"MAIRON {MESSAGE_ID}"
        with closing(sqlite3.connect(self.db_path)) as db:
            db.execute("INSERT INTO chat VALUES (?,45)", (PEER,))
            db.execute("INSERT INTO chat VALUES (?,43)", (PEER,))
            db.execute("INSERT INTO handle VALUES (?)", (PEER,))
            rows = [
                (1, 1, 0, prefix + "\noutbound undelivered", "iMessage"),
                (2, 1, 1, prefix + "\nwrong chat style", "iMessage"),
                (1, 1, 1, prefix + "\nsms service", "SMS"),
                (1, 0, 0, prefix + " |    ", "iMessage"),
            ]
            for chat_id, mine, is_delivered, text, service in rows:
                cur = db.execute(
                    "INSERT INTO message VALUES (?,?,?,NULL,1,?)",
                    (mine, is_delivered, text, service),
                )
                db.execute("INSERT INTO chat_message_join VALUES (?,?)", (chat_id, cur.lastrowid))
            db.commit()

        scripts = Path(__file__).resolve().parents[1] / "scripts"
        delivered, replies, track = chat_cli.receipts(MESSAGE_ID, scripts)
        self.assertFalse(delivered)
        self.assertEqual(replies, [])
        self.assertIsNone(track)


if __name__ == "__main__":
    unittest.main()
