import http.client
import json
import os
import stat
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

import cold_start_relay as relay


class ColdStartRelayTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="mairon-cold-start-test-")
        self.root = Path(self._tmp.name)
        (self.root / "phase").write_text("seed", encoding="utf-8")
        self.bearer = "a" * 32
        self.replacement = "b" * 32
        handler = relay.make_handler(self.root, self.bearer, self.replacement)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.port = self.server.server_port
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self._tmp.cleanup()

    def _post(self, path, payload, auth=None, raw_body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            body = raw_body if raw_body is not None else json.dumps(payload).encode("utf-8")
            headers = {"Content-Type": "application/json", "Content-Length": str(len(body))}
            if auth is not None:
                headers["Authorization"] = auth
            conn.putrequest("POST", path)
            for key, value in headers.items():
                conn.putheader(key, value)
            conn.endheaders()
            conn.send(body)
            resp = conn.getresponse()
            data = json.loads(resp.read().decode("utf-8"))
            return resp.status, data
        finally:
            conn.close()

    def test_non_ascii_authorization_returns_403_without_error(self):
        status, data = self._post("/v1/chat", {"op": "ping"}, auth="Bearer \xe9token")
        self.assertEqual(status, 403)
        self.assertEqual(data, {"error": "not a fixture request"})

    def test_invalid_path_and_wrong_bearer_return_403(self):
        status, _ = self._post("/other", {"op": "ping"}, auth=f"Bearer {self.bearer}")
        self.assertEqual(status, 403)
        status, _ = self._post("/v1/chat", {"op": "ping"}, auth="Bearer wrong")
        self.assertEqual(status, 403)

    def test_ping_accepts_original_and_replacement_bearers(self):
        for token in (self.bearer, self.replacement):
            status, data = self._post("/v1/chat", {"op": "ping"}, auth=f"Bearer {token}")
            self.assertEqual(status, 200)
            self.assertEqual(data, {"ok": True})

    def test_invalid_payload_and_unknown_phase_return_400(self):
        status, _ = self._post(
            "/v1/chat",
            None,
            auth=f"Bearer {self.bearer}",
            raw_body=b"not-json",
        )
        self.assertEqual(status, 400)
        (self.root / "phase").write_text("not-a-phase", encoding="utf-8")
        status, _ = self._post("/v1/chat", {"op": "ping"}, auth=f"Bearer {self.bearer}")
        self.assertEqual(status, 400)

    def test_thread_before_release_is_rejected_then_serves_same_cursor(self):
        (self.root / "phase").write_text("same", encoding="utf-8")
        status, _ = self._post(
            "/v1/chat",
            {"op": "thread", "lane": "instinct"},
            auth=f"Bearer {self.bearer}",
        )
        self.assertEqual(status, 409)
        self.assertTrue((self.root / "thread-while-held-same").exists())

        (self.root / "release-same").touch()
        status, data = self._post(
            "/v1/chat",
            {"op": "thread", "lane": "instinct", "after": relay.cursor(1)},
            auth=f"Bearer {self.bearer}",
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["next_after"], relay.cursor(2))
        self.assertEqual([item["guid"] for item in data["items"]], ["cold-b"])
        self.assertTrue((self.root / "same-cursor-verified").exists())

    def test_write_json_sets_private_mode_and_replaces_existing_file(self):
        target = self.root / "pairing-transfer.json"
        relay.write_json(target, {"step": 1})
        mode = stat.S_IMODE(os.stat(target).st_mode)
        self.assertEqual(mode, 0o600)
        relay.write_json(target, {"step": 2})
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"step": 2})
        self.assertFalse(target.with_suffix(".working").exists())

    def test_row_helper_for_media_and_mutable_phases(self):
        media = relay.row("media-seed")
        self.assertEqual(media["guid"], "fixture-media-same-row")
        self.assertEqual(len(media["attachments"]), 1)
        mutable = relay.row("mutable-recovery")
        self.assertEqual(mutable["guid"], "cold-a")


if __name__ == "__main__":
    unittest.main()
