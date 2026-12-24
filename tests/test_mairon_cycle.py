import json
import os
import plistlib
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "mairon_cycle.sh"


class CycleScriptTests(unittest.TestCase):
    def test_syntax(self):
        self.assertEqual(subprocess.run(["bash", "-n", str(SCRIPT)]).returncode, 0)

    def test_rejects_bad_window(self):
        r = subprocess.run(["bash", str(SCRIPT), "7"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)

    def test_expired_time_box_with_utc_offset_skips_the_run(self):
        with tempfile.TemporaryDirectory() as home:
            state = Path(home, ".local/state/mairon-orch")
            state.mkdir(parents=True)
            until = datetime.now(timezone(timedelta(hours=14))) - timedelta(hours=1)
            (state / "p1.json").write_text(json.dumps({"approved_until": until.isoformat()}))
            r = subprocess.run(["bash", str(SCRIPT), "4"], env={**os.environ, "HOME": home}, timeout=30)
            self.assertEqual(r.returncode, 0)
            self.assertEqual(len(list(Path(home).glob(".local/state/mairon-cycle/4h/*/skipped"))), 1)

    def test_plists_valid(self):
        for h in (4, 12):
            with open(SCRIPT.parent.parent / "launchd" / f"org.mairon.cycle-{h}h.plist", "rb") as f:
                self.assertEqual(plistlib.load(f)["ProgramArguments"][-1], str(h))


if __name__ == "__main__":
    unittest.main()
