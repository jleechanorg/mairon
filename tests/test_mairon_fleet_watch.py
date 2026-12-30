from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
import mairon_fleet_watch as fw
import mairon_fleet_archive


def record_refresh(root, identity):
    evidence = {
        **identity, "due": 1200, "seat": "G2", "at": 1210,
        "observation": "idle", "evidence": "activity-1210.json",
        "source": "provider-activity", "proof": "G2/activity/1210",
        "attempt": None, "finished": 0, "active": 0, "pending": 0,
    }
    source = root / "activity-1210.json"
    source.write_text(json.dumps(evidence))
    request = {**identity, "due": 1200, "observations": [evidence]}
    input_path = root / "input-1200.json"
    input_path.write_text(json.dumps(request))
    report_path = input_path.with_suffix(".md")
    receipt = {**identity, "due": 1200, "rows": [{"seat": "G2", "action": "refresh", "ref": None}]}
    report_path.write_text("```json\n" + json.dumps(receipt) + "\n```\nObserved idle.\n")
    mairon_fleet_archive.record_pass(root, input_path, 1210, lambda *_: receipt["rows"])


class FleetWatchTests(unittest.TestCase):
    def test_every_elapsed_slot_is_reported_and_short_final_is_retrospective(self):
        self.assertEqual(fw.missed_slots(now=1810, anchor=600, until=3600, valid_due=[1200]), [600])
        self.assertEqual(fw.missed_slots(now=1550, anchor=600, until=1550, valid_due=[600]), [])
        self.assertEqual(
            fw.retrospective(anchor=600, until=1550, valid_due=[600]),
            {"anchor": 600, "until": 1550, "missed": [1200], "shortened": [1200]},
        )

    def test_ack_proof_is_per_slot_identity_bound_and_requires_action(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            identity = {"owner": "cloud-sat-274", "revision": "r1", "until": 1800}
            archive = fw.mairon_fleet.archive(root, identity)
            archive.mkdir(parents=True)
            action = {
                **identity,
                "due": 600,
                "action": "refresh",
                "seat": "G2",
                "attempt": None,
                "source": "provider-activity",
                "ref": "G2/activity/1210",
                "at": 1210,
            }
            ack = {
                **identity,
                "due": 600,
                "by": "coord",
                "at": 1220,
                "action": "refresh",
                "proof": "action-600.json",
            }
            (archive / "action-600.json").write_text(json.dumps(action))
            (archive / "ack-600.json").write_text(json.dumps(ack))
            anchor = {**identity, "anchor": 0, "seats": ["G2"]}
            self.assertFalse(fw.valid_ack(root, anchor, 600, now=1250, open_attempt=None, used_refs=set()))
            (root / "refill-live-window.json").write_text(json.dumps(identity))
            (root / "cloud.json").write_text(json.dumps({"seats": {"G2": {"s": "IDLE"}}}))
            handoff = root / "handoff.json"
            handoff.write_text(json.dumps(anchor))
            mairon_fleet_archive.handoff(root, handoff, 0)
            record_refresh(root, identity)
            self.assertTrue(fw.valid_ack(root, anchor, 600, now=1250, open_attempt=None, used_refs=set()))
            self.assertFalse(fw.valid_ack(root, anchor, 1200, now=1250, open_attempt=None, used_refs=set()))
            self.assertFalse(fw.valid_ack(root, anchor, 600, now=1250, open_attempt=22, used_refs=set()))
            (archive / "action-1200.json").write_text(json.dumps({**action, "due": 1200}))
            (archive / "ack-1200.json").write_text(
                json.dumps({**ack, "due": 1200, "proof": "action-1200.json"})
            )
            self.assertFalse(
                fw.valid_ack(root, anchor, 1200, now=1250, open_attempt=None, used_refs={"G2/activity/1210"})
            )

    def test_notification_retries_until_verified_action(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "watchdog.json"
            self.assertEqual(fw.alerts_to_send(path, missed=[600], verified=[]), ["cloud_sat_missed:600"])
            self.assertEqual(fw.alerts_to_send(path, missed=[600], verified=[]), ["cloud_sat_missed:600"])
            self.assertEqual(
                fw.alerts_to_send(path, missed=[600, 1200], verified=[600]), ["cloud_sat_missed:1200"]
            )


class NotificationTests(unittest.TestCase):
    def test_real_notifier_attempts_and_expiry(self):
        from datetime import datetime, timezone
        from subprocess import CompletedProcess

        import mairon_watchdog as wd

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        info = {"owner": "cloud-sat-274", "revision": "r1", "until": 3600}
        group = fw.mairon_fleet.archive(root, info)
        group.mkdir(parents=True)
        (root / "refill-live-window.json").write_text(json.dumps(info))
        self.assertEqual(fw.monitor(root, 1200)[1], ["cloud_sat_anchor_missing"])
        for file in (root / "cloud-sat-anchor.json", group / "anchor.json"):
            file.write_text(json.dumps(dict(info, anchor=600, seats=["G2"])))
        messages = []

        def runner(cmd, **kwargs):
            if cmd[:3] == ["cmux", "agent", "message"]:
                messages.append(cmd[-1])
            return CompletedProcess(cmd, 0, "queued", "")

        import plistlib
        import shlex
        command = plistlib.loads((SCRIPTS.parent/"launchd/org.mairon.watchdog.plist").read_bytes())["ProgramArguments"][-1]
        flags = wd.build_parser().parse_args(shlex.split(command.split("mairon_watchdog.py",1)[1].lstrip('"')))
        self.assertTrue(flags.notify_on_change and flags.fleet_target)

        def tick(now, helper=False):
            messages.clear()
            snap, _, _ = wd.run_watchdog(
                orch_dir=root,
                gemini_dir=root,
                runner=runner,
                launchd_labels=(),
                cmux_targets=["coord"],
                notify_on_change=True,
                fleet_target=None if helper else flags.fleet_target,
                cycle_authorized=False,
                now=datetime.fromtimestamp(now, timezone.utc),
            )
            return snap, "\n".join(messages)

        self.assertIn("cloud_sat_missed:600", tick(1200)[1])
        self.assertIn("cloud_sat_missed:600", tick(1250)[1])
        ack = dict(info, by="coord", due=600, at=1220, action="refresh", proof="action-600.json")
        (group / "ack-600.json").write_text(json.dumps(ack))
        self.assertIn("cloud_sat_missed:600", tick(1250)[1])
        proof = dict(
            info,
            seat="G2",
            due=600,
            at=1210,
            action="refresh",
            attempt=None,
            source="provider-activity",
            ref="G2/activity/1210",
        )
        (group / "action-600.json").write_text(json.dumps(proof))
        self.assertIn("cloud_sat_missed:600", tick(1250)[1])
        record_refresh(root, info)
        snap, msg = tick(1250)
        self.assertIn("cloud_sat_missed:600", snap["alerts"])
        self.assertNotIn("cloud_sat_missed:600", msg)
        self.assertNotIn("cloud_sat_missed:1200", tick(1810)[1])
        self.assertIn("cloud_sat_missed:1800", tick(2410)[1])
        self.assertEqual(tick(3600, helper=True)[1],"")
        self.assertIn("no active alerts",tick(3600)[1])
        self.assertEqual(tick(3601)[1],"")
