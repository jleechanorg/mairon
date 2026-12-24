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
    def test_hung_transport_is_reported_instead_of_blocking(self):
        hb = load_heartbeat()
        expired = hb.subprocess.TimeoutExpired("dot", 600)
        with patch.object(hb.subprocess, "run", side_effect=expired):
            with self.assertRaisesRegex(RuntimeError, "transport timeout"):
                hb.call("dot")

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


if __name__ == "__main__":
    unittest.main()
