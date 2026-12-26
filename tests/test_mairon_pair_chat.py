import io
import json
import runpy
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


def _fake_ts_outputs(dns_name="mac.example.ts.net.", proxy="http://127.0.0.1:18796", allow_funnel=None, include_funnel=True):
    status = json.dumps({"Self": {"DNSName": dns_name}})
    key = f"{dns_name.rstrip('.').lower()}:10000"
    serve_dict = {
        "Web": {
            key: {
                "Handlers": {"/": {"Proxy": proxy}},
            }
        }
    }
    if include_funnel:
        serve_dict["AllowFunnel"] = allow_funnel
    serve = json.dumps(serve_dict)
    return [status, serve]


def _fake_conn(status=200, body='{"ok": true}'):
    conn = MagicMock()
    resp = io.BytesIO(body.encode("utf-8"))
    resp.status = status
    conn.getresponse.return_value = resp
    return conn


class MaironPairChatTests(unittest.TestCase):
    def test_chat_endpoint_returns_private_https_origin_and_bearer(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "bearer").write_text("secret-token\n")
            conn = _fake_conn()
            with (
                patch.object(mairon_pair_chat.pairing, "_run", side_effect=_fake_ts_outputs(include_funnel=False)),
                patch.object(mairon_pair_chat.http.client, "HTTPSConnection", return_value=conn) as https_cls,
            ):
                result = mairon_pair_chat.chat_endpoint(state)

            self.assertEqual(result, ("https://mac.example.ts.net:10000", "secret-token", None))
            https_cls.assert_called_once_with("mac.example.ts.net", 10000, timeout=12)
            conn.request.assert_called_once_with(
                "POST",
                "/v1/chat",
                '{"op":"ping"}',
                {"Authorization": "Bearer secret-token", "Content-Type": "application/json"},
            )
            conn.close.assert_called_once()

    def test_chat_endpoint_handles_null_allow_funnel(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "bearer").write_text("tok")
            conn = _fake_conn()
            with (
                patch.object(mairon_pair_chat.pairing, "_run", side_effect=_fake_ts_outputs(allow_funnel=None, include_funnel=True)),
                patch.object(mairon_pair_chat.http.client, "HTTPSConnection", return_value=conn),
            ):
                url, bearer, extra = mairon_pair_chat.chat_endpoint(state)

            self.assertEqual((url, bearer, extra), ("https://mac.example.ts.net:10000", "tok", None))
            conn.close.assert_called_once()

    def test_chat_endpoint_rejects_public_funnel(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "bearer").write_text("tok")
            funnel = {"mac.example.ts.net:10000": True}
            with (
                patch.object(mairon_pair_chat.pairing, "_run", side_effect=_fake_ts_outputs(allow_funnel=funnel)),
                self.assertRaises(pairing.PairingError),
            ):
                mairon_pair_chat.chat_endpoint(state)

    def test_chat_endpoint_rejects_wrong_proxy_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "bearer").write_text("tok")
            with (
                patch.object(mairon_pair_chat.pairing, "_run", side_effect=_fake_ts_outputs(proxy="http://127.0.0.1:19999")),
                self.assertRaises(pairing.PairingError),
            ):
                mairon_pair_chat.chat_endpoint(state)

    def test_chat_endpoint_rejects_failed_ping_and_closes_connection(self):
        for status, body in (
            (500, '{"ok": true}'),
            (200, '{"ok": false}'),
            (200, '{}'),
        ):
            with self.subTest(status=status, body=body), tempfile.TemporaryDirectory() as tmp:
                state = Path(tmp)
                (state / "bearer").write_text("tok")
                conn = _fake_conn(status=status, body=body)
                with (
                    patch.object(mairon_pair_chat.pairing, "_run", side_effect=_fake_ts_outputs(include_funnel=False)),
                    patch.object(mairon_pair_chat.http.client, "HTTPSConnection", return_value=conn),
                    self.assertRaises(pairing.PairingError),
                ):
                    mairon_pair_chat.chat_endpoint(state)
                conn.close.assert_called_once()

    def test_receipt_accepts_matching_connected_payload(self):
        raw = json.dumps({"nonce": "n-1", "status": "connected"})
        self.assertTrue(mairon_pair_chat.receipt(raw, "n-1"))

    def test_receipt_rejects_stale_or_non_dict_payload(self):
        for raw in (
            json.dumps({"nonce": "other", "status": "connected"}),
            json.dumps(["n-1", "connected"]),
            json.dumps("connected"),
            json.dumps({"status": "connected"}),
        ):
            with self.subTest(raw=raw), self.assertRaises(pairing.StalePairingReceipt):
                mairon_pair_chat.receipt(raw, "n-1")

    def test_receipt_rejects_unconfirmed_connection_status(self):
        for status in ("failed", "timeout", None):
            with self.subTest(status=status), self.assertRaises(pairing.ConnectionUnconfirmed):
                mairon_pair_chat.receipt(json.dumps({"nonce": "n-1", "status": status}), "n-1")

    def test_cli_malformed_receipt_redacts_parser_diagnostic(self):
        for raw in ("", '{"nonce":"synthetic-private-marker"'):
            with self.subTest(raw=raw):
                # Inject a real parser failure before touching local state.
                with (
                    patch(
                        "argparse.ArgumentParser.parse_args",
                        side_effect=lambda: mairon_pair_chat.receipt(raw, "n-1"),
                    ),
                    patch.object(pairing, "_run") as run_mock,
                    patch.object(pairing, "pair") as pair_mock,
                    self.assertRaises(SystemExit) as error,
                ):
                    runpy.run_module("mairon_pair_chat", run_name="__main__")
                self.assertEqual(
                    error.exception.code,
                    "Check the Mac chat service, private route and paired device.",
                )
                self.assertTrue(error.exception.__suppress_context__)
                run_mock.assert_not_called()
                pair_mock.assert_not_called()

    def test_main_rejects_peer_mismatch_without_calling_pair(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            state = home / ".local/share/mairon/chat"
            state.mkdir(parents=True)
            (state / "peer").write_text("+12025550101\n")
            with (
                patch("pathlib.Path.home", return_value=home),
                patch("sys.argv", ["mairon_pair_chat.py", "--device", "iphone-1"]),
                patch.object(mairon_pair_chat.pairing, "_load_contact", return_value="+12025550102"),
                patch.object(mairon_pair_chat.pairing, "pair") as pair_mock,
                self.assertRaises(pairing.PairingError),
            ):
                mairon_pair_chat.main()
            pair_mock.assert_not_called()

    def test_main_invokes_pair_when_peer_matches(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            state = home / ".local/share/mairon/chat"
            state.mkdir(parents=True)
            (state / "peer").write_text("+12025550103\n")
            with (
                patch("pathlib.Path.home", return_value=home),
                patch("sys.argv", ["mairon_pair_chat.py", "--device", "iphone-1"]),
                patch.object(mairon_pair_chat.pairing, "_load_contact", return_value="+12025550103"),
                patch.object(mairon_pair_chat.pairing, "pair") as pair_mock,
            ):
                mairon_pair_chat.main()
            pair_mock.assert_called_once()
            args, kwargs = pair_mock.call_args
            self.assertEqual(args[0], "iphone-1")
            self.assertEqual(args[1], state)
            self.assertEqual(kwargs["get_remote_pair"], mairon_pair_chat.chat_endpoint)
            self.assertEqual(kwargs["parse_result"], mairon_pair_chat.receipt)


if __name__ == "__main__":
    unittest.main()
