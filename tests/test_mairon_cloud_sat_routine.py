"""Scheduled Cloud Sat assignment comparison tests."""
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import mairon_cloud_sat_routine as routine


class ComparisonRoutineTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.home / ".local/state/mairon-orch"
        self.stamp = self.root / "cloud-sat-routine.json"
        self.assignment_path = self.root / "dispatches" / "A.json"
        self.assignment_path.parent.mkdir(parents=True)
        self.now = int(dt.datetime.now(dt.timezone.utc).timestamp() // 60)
        self.sample = {
            "now": self.now,
            "work": {"id": "A", "attempt_id": "attempt-1", "seat": "TestDot",
                     "repo": "jleechanorg/mairon", "head": "020084732ff7b3881e4e4f22e4ab2986ff2c9b9e",
                     "finding_ref": None, "owner": "coord", "sent": self.now-120, "check": self.now-30, "expected": "review"},
            "probe": {"at": self.now-2, "status": "ok"}, "hold": None, "events": [],
        }
        self.record = {"seat": "TestDot", "owner": "coord", "backlog_id": "A",
                    "dispatched_at": dt.datetime.fromtimestamp((self.now-120)*60, dt.timezone.utc).isoformat(),
                    "comparison": self.sample}
        self.write(self.record)
        self.delivered = routine.cmux_steer.DeliveryResult(
            status="delivered",
            reason="pickup_verified",
            workspace=routine.COORD_WORKSPACE,
            surface=routine.COORD,
            enter_sent=1,
            verified=True,
        )
        self.failed_delivery = routine.cmux_steer.DeliveryResult(
            status="pending_retry",
            reason="target_busy",
            workspace=routine.COORD_WORKSPACE,
            surface=routine.COORD,
        )
        self.sent = self.enterContext(patch.object(routine.cmux_steer, "steer", return_value=self.delivered))
        self.enterContext(patch.multiple(routine, ORCH=self.root, STAMP=self.stamp))
        (self.root / "cloud.json").write_text(json.dumps({"seats": {}, "alerts": []}))
        (self.root / "watchdog.json").write_text(json.dumps({"alerts": []}))

    def write(self, record):
        self.assignment_path.write_text(json.dumps(record))

    def run_once(self):
        with redirect_stdout(StringIO()):
            routine.main()
        return json.loads(self.stamp.read_text())

    def test_records_matched_result_and_alerts_only_on_change(self):
        identity = {k: self.sample["work"][k] for k in ("id", "attempt_id", "seat", "repo", "head", "finding_ref")}
        event = dict(identity, at=self.now-5, kind="review", ev_ref="review-1",
                     verified_by="artifact_verifier", outcome="withheld")
        self.write(dict(self.record, comparison=dict(self.sample, events=[event])))
        stamp = self.run_once()
        self.assertEqual(stamp["comparisons"][0]["proof"], "matched")
        self.assertEqual(stamp["comparisons"][0]["action"], "verify_outcome")
        self.assertEqual(self.sent.call_args.args[0], routine.COORD)
        count = len(self.sent.call_args_list)
        self.run_once()
        self.assertEqual(len(self.sent.call_args_list), count)

    def test_incomplete_and_legacy_rows_are_unknown_not_overdue(self):
        record = json.loads(self.assignment_path.read_text())
        record.pop("comparison")
        self.write(record)
        row = self.run_once()["comparisons"][0]
        self.assertEqual(row["proof"], "unknown")
        self.assertIsNone(row["legacy_overdue"])
        self.assertIn("comparison", row["missing"])

    def test_p0_summary_rows_remain_unknown(self):
        p0 = self.root / "dispatches" / "p0-review-assignments.json"
        p0.write_text(json.dumps({"assignments": {"A": [{"seat": "TestDot",
                          "sent_at": "2026-12-24T00:00:00Z", "status": "DOT_SENT_VERIFIED"}]}}))
        self.assertTrue(any(row["proof"] == "unknown" for row in self.run_once()["comparisons"]))

    def test_malformed_comparison_does_not_break_health(self):
        self.write(dict(self.record, comparison={"bad": True}))
        (self.root / "cloud.json").write_text(json.dumps({"alerts": ["G1:stale"]}))
        stamp = self.run_once()
        self.assertTrue(any(row["proof"] == "unknown" for row in stamp["comparisons"]))
        self.assertEqual(stamp["alarms"], ["G1:stale"])
        self.assertIn("G1:stale", self.sent.call_args.args[1])

    def test_same_seat_unrelated_result_cannot_hide_due_work(self):
        (self.root / "seats.json").write_text(json.dumps({"seats": {"TestDot": {
            "last_artifact": {"kind": "review", "ref": "other", "age_min": 5}}}}))
        before = self.assignment_path.read_bytes()
        row = self.run_once()["comparisons"][0]
        self.assertFalse(row["legacy_overdue"])
        self.assertEqual(row["action"], "inspect_now")
        self.assertEqual(self.assignment_path.read_bytes(), before)
        self.assertIn("inspect_now", self.sent.call_args.args[1])

    def test_held_closed_and_wrong_binding(self):
        record = json.loads(self.assignment_path.read_text())
        self.sample["hold"] = {"reason": "quota", "release_condition": "renewal"}
        for fields, action in (({"comparison": self.sample}, "respect_hold"), ({"seat": "G2"}, None)):
            self.write(dict(record, **fields))
            self.assertEqual(self.run_once()["comparisons"][0]["action"], action)
        self.write(dict(record, completed=True))
        self.assertEqual(self.run_once()["comparisons"], [])
        self.assertEqual(len(self.sent.call_args_list), 1)  # one unknown summary via cmux_steer.steer
        self.assertIn("unknown", self.sent.call_args.args[1])

    def test_failed_delivery_retries_until_ack_and_never_echoes_identifiers(self):
        def observe_send(*args, **kwargs):
            stamp = json.loads(self.stamp.read_text())
            self.assertEqual(stamp["comparisons"][0]["action"], "inspect_now")
            self.assertFalse(stamp["work_notified"])
            return self.failed_delivery
        self.sent.side_effect = observe_send
        self.assertFalse(self.run_once()["work_notified"])
        self.sent.side_effect = None
        self.assertTrue(self.run_once()["work_notified"])
        self.assertNotIn("attempt-1", self.sent.call_args.args[1])
        self.sent.reset_mock()
        self.run_once()
        self.sent.assert_not_called()

    def test_live_window_notifies_coord_for_newly_idle_seat_once(self):
        until = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=5)).isoformat()
        (self.root / "refill-live-window.json").write_text(json.dumps({"until": until}))
        (self.root / "cloud.json").write_text(json.dumps({"seats": {"G1": {"s": "IDLE"}}, "alerts": []}))
        self.assertEqual(self.run_once()["idle_notified"], ["G1"])
        self.assertIn("Refresh ranked targets", self.sent.call_args.args[1])
        self.assertEqual(self.run_once()["idle_notified"], ["G1"])
        idle_msgs = [call.args[1] for call in self.sent.call_args_list if "idle cloud seats" in call.args[1]]
        self.assertEqual(len(idle_msgs), 1)

    def test_missing_or_malformed_lease_requests_repair_once(self):
        (self.root / "cloud.json").write_text('{"seats":{"G1":{"s":"IDLE"}}}')
        self.assertTrue(self.run_once()["lease_needs_refresh"])
        self.assertIn("refresh_sender_lease", self.sent.call_args.args[1])
        self.sent.reset_mock()
        for value in ("{", "{}", '{"until":"invalid"}'):
            (self.root / "refill-live-window.json").write_text(value)
            self.assertTrue(self.run_once()["lease_needs_refresh"])
        self.sent.assert_not_called()

    def test_expired_or_missing_live_window_does_not_notify_idle(self):
        expired = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=1)).isoformat()
        (self.root / "refill-live-window.json").write_text(json.dumps({"until": expired}))
        (self.root / "cloud.json").write_text(json.dumps({"seats": {"G1": {"s": "IDLE"}}, "alerts": []}))
        self.assertEqual(self.run_once()["idle_notified"], [])
        self.assertIn("refresh_sender_lease", self.sent.call_args.args[1])
        self.assertFalse(any("idle cloud seats" in call.args[1] for call in self.sent.call_args_list))

    def test_busy_to_idle_transition_notifies_and_busy_clears_dedup(self):
        until = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=5)).isoformat()
        (self.root / "refill-live-window.json").write_text(json.dumps({"until": until}))
        (self.root / "cloud.json").write_text(json.dumps({"seats": {"G1": {"s": "IDLE"}}, "alerts": []}))
        self.run_once()
        (self.root / "cloud.json").write_text(json.dumps({"seats": {"G1": {"s": "BUSY"}}, "alerts": []}))
        self.assertEqual(self.run_once()["idle_notified"], [])
        (self.root / "cloud.json").write_text(json.dumps({"seats": {"G1": {"s": "IDLE"}}, "alerts": []}))
        self.assertEqual(self.run_once()["idle_notified"], ["G1"])
        idle_msgs = [call.args[1] for call in self.sent.call_args_list if "idle cloud seats" in call.args[1]]
        self.assertEqual(len(idle_msgs), 2)

    def test_finished_short_job_rearms_seat_when_both_samples_are_idle(self):
        until = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=5)).isoformat()
        (self.root / "refill-live-window.json").write_text(json.dumps({"until": until}))
        (self.root / "cloud.json").write_text(json.dumps({"seats": {"G1": {"s": "IDLE"}}, "alerts": []}))
        self.run_once()
        journal = self.root / "refill-live.jsonl"
        journal.write_text(
            '{"attempt":1,"job":"short-review","owner":"coord","pass":29976360,'
            '"seat":"G1","target":"repo#pr@sha"}\n'
            '{"finish":1,"evidence":"/private/proof.json"}\n'
        )
        self.assertEqual(self.run_once()["idle_notified"], ["G1"])
        idle_msgs = [call.args[1] for call in self.sent.call_args_list if "idle cloud seats" in call.args[1]]
        self.assertEqual(len(idle_msgs), 2)
        self.assertEqual(self.run_once()["idle_notified"], ["G1"])
        idle_msgs = [call.args[1] for call in self.sent.call_args_list if "idle cloud seats" in call.args[1]]
        self.assertEqual(len(idle_msgs), 2)

    def idle_feed(self):
        now = dt.datetime.now(dt.timezone.utc)
        end = (now + dt.timedelta(minutes=10)).isoformat()
        (self.root / "refill-live-window.json").write_text(json.dumps({"until": end}))
        (self.root / "cloud.json").write_text(json.dumps({"seats": {
            "G1": {"s": "IDLE"}, "G2": {"s": "IDLE"}, "TestDot": {"s": "HEALTHY"}}}))
        job = dict(id="audit", owner="coord", eligible=["G1", "G2"], target="repo@abc",
                   stream="audit", task="Compare responses", first_action="Read diff", evidence="brief")
        return dict(version=1, scope="P0", complete=True, revision="R1", generated_at=now.isoformat(),
                    until=end, jobs=[job])

    def offer(self, feed):
        (self.root / "refill-idle.json").write_text(json.dumps(feed))
        return self.run_once()

    def test_expired_owner_feed_alerts_even_without_free_seats(self):
        feed = self.idle_feed()
        (self.root / "cloud.json").write_text('{"seats":{"G1":{"s":"HEALTHY"}}}')
        feed["until"] = "2000-01-01T00:00:00Z"
        self.assertEqual(self.offer(feed)["idle_status"], "refresh")
        self.assertIn("refresh_owner_feed", self.sent.call_args.args[1])
        self.sent.reset_mock()
        self.offer(feed)
        self.sent.assert_not_called()

    def test_review_reconciliation_requires_marker_target_and_send_before_handoff(self):
        feed = self.idle_feed()
        work = self.sample["work"]
        work.update(seat="G1", attempt_id="A.json")
        self.record["seat"] = "G1"
        self.write(self.record)
        target = f"{work['repo']}#42@{work['head']}"
        journal = self.root / "refill-live.jsonl"
        claim = {"seat":"G1", "job":"A", "owner":"coord", "pass":work["sent"], "attempt":1, "target":target}
        journal.write_text(json.dumps(claim) + "\n")
        item = dict(body="G1-LIVE-1\n" + work["head"], user={"login":"reviewer"},
                    created_at=self.record["dispatched_at"], html_url="https://github.com/example")
        with patch.object(routine.subprocess, "check_output") as api:
            for bad in (dict(item, body="G1-LIVE-10\n"+work["head"]), dict(item, body="G1-LIVE-1\nother"),
                        dict(item, created_at="2000-01-01T00:00:00Z")):
                api.return_value = json.dumps([[bad]])
                self.assertEqual(self.offer(feed)["review_results"], {})
            api.return_value = json.dumps([[item]])
            stamp = self.offer(feed)
            self.assertEqual(stamp["review_results"]["1"]["source"], item["html_url"])
            self.assertIn("verify_review", self.sent.call_args.args[1])
            self.assertNotIn("G1", stamp["idle_work"])
            self.sent.reset_mock()
            self.offer(feed)
            self.sent.assert_not_called()
            with journal.open("a") as f:
                print(json.dumps(dict(finish=1, evidence="verified")), file=f)
            self.assertEqual(self.offer(feed)["review_results"], {})
            self.assertIn("G1", self.offer(feed)["idle_work"])

    def test_ranked_idle_handoff_and_changed_work_without_busy_sample(self):
        feed = self.idle_feed()
        first = feed["jobs"][0]
        fixed = dict(first, id="specific", eligible=["G1"])
        feed["jobs"].extend([fixed, dict(first, id="busy-only", eligible=["TestDot"])])
        stamp = self.offer(feed)
        self.assertEqual(stamp["idle_work"], {"G1": fixed, "G2": first})
        self.assertEqual(stamp["idle_status"], "ready")
        self.assertIn("specific", self.sent.call_args.args[1])
        self.sent.reset_mock()
        feed["revision"] = "R2"  # Republish without a work change.
        self.offer(feed)
        self.sent.assert_not_called()
        fixed["first_action"] = "Inspect results"
        self.offer(feed)
        self.assertEqual(self.sent.call_args.args[0], routine.COORD)

    def test_failed_idle_cue_retries_and_stamp_survives(self):
        feed = self.idle_feed()
        self.sent.side_effect = [self.failed_delivery, self.delivered]
        first = self.offer(feed)
        self.assertEqual(first["idle_notified"], [])
        self.assertTrue(first["idle_work"])
        self.assertEqual(self.offer(feed)["idle_notified"], ["G1", "G2"])

    def test_invalid_idle_feed_preserves_refresh_only(self):
        feed = self.idle_feed()
        for changes in ({"complete": False}, {"version": True}, {"scope": "P1"}, {"revision": ""},
                        {"until": "2000-01-01T00:00:00Z"}, {"generated_at": "2100-01-01T00:00:00Z"},
                        {"jobs": [dict(feed["jobs"][0], evidence="")]}):
            stamp = self.offer(dict(feed, **changes))
            self.assertEqual((stamp["idle_status"], stamp["idle_work"]), ("refresh", {}))
        (self.root / "refill-live-window.json").write_text("{}")
        self.assertEqual(self.offer(feed)["idle_status"], "inactive")

    def test_journal_retry_requires_latest_attempt_for_same_target(self):
        feed = self.idle_feed()
        job = feed["jobs"][0]
        path = self.root / "refill-live.jsonl"
        claim = dict(attempt=1, job="audit", owner="coord", target="repo@abc", seat="G1", **{"pass": self.now})
        path.write_text(json.dumps(claim) + "\n")
        self.assertEqual(self.offer(feed)["idle_work"], {})
        with path.open("a") as out:
            for n in (1, 2):
                if n == 2:
                    print(json.dumps(dict(claim, attempt=n)), file=out)
                print(json.dumps(dict(finish=n, evidence="ref", undelivered=True)), file=out)
        self.assertEqual(self.offer(feed)["idle_work"], {})
        self.assertEqual(self.offer(feed)["unconsumed_jobs"], 1)
        job["retry_after_attempt"] = 1
        self.assertEqual(self.offer(feed)["idle_work"], {})
        job["retry_after_attempt"] = 2
        self.assertEqual(self.offer(feed)["idle_work"], {"G1": job})
        with path.open("a") as out:
            print(json.dumps(dict(claim, attempt=3)), file=out)
            print(json.dumps(dict(finish=3, evidence="done")), file=out)
        self.assertEqual(self.offer(feed)["idle_work"], {})
        job["target"] = "repo@changed"
        self.assertEqual(self.offer(feed)["idle_status"], "refresh")
        with path.open("a") as out:
            out.write("partial")
        self.assertEqual(self.offer(feed)["idle_work"], {})

    def test_p0_scheduled_check_and_recovery_after_invalid_record(self):
        record = json.loads(self.assignment_path.read_text())
        record["comparison"]["work"]["check"] = self.now + 20
        record["sent_at"] = record.pop("dispatched_at")
        p0 = self.root / "dispatches" / "p0-review-assignments.json"
        p0.write_text(json.dumps({"assignments": {"A": [record]}}))
        self.write({"completed": True, **record})
        row, = self.run_once()["comparisons"]
        self.assertEqual(row["action"], "wait_for_check")
        self.sent.assert_not_called()
        self.assignment_path.write_text('{"comparison":null,"comparison":{}}')
        self.assertEqual(len(self.run_once()["comparisons"]), 2)
        self.assertIn("unknown", self.sent.call_args.args[1])

    def test_clock_advances_without_promoting_future_data(self):
        record = json.loads(self.assignment_path.read_text())
        sample = record["comparison"]
        sample["now"] -= 60
        sample["probe"]["at"] = sample["now"] + 1
        self.write(record)
        row = self.run_once()["comparisons"][0]
        self.assertEqual((row["action"], row["reachability"]), ("inspect_now", "unknown"))

    def test_writer_to_scheduled_result_without_editing_receipt(self):
        dr = routine.dispatch
        directory = self.assignment_path.parent
        sent = dt.datetime.fromtimestamp((self.now - 120) * 60, dt.timezone.utc)
        deadline = (sent + dt.timedelta(hours=4)).isoformat()
        meta = {k: self.sample["work"][k] for k in ("expected", "repo", "head", "finding_ref", "check")}
        args = ["write", "--track", "--owner", "coord", "--source-file", "brief.md", "--seat", "TestDot", "--task", "review", "--expected-artifact",
                "review", "--backlog-id", "B", "--deadline", deadline, "--window-end", deadline,
                "--dispatches-dir", str(directory), "--now", sent.isoformat()]
        with patch("sys.stdin", StringIO(json.dumps(dict(meta, hold=None)))), redirect_stdout(StringIO()) as out:
            self.assertEqual(dr.main(args), 0)
        receipt = Path(out.getvalue().strip())
        before = receipt.read_bytes()
        work = json.loads(before)["comparison"]["work"]
        self.assertEqual(work["attempt_id"], receipt.name)
        event = {k: work[k] for k in ("id", "seat", "attempt_id", "head", "repo", "finding_ref")}

        self.assertEqual((work["owner"], json.loads(before)["source_file"]), ("coord", "brief.md"))
        index = directory / "p0-review-assignments.json"
        entry = dict(seat="TestDot", sent_at=json.loads(before)["dispatched_at"], dispatch_ref=receipt.name)
        index.write_text(json.dumps({"assignments": {"B": [entry]}}))

        def tick():
            row, = [r for r in self.run_once()["comparisons"] if r["id"] == "B"]
            return row

        self.assertEqual(tick()["last_step"], "sent")
        for revision, kind, issuer, outcome in [(1, "ack", "coordinator", None), (2, "review", "artifact_verifier", "approved")]:
            evidence = dict(event, at=self.now-1, kind=kind, ev_ref=kind, verified_by=issuer, outcome=outcome)
            update = dict(revision=revision, now=self.now, events=[evidence], probe=None, hold=None)
            with patch("sys.stdin", StringIO(json.dumps(update))), redirect_stdout(StringIO()):
                self.assertEqual(dr.main(["observe-work", str(receipt)]), 0)
            row = tick()
            self.assertEqual(row["last_step"], kind)
        self.assertEqual(row["action"], "verify_outcome")
        sidecar = directory / "observations" / receipt.name
        verified = sidecar.read_bytes()
        for bad in (dict(update, now=self.now-1),
                    dict(update, events=[dict(evidence, attempt_id="prior")]),
                    dict(update, events=[dict(evidence, at=self.now+1)])):
            with self.assertRaises(ValueError):
                dr.observe_work(receipt, dict(bad, revision=3))
            self.assertEqual(sidecar.read_bytes(), verified)
        dr.observe_work(receipt, update)
        self.assertEqual(len(json.loads(sidecar.read_bytes())["events"]), 2)
        opposed = dict(evidence, ev_ref="independent", outcome="withheld")
        dr.observe_work(receipt, dict(update, revision=3, events=[opposed]))
        self.assertEqual(tick()["proof"], "conflict")
        held = dict(update, revision=4, events=[], hold={"reason": "pause", "release_condition": "owner"})
        dr.observe_work(receipt, held)
        with self.assertRaises(ValueError):
            dr.observe_work(receipt, update)
        self.assertEqual(tick()["action"], "respect_hold")
        self.assertEqual(receipt.read_bytes(), before)
        # No actionable rows or health alarms, so no real coordinator contact.
        self.write({"completed": True})
        self.stamp.write_text("{}")  # Require the new process to produce the verdict.
        subprocess.run([sys.executable, "-B", routine.__file__], check=True, capture_output=True,
                       env=dict(os.environ, HOME=str(self.home)))
        row, = json.loads(self.stamp.read_text())["comparisons"]
        self.assertEqual((row["proof"], row["action"]), ("conflict", "respect_hold"))
        dr.observe_work(receipt, dict(update, revision=5))
        with self.assertRaises(ValueError):
            dr.observe_work(receipt, held)
        self.assertEqual(tick()["action"], "inspect_now")

    def scheduled(self, **states):
        now = int(dt.datetime.now(dt.timezone.utc).timestamp())
        window = dict(owner="cloud-sat", revision="trial", until=now+3600, anchor=now-10)
        (self.root/"refill-live-window.json").write_text(json.dumps(window))
        seats = {s:dict(s=v,observed=now) for s,v in states.items()}
        (self.root/"cloud.json").write_text(json.dumps(dict(seats=seats)))
        return self.root/"refill-idle.json"

    def test_empty_feed_refills_once_excluding_open_and_held(self):
        path = self.scheduled(G1="IDLE", G2="IDLE", Duet="IDLE")
        (self.root/"p0.json").write_text('{"duet_dispatch_hold":"draft"}')
        (self.root/"refill-live.jsonl").write_text(json.dumps(dict(attempt=1, job="active", seat="G2",
            owner="coord", target="jleechanorg/worldarchitect.ai#2@old", **{"pass":self.now}))+"\n")
        def rows(*args):
            if args[3] != "jleechanorg/worldarchitect.ai":
                return []
            return [dict(number=n, headRefOid=("fcf0a093" if n==4 else "a"*40),
                         labels=[{"name":"hold:operator"}] if n==3 else []) for n in [2,3,4,13055,12835,6]]
        with patch.object(routine,"github",side_effect=rows) as api:
            first = self.run_once()
            self.assertEqual(first["fleet_actions"]["Duet"]["action"],"held")
            self.assertEqual(set(first["idle_work"]), {"G1"})
            self.assertEqual(first["idle_work"]["G1"]["target"], "jleechanorg/worldarchitect.ai#6@"+"a"*40)
            self.assertEqual(len(json.loads(path.read_text())["jobs"]),1)
            self.run_once()
            self.assertEqual(api.call_count,3)
        self.assertEqual(json.loads((self.root/"cloud-sat-anchor.json").read_text())["seats"],["Duet","G1","G2"])

    def test_preserve_existing_work_and_handle_missing_first_action(self):
        feed = self.idle_feed()
        feed["jobs"][0].pop("first_action")
        feed["jobs"][0]["eligible"].append("Duet")
        path = self.scheduled(G1="IDLE")
        with patch.object(routine, "github", side_effect=AssertionError):
            self.assertIn("G1", self.offer(feed)["idle_work"])
            self.assertEqual(json.loads(path.read_text()),feed)

    def test_dot_activity_and_missing_heartbeat(self):
        self.scheduled(**{"jlc-mini":"UNVERIFIED","jlc-wa":"UNVERIFIED","TestDot":"UNVERIFIED"})
        now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        def evidence(command, path, *args):
            if "/pulls?" in path:
                return [dict(head=dict(ref="cloud/jlc-mini-feature"),created_at=now)]
            return [[dict(body="Independent jlc-wa review",created_at=now)]]
        with patch.object(routine, "github", side_effect=evidence):
            actions = self.run_once()["fleet_actions"]
            self.assertEqual([actions[s]["action"] for s in ("jlc-mini","jlc-wa","TestDot")],["busy","busy","unknown"])

    def test_competing_refresh_wins_during_discovery(self):
        feed = self.idle_feed()
        path = self.scheduled(G1="IDLE")
        def race(*args):
            path.write_text(json.dumps(feed))
            return [dict(number=5,headRefOid="b"*40,labels=[])]
        with patch.object(routine,"github",side_effect=race):
            self.run_once()
        self.assertEqual(json.loads(path.read_text()),feed)

    def test_single_rotation_after_proven_undelivered(self):
        feed = self.idle_feed()
        claim = dict(attempt=1,job="audit",seat="G1",owner="coord",target="repo@abc",**{"pass":self.now})
        (self.root/"refill-live.jsonl").write_text(json.dumps(claim)+"\n"+json.dumps(
            dict(finish=1,evidence="proof",undelivered=True))+"\n")
        state = self.offer(feed)
        self.assertEqual(state["DELIVERY_BLOCKED"], {"audit":["G1"]})
        self.assertEqual(list(state["idle_work"]),["G2"])
        self.assertEqual(state["idle_work"]["G2"]["retry_after_attempt"],1)

    def test_held_unconsumed_work_prevents_replacement(self):
        feed = self.idle_feed()
        feed["jobs"][0]["eligible"] = ["Duet"]
        path = self.scheduled(G1="IDLE", Duet="HELD")
        with patch.object(routine, "github", side_effect=AssertionError):
            self.assertEqual(self.offer(feed)["unconsumed_jobs"],1)
        self.assertEqual(json.loads(path.read_text()),feed)

    def test_empty_queue_can_see_past_one_hundred(self):
        self.scheduled(G1="IDLE")
        def pages(*args):
            if args[3] != "jleechanorg/worldarchitect.ai":
                return []
            return [dict(number=n,headRefOid="a"*40,labels=[] if n==101 else [{"name":"hold:operator"}])
                    for n in range(1, min(101,int(args[5]))+1)]
        with patch.object(routine,"github",side_effect=pages):
            result = self.run_once()
        self.assertIn("#101@",result["idle_work"]["G1"]["target"])

    def test_dot_recent_branch_on_second_page(self):
        now = dt.datetime.now(dt.timezone.utc)
        def pages(cmd,path,*args):
            if "/pulls?" not in path:
                return [[]]
            last = path.endswith("page=2")
            return [dict(created_at=now.isoformat(),head=dict(ref="cloud/testdot-review" if last else "other"))] * (1 if last else 100)
        with patch.object(routine,"github",side_effect=pages):
            self.assertEqual(routine.dot_activity(now),{"TestDot"})

    def test_duet_hold_rechecked_at_claim(self):
        import mairon_fleet as fleet
        self.scheduled(Duet="IDLE")
        now = dt.datetime.now(dt.timezone.utc)
        routine.renew_anchor(self.root,now)
        (self.root/"p0.json").write_text('{"duet_dispatch_hold":"unsent draft"}')
        with self.assertRaisesRegex(ValueError,"Duet dispatch held"):
            fleet.admit(self.root,dict(seat="Duet",attempt=1,job="a",target="b"),int(now.timestamp()))

    def test_same_pr_under_other_job_id_stays_reserved(self):
        feed = self.idle_feed()
        feed["jobs"][0]["target"]="org/repo#1"
        claim = dict(attempt=1,job="other",seat="G1",owner="coord",target="org/repo#1@abcdef",**{"pass":self.now})
        (self.root/"refill-live.jsonl").write_text(json.dumps(claim)+"\n")
        self.scheduled(G1="IDLE", G2="IDLE")
        with patch.object(routine, "github", side_effect=AssertionError):
            state = self.offer(feed)
        self.assertEqual(state["idle_work"],{})
        self.assertEqual(state["unconsumed_jobs"],1)

    def test_duet_credit_exhausted_or_unknown_blocks_duet_and_keeps_other_worker(self):
        import mairon_fleet as fleet
        self.scheduled(G1="IDLE", Duet="IDLE")
        now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        routine.renew_anchor(self.root, now)
        (self.root / "p0.json").write_text(json.dumps({"duet_dispatch_hold": False}))
        # Exhausted probe -> Duet admission denied without rewriting p0.json.
        (self.root / "duet-credit.json").write_text(json.dumps({
            "enabled": True, "held": False, "automatic": True, "sameAccount": True,
            "observedAt": now.isoformat().replace("+00:00", "Z"), "spentCents": 50000, "grantCents": 50000, "capCents": 49500, "planFallback": True,
        }))
        with self.assertRaisesRegex(ValueError, "Duet credit denied: exhausted"):
            fleet.admit(self.root, dict(seat="Duet", attempt=1, job="a", target="b"), int(now.timestamp()))
        self.assertFalse(json.loads((self.root / "p0.json").read_text())["duet_dispatch_hold"])
        # Stale probe -> unknown at admit.
        with self.assertRaisesRegex(ValueError, "Duet credit denied: unknown"):
            fleet.admit(
                self.root,
                dict(seat="Duet", attempt=1, job="a", target="b"),
                int(now.timestamp()),
                duet_credit={
                    "enabled": True, "held": False, "automatic": True, "sameAccount": True,
                    "observedAt": (now - dt.timedelta(seconds=60)).isoformat().replace("+00:00", "Z"), "spentCents": 0, "grantCents": 50000, "capCents": 49500, "planFallback": False,
                },
            )

    def test_p0_1_admit_fails_closed_when_duet_credit_missing(self):
        import mairon_fleet as fleet
        self.scheduled(G1="IDLE", Duet="IDLE")
        now = dt.datetime.now(dt.timezone.utc)
        routine.renew_anchor(self.root, now)
        (self.root / "p0.json").write_text(json.dumps({"duet_dispatch_hold": False}))
        # Ensure duet-credit.json does NOT exist.
        with self.assertRaisesRegex(ValueError, "Duet credit denied: unknown"):
            fleet.admit(self.root, dict(seat="Duet", attempt=1, job="a", target="b"), int(now.timestamp()))
        # Other worker (G1) stays assignable without duet-credit.json.
        fleet.admit(self.root, dict(seat="G1", attempt=1, job="a", target="b"), int(now.timestamp()))

    def test_p0_2_routine_fails_closed_when_duet_credit_missing(self):
        import inspect
        src = inspect.getsource(routine.main)
        self.assertIn('observed["Duet"] = "unknown"', src)
