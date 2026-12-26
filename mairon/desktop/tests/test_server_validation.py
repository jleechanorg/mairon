"""Pure-stdlib unit tests for mairon.desktop.server request and config validation."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest
import uuid

from mairon.desktop import server


class TokenValidationTests(unittest.TestCase):
    def test_accepts_printable_ascii_non_space_within_limit(self):
        self.assertTrue(server._token("a", 1))
        self.assertTrue(server._token("tok_123.-~+/=", 20))
        self.assertTrue(server._token("x" * 256, 256))

    def test_rejects_empty_over_limit_whitespace_control_non_ascii_and_non_str(self):
        cases = [
            ("", 10),
            ("abcd", 3),
            ("has space", 20),
            ("tab\tchar", 20),
            ("newline\n", 20),
            ("ctrl\x1f", 20),
            ("del\x7f", 20),
            ("caf\u00e9", 20),
            (None, 20),
            (123, 20),
            (b"abc", 20),
        ]
        for value, limit in cases:
            with self.subTest(value=value, limit=limit):
                self.assertFalse(server._token(value, limit))


class ValidateChatDecisionAndAppOpsTests(unittest.TestCase):
    def test_decide_accepts_valid_payloads(self):
        sha40 = "a" * 40
        sha64 = "0123456789ABCDEF" * 4
        valid = [
            {
                "op": "decide",
                "repository": "jleechanorg/mairon",
                "number": 42,
                "head": sha40,
                "action": "approve",
            },
            {
                "op": "decide",
                "repository": "org_1/repo-2.py",
                "number": 1,
                "head": sha64,
                "action": "request changes",
                "workflow": "pr-review",
            },
        ]
        for body in valid:
            with self.subTest(body=body):
                self.assertEqual(server._validate_chat(body), ("decide", 200))

    def test_decide_rejects_invalid_fields(self):
        base = {
            "op": "decide",
            "repository": "jleechanorg/mairon",
            "number": 7,
            "head": "a" * 40,
            "action": "approve",
        }
        invalid = [
            {**base, "extra": 1},
            {k: v for k, v in base.items() if k != "action"},
            {**base, "repository": "no-slash"},
            {**base, "repository": "a/b/c"},
            {**base, "number": True},
            {**base, "number": 0},
            {**base, "number": -5},
            {**base, "number": "7"},
            {**base, "head": "a" * 39},
            {**base, "head": "a" * 41},
            {**base, "head": "z" * 40},
            {**base, "action": "merge"},
        ]
        for body in invalid:
            with self.subTest(body=body):
                with self.assertRaises(ValueError):
                    server._validate_chat(body)

    def test_app_ops_accept_valid_instinct_payloads(self):
        msg_id = str(uuid.uuid4())
        valid = [
            {
                "op": "app_send",
                "lane": "instinct",
                "revision": "rev-1",
                "id": msg_id,
                "text": "hello",
            },
            {
                "op": "app_send",
                "lane": "instinct",
                "revision": "rev-1",
                "id": msg_id,
                "text": "replying",
                "reply_to": {"lane": "instinct", "kind": "message_id", "id": "m-1"},
            },
            {
                "op": "app_history",
                "lane": "instinct",
                "revision": "rev-1",
            },
            {
                "op": "app_history",
                "lane": "instinct",
                "revision": "rev-1",
                "cursor": "cur-2",
            },
            {
                "op": "app_remove",
                "lane": "instinct",
                "revision": "rev-1",
                "id": msg_id,
            },
        ]
        for body in valid:
            with self.subTest(body=body):
                self.assertEqual(server._validate_chat(body), (body["op"], 200))

    def test_app_ops_reject_invalid_payloads(self):
        msg_id = str(uuid.uuid4())
        send_base = {
            "op": "app_send",
            "lane": "instinct",
            "revision": "rev-1",
            "id": msg_id,
            "text": "ok",
        }
        invalid = [
            {**send_base, "lane": "dot"},
            {**send_base, "revision": "bad space"},
            {**send_base, "id": msg_id.upper()},
            {**send_base, "id": "not-a-uuid"},
            {**send_base, "text": "   "},
            {**send_base, "text": "x" * 12001},
            {**send_base, "reply_to": {"lane": "dot", "kind": "message_id", "id": "m-1"}},
            {**send_base, "reply_to": {"lane": "instinct", "kind": "other", "id": "m-1"}},
            {**send_base, "reply_to": {"lane": "instinct", "kind": "reply_id", "id": ""}},
            {**send_base, "reply_to": {"lane": "instinct", "kind": "reply_id", "id": "m-1", "extra": 1}},
            {**send_base, "extra": True},
            {"op": "app_history", "lane": "instinct", "revision": "rev-1", "cursor": ""},
            {"op": "app_history", "lane": "instinct", "revision": "rev-1", "id": msg_id},
            {"op": "app_remove", "lane": "instinct", "revision": "rev-1", "id": "bad"},
            {"op": "app_remove", "lane": "instinct", "revision": "rev-1"},
        ]
        for body in invalid:
            with self.subTest(body=body):
                with self.assertRaises(ValueError):
                    server._validate_chat(body)

    def test_thread_lanes_and_ping_boundaries(self):
        self.assertEqual(server._validate_chat({"op": "lanes"}), ("lanes", 200))
        self.assertEqual(
            server._validate_chat({"op": "lanes", "scope": "instinct"}),
            ("lanes", 200),
        )
        self.assertEqual(server._validate_chat({"op": "reviews"}), ("reviews", 200))
        self.assertEqual(server._validate_chat({"op": "ping"}), ("ping", 200))
        self.assertEqual(
            server._validate_chat(
                {
                    "op": "thread",
                    "lane": "instinct",
                    "after": "tok1",
                    "limit": 200,
                    "wait_ms": 10_000,
                    "transcript_contract": "scope-receipts-v1",
                }
            ),
            ("thread", 200),
        )
        invalid = [
            {"op": "lanes", "scope": "dot"},
            {"op": "reviews", "lane": "instinct"},
            {"op": "ping", "extra": 1},
            {"op": "thread", "lane": "dot"},
            {"op": "thread", "lane": "instinct", "after": "a", "before": "b"},
            {"op": "thread", "lane": "instinct", "limit": True},
            {"op": "thread", "lane": "instinct", "limit": 0},
            {"op": "thread", "lane": "instinct", "limit": 201},
            {"op": "thread", "lane": "instinct", "wait_ms": False},
            {"op": "thread", "lane": "instinct", "wait_ms": -1},
            {"op": "thread", "lane": "instinct", "wait_ms": 10_001},
            {"op": "thread", "lane": "instinct", "transcript_contract": "v2"},
        ]
        for body in invalid:
            with self.subTest(body=body):
                with self.assertRaises(ValueError):
                    server._validate_chat(body)


class ReadPrivateValueTests(unittest.TestCase):
    def _write(self, directory: Path, name: str, text: str, mode: int = 0o600) -> Path:
        path = directory / name
        path.write_text(text, encoding="ascii")
        os.chmod(path, mode)
        return path

    def test_valid_token_and_origin(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tok_path = self._write(root, "token", "A" * 32 + "\n")
            origin_path = self._write(root, "origin", "https://example.com:8443/\n")
            self.assertEqual(server.read_private_value(tok_path, kind="token"), "A" * 32)
            self.assertEqual(
                server.read_private_value(origin_path, kind="origin"),
                "https://example.com:8443",
            )

    def test_rejects_bad_permissions_symlinks_size_kind_and_origin(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tok_ok = self._write(root, "tok_ok", "A" * 32)
            link = root / "tok_link"
            link.symlink_to(tok_ok)
            world = self._write(root, "world", "A" * 32, mode=0o644)
            huge = self._write(root, "huge", "A" * 4097)
            short_tok = self._write(root, "short", "too-short")
            bad_origins = [
                "http://example.com",
                "https://user:pass@example.com",
                "https://example.com:0",
                "https://example.com/path",
                "https://example.com?q=1",
                "https://example.com#frag",
                "https://example.com?",
                "https://example.com#",
                "https://example.com\nignored",
            ]
            for path, kind in [
                (link, "token"),
                (world, "token"),
                (huge, "token"),
                (short_tok, "token"),
                (tok_ok, "unknown"),
            ]:
                with self.subTest(path=path.name, kind=kind):
                    with self.assertRaises(server.ServerConfigurationError):
                        server.read_private_value(path, kind=kind)
            for idx, origin in enumerate(bad_origins):
                p = self._write(root, f"bad_origin_{idx}", origin)
                with self.subTest(origin=origin):
                    with self.assertRaises(server.ServerConfigurationError):
                        server.read_private_value(p, kind="origin")


if __name__ == "__main__":
    unittest.main()
