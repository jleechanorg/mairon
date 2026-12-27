"""Offline unit tests for mairon/fixtures/serve_synced_reply_loopback.py."""

import json
from pathlib import Path
import signal
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "mairon/fixtures/serve_synced_reply_loopback.py"
FIXTURE = ROOT / "mairon/fixtures/synced-reply-incoming.json"
TOKEN = "a1b2c3d4e5f6g7h8i9j0k1l2m3n4o5p6"


def _make_ssl_ctx():
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


class LoopbackServerHandle:
    def __init__(self, cert, key, token_file, mode, extra_args=()):
        self.cmd = [
            sys.executable,
            str(SCRIPT),
            "--cert", str(cert),
            "--key", str(key),
            "--token-file", str(token_file),
            "--mode", mode,
            "--port", "0",
            *extra_args,
        ]
        self.proc = None
        self.origin = None
        self.events = []
        self._ctx = _make_ssl_ctx()
        self._reader_thread = None

    def __enter__(self):
        self.proc = subprocess.Popen(
            self.cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        ready_line = self.proc.stdout.readline()
        if not ready_line:
            stderr = self.proc.stderr.read()
            raise RuntimeError(f"fixture failed to start: {stderr}")
        ready = json.loads(ready_line)
        self.events.append(ready)
        self.origin = ready["origin"]
        self._reader_thread = threading.Thread(target=self._drain_stdout, daemon=True)
        self._reader_thread.start()
        return self

    def _drain_stdout(self):
        for line in self.proc.stdout:
            line = line.strip()
            if line:
                self.events.append(json.loads(line))

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.send_signal(signal.SIGINT)
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
        if self._reader_thread:
            self._reader_thread.join(timeout=2)
        if self.proc:
            if self.proc.stdout:
                self.proc.stdout.close()
            if self.proc.stderr:
                self.proc.stderr.close()
        return self.proc.returncode if self.proc else None

    def __exit__(self, *_):
        self.stop()

    def post(self, path, payload, token=TOKEN, raw_body=None, headers=None):
        data = raw_body if raw_body is not None else json.dumps(payload).encode("utf-8")
        req_headers = {"Content-Type": "application/json"}
        if token is not None:
            req_headers["Authorization"] = f"Bearer {token}"
        if headers:
            req_headers.update(headers)
        req = urllib.request.Request(
            f"{self.origin}{path}",
            data=data,
            headers=req_headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, context=self._ctx, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))


class TestServeSyncedReplyLoopback(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmpdir = tempfile.TemporaryDirectory()
        tmp = Path(cls._tmpdir.name)
        cls.cert = tmp / "cert.pem"
        cls.key = tmp / "key.pem"
        cls.token_file = tmp / "token.txt"
        cls.token_file.write_text(TOKEN + "\n")
        cls.fixture = json.loads(FIXTURE.read_text())
        subprocess.run(
            [
                "openssl", "req", "-x509", "-newkey", "rsa:2048",
                "-nodes", "-keyout", str(cls.key), "-out", str(cls.cert),
                "-days", "1", "-subj", "/CN=127.0.0.1",
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    @classmethod
    def tearDownClass(cls):
        cls._tmpdir.cleanup()

    def _run_cli(self, *args, token_file=None):
        tf = token_file or self.token_file
        return subprocess.run(
            [
                sys.executable, str(SCRIPT),
                "--cert", str(self.cert),
                "--key", str(self.key),
                "--token-file", str(tf),
                *args,
            ],
            capture_output=True,
            text=True,
            timeout=5,
        )

    def test_cli_validation_rejects_invalid_flag_combinations(self):
        res = self._run_cli("--mode", "legacy", "--hold-old", "clean")
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("race fixtures require verified mode", res.stderr)

        res = self._run_cli("--mode", "legacy", "--stale-burst")
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("race fixtures require verified mode", res.stderr)

        res = self._run_cli("--mode", "verified", "--hold-old", "clean", "--stale-burst")
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("select one race fixture", res.stderr)

    def test_cli_validation_rejects_weak_or_non_ascii_tokens(self):
        tmp = Path(self._tmpdir.name)
        for name, content in (
            ("short.txt", "short-token"),
            ("space.txt", "a" * 16 + " " + "b" * 16),
            ("unicode.txt", "a" * 31 + "é"),
        ):
            tf = tmp / name
            tf.write_text(content)
            res = self._run_cli("--mode", "verified", token_file=tf)
            self.assertNotEqual(res.returncode, 0, msg=name)
            self.assertIn("32 printable ASCII", res.stderr)

    def test_auth_routing_and_request_validation(self):
        with LoopbackServerHandle(self.cert, self.key, self.token_file, "verified") as srv:
            status, body = srv.post("/unknown", {"op": "ping"})
            self.assertEqual(status, 404)
            self.assertIn("error", body)

            status, _ = srv.post("/v1/chat", {"op": "ping"}, token=None)
            self.assertEqual(status, 401)
            status, _ = srv.post("/v1/chat", {"op": "ping"}, token="wrong-token")
            self.assertEqual(status, 401)

            status, _ = srv.post("/v1/chat", None, raw_body=b"")
            self.assertEqual(status, 400)
            status, _ = srv.post("/v1/chat", None, raw_body=b"{not-json")
            self.assertEqual(status, 400)
            status, _ = srv.post("/v1/chat", ["not", "a", "dict"])
            self.assertEqual(status, 400)
            status, _ = srv.post("/v1/chat", {"op": "bogus"})
            self.assertEqual(status, 400)

            status, body = srv.post("/v1/chat", {"op": "ping"})
            self.assertEqual((status, body), (200, {"ok": True}))

            status, _ = srv.post("/fixture/timeline", {"op": "status"})
            self.assertEqual(status, 404)

    def test_legacy_mode_strips_scope_and_blocks_send_with_exit_code_1(self):
        with LoopbackServerHandle(self.cert, self.key, self.token_file, "legacy") as srv:
            status, body = srv.post("/v1/chat", {"op": "lanes"})
            self.assertEqual(status, 200)
            for lane in body["lanes"]:
                self.assertNotIn("transcript_scope", lane)

            status, body = srv.post("/v1/chat", {
                "op": "thread",
                "lane": "instinct",
                "transcript_contract": "scope-receipts-v1",
            })
            self.assertEqual(status, 200)
            self.assertEqual(body, self.fixture["legacy"])

            status, body = srv.post("/v1/chat", {
                "op": "thread",
                "lane": "instinct",
                "before": "x",
            })
            self.assertEqual(status, 400)
            self.assertEqual(body["code"], "thread_invalid")

            status, body = srv.post("/v1/chat", {"op": "send", "text": "hi"})
            self.assertEqual(status, 409)
            self.assertTrue(body["not_sent"])
            rc = srv.stop()
            self.assertEqual(rc, 1)
            event_names = [e["event"] for e in srv.events]
            self.assertIn("denied_proof", event_names)
            self.assertIn("send_attempt", event_names)

    def test_verified_mode_returns_scope_and_negotiates_contract(self):
        with LoopbackServerHandle(self.cert, self.key, self.token_file, "verified") as srv:
            status, body = srv.post("/v1/chat", {"op": "lanes"})
            self.assertEqual(status, 200)
            self.assertEqual(body, self.fixture["lanes"])

            status, body = srv.post("/v1/chat", {
                "op": "thread",
                "lane": "instinct",
                "transcript_contract": "scope-receipts-v1",
            })
            self.assertEqual(status, 200)
            self.assertEqual(body, self.fixture["verified"])

            rc = srv.stop()
            self.assertEqual(rc, 0)
            event_names = [e["event"] for e in srv.events]
            self.assertIn("negotiated", event_names)

    def test_stale_burst_timeline_and_pagination(self):
        orig_cursor = self.fixture["legacy"]["next_after"]
        with LoopbackServerHandle(
            self.cert, self.key, self.token_file, "verified", extra_args=("--stale-burst",)
        ) as srv:
            status, _ = srv.post("/fixture/timeline", {"op": "rotate"})
            self.assertEqual(status, 409)

            status, state = srv.post("/fixture/timeline", {"op": "arm"})
            self.assertEqual(status, 200)
            self.assertTrue(state["armed"])

            # Repeated arm must fail with 409.
            status, _ = srv.post("/fixture/timeline", {"op": "arm"})
            self.assertEqual(status, 409)

            # First after triggers stale page.
            status, stale = srv.post("/v1/chat", {"op": "thread", "lane": "instinct", "after": orig_cursor})
            self.assertEqual(status, 200)
            self.assertTrue(stale["stale"])
            self.assertEqual(stale["items"], [])

            # Newest page returns last 100 burst items.
            status, newest = srv.post("/v1/chat", {"op": "thread", "lane": "instinct"})
            self.assertEqual(status, 200)
            self.assertEqual(len(newest["items"]), 100)
            self.assertEqual(newest["items"][0]["guid"], "fixture-burst-031")
            self.assertEqual(newest["items"][-1]["guid"], "fixture-burst-130")

            # After original cursor returns first 100 burst items with has_more.
            status, page1 = srv.post("/v1/chat", {"op": "thread", "lane": "instinct", "after": orig_cursor})
            self.assertEqual(status, 200)
            self.assertEqual(len(page1["items"]), 100)
            self.assertTrue(page1["has_more"])
            self.assertEqual(page1["next_after"], "v3:106:bbbbbbbbbbbbbbbb")

            # Follow-up page returns remaining 30 burst items.
            status, page2 = srv.post("/v1/chat", {"op": "thread", "lane": "instinct", "after": page1["next_after"]})
            self.assertEqual(status, 200)
            self.assertEqual(len(page2["items"]), 30)
            self.assertEqual(page2["next_after"], "v3:136:cccccccccccccccc")

            status, final_state = srv.post("/fixture/timeline", {"op": "status"})
            self.assertEqual(status, 200)
            self.assertTrue(final_state["stale"])
            self.assertTrue(final_state["newest"])
            self.assertTrue(final_state["first_after_preserved"])
            self.assertEqual(final_state["rows_served"], 130)
            self.assertEqual(final_state["send_attempts"], 0)

    def test_hold_old_race_fixture_lifecycle(self):
        orig_cursor = self.fixture["legacy"]["next_after"]
        with LoopbackServerHandle(
            self.cert, self.key, self.token_file, "verified", extra_args=("--hold-old", "reset")
        ) as srv:
            # Rotate before held must return 409.
            status, _ = srv.post("/fixture/timeline", {"op": "rotate"})
            self.assertEqual(status, 409)

            status, state = srv.post("/fixture/timeline", {"op": "arm"})
            self.assertEqual(status, 200)
            self.assertTrue(state["armed"])

            held_result = {}

            def fetch_held():
                held_result["res"] = srv.post(
                    "/v1/chat", {"op": "thread", "lane": "instinct", "after": orig_cursor}
                )

            t = threading.Thread(target=fetch_held)
            t.start()

            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                _, st = srv.post("/fixture/timeline", {"op": "status"})
                if st["held"]:
                    break
                time.sleep(0.05)
            self.assertTrue(st["held"])

            status, st = srv.post("/fixture/timeline", {"op": "rotate"})
            self.assertEqual(status, 200)
            self.assertTrue(st["rotated"])

            status, lanes = srv.post("/v1/chat", {"op": "lanes"})
            self.assertEqual(status, 200)
            self.assertEqual(lanes["lanes"][0]["name"], "Messages (fixture rotated)")

            status, newest = srv.post("/v1/chat", {"op": "thread", "lane": "instinct"})
            self.assertEqual(status, 200)
            self.assertEqual(newest["next_after"], "v3:1337:eeeeeeeeeeeeeeee")

            status, st = srv.post("/fixture/timeline", {"op": "release"})
            self.assertEqual(status, 200)
            self.assertTrue(st["released"])

            t.join(timeout=5)
            self.assertFalse(t.is_alive())
            h_status, h_body = held_result["res"]
            self.assertEqual(h_status, 200)
            self.assertEqual(h_body["items"][0]["guid"], "fixture-late-old-binding")
            self.assertEqual(h_body["next_after"], "v3:2666:aaaaaaaaaaaaaaaa")
            self.assertTrue(h_body["reset"])
            self.assertFalse(h_body["stale"])

            # Verified contract call after release increments verified count.
            status, _ = srv.post("/v1/chat", {
                "op": "thread",
                "lane": "instinct",
                "transcript_contract": "scope-receipts-v1",
            })
            self.assertEqual(status, 200)

            status, after_res = srv.post(
                "/v1/chat", {"op": "thread", "lane": "instinct", "after": orig_cursor}
            )
            self.assertEqual(status, 200)
            self.assertEqual(after_res["items"], [])

            status, final_state = srv.post("/fixture/timeline", {"op": "status"})
            self.assertEqual(status, 200)
            self.assertEqual(final_state["newest"], 1)
            self.assertEqual(final_state["verified"], 1)
            self.assertTrue(final_state["first_after_preserved"])


if __name__ == "__main__":
    unittest.main()
