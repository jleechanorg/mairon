"""Offline stdlib unittest coverage for untested helpers in mairon/desktop/server.py."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import subprocess
import unittest
from unittest import mock

SERVER_PATH = Path(__file__).resolve().parents[1] / "server.py"
SPEC = importlib.util.spec_from_file_location("mairon_desktop_server_helpers", SERVER_PATH)
assert SPEC is not None and SPEC.loader is not None
server = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(server)

VALID_UUID = "79e65ce5-ecb9-4e61-a467-2b8dcc611f01"


class ValidateWorkTests(unittest.TestCase):
    def test_list_accepts_only_op(self):
        self.assertEqual(server._validate_work({"op": "list"}), ("list", 200))
        with self.assertRaises(ValueError):
            server._validate_work({"op": "list", "extra": True})

    def test_submit_accepts_valid_payloads(self):
        for kind in ("check", "recovery", "agent"):
            for host in ("mac", "linux"):
                body = {
                    "op": "submit",
                    "id": VALID_UUID,
                    "kind": kind,
                    "host": host,
                    "payload": "x" * 48_000,
                }
                self.assertEqual(server._validate_work(body), ("submit", 200))

    def test_submit_rejects_invalid_fields(self):
        base = {
            "op": "submit",
            "id": VALID_UUID,
            "kind": "check",
            "host": "mac",
            "payload": "run check",
        }
        invalid_variants = [
            {**base, "extra": 1},
            {k: v for k, v in base.items() if k != "payload"},
            {**base, "id": VALID_UUID.upper()},
            {**base, "id": "not-a-uuid"},
            {**base, "id": 123},
            {**base, "kind": "shell"},
            {**base, "host": "windows"},
            {**base, "payload": "   \n\t"},
            {**base, "payload": "a" * 48_001},
            {**base, "payload": 42},
        ]
        for body in invalid_variants:
            with self.subTest(body=body):
                with self.assertRaises(ValueError):
                    server._validate_work(body)

    def test_stop_accepts_printable_ascii_id(self):
        self.assertEqual(server._validate_work({"op": "stop", "id": "job-1_2.3"}), ("stop", 200))
        self.assertEqual(server._validate_work({"op": "stop", "id": "x" * 128}), ("stop", 200))

    def test_stop_rejects_invalid_ids_and_keys(self):
        for body in (
            {"op": "stop"},
            {"op": "stop", "id": "ok", "extra": 1},
            {"op": "stop", "id": ""},
            {"op": "stop", "id": "x" * 129},
            {"op": "stop", "id": "bad id"},
            {"op": "stop", "id": "bad\nid"},
            {"op": "stop", "id": "bad\x7fid"},
            {"op": "stop", "id": 123},
        ):
            with self.subTest(body=body):
                with self.assertRaises(ValueError):
                    server._validate_work(body)

    def test_unknown_op_rejected(self):
        with self.assertRaises(ValueError):
            server._validate_work({"op": "delete"})
        with self.assertRaises(ValueError):
            server._validate_work({})


class SafeJsonTests(unittest.TestCase):
    def test_redacts_secrets_and_bearer_tokens_recursively(self):
        secret = "tok_secret_123"
        payload = {
            "header": f"Bearer {secret}",
            f"key-{secret}": [secret, {"nested": f"prefix {secret} suffix"}, 7, True, None],
        }
        result = server._safe_json(payload, (secret, ""))
        self.assertEqual(
            result,
            {
                "header": "[redacted]",
                "key-[redacted]": [
                    "[redacted]",
                    {"nested": "prefix [redacted] suffix"},
                    7,
                    True,
                    None,
                ],
            },
        )

    def test_empty_secrets_leave_value_unchanged(self):
        data = {"a": [1, "hello", False]}
        self.assertEqual(server._safe_json(data, ("",)), data)


class EpochTests(unittest.TestCase):
    def test_parses_utc_z_and_offset_timestamps(self):
        self.assertEqual(server._epoch("2026-12-27T00:00:00Z"), 1798329600)
        self.assertEqual(server._epoch("2026-12-27T02:00:00+02:00"), 1798329600)

    def test_rejects_naive_non_string_and_invalid_values(self):
        for bad in (None, 12345, "2026-12-27T00:00:00", "not-a-timestamp", ""):
            with self.subTest(bad=bad):
                self.assertIsNone(server._epoch(bad))


class RunCmuxReadTests(unittest.TestCase):
    def test_missing_binary_raises_unavailable(self):
        with mock.patch.object(server.shutil, "which", return_value=None):
            with self.assertRaises(server.CmuxReadError) as ctx:
                server.run_cmux_read(["--json", "workspace", "list"])
        self.assertEqual(ctx.exception.reason, "cmux_unavailable")

    def test_timeout_and_oserror_map_to_expected_reasons(self):
        with mock.patch.object(server.shutil, "which", return_value="/usr/bin/cmux"):
            with mock.patch.object(
                server.subprocess,
                "run",
                side_effect=subprocess.TimeoutExpired(cmd=["cmux"], timeout=1),
            ):
                with self.assertRaises(server.CmuxReadError) as ctx:
                    server.run_cmux_read(["--json", "workspace", "list"])
            self.assertEqual(ctx.exception.reason, "timeout")

            with mock.patch.object(server.subprocess, "run", side_effect=OSError("exec failed")):
                with self.assertRaises(server.CmuxReadError) as ctx:
                    server.run_cmux_read(["--json", "workspace", "list"])
            self.assertEqual(ctx.exception.reason, "cmux_unavailable")

    def test_nonzero_exit_and_oversized_output_rejected(self):
        with mock.patch.object(server.shutil, "which", return_value="/usr/bin/cmux"):
            failed = subprocess.CompletedProcess(["cmux"], returncode=1, stdout=b"err")
            with mock.patch.object(server.subprocess, "run", return_value=failed):
                with self.assertRaises(server.CmuxReadError) as ctx:
                    server.run_cmux_read(["--json", "workspace", "list"])
            self.assertEqual(ctx.exception.reason, "cmux_unavailable")

            huge = subprocess.CompletedProcess(
                ["cmux"], returncode=0, stdout=b"a" * (server.MAX_CMUX_OUTPUT + 1)
            )
            with mock.patch.object(server.subprocess, "run", return_value=huge):
                with self.assertRaises(server.CmuxReadError) as ctx:
                    server.run_cmux_read(["--json", "workspace", "list"])
            self.assertEqual(ctx.exception.reason, "unsupported_response")

    def test_success_decodes_utf8_replace_and_sets_quiet_env(self):
        completed = subprocess.CompletedProcess(["cmux"], returncode=0, stdout=b"ok-\xff")
        with mock.patch.object(server.shutil, "which", return_value="/usr/bin/cmux"):
            with mock.patch.object(server.subprocess, "run", return_value=completed) as run_mock:
                out = server.run_cmux_read(["--json", "list-notifications"])
        self.assertEqual(out, "ok-\ufffd")
        _, kwargs = run_mock.call_args
        self.assertEqual(run_mock.call_args.args[0], ["/usr/bin/cmux", "--json", "list-notifications"])
        self.assertEqual(kwargs["env"]["CMUX_QUIET"], "1")
        self.assertIs(kwargs["stdin"], subprocess.DEVNULL)
        self.assertIs(kwargs["check"], False)


class ResponseHeadersTests(unittest.TestCase):
    def test_sets_expected_security_headers(self):
        recorded: dict[str, str] = {}

        class FakeHandler:
            def send_header(self, name: str, value: str) -> None:
                recorded[name] = value

        server._response_headers(FakeHandler(), "application/json", 42)
        self.assertEqual(recorded["Content-Type"], "application/json")
        self.assertEqual(recorded["Content-Length"], "42")
        self.assertEqual(recorded["Cache-Control"], "no-store")
        self.assertEqual(recorded["X-Content-Type-Options"], "nosniff")
        self.assertEqual(recorded["Referrer-Policy"], "no-referrer")
        self.assertEqual(recorded["X-Frame-Options"], "DENY")
        self.assertIn("default-src 'self'", recorded["Content-Security-Policy"])
        self.assertIn("frame-ancestors 'none'", recorded["Content-Security-Policy"])


if __name__ == "__main__":
    unittest.main()
