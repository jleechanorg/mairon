"""Window-specific live admission and handoff races."""

import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import mairon_fleet as fleet


class WindowTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory(dir=os.getenv("OUTPUT_ROOT")))
        self.root = Path(tmp) / "mairon-orch"
        self.root.mkdir()
        self.physical = self.root.parent / "gemini-agent" / "paused"
        self.physical.parent.mkdir()
        self.obj = {"owner": "cloud-sat-274", "revision": "example-1", "until": 3600}
        self.anchor = dict(self.obj, anchor=600, seats=["G2"])
        self.directory = fleet.archive(self.root, self.obj)
        self.directory.mkdir(parents=True)
        for path, obj in [
            (self.root / "refill-live-window.json", self.obj),
            (self.root / "cloud-sat-anchor.json", self.anchor),
            (self.directory / "anchor.json", self.anchor),
        ]:
            path.write_text(json.dumps(obj))
        self.journal = self.root / "refill-live.jsonl"
        self.claim = {"attempt": 1, "seat": "G2", "owner": "coord", "job": "A", "target": "repo@abc"}
        self.claim["pass"] = 12
        self.proof = self.root / "input.json"

    def control(self, op, now, **fields):
        self.proof.write_text(json.dumps({**self.obj, **fields}))
        return fleet.control(self.root, op, self.proof, now)

    def pause(self, now):
        self.physical.touch()
        self.control("--pause", now, paused_at=now, active=True)

    def drain(self, start, now, ids):
        return self.control(
            "--drain",
            now,
            paused_at=start,
            checked=now,
            workers=0,
            pending_browser_calls=0,
            pending_intent_writes=0,
            open_attempts=ids,
        )

    def cutoff(self, start, now):
        return self.control("--cutoff", now, paused_at=start, cutoff=now, reason="superseded")

    def test_pause_generation_and_finish_race(self):
        self.journal.write_text(json.dumps(self.claim) + "\n")
        self.pause(1500)
        self.drain(1500, 1501, [1])
        self.control("--resume", 1510, paused_at=1500, active=False)
        self.pause(1520)
        with self.assertRaises(ValueError):
            self.cutoff(1500, 1521)
        self.drain(1520, 1522, [1])
        path = self.directory / (
            "drain-1520-" + hashlib.sha256(self.journal.read_bytes()).hexdigest() + ".json"
        )
        before = path.read_bytes()
        with self.journal.open("a") as stream:
            stream.write(json.dumps({"finish": 1, "evidence": "source"}) + "\n")
        with self.assertRaises(ValueError):
            self.cutoff(1520, 1524)
        self.assertTrue(self.physical.exists())
        self.drain(1520, 1525, [])
        self.assertEqual(self.cutoff(1520, 1526)["cutoff"], 1526)
        self.assertEqual(self.cutoff(1520, 1526), fleet.read(self.directory / "cutoff.json"))
        self.assertEqual(fleet.end(self.root, self.anchor), 1526)
        self.assertEqual(before, path.read_bytes())
        with self.assertRaises(ValueError):
            self.control("--resume", 1530, paused_at=1520, active=False)

    def test_physical_pause_and_stale_owner(self):
        with self.assertRaises(ValueError):
            self.control("--pause", 1500, paused_at=1500, active=True)
        self.pause(1500)
        with self.assertRaises(ValueError):
            self.control(
                "--drain",
                1510,
                paused_at=1500,
                checked=1510,
                workers=1,
                pending_browser_calls=0,
                pending_intent_writes=0,
                open_attempts=[],
            )
        self.drain(1500, 1510, [])
        with self.assertRaises(ValueError):
            self.control("--cutoff", 1520, owner="old", paused_at=1500, cutoff=1520, reason="superseded")
        self.assertFalse((self.directory / "cutoff.json").exists())

    def test_admission_binds_identity_before_journal_append(self):
        fleet.admit(self.root, self.claim, 700)
        proof = fleet.read(self.directory / "claim-1.json")
        self.assertEqual(proof, {**self.obj, "attempt": 1, "job": "A", "target": "repo@abc", "seat": "G2"})
        self.assertFalse(self.journal.exists())
        with self.assertRaises(ValueError):
            fleet.admit(self.root, dict(self.claim, target="other"), 710)
        with self.assertRaises(ValueError):
            fleet.admit(self.root, self.claim, 3600)
        self.pause(1500)
        with self.assertRaises(ValueError):
            fleet.admit(self.root, self.claim, 1500)

    def test_uncommitted_claim_is_preserved_and_does_not_block_next_journal_claim(self):
        orphan_row = dict(self.claim, job="old-job", target="repo@old")
        fleet.admit(self.root, orphan_row, 700)
        stale = (self.directory / "claim-1.json").read_bytes()

        # No journal row committed attempt 1, so replay may assign it again.
        fleet.admit(self.root, self.claim, 710, journal_count=0)

        self.assertEqual((self.directory / "claim-1.json").read_bytes(), json.dumps(
            {**self.obj, "attempt": 1, "job": "A", "target": "repo@abc", "seat": "G2"},
            sort_keys=True, separators=(",", ":"),
        ).encode() + b"\n")
        preserved = list(self.directory.glob("orphan-claim-1-*.json"))
        self.assertEqual(len(preserved), 1)
        self.assertEqual(preserved[0].read_bytes(), stale)

    def test_sender_prevents_cutoff_and_release_during_submission(self):
        from contextlib import redirect_stderr
        from io import StringIO
        from unittest.mock import patch

        self.pause(1500)
        self.drain(1500, 1510, [])
        self.proof.write_text(json.dumps(dict(self.obj, paused_at=1500, cutoff=1550, reason="superseded")))
        with (
            fleet.sender_lock(self.root),
            patch.object(fleet.time, "time", return_value=1550),
            redirect_stderr(StringIO()),
        ):
            self.assertEqual(fleet.cli(self.root, ["--cutoff", str(self.proof)], None), 2)
        self.assertFalse((self.directory / "cutoff.json").exists())
        self.assertEqual(self.cutoff(1500, 1551)["cutoff"], 1551)

    def test_dead_pid_does_not_break_an_inherited_kernel_lock(self):
        from unittest.mock import patch
        with fleet.sender_lock(self.root) as lock:
            self.assertEqual((self.root/"sender.lock").read_text(), str(os.getpid()))
            with patch.object(os,"kill",side_effect=ProcessLookupError) as check:
                with self.assertRaises(BlockingIOError):
                    fleet.sender_lock(self.root)
                check.assert_called_once_with(os.getpid(),0)
        with fleet.sender_lock(self.root):
            pass
