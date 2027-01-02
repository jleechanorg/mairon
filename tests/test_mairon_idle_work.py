"""Automatic refill uses real journal files and the same sender boundary as manual work."""
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import mairon_fleet as fleet
import mairon_fleet_archive as archive
import mairon_idle_work as idle
import mairon_refill_live as live


class AutomaticTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "orch"
        self.root.mkdir()
        self.now = int(time.time())
        self.window = dict(owner="cloud-sat", revision="test", until=self.now + 3600)
        self.anchor = dict(self.window, anchor=self.now-10, seats=["G1","G3"])
        self.save("refill-live-window.json", self.window)
        self.save("cloud.json", {"seats":{s:dict(s="IDLE", observed=self.now) for s in self.anchor["seats"]}})
        archive.handoff(self.root, self.save("anchor.json",self.anchor),self.anchor["anchor"])
        self.journal = self.root/"refill-live.jsonl"

    def save(self, name, value):
        p = self.root/name
        p.write_text(json.dumps(value))
        return p

    def auto(self):
        idle.change(self.root, "automatic", "start")
        return idle.request(self.root, self.now)

    def publish(self):
        req = self.auto()
        job = dict(id="case1", key="issue/1", target="case/1/v1", owner="coord", task="Trace the fault",
                   first_action="Read the log", stream="incident", evidence="case1", event=self.now,
                   provider_id="record1", eligible=["G1","Duet"])
        page = {"source":"gmail","binding":"inbox","from":self.now-604800,"to":self.now,
                "prior":None,"next":None,"rows":[job],"complete":True,
                "inventory_ids":["record1"],"snapshot_id":"s1","stable_snapshot":True}
        return idle.publish(self.root, req, [page], self.now)

    def test_manual_until_enabled_and_missing_anchor(self):
        self.assertIsNone(idle.request(self.root, self.now))
        self.auto()
        self.save("cloud-sat-anchor.json", {})
        with self.assertRaises((KeyError,ValueError)):
            idle.request(self.root,self.now)

    def test_delayed_publisher_and_aba(self):
        old = self.auto()
        idle.change(self.root, "manual", "stop")
        self.assertIsNone(idle.request(self.root,self.now))
        idle.change(self.root, "automatic", "start2")
        self.assertNotEqual(old, idle.request(self.root,self.now))
        with self.assertRaises(ValueError):
            idle.publish(self.root,old,[],self.now)
        self.assertFalse((self.root/"refill-idle.json").exists())

    def test_publish_and_claim_uses_immutable_current_feed(self):
        f = self.publish()
        self.assertTrue(f["provisional"])
        self.assertEqual(f["jobs"][0]["eligible"],["G1"])
        with self.assertRaises(ValueError):
            idle.publish(self.root,self.auto() | {"previous":"wrong"},[],self.now)
        r = idle.deliver(self.root, f["revision"], "G1", lambda job,row,gate: "accepted" if gate() else "failed")
        self.assertEqual(r["status"],"accepted")
        self.assertEqual(len(self.journal.read_text().splitlines()),1)
        with self.assertRaises(ValueError):
            idle.deliver(self.root, f["revision"],"G1",lambda *_:self.fail("duplicate"))
        self.assertEqual(len(live.replay(self.journal)[0]),1)

    def test_busy_and_expired_and_tampered(self):
        f = self.publish()
        cloud = fleet.read(self.root/"cloud.json")
        cloud["seats"]["G1"]["s"]="HEALTHY"
        self.save("cloud.json",cloud)
        with self.assertRaises(ValueError):
            idle.deliver(self.root,f["revision"],"G1",lambda *_: self.fail())
        with self.assertRaises(ValueError):
            idle.offers(self.root,self.now+601)
        f["jobs"][0]["task"]="changed"
        self.save("refill-idle.json",f)
        with self.assertRaises(ValueError):
            idle.offers(self.root,self.now)
        self.assertFalse(self.journal.exists())

    def test_timeout_is_not_retryable(self):
        f=self.publish()
        def timeout(job,row,gate):
            self.assertTrue(gate())
            self.assertFalse(gate())
            raise TimeoutError
        r=idle.deliver(self.root,f["revision"],"G1",timeout)
        self.assertEqual(r["status"],"unresolved")
        self.assertEqual(idle.offers(self.root,self.now)["idle_work"],{})
        self.assertEqual(len(live.replay(self.journal)[0]),1)

    def test_hold_during_fill_and_idempotent_requests(self):
        f=self.publish()
        def race(job,row,gate):
            with self.assertRaises(BlockingIOError):
                idle.change(self.root,"hold","first")
            self.assertFalse(gate())
            return "unsent"
        r=idle.deliver(self.root,f["revision"],"G1",race)
        self.assertEqual(r["status"],"unsent")
        state=idle.change(self.root,"hold","first")
        self.assertTrue(state["held"])
        self.assertEqual(state,idle.change(self.root,"hold","first"))
        self.assertFalse(idle.change(self.root,"release","second")["held"])

    def test_slot_refresh_retries_failed_notifications_and_skips_sleep(self):
        self.auto()
        alerts = {}
        _, handoff = idle.tick(self.root, self.now, {}, alerts)
        self.assertEqual(list(alerts.values()), ["discover"])
        again = {}
        idle.tick(self.root, self.now + 1, handoff, again)
        self.assertEqual(alerts, again)
        next_alerts = {}
        _, later = idle.tick(self.root, self.now + 1800, handoff, next_alerts)
        self.assertNotEqual(alerts, next_alerts)
        self.assertEqual(later["discovery"]["skipped"], 2)
        self.assertEqual(fleet.read(self.root/"idle-request.json")["slot"], self.anchor["anchor"]+1800)

    def test_observation_changes_before_click(self):
        f = self.publish()
        def race(job, row, gate):
            cloud = fleet.read(self.root/"cloud.json")
            cloud["seats"]["G1"]["s"] = "BUSY"
            self.save("cloud.json", cloud)
            self.assertFalse(gate())
            return "unsent"
        self.assertEqual(idle.deliver(self.root, f["revision"], "G1", race)["status"], "unsent")

    def test_subprocess_inherits_lock_and_can_only_cross_gate_once(self):
        f = self.publish()
        adapter = self.root/"provider"
        adapter.write_text(f"#!{sys.executable}\n" + """
import json, os, urllib.request, urllib.error
os.fstat(int(os.environ['MAIRON_SENDER_FD']))
assert os.environ['MAIRON_IDLE_INSTRUCTIONS'].startswith('[REFILL-LIVE attempt=1 job=case1 ')
gate = os.environ['MAIRON_IDLE_GATE']
assert urllib.request.urlopen(gate).status == 204
try:
    urllib.request.urlopen(gate)
except urllib.error.HTTPError as error:
    assert error.code == 409
else:
    raise RuntimeError("replayed")
print('IDLE_CLAIM_RESULT '+json.dumps(dict(agent='G1', attempt=1, job='case1', target='case/1/v1',
    windowRevision='test', generation=1, action='sent', markerVerified=True)))
""")
        adapter.chmod(0o700)
        result = idle.deliver(self.root, f["revision"], "G1", idle.adapter(self.root, adapter))
        self.assertEqual(result["status"], "accepted")
        self.assertEqual(result, fleet.read(self.root/"idle-receipts/1.json"))
