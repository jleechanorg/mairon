"""Offline stdlib edge-case unit tests for scripts/mairon_pair_chat.py."""

import contextlib
import fcntl
import http.client
import io
import json
import runpy
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import mairon_pair as pairing
import mairon_pair_chat


def _ts_outputs(
    dns_name="mac.example.ts.net.",
    handlers=None,
    allow_funnel=None,
    include_funnel=True,
    key_override=None,
):
    status = json.dumps({"Self": {"DNSName": dns_name}})
    key = key_override or f"{dns_name.rstrip('.').lower()}:10000"
    if handlers is None:
        handlers = {"/": {"Proxy": "http://127.0.0.1:18796"}}
    serve = {"Web": {key: {"Handlers": handlers}}}
    if include_funnel:
        serve["AllowFunnel"] = allow_funnel
    return [status, json.dumps(serve)]


def _fake_conn(status=200, body='{"ok": true}'):
    conn = MagicMock()
    resp = io.BytesIO(body.encode("utf-8"))
    resp.status = status
    conn.getresponse.return_value = resp
    return conn


class ChatEndpointEdgeTests(unittest.TestCase):
    def test_normalizes_uppercase_and_trailing_dots_and_strips_bearer(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "bearer").write_text("  tok-with-space \n\t")
            conn = _fake_conn()
            with (
                patch.object(
                    mairon_pair_chat.pairing,
                    "_run",
                    side_effect=_ts_outputs(
                        dns_name="Mac-Mini.Example.TS.Net..",
                        allow_funnel={"mac-mini.example.ts.net:10000": False},
                    ),
                ),
                patch.object(
                    mairon_pair_chat.http.client,
                    "HTTPSConnection",
                    return_value=conn,
                ) as https_cls,
            ):
                result = mairon_pair_chat.chat_endpoint(state)

            self.assertEqual(
                result,
                ("https://mac-mini.example.ts.net:10000", "tok-with-space", None),
            )
            https_cls.assert_called_once_with("mac-mini.example.ts.net", 10000, timeout=12)
            conn.request.assert_called_once_with(
                "POST",
                "/v1/chat",
                '{"op":"ping"}',
                {
                    "Authorization": "Bearer tok-with-space",
                    "Content-Type": "application/json",
                },
            )
            conn.close.assert_called_once()

    def test_rejects_extra_handler_route(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "bearer").write_text("tok")
            handlers = {
                "/": {"Proxy": "http://127.0.0.1:18796"},
                "/debug": {"Proxy": "http://127.0.0.1:18797"},
            }
            with (
                patch.object(
                    mairon_pair_chat.pairing,
                    "_run",
                    side_effect=_ts_outputs(handlers=handlers),
                ),
                self.assertRaises(pairing.PairingError),
            ):
                mairon_pair_chat.chat_endpoint(state)

    def test_rejects_truthy_non_bool_funnel_value(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "bearer").write_text("tok")
            with (
                patch.object(
                    mairon_pair_chat.pairing,
                    "_run",
                    side_effect=_ts_outputs(
                        allow_funnel={"mac.example.ts.net:10000": "enabled"}
                    ),
                ),
                self.assertRaises(pairing.PairingError),
            ):
                mairon_pair_chat.chat_endpoint(state)

    def test_missing_serve_key_raises_key_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "bearer").write_text("tok")
            with (
                patch.object(
                    mairon_pair_chat.pairing,
                    "_run",
                    side_effect=_ts_outputs(key_override="other.example.ts.net:10000"),
                ),
                self.assertRaises(KeyError),
            ):
                mairon_pair_chat.chat_endpoint(state)

    def test_invalid_tailscale_json_raises_value_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "bearer").write_text("tok")
            with (
                patch.object(
                    mairon_pair_chat.pairing,
                    "_run",
                    side_effect=["{not json"],
                ),
                self.assertRaises(ValueError),
            ):
                mairon_pair_chat.chat_endpoint(state)

    def test_closes_connection_on_http_exception_and_invalid_response_json(self):
        for exc_mode in ("request_raises", "bad_json"):
            with self.subTest(exc_mode=exc_mode), tempfile.TemporaryDirectory() as tmp:
                state = Path(tmp)
                (state / "bearer").write_text("tok")
                if exc_mode == "request_raises":
                    conn = MagicMock()
                    conn.request.side_effect = http.client.RemoteDisconnected("closed")
                    expected_exc = http.client.RemoteDisconnected
                else:
                    conn = _fake_conn(status=200, body="not-json")
                    expected_exc = ValueError
                with (
                    patch.object(
                        mairon_pair_chat.pairing,
                        "_run",
                        side_effect=_ts_outputs(include_funnel=False),
                    ),
                    patch.object(
                        mairon_pair_chat.http.client,
                        "HTTPSConnection",
                        return_value=conn,
                    ),
                    self.assertRaises(expected_exc),
                ):
                    mairon_pair_chat.chat_endpoint(state)
                conn.close.assert_called_once()


class ReceiptEdgeTests(unittest.TestCase):
    def test_accepts_extra_fields_when_nonce_and_status_match(self):
        raw = json.dumps({"nonce": "abc", "status": "connected", "detail": "ok"})
        self.assertTrue(mairon_pair_chat.receipt(raw, "abc"))

    def test_rejects_nonce_type_mismatch(self):
        raw = json.dumps({"nonce": 123, "status": "connected"})
        with self.assertRaises(pairing.StalePairingReceipt):
            mairon_pair_chat.receipt(raw, "123")

    def test_rejects_case_mismatched_status(self):
        raw = json.dumps({"nonce": "n-1", "status": "Connected"})
        with self.assertRaises(pairing.ConnectionUnconfirmed):
            mairon_pair_chat.receipt(raw, "n-1")

    def test_invalid_json_raises_json_decode_error(self):
        with self.assertRaises(json.JSONDecodeError):
            mairon_pair_chat.receipt("{bad", "n-1")


class MainAndEntrypointEdgeTests(unittest.TestCase):
    def test_missing_device_arg_exits_with_code_2(self):
        stderr = io.StringIO()
        with (
            patch("sys.argv", ["mairon_pair_chat.py"]),
            contextlib.redirect_stderr(stderr),
            self.assertRaises(SystemExit) as ctx,
        ):
            mairon_pair_chat.main()
        self.assertEqual(ctx.exception.code, 2)

    def test_creates_cache_dir_0700_binds_partials_and_prints_confirmation(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            state = home / ".local/share/mairon/chat"
            state.mkdir(parents=True)
            (state / "peer").write_text(" +12025550199 \n")
            stdout = io.StringIO()
            with (
                patch("pathlib.Path.home", return_value=home),
                patch("sys.argv", ["mairon_pair_chat.py", "--device", "dev-42"]),
                patch.object(
                    mairon_pair_chat.pairing, "_load_contact", return_value="+12025550199"
                ),
                patch.object(mairon_pair_chat.pairing, "pair") as pair_mock,
                contextlib.redirect_stdout(stdout),
            ):
                mairon_pair_chat.main()

            cache_dir = home / "Library/Caches/Mairon"
            self.assertTrue(cache_dir.is_dir())
            self.assertEqual(stat.S_IMODE(cache_dir.stat().st_mode), 0o700)
            self.assertEqual(
                stdout.getvalue().strip(),
                "The iPhone confirmed the authenticated Mac chat route. No message sent.",
            )
            _, kwargs = pair_mock.call_args
            self.assertEqual(
                kwargs["copy_to"].keywords,
                {"target": "Library/Caches/mairon-chat.json"},
            )
            self.assertEqual(
                kwargs["read_result"].keywords,
                {"source": "Library/Caches/mairon-chat-result.json"},
            )

    def test_lock_contention_raises_blocking_io_error_without_pairing(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            state = home / ".local/share/mairon/chat"
            state.mkdir(parents=True)
            (state / "peer").write_text("+12025550199")
            cache_dir = home / "Library/Caches/Mairon"
            cache_dir.mkdir(parents=True)
            with (cache_dir / "pair.lock").open("a") as held:
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                try:
                    with (
                        patch("pathlib.Path.home", return_value=home),
                        patch("sys.argv", ["mairon_pair_chat.py", "--device", "dev-42"]),
                        patch.object(mairon_pair_chat.pairing, "pair") as pair_mock,
                        self.assertRaises(BlockingIOError),
                    ):
                        mairon_pair_chat.main()
                    pair_mock.assert_not_called()
                finally:
                    fcntl.flock(held, fcntl.LOCK_UN)

    def test_script_entrypoint_formats_pairing_and_generic_errors(self):
        script_path = str(SCRIPTS_DIR / "mairon_pair_chat.py")
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            state = home / ".local/share/mairon/chat"
            state.mkdir(parents=True)
            (state / "peer").write_text("+12025550101")
            with (
                patch("pathlib.Path.home", return_value=home),
                patch("sys.argv", [script_path, "--device", "dev-1"]),
                patch.object(pairing, "_load_contact", return_value="+12025550102"),
                self.assertRaises(SystemExit) as ctx_pair,
            ):
                runpy.run_path(script_path, run_name="__main__")
            self.assertEqual(
                str(ctx_pair.exception),
                "the bridge peer does not match Instinct",
            )

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            with (
                patch("pathlib.Path.home", return_value=home),
                patch("sys.argv", [script_path, "--device", "dev-1"]),
                self.assertRaises(SystemExit) as ctx_os,
            ):
                runpy.run_path(script_path, run_name="__main__")
            self.assertEqual(
                str(ctx_os.exception),
                "Check the Mac chat service, private route and paired device.",
            )


if __name__ == "__main__":
    unittest.main()
