"""Exercise the scheduled analyst input offline, including the browser hold."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SKILL = Path(__file__).resolve().parents[1] / ".claude/skills/mairon-babysit"


class HealthReport(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.home = Path(home.name)
        self.state = self.home / ".local/state"
        self.orch = self.state / "mairon-orch"
        self.orch.mkdir(parents=True)
        (self.state / "mairon-babysit").mkdir()
        (self.state / "mairon-babysit/aside-focus-changed").touch()
        self.env = dict(os.environ, HOME=str(self.home), BABYSIT_CLI="agy")

    def snapshot(self):
        output = subprocess.check_output([sys.executable, "-B", SKILL / "cloud.py"], env=self.env, text=True)
        self.assertIn("browser checks suspended", output)
        self.assertNotIn("PRIVATE", output)
        return json.loads(output.splitlines()[0].split("HEALTH_CONTEXT=")[1])

    def test_missing_and_malformed(self):
        (self.orch / "watchdog.json").write_text('{"checks":[],"ok":"true"}')
        (self.orch / "cloud.json").write_text('{')
        data = self.snapshot()
        for field in ("comparisons", "heartbeat_missing_alerts", "watchdog_ok", "seats"):
            self.assertIsNone(data[field])
        (self.orch / "watchdog.json").write_text('{"tailscale_ok":false}')
        self.assertIs(self.snapshot()["watchdog_tailscale_ok"], False)

    def test_evidence(self):
        (self.orch / "cloud.json").write_text(json.dumps({
            "seats": {"TestDot": {"s": "HEALTHY"}, "Muse": {"s": "PRIVATE"}},
            "alerts": ["TestDot:heartbeat_missing", "PRIVATE"]}))
        (self.orch / "watchdog.json").write_text('{"checks":{"tailscale":"ok"}}')
        (self.orch / "cloud-sat-routine.json").write_text(json.dumps({
            "at": "2025-01-01T01:02:00Z", "comparisons": [
                {"id": "repo/review", "owner": "coord", "outcome": "withheld", "check": 123,
                 "proof": "matched", "action": "verify_outcome", "sent_at": "2025-01-01T01:00:00Z"},
                {"sent_at": "2025-01-01T00:45:00Z"}, {"sent_at": "2024-01-01T00:45:00Z"}, {}]}))
        (self.state / "gemini-agent").mkdir()
        (self.state / "gemini-agent/receipts.jsonl").write_text("bad\n" + "\n".join(
            json.dumps(dict(agent="G1", time=t, active=i, activeProgressing=True, action="PRIVATE"))
            for i, t in enumerate(["2025-01-01T00:01:00Z", "2025-01-01T00:00:00Z", "9999-01-01T00:00:00Z"])))
        data = self.snapshot()
        self.assertTrue(data["watchdog_tailscale_ok"])
        self.assertEqual(data["heartbeat_missing_alerts"], ["TestDot"])
        self.assertEqual(data["seats"], {"TestDot": "HEALTHY"})
        self.assertEqual(data["comparisons"]["proof"], {"matched": 1, "unknown": 3})
        self.assertEqual(data["comparisons"]["unknown_dispatch_age"], dict(older=1, last_60_min=1, time_unknown=1))
        self.assertEqual(data["comparisons"]["last_60_min_proof"], {"matched": 1, "unknown": 1})
        item = data["comparisons"]["details"][0]
        self.assertEqual((item["owner"], item["outcome"], item["check_unix_minutes"]), ("coord", "withheld", 123))
        receipt = data["gemini_receipts"]["G1"]
        self.assertEqual(receipt["active"], 0)
        self.assertNotIn("activeProgressing", receipt)
        self.assertGreater(receipt["age_min"], 60)

    def test_hourly_prompt(self):
        for name in ("hourly.sh", "cloud-report.md", "cloud.py"):
            shutil.copy(SKILL / name, self.home)
        for name, text in (("surfaces", "CMUX_SURFACES_END"), ("heartbeat", "MB-offline")):
            (self.home / (name + ".py")).write_text(f"print('{text}')")
        (self.home / "bin").mkdir()
        agy = self.home / "bin/agy"
        agy.write_text('#!/bin/bash\necho MAIRON_PASS\necho "${!#}"\n')
        agy.chmod(0o700)
        subprocess.run(["bash", self.home / "hourly.sh"], env=self.env, check=True)
        report = next(self.state.glob("mairon-babysit/*/report.md")).read_text()
        self.assertLess(report.index("Proven WIP / 6"), report.index("HEALTH_CONTEXT="))
        self.assertIn((SKILL / "cloud-report.md").read_text().strip(), report)
