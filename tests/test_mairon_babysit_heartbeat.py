"""Offline unit tests for .claude/skills/mairon-babysit/heartbeat.py."""
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import uuid


MODULE_PATH = Path(__file__).resolve().parent.parent / ".claude/skills/mairon-babysit/heartbeat.py"


def load_heartbeat():
    spec = importlib.util.spec_from_file_location("mairon_babysit_heartbeat_refill", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestCall(unittest.TestCase):
    def test_returns_stdout_and_rc_when_stdout_nonempty_even_on_nonzero_rc(self):
        hb = load_heartbeat()
        completed = subprocess.CompletedProcess(["cmd"], 2, stdout="partial output\n", stderr="DOT_TIMEOUT")
        with patch.object(hb.subprocess, "run", return_value=completed) as mock_run:
            out, rc = hb.call("cmd", "--flag", message="hello")
        self.assertEqual((out, rc), ("partial output\n", 2))
        kwargs = mock_run.call_args.kwargs
        self.assertEqual(kwargs["input"], "hello")
        self.assertEqual(kwargs["env"]["DOT_ROTATE_ON_LIMIT"], "0")
        self.assertEqual(kwargs["timeout"], 600)

    def test_raises_sanitized_dot_code_when_stderr_contains_code_and_stdout_empty(self):
        hb = load_heartbeat()
        completed = subprocess.CompletedProcess(["dot"], 1, stdout="  ", stderr="banner /secret/path DOT_CHROME_UNAVAILABLE details")
        with patch.object(hb.subprocess, "run", return_value=completed):
            with self.assertRaises(RuntimeError) as ctx:
                hb.call("dot")
        self.assertEqual(str(ctx.exception), "DOT_CHROME_UNAVAILABLE")

    def test_raises_generic_exit_code_when_no_dot_code(self):
        hb = load_heartbeat()
        completed = subprocess.CompletedProcess(["dot"], 7, stdout="", stderr="some raw error https://private.example")
        with patch.object(hb.subprocess, "run", return_value=completed):
            with self.assertRaises(RuntimeError) as ctx:
                hb.call("dot")
        self.assertEqual(str(ctx.exception), "transport exit 7")


class TestTaggedContext(unittest.TestCase):
    def test_returns_empty_string_when_tag_absent(self):
        hb = load_heartbeat()
        self.assertEqual(hb.tagged_context("nothing matching here", "MB-20261227T03-Dot1"), "")

    def test_extracts_last_max_receipts_without_overlapping_and_redacts(self):
        hb = load_heartbeat()
        tag = "MB-20261227T03-Dot1"
        text = (
            f"prefix0 {tag} body0 https://secret.example/a\n"
            f"prefix1 {tag} body1\n"
            f"prefix2 {tag} body2"
        )
        result = hb.tagged_context(text, tag, max_receipts=2, context_before=10, receipt_chars=40)
        parts = result.split("\n[receipt context]\n")
        self.assertEqual(len(parts), 2)
        self.assertIn("body1", parts[0])
        self.assertIn("body2", parts[1])
        self.assertNotIn("body0", result)
        self.assertNotIn("https://secret.example", result)


class TestDot(unittest.TestCase):
    def test_rejects_invalid_account_or_missing_expected_identity(self):
        hb = load_heartbeat()
        with tempfile.TemporaryDirectory() as tmp:
            req = Path(tmp) / "req"
            with self.assertRaisesRegex(RuntimeError, "missing private seat binding"):
                hb.dot("bad account!", "seat@example", "TAG", req)
            with self.assertRaisesRegex(RuntimeError, "missing private seat binding"):
                hb.dot("acct_1", "", "TAG", req)

    def test_retries_once_on_dot_chrome_unavailable(self):
        hb = load_heartbeat()
        tag = "MB-20261227T03-Dot1"
        with tempfile.TemporaryDirectory() as tmp:
            req = Path(tmp) / "dot.request"
            calls = [
                RuntimeError("DOT_CHROME_UNAVAILABLE"),
                (f"header\n{tag} ok\nExpectedSeat\n", 0),
            ]
            with patch.object(hb, "call", side_effect=calls) as mock_call, \
                 patch.object(hb.time, "sleep") as mock_sleep, \
                 patch("sys.stdout", new_callable=io.StringIO):
                result = hb.dot("acct-1", "ExpectedSeat", tag, req)
        self.assertEqual(mock_call.call_count, 2)
        mock_sleep.assert_called_once_with(15)
        self.assertIn(f"{tag} ok", result)

    def test_sends_once_when_tag_missing_and_request_file_absent(self):
        hb = load_heartbeat()
        tag = "MB-20261227T03-Dot1"
        with tempfile.TemporaryDirectory() as tmp:
            req = Path(tmp) / "dot.request"
            side_effects = [
                ("prior line\nExpectedSeat\n", 0),
                ("", 0),
                (f"prior line\n{tag} replied\nExpectedSeat\n", 0),
            ]
            with patch.object(hb, "call", side_effect=side_effects) as mock_call, \
                 patch.object(hb, "STATUS", False), \
                 patch("sys.stdout", new_callable=io.StringIO):
                result = hb.dot("acct_1", "ExpectedSeat", tag, req)
            self.assertTrue(req.exists())
            self.assertIn(tag, req.read_text(encoding="utf-8"))
        self.assertEqual(mock_call.call_count, 3)
        self.assertEqual(mock_call.call_args_list[1].args[3], "send-once")
        self.assertIn(f"{tag} replied", result)

    def test_no_resend_when_status_mode_or_request_already_exists(self):
        hb = load_heartbeat()
        tag = "MB-20261227T03-Dot1"
        with tempfile.TemporaryDirectory() as tmp:
            req = Path(tmp) / "dot.request"
            req.write_text("already sent", encoding="utf-8")
            with patch.object(hb, "call", return_value=("prior\nExpectedSeat\n", 0)) as mock_call, \
                 patch.object(hb, "STATUS", False), \
                 patch("sys.stdout", new_callable=io.StringIO):
                result = hb.dot("acct_1", "ExpectedSeat", tag, req)
        self.assertEqual(mock_call.call_count, 1)
        self.assertEqual(result, "UNVERIFIED request missing, no resend")

    def test_raises_when_expected_identity_not_in_last_six_lines(self):
        hb = load_heartbeat()
        page = "\n".join(["ExpectedSeat", "l1", "l2", "l3", "l4", "l5", "l6"])
        with tempfile.TemporaryDirectory() as tmp:
            req = Path(tmp) / "dot.request"
            with patch.object(hb, "call", return_value=(page, 0)):
                with self.assertRaisesRegex(RuntimeError, "unverified Dot identity or read failure"):
                    hb.dot("acct_1", "ExpectedSeat", "TAG", req)


class TestInstinctClassification(unittest.TestCase):
    def test_instinct_route_label_precedence_and_formats(self):
        hb = load_heartbeat()
        self.assertEqual(hb.instinct_route_label("VERIFIED relay=reachable ack=replied http=404"), "verified")
        self.assertEqual(hb.instinct_route_label('UNVERIFIED {"http": 404}'), "http_404")
        self.assertEqual(hb.instinct_route_label("relay http=404"), "http_404")
        self.assertEqual(hb.instinct_route_label('{"delivery": "unverified"}'), "unverified")
        self.assertEqual(hb.instinct_route_label("UNVERIFIED relay=unknown"), "unverified")
        self.assertIsNone(hb.instinct_route_label("plain info line"))

    def test_classify_instinct_receipt_edge_cases(self):
        hb = load_heartbeat()
        ident = str(uuid.uuid4())
        self.assertEqual(
            hb.classify_instinct_receipt("not json", 3, ident),
            "UNVERIFIED relay=unknown delivery=unverified rc=3",
        )
        self.assertEqual(
            hb.classify_instinct_receipt("[]", 0, ident),
            "UNVERIFIED relay=unknown delivery=unverified rc=0",
        )
        self.assertEqual(
            hb.classify_instinct_receipt(json.dumps({"id": "other", "lane": "instinct"}), 0, ident),
            "UNVERIFIED relay=reachable delivery=unverified reason=mismatched_receipt",
        )
        self.assertEqual(
            hb.classify_instinct_receipt(
                json.dumps({"id": ident, "lane": "instinct", "http": True, "error": "boom"}),
                1,
                ident,
                send_error="https://secret.example failed",
            ),
            "UNVERIFIED relay=unreachable delivery=unverified error=boom send_error=[redacted] failed",
        )
        self.assertEqual(
            hb.classify_instinct_receipt(
                json.dumps({"id": ident, "lane": "instinct", "http": 502, "error": "bad gateway"}),
                1,
                ident,
            ),
            "UNVERIFIED relay=http_502 delivery=unverified error=bad gateway",
        )
        self.assertEqual(
            hb.classify_instinct_receipt(
                json.dumps({"id": ident, "lane": "instinct", "delivery": "confirmed", "state": "queued"}),
                0,
                ident,
            ),
            "UNVERIFIED relay=reachable delivery=confirmed ack=pending state=queued",
        )
        self.assertEqual(
            hb.classify_instinct_receipt(
                json.dumps({"id": ident, "lane": "instinct", "state": "waiting"}),
                0,
                ident,
            ),
            "UNVERIFIED relay=reachable delivery=unverified state=waiting",
        )


class TestSlotInstinctRouteAndAccounting(unittest.TestCase):
    def test_slot_instinct_route_prefers_follow_and_latest_matching_tag(self):
        hb = load_heartbeat()
        with tempfile.TemporaryDirectory() as tmp:
            slot = Path(tmp)
            (slot / "receipts").write_text(
                "MB-20261227T01-Instinct\nUNVERIFIED http=404\n",
                encoding="utf-8",
            )
            (slot / "follow").write_text(
                "MB-20261227T01-Instinct\nUNVERIFIED http=404\n"
                "MB-20261227T02-Instinct\nVERIFIED relay=reachable ack=replied\n",
                encoding="utf-8",
            )
            self.assertEqual(hb.slot_instinct_route(slot), "verified")

    def test_account_hourly_slots_classifies_completed_and_failed(self):
        hb = load_heartbeat()
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            done = state / "20261227T01"
            done.mkdir()
            (done / "completed").write_text("ok", encoding="utf-8")
            (done / "report.md").write_text("# report", encoding="utf-8")
            (done / "receipts").write_text(
                "MB-20261227T01-Instinct\nVERIFIED relay=reachable ack=replied\n",
                encoding="utf-8",
            )
            failed = state / "20261227T02"
            failed.mkdir()
            (failed / "failed").write_text("err", encoding="utf-8")
            (failed / "receipts").write_text(
                "MB-20261227T02-Instinct\nUNVERIFIED http=404\n",
                encoding="utf-8",
            )
            incomplete = state / "20261227T03"
            incomplete.mkdir()
            (incomplete / "completed").write_text("ok", encoding="utf-8")
            # report.md missing -> unresolved

            summary = hb.account_hourly_slots(
                state,
                ["20261227T01", "20261227T02", "20261227T03", "20261227T04"],
            )
        self.assertEqual(summary["expected"], 4)
        self.assertEqual(summary["completed"], 1)
        self.assertEqual(summary["failed"], 1)
        self.assertEqual(summary["unresolved"], 1)
        self.assertEqual(summary["absent"], 1)
        self.assertEqual(summary["failed_hours"], ["20261227T02"])
        self.assertEqual(summary["unresolved_hours"], ["20261227T03"])
        self.assertEqual(summary["absent_hours"], ["20261227T04"])
        by_hour = {item["hour"]: item for item in summary["slots"]}
        self.assertEqual(by_hour["20261227T01"]["instinct_route"], "verified")
        self.assertEqual(by_hour["20261227T02"]["instinct_route"], "http_404")


class TestInstinct(unittest.TestCase):
    def test_status_mode_returns_unverified_when_request_file_missing(self):
        hb = load_heartbeat()
        with tempfile.TemporaryDirectory() as tmp:
            req = Path(tmp) / "instinct.request"
            with patch.object(hb, "STATUS", True):
                self.assertEqual(hb.instinct("MB-20261227T03-Instinct", req), "UNVERIFIED no request ID")

    def test_send_error_is_parsed_and_included_in_status_receipt(self):
        hb = load_heartbeat()
        with tempfile.TemporaryDirectory() as tmp:
            req = Path(tmp) / "instinct.request"

            def fake_call(*args, message=None):
                if "send" in args:
                    return json.dumps({"http": 503, "error": "relay down"}), 1
                ident = req.read_text(encoding="utf-8")
                return json.dumps({"id": ident, "lane": "instinct", "delivery": "confirmed", "state": "queued"}), 0

            with patch.object(hb, "STATUS", False), patch.object(hb, "call", side_effect=fake_call):
                result = hb.instinct("MB-20261227T03-Instinct", req)
        self.assertIn("delivery=confirmed ack=pending state=queued", result)
        self.assertIn("send_error=http=503 relay down", result)

    def test_non_dict_send_error_falls_back_to_exit_code(self):
        hb = load_heartbeat()
        with tempfile.TemporaryDirectory() as tmp:
            req = Path(tmp) / "instinct.request"

            def fake_call(*args, message=None):
                if "send" in args:
                    return "[]", 4
                ident = req.read_text(encoding="utf-8")
                return json.dumps({"id": ident, "lane": "instinct", "replies": ["all good"]}), 0

            with patch.object(hb, "STATUS", False), patch.object(hb, "call", side_effect=fake_call):
                result = hb.instinct("MB-20261227T03-Instinct", req)
        self.assertTrue(result.startswith("VERIFIED relay=reachable delivery=unverified ack=replied send_error=exit_4"))
        self.assertIn("all good", result)


if __name__ == "__main__":
    unittest.main()
