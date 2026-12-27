"""Offline edge-case unit tests for scripts/mairon_dot.py."""

import io
import json
import os
import subprocess
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

from scripts import mairon_dot as adapter


class MaironDotEdgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.state = self.root / "state"
        self.dot = self.root / "dot.sh"
        self.dot.write_text("#!/bin/sh\nexit 99\n", encoding="utf-8")
        self.dot.chmod(0o700)
        self.config = self.root / "dot-config.json"
        self.config.write_text(
            json.dumps(
                {
                    "default_account": "work",
                    "accounts": {"work": {"url": "https://chatgpt.com/dots/example"}},
                    "aliases": {"work-alias": "work", "work@example.invalid": "work"},
                }
            ),
            encoding="utf-8",
        )
        self.env = patch.dict(os.environ, {"DOT_CONFIG_FILE": str(self.config)})
        self.env.start()
        self.addCleanup(self.env.stop)
        account, digest = adapter._load_dot_identity("work-alias")
        self.args = Namespace(
            account=account,
            expected_digest=digest,
            dot=self.dot,
            state=self.state,
            lane="lane-a",
        )

    def tearDown(self):
        self.temp.cleanup()

    def _req(self, op="send", **overrides):
        base = {
            "op": op,
            "id": "work-42",
            "lane": "lane-a",
            "text": "Inspect this task",
        }
        base.update(overrides)
        return base

    def _msg(self, mid, role, text, sender=None):
        return {
            "message_id": mid,
            "sender": role if sender is None else sender,
            "role": role,
            "timestamp": None,
            "text": text,
        }

    def test_load_dot_identity_error_cases(self):
        missing = self.root / "missing.json"
        with patch.dict(os.environ, {"DOT_CONFIG_FILE": str(missing)}):
            with self.assertRaises(adapter.AdapterError):
                adapter._load_dot_identity("work-alias")

        cases = [
            "{not-json",
            json.dumps({"accounts": [], "aliases": {}}),
            json.dumps({"accounts": {}, "aliases": []}),
            json.dumps({"accounts": {"work": {}}, "aliases": {"x": "other"}}),
            json.dumps({"accounts": {"work": {}}, "aliases": {"bad": 123}}),
            json.dumps({"accounts": {"work": {}}, "aliases": {"plain": "work"}}),
        ]
        for raw in cases:
            with self.subTest(raw=raw):
                self.config.write_text(raw, encoding="utf-8")
                with self.assertRaises(adapter.AdapterError):
                    adapter._load_dot_identity("bad" if "123" in raw else "plain")

    def test_run_dot_missing_nonexec_oserror_and_timeout(self):
        nonexec = self.root / "nonexec.sh"
        nonexec.write_text("#!/bin/sh\n", encoding="utf-8")
        nonexec.chmod(0o600)
        for path in (self.root / "absent.sh", nonexec):
            with self.subTest(path=path.name):
                with self.assertRaises(adapter.AdapterError):
                    adapter._run_dot(path, "work", "probe")

        for exc in (OSError("boom"), subprocess.TimeoutExpired(["dot"], 1)):
            with self.subTest(exc=type(exc).__name__):
                with patch.object(adapter.subprocess, "run", side_effect=exc):
                    with self.assertRaises(adapter.AdapterError):
                        adapter._run_dot(self.dot, "work", "probe")

    def test_structured_reader_available_edge_cases(self):
        nonexec = self.root / "nonexec.sh"
        nonexec.write_text("#!/bin/sh\n", encoding="utf-8")
        nonexec.chmod(0o600)
        self.assertFalse(adapter._structured_reader_available(nonexec, "work"))

        with patch.object(
            adapter.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired(["dot"], 10),
        ):
            self.assertFalse(adapter._structured_reader_available(self.dot, "work"))

        with patch.object(
            adapter.subprocess,
            "run",
            return_value=subprocess.CompletedProcess(
                [], 0, "read-structured <nonce>", ""
            ),
        ):
            self.assertFalse(adapter._structured_reader_available(self.dot, "work"))

        with patch.object(
            adapter.subprocess,
            "run",
            return_value=subprocess.CompletedProcess(
                [], 0, "read-structured <nonce>", "DOT_READ_MESSAGES <nonce> "
            ),
        ):
            self.assertTrue(adapter._structured_reader_available(self.dot, "work"))

    def test_probe_fail_closed_branches(self):
        with (
            patch.object(adapter, "_structured_reader_available", return_value=True),
            patch.object(
                adapter, "_run_dot", side_effect=adapter.AdapterError("boom")
            ),
        ):
            self.assertEqual(
                adapter._probe(self.dot, "work", self.args.expected_digest), "down"
            )

        bad_outputs = [
            subprocess.CompletedProcess([], 0, "DOT_SESSION_PROBE {bad", ""),
            subprocess.CompletedProcess(
                [],
                1,
                "DOT_SESSION_PROBE "
                + json.dumps(
                    {
                        "status": "authenticated",
                        "identity_match": True,
                        "composer_available": True,
                    }
                ),
                "",
            ),
            subprocess.CompletedProcess([], 0, "no probe line here", ""),
            subprocess.CompletedProcess(
                [], 0, "DOT_SESSION_PROBE " + json.dumps({"status": "unknown"}), ""
            ),
        ]
        for proc in bad_outputs:
            with self.subTest(stdout=proc.stdout, rc=proc.returncode):
                with (
                    patch.object(
                        adapter, "_structured_reader_available", return_value=True
                    ),
                    patch.object(adapter, "_run_dot", return_value=proc),
                ):
                    self.assertEqual(
                        adapter._probe(self.dot, "work", self.args.expected_digest),
                        "down",
                    )

    def test_ensure_state_dir_and_read_record_validation(self):
        file_as_dir = self.root / "not-a-dir"
        file_as_dir.write_text("x", encoding="utf-8")
        with self.assertRaises(FileExistsError):
            adapter._ensure_state_dir(file_as_dir)

        open_dir = self.root / "open-dir"
        open_dir.mkdir(mode=0o755)
        open_dir.chmod(0o755)
        with self.assertRaises(adapter.AdapterError):
            adapter._ensure_state_dir(open_dir)

        adapter._ensure_state_dir(self.state)
        self.assertIsNone(adapter._read_record(self.state / "missing.json"))

        link_path = self.state / "link.json"
        target = self.root / "target.json"
        target.write_text("{}", encoding="utf-8")
        target.chmod(0o600)
        link_path.symlink_to(target)
        with self.assertRaises(adapter.AdapterError):
            adapter._read_record(link_path)

        world_file = self.state / "world.json"
        world_file.write_text("{}", encoding="utf-8")
        world_file.chmod(0o644)
        with self.assertRaises(adapter.AdapterError):
            adapter._read_record(world_file)

        for bad_content in ("{invalid", "[]"):
            bad_file = self.state / "bad.json"
            bad_file.write_text(bad_content, encoding="utf-8")
            bad_file.chmod(0o600)
            with self.assertRaises(adapter.AdapterError):
                adapter._read_record(bad_file)

    def test_parse_messages_edge_cases(self):
        nonce = "abc123"
        prefix = f"DOT_READ_MESSAGES {nonce} "
        for stdout in (
            "no marker at all",
            prefix + '{"messages":[]}\n' + prefix + '{"messages":[]}',
            prefix + "{bad-json",
            prefix + '{"messages":"not-a-list"}',
            prefix + '{"messages":["not-a-dict"]}',
        ):
            with self.subTest(stdout=stdout):
                with self.assertRaises(adapter.AdapterError):
                    adapter._parse_messages(stdout, nonce)

    def test_matching_reply_edge_cases(self):
        sent = self._msg("sent-1", "user", "MAIRON-DIRECT lane=lane-a id=work-42\nGo")
        record = {"id": "work-42", "lane": "lane-a", "message_id": "sent-1"}

        self.assertIsNone(
            adapter._matching_reply(
                [
                    sent,
                    self._msg(
                        "r1", "assistant", "MAIRON-REPLY work-42\nSpoof", sender="user"
                    ),
                ],
                record,
            )
        )
        self.assertIsNone(
            adapter._matching_reply(
                [sent, self._msg("", "assistant", "MAIRON-REPLY work-42\nEmpty id")],
                record,
            )
        )
        self.assertIsNone(
            adapter._matching_reply(
                [
                    sent,
                    self._msg("sent-1", "assistant", "MAIRON-REPLY work-42\nEchoed id"),
                ],
                record,
            )
        )
        self.assertIsNone(
            adapter._matching_reply([sent, self._msg("r2", "assistant", None)], record)
        )
        self.assertIsNone(
            adapter._matching_reply(
                [sent, self._msg("r3", "assistant", "MAIRON-REPLY work-42\n   ")], record
            )
        )
        self.assertIsNone(
            adapter._matching_reply(
                [sent, self._msg("r4", "assistant", "MAIRON-REPLY work-420\nWrong id")],
                record,
            )
        )
        self.assertEqual(
            adapter._matching_reply(
                [
                    sent,
                    self._msg("r5", "assistant", "MAIRON-REPLY work-42\nOnly valid"),
                ],
                record,
            ),
            "Only valid",
        )

    def test_status_unhealthy_and_read_error_and_pending_vs_uncertain(self):
        record = {
            "id": "work-42",
            "lane": "lane-a",
            "text": "Inspect",
            "state": "pending",
            "phase": "sent",
            "reply": None,
        }
        with (
            patch.object(adapter, "_health", return_value=False),
            patch("sys.stderr", new_callable=io.StringIO),
        ):
            out, ok = adapter._status(
                self.dot, "work", self.args.expected_digest, dict(record)
            )
        self.assertEqual((out["state"], ok), ("uncertain", False))

        with (
            patch.object(adapter, "_health", return_value=True),
            patch.object(
                adapter,
                "_run_dot",
                return_value=subprocess.CompletedProcess([], 1, "", "err"),
            ),
            patch("sys.stderr", new_callable=io.StringIO),
        ):
            out, ok = adapter._status(
                self.dot, "work", self.args.expected_digest, dict(record)
            )
        self.assertEqual((out["state"], ok), ("uncertain", False))

        def empty_read(_dot, _account, _op, nonce):
            return subprocess.CompletedProcess(
                [], 0, f'DOT_READ_MESSAGES {nonce} {{"messages":[]}}', ""
            )

        with (
            patch.object(adapter, "_health", return_value=True),
            patch.object(adapter, "_run_dot", side_effect=empty_read),
        ):
            sent_out, sent_ok = adapter._status(
                self.dot, "work", self.args.expected_digest, dict(record, phase="sent")
            )
            unc_out, unc_ok = adapter._status(
                self.dot,
                "work",
                self.args.expected_digest,
                dict(record, phase="sent_or_uncertain"),
            )
        self.assertEqual((sent_out["state"], sent_ok), ("pending", True))
        self.assertEqual((unc_out["state"], unc_ok), ("uncertain", True))

    def test_dispatch_unverified_and_adapter_error_clean_temp_file(self):
        adapter._ensure_state_dir(self.state)
        for side_effect in (
            subprocess.CompletedProcess([], 0, "ok without marker", ""),
            subprocess.CompletedProcess([], 1, "DOT_SENT_VERIFIED", ""),
            adapter.AdapterError("timeout"),
        ):
            record = {
                "id": "work-42",
                "lane": "lane-a",
                "text": "Inspect",
                "state": "uncertain",
                "phase": "dispatching",
            }
            if isinstance(side_effect, Exception):
                ctx = patch.object(adapter, "_run_dot", side_effect=side_effect)
            else:
                ctx = patch.object(adapter, "_run_dot", return_value=side_effect)
            with ctx:
                adapter._dispatch(self.dot, "work", self.state, record)
            self.assertEqual(record["state"], "uncertain")
            self.assertEqual(record["phase"], "sent_or_uncertain")
            self.assertEqual(list(self.state.glob(".message-*")), [])

    def test_send_validation_content_conflict_and_preflight_retry(self):
        for overrides in (
            {"id": ""},
            {"id": "bad id!"},
            {"id": "a" * 129},
            {"lane": "lane-b"},
            {"text": "   "},
            {"text": "x" * 12001},
        ):
            with self.subTest(overrides=overrides):
                with self.assertRaises(adapter.AdapterError):
                    adapter._send(self.args, self._req(**overrides))

        with (
            patch.object(adapter, "_health", return_value=False),
            patch("sys.stderr", new_callable=io.StringIO),
        ):
            out, rc = adapter._send(self.args, self._req())
        self.assertEqual((out["state"], rc), ("uncertain", 2))

        with self.assertRaises(adapter.AdapterError):
            adapter._send(self.args, self._req(text="Different content"))

        # Retry from preflight_failed while still unhealthy stays uncertain/2
        with patch.object(adapter, "_health", return_value=False):
            out, rc = adapter._send(self.args, self._req())
        self.assertEqual((out["state"], rc), ("uncertain", 2))

        # Retry from preflight_failed once healthy dispatches and reads back status
        def run_dot(_dot, _account, operation, *args):
            if operation == "send-once":
                return subprocess.CompletedProcess([], 0, "DOT_SENT_VERIFIED", "")
            nonce = args[0]
            return subprocess.CompletedProcess(
                [], 0, f'DOT_READ_MESSAGES {nonce} {{"messages":[]}}', ""
            )

        with (
            patch.object(adapter, "_health", return_value=True),
            patch.object(adapter, "_run_dot", side_effect=run_dot) as mock_run,
        ):
            out, rc = adapter._send(self.args, self._req())
        self.assertEqual(
            [call.args[2] for call in mock_run.call_args_list],
            ["send-once", "read-structured"],
        )
        self.assertEqual((out["state"], rc), ("pending", 0))

    def test_handle_ping_unsupported_and_status_branches(self):
        with patch.object(adapter, "_probe", return_value="down"):
            self.assertEqual(adapter.handle(self.args, {"op": "ping"}), ({"ok": False}, 0))
        with patch.object(adapter, "_probe", return_value="healthy"):
            self.assertEqual(adapter.handle(self.args, {"op": "ping"}), ({"ok": True}, 0))

        with self.assertRaises(adapter.AdapterError):
            adapter.handle(self.args, {"op": "delete"})
        with self.assertRaises(adapter.AdapterError):
            adapter.handle(self.args, {"op": "status", "id": "bad id"})

        # Missing record
        out, rc = adapter.handle(self.args, self._req("status", id="missing-1"))
        self.assertEqual((out["state"], rc), ("uncertain", 2))

        # Lane mismatch
        adapter._ensure_state_dir(self.state)
        adapter._write_record(
            adapter._state_path(self.state, "other-lane"),
            {
                "id": "other-lane",
                "lane": "lane-z",
                "text": "x",
                "state": "pending",
                "phase": "sent",
            },
        )
        out, rc = adapter.handle(self.args, self._req("status", id="other-lane"))
        self.assertEqual((out["state"], rc), ("uncertain", 2))

        # Already replied short-circuits without calling _status
        adapter._write_record(
            adapter._state_path(self.state, "done-1"),
            {
                "id": "done-1",
                "lane": "lane-a",
                "text": "x",
                "state": "replied",
                "phase": "sent",
                "reply": "ok",
            },
        )
        with patch.object(adapter, "_status") as status_fn:
            out, rc = adapter.handle(self.args, self._req("status", id="done-1"))
        self.assertEqual((out["state"], out["reply"], rc), ("replied", "ok", 0))
        status_fn.assert_not_called()

        # preflight_failed cannot be read back as healthy
        adapter._write_record(
            adapter._state_path(self.state, "pf-1"),
            {
                "id": "pf-1",
                "lane": "lane-a",
                "text": "x",
                "state": "uncertain",
                "phase": "preflight_failed",
            },
        )
        out, rc = adapter.handle(self.args, self._req("status", id="pf-1"))
        self.assertEqual((out["state"], rc), ("uncertain", 2))

    def test_main_error_outputs(self):
        argv = [
            "mairon_dot.py",
            "--account",
            "work-alias",
            "--dot",
            str(self.dot),
            "--state",
            str(self.state),
            "--lane",
            "lane-a",
        ]
        cases = [
            ("x" * 1_000_001, {"ok": False}),
            ("{bad", {"ok": False}),
            (json.dumps({"op": "ping", "extra": 1}), {"ok": True}),
            (
                json.dumps({"op": "unknown", "id": "w-1", "lane": "lane-a", "text": "hi"}),
                {
                    "id": "w-1",
                    "lane": "lane-a",
                    "text": "hi",
                    "state": "uncertain",
                    "reply": None,
                },
            ),
        ]
        for stdin_data, expected in cases:
            with self.subTest(stdin_len=len(stdin_data), expected=expected):
                stdout = io.StringIO()
                stderr = io.StringIO()
                with (
                    patch("sys.argv", argv),
                    patch("sys.stdin", io.StringIO(stdin_data)),
                    patch("sys.stdout", stdout),
                    patch("sys.stderr", stderr),
                    patch.object(adapter, "_probe", return_value="healthy"),
                ):
                    rc = adapter.main()
                self.assertEqual(json.loads(stdout.getvalue()), expected)
                self.assertEqual(rc, 0 if expected == {"ok": True} else 2)

        # Known bug edge: non-dict JSON triggers AttributeError in except handler
        with (
            patch("sys.argv", argv),
            patch("sys.stdin", io.StringIO("[]")),
            patch("sys.stderr", io.StringIO()),
        ):
            with self.assertRaises(AttributeError):
                adapter.main()


if __name__ == "__main__":
    unittest.main()
