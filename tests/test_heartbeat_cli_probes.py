"""Unit checks for Dot hourly Tailscale + read-only Google/GH CLI heartbeat probes."""
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch


def load_heartbeat():
    path = Path(__file__).resolve().parent.parent / ".claude/skills/mairon-babysit/heartbeat.py"
    spec = importlib.util.spec_from_file_location("mairon_babysit_heartbeat", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestHeartbeatCliProbes(unittest.TestCase):
    def test_dot_uses_aside_adapter_and_keeps_identity_check(self):
        import tempfile
        hb = load_heartbeat()
        with tempfile.TemporaryDirectory() as d, patch.object(hb, "STATUS", False), \
                patch.object(hb, "call", side_effect=[("prior\njlc-mini", 0), ("", 0), ("MB-hour-jleechan\njlc-mini", 0)]) as call:
            notes = []
            result = hb.dot("jleechan", "jlc-mini", "MB-hour-jleechan", Path(d) / "request", notes)
        self.assertIn("MB-hour-jleechan", result)
        self.assertEqual(len(call.call_args_list), 3)
        for args in (call.call_args_list[0].args, call.call_args_list[1].args):
            self.assertEqual(args[0], hb.sys.executable)
            self.assertEqual(args[1], hb.DOT)

    def test_dot_aside_error_is_preserved_without_chrome_retry(self):
        hb = load_heartbeat()
        failed = hb.subprocess.CompletedProcess([], 2, "", "DOT_ASIDE_PROFILE_LOCKED_47557")
        with patch.object(hb.subprocess, "run", return_value=failed) as run:
            with self.assertRaisesRegex(RuntimeError, "DOT_ASIDE_PROFILE_LOCKED_47557"):
                hb.call("python", hb.DOT, "--account", "test", "read", "10000")
        run.assert_called_once()

    def test_hung_transport_is_reported_instead_of_blocking(self):
        hb = load_heartbeat()
        expired = hb.subprocess.TimeoutExpired("dot", 600)
        with patch.object(hb.subprocess, "run", side_effect=expired):
            with self.assertRaisesRegex(RuntimeError, "transport timeout"):
                hb.call("dot")

    def test_dot_profiles_are_serialized_not_concurrent(self):
        import tempfile, threading, time
        hb = load_heartbeat()
        active, max_active, lock = [0], [0], threading.Lock()
        def probe(account, *args):
            with lock:
                active[0] += 1
                max_active[0] = max(max_active[0], active[0])
            time.sleep(0.05)
            with lock:
                active[0] -= 1
            return account
        with tempfile.TemporaryDirectory() as d, patch.object(hb, "dot", side_effect=probe), patch.object(hb, "instinct", return_value="ok"):
            hb.collect_seats(Path(d)/"slots", "20261228T06", ["jleechan", "worldarchitect", "test"], {})
        self.assertEqual(max_active[0], 1)

    def test_held_profile_skipped(self):
        import tempfile, threading
        hb = load_heartbeat()
        def probe(account, *args):
            return account
        with tempfile.TemporaryDirectory() as d, patch.object(hb, "dot", side_effect=probe) as dot, patch.object(hb, "instinct", return_value="ok"):
            ledger = Path(d) / "mairon-orch/p1.json"
            ledger.parent.mkdir()
            ledger.write_text('{"holds":["jlc-mini:DOT_STORE_REBUILD"]}')
            hb.collect_seats(Path(d)/"slots", "20261228T06", ["jleechan", "worldarchitect", "test"], {})
            self.assertCountEqual([call.args[0] for call in dot.call_args_list], ["worldarchitect", "test"])

    EXPECTED_CMDS = (
        "gh auth status",
        "gcloud auth list",
        "bq ls --max_results=1 --project_id=worldarchitecture-ai",
        "gcloud firestore databases list --project=worldarchitecture-ai",
        "gcloud run services list --region=us-central1 --limit=1 --project=worldarchitecture-ai",
    )

    def test_dot_request_includes_tailscale_and_all_cli_probes(self):
        hb = load_heartbeat()
        msg = hb.dot_request("MB-20261222T23-worldarchitect")
        self.assertIn("MB-20261222T23-worldarchitect", msg)
        self.assertIn("Tailscale POST /exec", msg)
        self.assertIn("Mac then Ubuntu", msg)
        self.assertIn("NO secrets/tokens", msg)
        self.assertIn("not inside your container", msg)
        self.assertIn("via your existing authorized Tailscale POST /exec Mac door", msg)
        for cmd in self.EXPECTED_CMDS:
            self.assertIn(cmd, msg)

    def test_base_request_remains_tailscale_only(self):
        hb = load_heartbeat()
        msg = hb.request("MB-20261222T23-Instinct")
        self.assertIn("Tailscale POST /exec", msg)
        self.assertNotIn("gcloud firestore", msg)

    def test_clean_redacts_tokens_and_secret_lines(self):
        hb = load_heartbeat()
        sample = (
            "ok ghp_1234567890abcdef gho_abcdef1234567890 ya29.abc-DEF_123 "
            "https://example.com/secret user@example.com\n"
            "Bearer abcdef\n"
            "API_KEY=xyz\n"
            "exit=0"
        )
        cleaned = hb.clean(sample)
        for leak in ("ghp_", "gho_", "ya29.", "example.com", "user@example.com", "Bearer", "API_KEY"):
            self.assertNotIn(leak, cleaned)
        self.assertIn("exit=0", cleaned)

    def test_instinct_404_stays_unverified_until_matching_ack(self):
        import json, tempfile
        hb = load_heartbeat()
        ident = "341d1960-fae2-4ff0-94c1-4fdd3b5176f0"
        miss = json.dumps({"id": ident, "lane": "instinct", "delivery": "unverified", "http": 404, "error": "message not found"})
        with tempfile.TemporaryDirectory() as d:
            req = Path(d) / "MB-20261226T20-Instinct.request"
            with patch.object(hb.uuid, "uuid4", return_value=hb.uuid.UUID(ident)), \
                 patch.object(hb, "call", side_effect=[(json.dumps({"http": 502, "error": "bridge down"}), 1), (miss, 1)]):
                out_404 = hb.instinct("MB-20261226T20-Instinct", req)
            self.assertEqual(req.read_text(), ident)
        self.assertTrue(out_404.startswith("UNVERIFIED relay=reachable_404 delivery=unverified http=404"))
        self.assertIn("send_error=http=502 bridge down", out_404)
        pending = json.dumps({"id": ident, "lane": "instinct", "delivery": "unverified", "state": "pending", "replies": []})
        self.assertIn("delivery=unverified", hb.classify_instinct_receipt(pending, 0, ident))
        mismatch = json.dumps({"id": "00000000-0000-4000-8000-000000000000", "lane": "instinct", "delivery": "confirmed", "replies": ["ok"]})
        self.assertIn("mismatched_receipt", hb.classify_instinct_receipt(mismatch, 0, ident))
        acked = json.dumps({"id": ident, "lane": "instinct", "delivery": "confirmed", "state": "replied", "replies": ["MB-20261226T21-Instinct ok"]})
        self.assertTrue(hb.classify_instinct_receipt(acked, 0, ident).startswith("VERIFIED relay=reachable delivery=confirmed ack=replied"))
        self.assertIn("relay=unreachable", hb.classify_instinct_receipt(json.dumps({"id": ident, "lane": "instinct", "http": True, "error": "x"}), 1, ident))
        with tempfile.TemporaryDirectory() as d:
            req = Path(d) / "MB-20261226T22-Instinct.request"
            with patch.object(hb.uuid, "uuid4", return_value=hb.uuid.UUID(ident)), patch.object(hb, "call", side_effect=[("[]", 1), (miss, 1)]):
                self.assertIn("send_error=exit_1", hb.instinct("MB-20261226T22-Instinct", req))

    def test_account_hourly_slots_absent_and_unresolved(self):
        import json, tempfile
        hb = load_heartbeat()
        hours = [f"20261226T{h:02d}" for h in range(24)]
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            root = home / ".local/state/mairon-babysit"
            root.mkdir(parents=True)
            for h in hours:
                if h in ("20261226T03", "20261226T18"):
                    continue  # two absent slots
                slot = root / h
                slot.mkdir()
                (slot / "started").write_text("start\n")
                (slot / "follow").write_text(f'MB-{h}-Instinct\n{{"id":"x","http":404,"delivery":"unverified"}}\n')
                if h == "20261226T01":
                    # Later entry mentioning http=404 in verified reply body must win as verified.
                    (slot / "follow").write_text((slot / "follow").read_text() + f"MB-{h}-Instinct\nVERIFIED relay=reachable delivery=confirmed ack=replied\nhttp=404 resolved\n")
                if h != "20261226T23":
                    (slot / "report.md").write_text("MAIRON_PASS\n")
                    (slot / "completed").write_text("done\n")
            summary = hb.account_hourly_slots(root, hours)
            with patch.object(hb, "HOME", home), patch.object(hb.sys, "argv", ["heartbeat.py", "slots", *hours[:2]]):
                import io, contextlib
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    hb.main()
                self.assertEqual(json.loads(buf.getvalue())["slots"][1]["instinct_route"], "verified")
        self.assertEqual((summary["expected"], summary["completed"], summary["absent"], summary["unresolved"], summary["failed"]), (24, 21, 2, 1, 0))
        self.assertEqual(summary["absent_hours"], ["20261226T03", "20261226T18"])
        self.assertEqual(summary["unresolved_hours"], ["20261226T23"])
        self.assertEqual((summary["slots"][0]["instinct_route"], summary["slots"][1]["instinct_route"]), ("http_404", "verified"))


if __name__ == "__main__":
    unittest.main()
