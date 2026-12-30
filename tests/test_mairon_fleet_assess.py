import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "mairon_cloud_sat_routine.py"
spec = importlib.util.spec_from_file_location("routine", SCRIPT)
routine = importlib.util.module_from_spec(spec)
spec.loader.exec_module(routine)
sys.path.insert(0, str(SCRIPT.parents[1] / "scripts"))
import mairon_fleet as fleet


class AssessTests(unittest.TestCase):
    def test_dispositions(self):
        cases = [
            (
                {"live": True, "seat": "G2", "observation": "idle", "attempt": 22, "offer": None},
                "reconcile",
                22,
            ),
            (
                {"live": True, "seat": "G2", "observation": "idle", "attempt": None, "offer": "ALERT-1"},
                "propose",
                "ALERT-1",
            ),
            (
                {"live": True, "seat": "G2", "observation": "idle", "attempt": None, "offer": None},
                "refresh",
                None,
            ),
            (
                {"live": True, "seat": "Duet", "observation": "unknown", "attempt": None, "offer": None},
                "unknown",
                None,
            ),
            (
                {"live": True, "seat": "G3", "observation": "busy", "attempt": None, "offer": None},
                "busy",
                None,
            ),
            (
                {"live": False, "seat": "G1", "observation": "idle", "attempt": None, "offer": "ALERT-1"},
                "inactive",
                None,
            ),
        ]
        for row, action, ref in cases:
            with self.subTest(row=row):
                result = routine.fleet_disposition(row)
                self.assertEqual((result["action"], result["ref"]), (action, ref))

    def test_disposition_keeps_attempt_reference_for_busy_observation(self):
        self.assertEqual(
            routine.fleet_disposition(
                {"live": True, "seat": "G2", "observation": "busy", "attempt": 22, "offer": "other"}
            ),
            {"seat": "G2", "action": "busy", "ref": 22},
        )

    def test_assessment_rejects_duplicate_seat_and_stale_slot_before_evidence(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            obj = {"owner": "cloud-sat-274", "revision": "test", "until": 1800}
            anchor = {**obj, "anchor": 600, "seats": ["G1", "G2"]}
            directory = fleet.archive(root, obj)
            directory.mkdir(parents=True)
            (root / "refill-live-window.json").write_text(json.dumps(obj))
            (root / "cloud-sat-anchor.json").write_text(json.dumps(anchor))
            (directory / "anchor.json").write_text(json.dumps(anchor))
            (root / "cloud.json").write_text(
                json.dumps({"seats": {"G1": {"s": "IDLE"}, "G2": {"s": "IDLE"}}})
            )
            (root / "refill-idle.json").write_text("{}")
            (root / "refill-live.jsonl").write_text("")
            source = root / "pass.json"
            source.write_text(
                json.dumps({**obj, "due": 600, "observations": [{"seat": "G1"}, {"seat": "G1"}]})
            )
            with self.assertRaises(ValueError):
                routine.assess(root, source, 650)
            source.write_text(json.dumps({**obj, "due": 0, "observations": []}))
            with self.assertRaises(ValueError):
                routine.assess(root, source, 650)

    def test_idle_reservation_needs_result_then_fresh_observation(self):
        import os

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        meta = {"owner": "cloud-sat-274", "revision": "test", "until": 1800}
        anchor = dict(meta, anchor=600, seats=["G2"])
        directory = fleet.archive(root, anchor)
        directory.mkdir(parents=True)
        for path, obj in [
            (root / "refill-live-window.json", meta),
            (root / "cloud-sat-anchor.json", anchor),
            (directory / "anchor.json", anchor),
        ]:
            path.write_text(json.dumps(obj))
        job = {
            "id": "B",
            "owner": "coord",
            "target": "repo@b",
            "stream": "audit",
            "first_action": "read",
            "evidence": "result",
            "task": "verify",
            "eligible": ["G2"],
        }
        feed = {
            "scope": "P0",
            "complete": True,
            "revision": "r1",
            "version": 1,
            "generated_at": "1970-01-01T00:10:00Z",
            "until": "1970-01-01T00:30:00Z",
            "jobs": [job],
        }
        (root / "refill-idle.json").write_text(json.dumps(feed))
        path = root / "sample.json"
        journal = root / "refill-live.jsonl"
        claim = {"attempt": 1, "seat": "G2", "job": "A", "owner": "coord", "target": "repo@a", "pass": 10}
        journal.write_text(json.dumps(claim) + "\n")
        (root / "dispatches").mkdir()
        (root / "dispatches" / "send.json").write_text(
            json.dumps(
                {"seat": "G2", "owner": "coord", "backlog_id": "A", "dispatched_at": "1970-01-01T00:10:30Z"}
            )
        )

        def check(at, attempt, finished, source="provider-activity"):
            row = {"seat": "G2", "at": at, "observation": "idle", "evidence": "activity.json"}
            path.write_text(json.dumps(dict(meta, due=600, observations=[row])))
            proof = dict(
                meta,
                seat="G2",
                at=at,
                due=600,
                observation="idle",
                source=source,
                active=0,
                pending=0,
                attempt=attempt,
                finished=finished,
                proof="activity/1",
            )
            (root / "activity.json").write_text(json.dumps(proof))
            return routine.assess(root, path, 690)[0]

        self.assertEqual(check(630, 1, 0)["action"], "unknown")
        self.assertEqual(check(640, 1, 0), {"seat": "G2", "action": "reconcile", "ref": 1})
        self.assertEqual(check(640, 1, 0, "heartbeat")["action"], "unknown")
        evidence = root / "verified-1.json"
        evidence.write_text(json.dumps(dict(claim, disposition="completed", source="proof", verifier="sat")))
        os.utime(evidence, (660, 660))
        with journal.open("a") as out:
            out.write(json.dumps({"finish": 1, "evidence": str(evidence)}) + "\n")
        before = journal.read_bytes()
        self.assertEqual(check(660, None, 1)["action"], "unknown")
        self.assertEqual(check(665, None, 1), {"seat": "G2", "action": "propose", "ref": "B"})
        self.assertEqual(before, journal.read_bytes())
