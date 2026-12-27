"""Offline unit tests for mairon/Tests/cold_start_relay.py."""

import http.client
import importlib.util
import json
import os
import stat
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

MODULE_PATH = Path(__file__).resolve().parent.parent / "mairon" / "Tests" / "cold_start_relay.py"
SPEC = importlib.util.spec_from_file_location("cold_start_relay", MODULE_PATH)
assert SPEC and SPEC.loader
relay = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(relay)

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


class HelpersTest(unittest.TestCase):
    def test_cursor_format(self):
        self.assertEqual(relay.cursor(0), "v3:0:0000000000000000")
        self.assertEqual(relay.cursor(42), "v3:42:0000000000000000")

    def test_row_standard_phases(self):
        for phase in ("seed", "same", "changed", "discovery-recovered"):
            guid, text, ts, _seq = relay.ROWS[phase]
            self.assertEqual(relay.row(phase), {"guid": guid, "text": text, "ts": ts})

    def test_row_aliases_to_seed(self):
        seed_guid, seed_text, seed_ts, _seq = relay.ROWS["seed"]
        expected = {"guid": seed_guid, "text": seed_text, "ts": seed_ts}
        for phase in (
            "mutable-seed",
            "mutable-failure",
            "mutable-recovery",
            "mutable-repaired",
            "discovery-offline",
            "discovery-stale",
        ):
            self.assertEqual(relay.row(phase), expected)

    def test_row_media_phase(self):
        item = relay.row("media-seed")
        self.assertEqual(item["guid"], "fixture-media-same-row")
        self.assertEqual(item["ts"], relay.ROWS["seed"][2])
        self.assertEqual(len(item["attachments"]), 1)
        self.assertEqual(item["attachments"][0]["id"], "fixture-media-id")
        self.assertEqual(item["attachments"][0]["mime"], "image/png")

    def test_private_open_and_write_json_mode_0600(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            raw_path = root / "secret.bin"
            fd = relay.private_open(raw_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
            self.assertEqual(stat.S_IMODE(raw_path.stat().st_mode), 0o600)

            json_path = root / "pairing.json"
            payload = {"endpoint": "https://127.0.0.1:1234", "ok": True}
            relay.write_json(json_path, payload)
            self.assertEqual(stat.S_IMODE(json_path.stat().st_mode), 0o600)
            self.assertEqual(json.loads(json_path.read_text(encoding="utf-8")), payload)
            self.assertFalse(json_path.with_suffix(".working").exists())


class RelayHandlerTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmpdir.name)
        self.bearer = "original-bearer-token"
        self.replacement = "replacement-bearer-token"
        (self.root / "phase").write_text("seed", encoding="utf-8")

        handler_cls = relay.make_handler(self.root, self.bearer, self.replacement)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.tmpdir.cleanup()

    def _set_phase(self, phase):
        (self.root / "phase").write_text(phase, encoding="utf-8")

    def _post(self, body, *, path="/v1/chat", token=None, headers=None, raw_body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            req_headers = {}
            if token is not None:
                req_headers["Authorization"] = f"Bearer {token}"
            if headers:
                req_headers.update(headers)
            data = raw_body if raw_body is not None else json.dumps(body).encode("utf-8")
            conn.request("POST", path, body=data, headers=req_headers)
            resp = conn.getresponse()
            return resp.status, resp.getheader("Content-Type"), resp.read()
        finally:
            conn.close()

    def _post_json(self, body, *, token=None, path="/v1/chat"):
        if token is None:
            token = self.bearer
        status, ctype, raw = self._post(body, path=path, token=token)
        self.assertEqual(ctype, "application/json")
        return status, json.loads(raw.decode("utf-8"))

    def test_auth_and_path_rejected(self):
        status, payload = self._post_json({"op": "ping"}, path="/v1/other")
        self.assertEqual(status, 403)
        self.assertIn("error", payload)

        status, _ctype, raw = self._post({"op": "ping"}, token="wrong-token")
        self.assertEqual(status, 403)
        self.assertIn("error", json.loads(raw))

        status, _ctype, _raw = self._post({"op": "ping"}, token=None)
        self.assertEqual(status, 403)

    def test_invalid_requests_return_400(self):
        status, _ctype, _raw = self._post(None, token=self.bearer, raw_body=b"")
        self.assertEqual(status, 400)

        status, _ctype, _raw = self._post(None, token=self.bearer, raw_body=b"x" * 8193)
        self.assertEqual(status, 400)

        status, _ctype, _raw = self._post(
            None, token=self.bearer, raw_body=b"{not-json", headers={"Content-Length": "9"}
        )
        self.assertEqual(status, 400)

        status, _ctype, _raw = self._post({}, token=self.bearer)
        self.assertEqual(status, 400)

        self._set_phase("not-a-real-phase")
        status, _ctype, _raw = self._post({"op": "ping"}, token=self.bearer)
        self.assertEqual(status, 400)

    def test_ping_accepts_original_and_replacement_bearers(self):
        for tok in (self.bearer, self.replacement):
            status, payload = self._post_json({"op": "ping"}, token=tok)
            self.assertEqual(status, 200)
            self.assertEqual(payload, {"ok": True})

    def test_lanes_seed_changed_and_offline_phases(self):
        for phase, online, rev_char in (
            ("seed", True, "a"),
            ("changed", True, "b"),
            ("mutable-seed", False, "a"),
            ("mutable-recovery", False, "a"),
            ("discovery-offline", False, "a"),
        ):
            self._set_phase(phase)
            (self.root / f"release-{phase}").touch()
            status, payload = self._post_json({"op": "lanes"})
            self.assertEqual(status, 200)
            lane = payload["lanes"][0]
            self.assertEqual(lane["id"], "instinct")
            self.assertIs(lane["online"], online)
            self.assertEqual(lane["revision"], rev_char * 64)
            self.assertTrue((self.root / f"lanes-held-{phase}").exists())
            self.assertTrue((self.root / f"lanes-served-{phase}").exists())

    def test_lanes_deliberate_failures_and_repaired_marker(self):
        self._set_phase("discovery-stale")
        (self.root / "release-discovery-stale").touch()
        status, _payload = self._post_json({"op": "lanes"})
        self.assertEqual(status, 503)
        self.assertTrue((self.root / "lanes-served-discovery-stale").exists())

        self._set_phase("mutable-failure")
        (self.root / "release-mutable-failure").touch()
        status, _payload = self._post_json({"op": "lanes"})
        self.assertEqual(status, 503)
        self.assertTrue((self.root / "mutable-failure-returned").exists())

        self._set_phase("mutable-repaired")
        (self.root / "release-mutable-repaired").touch()
        status, _payload = self._post_json({"op": "lanes"}, token=self.replacement)
        self.assertEqual(status, 200)
        self.assertTrue((self.root / "mutable-new-pair-lanes").exists())

    def test_lanes_timeout_when_gate_never_released(self):
        self._set_phase("seed")
        with (
            mock.patch.object(relay.time, "monotonic", side_effect=[0.0, 19.0]),
            mock.patch.object(relay.time, "sleep"),
        ):
            status, payload = self._post_json({"op": "lanes"})
        self.assertEqual(status, 503)
        self.assertIn("timed out", payload["error"])
        self.assertTrue((self.root / "lanes-timeout-seed").exists())

    def test_thread_held_returns_409(self):
        self._set_phase("seed")
        status, _payload = self._post_json({"op": "thread", "lane": "instinct"})
        self.assertEqual(status, 409)
        self.assertTrue((self.root / "thread-while-held-seed").exists())

    def test_thread_standard_phases_and_cursors(self):
        self._set_phase("same")
        (self.root / "release-same").touch()
        status, payload = self._post_json({"op": "thread", "lane": "instinct"})
        self.assertEqual(status, 200)
        self.assertEqual([i["guid"] for i in payload["items"]], ["cold-a", "cold-b"])
        self.assertEqual(payload["next_after"], relay.cursor(2))
        self.assertEqual(payload["epoch"], "cold-a")

        status, payload = self._post_json(
            {"op": "thread", "lane": "instinct", "after": relay.cursor(1)}
        )
        self.assertEqual(status, 200)
        self.assertEqual([i["guid"] for i in payload["items"]], ["cold-b"])
        self.assertTrue((self.root / "same-cursor-verified").exists())

        self._set_phase("changed")
        (self.root / "release-changed").touch()
        status, payload = self._post_json({"op": "thread", "lane": "instinct"})
        self.assertEqual(status, 200)
        self.assertEqual(payload["epoch"], "cold-b")
        self.assertEqual(payload["next_after"], relay.cursor(3))

        self._set_phase("discovery-recovered")
        (self.root / "release-discovery-recovered").touch()
        status, payload = self._post_json(
            {"op": "thread", "lane": "instinct", "after": relay.cursor(1)}
        )
        self.assertEqual(status, 200)
        self.assertEqual([i["guid"] for i in payload["items"]], ["recovered-relay-row"])

        with mock.patch.object(relay.time, "sleep"):
            status, payload = self._post_json(
                {"op": "thread", "lane": "instinct", "after": relay.cursor(99)}
            )
        self.assertEqual(status, 200)
        self.assertEqual(payload["items"], [])

    def test_thread_tail_seed_and_relaunch(self):
        self._set_phase("tail-seed")
        (self.root / "release-tail-seed").touch()
        status, payload = self._post_json({"op": "thread", "lane": "instinct"})
        self.assertEqual(status, 200)
        self.assertEqual(len(payload["items"]), 40)
        self.assertEqual(payload["items"][-1]["text"], "Cached startup tail 40")
        self.assertEqual(payload["next_after"], relay.cursor(40))
        self.assertEqual(payload["epoch"], "cold-tail")

        with mock.patch.object(relay.time, "sleep"):
            status, payload = self._post_json(
                {"op": "thread", "lane": "instinct", "after": relay.cursor(40)}
            )
        self.assertEqual(status, 200)
        self.assertEqual(payload["items"], [])

        self._set_phase("tail-relaunch")
        (self.root / "release-tail-relaunch").touch()
        (self.root / "release-tail-thread").touch()
        status, payload = self._post_json(
            {"op": "thread", "lane": "instinct", "after": relay.cursor(40)}
        )
        self.assertEqual(status, 200)
        self.assertEqual([i["guid"] for i in payload["items"]], [f"tail-{i}" for i in range(41, 53)])
        self.assertEqual(payload["items"][-1]["text"], "Authoritative startup tail 52")
        self.assertTrue((self.root / "tail-thread-started").exists())
        self.assertTrue((self.root / "tail-authoritative-served").exists())

    def test_media_gates_validation_and_png_bytes(self):
        self._set_phase("media-seed")
        status, _payload = self._post_json(
            {"op": "media", "guid": "wrong", "attachment": "fixture-media-id"}
        )
        self.assertEqual(status, 404)
        self.assertTrue((self.root / "unexpected-operation").exists())

        status, _payload = self._post_json(
            {"op": "media", "guid": "fixture-media-same-row", "attachment": "fixture-media-id"}
        )
        self.assertEqual(status, 409)
        self.assertTrue((self.root / "media-before-discovery-media-seed").exists())

        (self.root / "release-media-seed").touch()
        (self.root / "release-bytes-media-seed-new").touch()
        status, ctype, raw = self._post(
            {"op": "media", "guid": "fixture-media-same-row", "attachment": "fixture-media-id"},
            token=self.replacement,
        )
        self.assertEqual(status, 200)
        self.assertEqual(ctype, "image/png")
        self.assertTrue(raw.startswith(PNG_MAGIC))
        self.assertTrue((self.root / "media-request-media-seed-new").exists())
        self.assertTrue((self.root / "media-response-attempted-media-seed-new").exists())

    def test_media_timeout_returns_503(self):
        self._set_phase("media-held")
        (self.root / "release-media-held").touch()
        with (
            mock.patch.object(relay.time, "monotonic", side_effect=[0.0, 16.0]),
            mock.patch.object(relay.time, "sleep"),
        ):
            status, payload = self._post_json(
                {"op": "media", "guid": "fixture-media-same-row", "attachment": "fixture-media-id"}
            )
        self.assertEqual(status, 503)
        self.assertIn("timed out", payload["error"])

    def test_status_and_unexpected_operations(self):
        self._set_phase("mutable-seed")
        with mock.patch.object(relay.time, "sleep") as sleep_mock:
            status, _payload = self._post_json({"op": "status"}, token=self.bearer)
        self.assertEqual(status, 503)
        sleep_mock.assert_called_once_with(20)
        self.assertTrue((self.root / "mutable-original-status-mutable-seed").exists())

        self._set_phase("mutable-repaired")
        status, _payload = self._post_json({"op": "bogus"}, token=self.replacement)
        self.assertEqual(status, 405)
        self.assertTrue((self.root / "mutable-new-pair-unexpected").exists())
        self.assertTrue((self.root / "unexpected-operation").exists())


class MainGuardTest(unittest.TestCase):
    def test_main_rejects_reused_scratch_directory(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "pairing-transfer.json").write_text("{}", encoding="utf-8")
            argv = [
                "cold_start_relay.py",
                "--root",
                str(root),
                "--cert",
                str(root / "cert.pem"),
                "--key",
                str(root / "key.pem"),
            ]
            with mock.patch("sys.argv", argv), self.assertRaises(SystemExit) as ctx:
                relay.main()
            self.assertNotEqual(ctx.exception.code, 0)


if __name__ == "__main__":
    unittest.main()
