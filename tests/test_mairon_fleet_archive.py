"""Archive integrity and idempotency for operator fleet pass receipts."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import mairon_fleet_archive as archive


class FleetArchiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.owner = "cloud-sat-274"
        self.revision = "test-window"
        self.until = 1800
        self.due = 600
        self.window = {"owner": self.owner, "revision": self.revision, "until": self.until}
        self.anchor = {**self.window, "anchor": self.due, "seats": ["G2"]}
        self.report = (
            "```json\n"
            + json.dumps(
                {
                    "owner": self.owner,
                    "revision": self.revision,
                    "until": self.until,
                    "due": self.due,
                    "rows": [{"seat": "G2", "action": "refresh", "ref": None}],
                }
            )
            + "\n```\nObserved G2 idle, no claim.\n"
        )
        self.input = {
            "owner": self.owner,
            "revision": self.revision,
            "until": self.until,
            "due": self.due,
            "observations": [
                {
                    "seat": "G2",
                    "at": 640,
                    "observation": "idle",
                    "evidence": "activity-640.json",
                    "active": 0,
                    "pending": 0,
                    "source": "provider-activity",
                    "attempt": None,
                    "finished": 0,
                    "proof": "G2-LIVE-22/activity/640",
                }
            ],
        }
        self.source = self.root / "activity-640.json"
        self.source.write_text(
            json.dumps(
                {
                    "owner": self.owner,
                    "revision": self.revision,
                    "until": self.until,
                    "due": self.due,
                    **self.input["observations"][0],
                    "source": "provider-activity",
                    "proof": "G2-LIVE-22/activity/640",
                    "active": 0,
                    "pending": 0,
                    "attempt": None,
                    "finished": 0,
                }
            )
        )
        (self.root / "refill-live-window.json").write_text(json.dumps(self.window))
        (self.root / "cloud.json").write_text(json.dumps({"seats": {"G2": {"s": "IDLE"}}}))
        handoff_source = self.root / "handoff.json"
        handoff_source.write_text(json.dumps(self.anchor))
        archive.handoff(self.root, handoff_source, self.due)

    def write_pass(self, *, request=None, report=None):
        path = self.root / "input.json"
        path.write_text(json.dumps(request if request is not None else self.input))
        raw = report if report is not None else self.report
        path.with_suffix(".md").write_text(raw)
        return path

    def tearDown(self):
        self.tmp.cleanup()

    def test_handoff_archive_is_exclusive_and_byte_identical_on_retry(self):
        anchor_path = self.root / "cloud-sat-anchor.json"
        source = self.root / "handoff.json"
        source.write_text(json.dumps(self.anchor))
        result = archive.handoff(self.root, source, self.due)
        self.assertEqual(result, self.anchor)
        key = archive.fleet.key(self.anchor)
        saved = self.root / "passes" / key / "anchor.json"
        self.assertEqual(saved.read_bytes(), anchor_path.read_bytes())
        self.assertEqual(archive.handoff(self.root, source, self.due), self.anchor)
        source.write_text(json.dumps({**self.anchor, "seats": ["G1"]}))
        with self.assertRaises(ValueError):
            archive.handoff(self.root, source, self.due)

    def test_failed_archive_fsync_leaves_no_final_file_and_retry_succeeds(self):
        target = self.root / "interrupted" / "archive.json"
        with patch.object(archive.os, "fsync", side_effect=OSError("simulated fsync failure")):
            with self.assertRaises(OSError):
                archive._exclusive(target, b"complete bytes")
        self.assertFalse(target.exists())
        self.assertEqual(list(target.parent.iterdir()), [])
        self.assertTrue(archive._exclusive(target, b"complete bytes"))
        self.assertEqual(target.read_bytes(), b"complete bytes")
        self.assertFalse(archive._exclusive(target, b"complete bytes"))
        with self.assertRaisesRegex(ValueError, "archive conflict"):
            archive._exclusive(target, b"different bytes")

    def test_receipt_publication_archives_input_report_and_evidence(self):
        path = self.write_pass()
        rows = [{"seat": "G2", "action": "refresh", "ref": None}]
        result = archive.record_pass(self.root, path, 650, lambda _root, _path, _now, rows=rows: rows)
        directory = self.root / "passes" / archive.fleet.key(self.anchor)
        self.assertEqual(result["checked"], 650)
        self.assertEqual(result["rows"], rows)
        self.assertEqual((directory / "pass-600" / self.source.name).read_bytes(), self.source.read_bytes())
        hashes = archive.fleet.read(directory / "pass-600" / "evidence.json")
        self.assertEqual(set(hashes), {self.source.name})
        self.assertEqual((directory / "pass-600" / "input.json").read_bytes(), path.read_bytes())
        self.assertTrue(archive.valid_receipt(directory, self.anchor, 600, 650, 1800))

    def test_changed_live_state_after_receipt_replay_returns_original(self):
        path = self.write_pass()
        rows = [{"seat": "G2", "action": "refresh", "ref": None}]
        assess = lambda _root, _path, _now, rows=rows: rows
        original = archive.record_pass(self.root, path, 650, assess)
        self.source.write_text("provider changed after receipt")
        replay = archive.record_pass(
            self.root, path, 660, lambda *_args: self.fail("replay must precede live assessment")
        )
        self.assertEqual(replay, original)
        latest = archive.fleet.read(self.root / "cloud-sat-pass.json")
        self.assertEqual(latest, original)

    def test_rejects_changed_input_report_and_evidence(self):
        path = self.write_pass()
        mutations = (
            lambda directory, _path: (directory / "pass-600.md").write_text("tampered report"),
            lambda directory, _path: (directory / "pass-600" / self.source.name).write_text(
                "tampered evidence"
            ),
        )
        for mutate in mutations:
            with self.subTest(mutate=mutate):
                self.tearDown()
                self.setUp()
                path = self.write_pass()
                rows = [{"seat": "G2", "action": "refresh", "ref": None}]
                archive.record_pass(self.root, path, 650, lambda _root, _path, _now, rows=rows: rows)
                directory = self.root / "passes" / archive.fleet.key(self.anchor)
                mutate(directory, path)
                self.assertFalse(archive.valid_receipt(directory, self.anchor, 600, 650, 1800))
                with self.assertRaises(ValueError):
                    archive.record_pass(
                        self.root, path, 660, lambda *_args: self.fail("tamper replay must not reassess")
                    )

    def test_changed_input_after_receipt_is_rejected(self):
        path = self.write_pass()
        rows = [{"seat": "G2", "action": "refresh", "ref": None}]
        archive.record_pass(self.root, path, 650, lambda *_args: rows)
        path.write_text(json.dumps({**self.input, "observations": []}))
        with self.assertRaises(ValueError):
            archive.record_pass(
                self.root, path, 660, lambda *_args: self.fail("changed input cannot be treated as replay")
            )

    def test_interruption_after_each_publication_step_recovers_idempotently(self):
        path = self.write_pass()
        rows = [{"seat": "G2", "action": "refresh", "ref": None}]
        original = archive._exclusive
        interrupted = {"count": 0}

        def fail_once(target, raw):
            interrupted["count"] += 1
            if interrupted["count"] == 4:
                raise OSError("simulated crash after evidence archive")
            return original(target, raw)

        archive._exclusive = fail_once
        try:
            with self.assertRaises(OSError):
                archive.record_pass(self.root, path, 650, lambda _root, _path, _now, rows=rows: rows)
        finally:
            archive._exclusive = original
        replay = archive.record_pass(
            self.root, path, 650, lambda *_args: self.fail("saved intent must not reassess")
        )
        self.assertEqual(replay["checked"], 650)

    def test_pending_intent_resumes_across_slot_without_reassessment_or_latest_rollback(self):
        path = self.write_pass()
        rows = [{"seat": "G2", "action": "refresh", "ref": None}]
        original = archive._exclusive
        interrupted = {"done": False}

        def fail_once(target, raw):
            if target.name == "pass-600.json" and not interrupted["done"]:
                interrupted["done"] = True
                raise OSError("simulated interruption")
            return original(target, raw)

        archive._exclusive = fail_once
        try:
            with self.assertRaises(OSError):
                archive.record_pass(self.root, path, 650, lambda *_args: rows)
        finally:
            archive._exclusive = original
        newer = {**self.anchor, "due": 1200, "checked": 1210, "report": "pass-1200.md", "rows": rows}
        (self.root / "cloud-sat-pass.json").write_text(json.dumps(newer))
        receipt = archive.record_pass(
            self.root, path, 1250, lambda *_args: self.fail("saved intent must not reassess")
        )
        self.assertEqual(receipt["due"], 600)
        self.assertEqual(receipt["checked"], 650)
        self.assertEqual(archive.fleet.read(self.root / "cloud-sat-pass.json")["due"], 1200)

    def test_report_rejects_malformed_duplicate_or_mismatched_json_block(self):
        receipt = {
            "owner": self.owner,
            "revision": self.revision,
            "until": self.until,
            "due": self.due,
            "rows": [{"seat": "G2", "action": "refresh", "ref": None}],
        }
        valid = "```json\n" + json.dumps(receipt) + "\n```\nObserved G2 idle.\n"
        archive._report(valid.encode(), receipt)
        for report in (
            '```json\n{"rows":[]}\n```\n',
            '```json\n{"rows":[],"rows":[]}\n```\n',
            "```json\n{}\n```\n```json\n{}\n```\n",
            "```json\n{broken}\n```\n",
        ):
            with self.subTest(report=report), self.assertRaises(ValueError):
                archive._report(report.encode(), receipt)

    def test_evidence_requires_regular_contained_files_and_exact_membership(self):
        path = self.write_pass()
        rows = [{"seat": "G2", "action": "refresh", "ref": None}]
        path.write_text(
            json.dumps(
                {
                    **self.input,
                    "observations": [
                        {"seat": "G2", "at": 640, "observation": "idle", "evidence": "../escape"}
                    ],
                }
            )
        )
        with self.assertRaises(ValueError):
            archive.record_pass(self.root, path, 650, lambda *_args: rows)
        path = self.write_pass()
        (self.root / "link.json").symlink_to(self.source)
        path.write_text(
            json.dumps(
                {
                    **self.input,
                    "observations": [
                        {"seat": "G2", "at": 640, "observation": "idle", "evidence": "link.json"}
                    ],
                }
            )
        )
        with self.assertRaises(ValueError):
            archive.record_pass(self.root, path, 650, lambda *_args: rows)
        saved = path.with_suffix(".md")
        saved.write_text(self.report.replace('"refresh"', '"busy"'))
        with self.assertRaises(ValueError):
            archive.record_pass(self.root, path, 650, lambda *_args: rows)


if __name__ == "__main__":
    unittest.main()
