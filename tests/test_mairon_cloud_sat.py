"""Tests for scripts/mairon_cloud_sat.py (headless cloud-sat worker)."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from datetime import datetime, timezone
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import mairon_cloud_sat as cs  # noqa: E402


def _proc(stdout: str = "", returncode: int = 0) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr="")


class FakeRunner:
    def __init__(self, *, tailscale_json=None, launchctl_out=None):
        self.tailscale_json = tailscale_json if tailscale_json is not None else {
            "BackendState": "Running", "Self": {"Online": True}, "Health": []
        }
        self.launchctl_out = launchctl_out if launchctl_out is not None else (
            "14543\t0\tcom.jleechanorg.dot-door\n"
            "-\t0\torg.jleechan.gemini-activity\n"
            "-\t0\torg.prw.pr-stage5-scanner\n"
        )
        self.calls: list[list[str]] = []

    def __call__(self, cmd, **kwargs):
        self.calls.append(list(cmd))
        if cmd[:2] == ["tailscale", "status"]:
            return _proc(json.dumps(self.tailscale_json))
        if cmd[:2] == ["launchctl", "list"]:
            return _proc(self.launchctl_out)
        if cmd[:2] == ["cmux", "agent"]:
            return _proc("ok")
        if cmd and str(cmd[0]).endswith("python3") and len(cmd) > 1:
            return _proc("")  # helper scripts
        return _proc("")


class SnapshotTests(unittest.TestCase):
    def test_encode_under_1kb(self):
        snap = cs.build_snapshot(
            now=datetime(2026, 12, 25, 2, 0, tzinfo=timezone.utc),
            tailscale_ok=True,
            launchd={"dot_door": "ok"},
            approved_until="2026-12-25T07:15:58Z",
            receipts={"G1": {"action": "observe", "active": 8}},
            seats={"G1": "IDLE"},
            alerts=[],
        )
        payload = cs.encode_snapshot(snap)
        self.assertLess(len(payload), 1024)
        self.assertEqual(json.loads(payload)["updated_at"], "2026-12-25T02:00:00Z")
        self.assertTrue(json.loads(payload)["tailscale_ok"])

    def test_encode_drops_optional_keys_over_cap(self):
        snap = {
            "role": "cloud-sat-orch",
            "updated_at": "2026-12-25T02:00:00Z",
            "util": "x" * 400,
            "duet": "y" * 400,
            "bots": {"GrokMain": {"s": "DEGRADED"}},
            "seats": {},
            "alerts": ["z" * 120],
        }
        payload = cs.encode_snapshot(snap)
        data = json.loads(payload)
        self.assertLessEqual(len(payload), 1024)
        self.assertNotIn("util", data)


class ReceiptTests(unittest.TestCase):
    def test_approved_until_read_only(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "config.json"
            cfg.write_text(json.dumps({"approved_until": "2026-12-25T07:15:58Z"}))
            before = cfg.read_bytes()
            self.assertEqual(cs.read_approved_until(cfg), "2026-12-25T07:15:58Z")
            self.assertEqual(cfg.read_bytes(), before)

    def test_read_receipts_latest_per_agent(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "receipts.jsonl"
            path.write_text(
                json.dumps({"time": "2026-12-25T02:00:00Z", "agent": "G1", "action": "observe", "active": 7}) + "\n"
                + json.dumps({"time": "2026-12-25T02:01:00Z", "agent": "G1", "action": "unverified"}) + "\n"
            )
            latest = cs.read_receipts(path)
            self.assertEqual(latest["G1"]["action"], "unverified")

    def test_receipt_alerts_flags_unverified_and_remaining(self):
        now = datetime(2026, 12, 25, 2, 0, tzinfo=timezone.utc)
        receipts = {
            "G1": {"time": "2026-12-25T01:59:00Z", "action": "observe", "active": 7},
            "G2": {"time": "2026-12-25T01:59:00Z", "action": "observe", "needsApprovalRemaining": 5,
                   "heldTitles": ["Easy-Merge PR Scan Report"]},
            "G3": {"time": "2026-12-25T01:59:00Z", "action": "unverified", "reason": "open_btn_count_0"},
        }
        alerts = cs.receipt_alerts(receipts, now)
        self.assertTrue(any(a.startswith("G2:approval_remaining(5") for a in alerts))
        self.assertTrue(any(a.startswith("G3:unverified") for a in alerts))
        self.assertFalse(any(a.startswith("G1:") for a in alerts))


class RequestTests(unittest.TestCase):
    def test_unknown_ask_is_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            req = root / "cloud-sat-requests"
            req.mkdir()
            (req / "r1.json").write_text(json.dumps({"id": "r1", "ask": "frobnicate"}))
            results = cs.handle_requests(root, now=datetime.now(timezone.utc), receipts={}, runner=FakeRunner())
            self.assertEqual(results[0]["status"], "rejected")
            self.assertEqual(results[0]["reason"], "unknown_ask")

    def test_forbidden_ask_is_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            req = root / "cloud-sat-requests"
            req.mkdir()
            (req / "r2.json").write_text(json.dumps({"id": "r2", "ask": "extend_approved_until"}))
            results = cs.handle_requests(root, now=datetime.now(timezone.utc), receipts={}, runner=FakeRunner())
            self.assertEqual(results[0]["status"], "rejected")
            self.assertEqual(results[0]["reason"], "forbidden_ask")

    def test_recheck_fresh_receipt_skips(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            req = root / "cloud-sat-requests"
            req.mkdir()
            (req / "r3.json").write_text(json.dumps({"id": "r3", "ask": "recheck", "seat": "G1"}))
            now = datetime(2026, 12, 25, 2, 0, tzinfo=timezone.utc)
            receipts = {"G1": {"time": "2026-12-25T01:58:00Z", "action": "observe", "active": 7}}
            results = cs.handle_requests(root, now=now, receipts=receipts, runner=FakeRunner())
            self.assertEqual(results[0]["status"], "skipped")


def _state_dirs(root):
    orch = root / "orch"
    gem = root / "gemini"
    orch.mkdir()
    gem.mkdir()
    (gem / "config.json").write_text(json.dumps({"approved_until": "2026-12-25T07:15:58Z"}))
    (orch / "seats.json").write_text(json.dumps({"seats": {"G1": {"state": "IDLE"}}}))
    return orch, gem


class OperatorObservationTests(unittest.TestCase):
    def test_private_observation_overlays_configured_seats_and_preserves_protected_states(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "cloud-seat-observations.json"
            now = datetime(2026, 12, 30, 20, 0, tzinfo=timezone.utc)
            timestamp = int(now.timestamp()) - 30
            def row(seat, state, **extra):
                return {"seat": seat, "provider": "provider", "verified_at": timestamp,
                        "state": state, "source": "provider-activity", "evidence": "opaque-ref-1", **extra}
            path.write_text(json.dumps({"version": 1, "observations": [
                row("G1", "IDLE", active=0, pending=0), row("G2", "IDLE", active=1, pending=0),
                row("G3", "BUSY"), row("jlc-wa", "HEALTHY"), row("GrokMain", "IDLE"),
                row("Duet", "IDLE", active=0, pending=0),
                row("G4", "IDLE", active=0, pending=0),
            ]}))
            cloud = {"seats": {"G1": {"s": "UNVERIFIED"}, "G2": {"s": "UNVERIFIED"},
                               "G3": {"s": "UNVERIFIED"}, "jlc-wa": {"s": "UNVERIFIED"},
                               "GrokMain": {"s": "BUSY_BLOCKED"}, "G3-held": {"s": "HELD"},
                               "G1-quota": {"s": "QUOTA_EXHAUSTED"},
                               "G4": {"s": "BUSY", "observed": timestamp + 1}}}
            out = cs.overlay_observations(root, cloud, now)
            self.assertIsNot(out, cloud)
            self.assertEqual(out["seats"]["G1"]["s"], "IDLE")
            self.assertEqual(out["seats"]["G1"]["observed"], timestamp)
            self.assertEqual(out["seats"]["G2"]["s"], "BUSY")
            self.assertEqual(out["seats"]["G3"]["s"], "BUSY")
            self.assertEqual(out["seats"]["jlc-wa"]["s"], "HEALTHY")
            self.assertEqual(out["seats"]["GrokMain"]["s"], "BUSY_BLOCKED")
            self.assertEqual(out["seats"]["G3-held"]["s"], "HELD")
            self.assertEqual(out["seats"]["G1-quota"]["s"], "QUOTA_EXHAUSTED")
            self.assertEqual(out["seats"]["G4"]["s"], "BUSY")
            self.assertEqual(out["seats"]["G4"]["observed"], timestamp + 1)
            self.assertNotIn("Duet", out["seats"])
            self.assertNotIn("opaque-ref-1", json.dumps(out))

    def test_private_observation_ignores_stale_future_malformed_and_duplicate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "cloud-seat-observations.json"
            now = datetime(2026, 12, 30, 20, 0, tzinfo=timezone.utc)
            def row(seat, when, evidence="ref"):
                return {"seat": seat, "provider": "provider", "verified_at": when, "state": "IDLE",
                        "source": "provider-activity", "evidence": evidence, "active": 0, "pending": 0}
            path.write_text(json.dumps({"version": 1, "observations": [
                row("G1", int(now.timestamp()) - 601), row("G2", int(now.timestamp()) + 1),
                row("G3", int(now.timestamp()) - 2, ""), row("jlc-wa", "bad"),
                row("jlc-mini", int(now.timestamp()) - 1), row("jlc-mini", int(now.timestamp()) - 1, "other"),
            ]}))
            cloud = {"seats": {name: {"s": "UNVERIFIED"}
                               for name in ("G1", "G2", "G3", "jlc-wa", "jlc-mini")}}
            out = cs.overlay_observations(root, cloud, now)
            self.assertTrue(all(out["seats"][name]["s"] == "UNVERIFIED" for name in cloud["seats"]))
            self.assertEqual(cloud["seats"]["jlc-mini"]["s"], "UNVERIFIED")

    def test_missing_or_malformed_private_observation_does_not_mutate_cloud(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            now = datetime(2026, 12, 30, 20, 0, tzinfo=timezone.utc)
            cloud = {"seats": {"G1": {"s": "UNVERIFIED"}}}
            self.assertEqual(cs.overlay_observations(root, cloud, now), cloud)
            (root / "cloud-seat-observations.json").write_text("not-json")
            self.assertEqual(cs.overlay_observations(root, cloud, now), cloud)


class RunOnceTests(unittest.TestCase):
    def test_dot_replies_survive_refresh_and_expire_independently(self):
        with tempfile.TemporaryDirectory() as d, patch.object(Path, "home", return_value=Path(d)):
            root = Path(d)
            slots = root / ".local/state/mairon-babysit"
            def tick(hour, minute):
                _, payload, _ = cs.run_once(
                    orch_dir=root, gemini_dir=root, run_helpers=False, runner=FakeRunner(),
                    now=datetime(2026, 12, 27, hour, minute, tzinfo=timezone.utc))
                self.assertLessEqual(len(payload), 1024)
                return json.loads((root / "cloud.json").read_bytes())

            first = tick(20, 50)
            for seat in ("TestDot", "jlc-wa", "jlc-mini"):
                self.assertEqual(first["seats"][seat]["s"], "UNVERIFIED")
                self.assertIn(f"{seat}:heartbeat_missing", first["alerts"])
            for hour, accounts in [(20, [("worldarchitect", "Seat: jlc-wa"),
                                         ("test", "Seat TestDot | BLOCKED")]),
                                   (21, [("test", "seat: TestDot")])]:
                slot = slots / f"20261227T{hour}"
                slot.mkdir(parents=True)
                (slot / "follow").write_text("".join(
                    f"MB-{slot.name}-{a}\nPrior activity: ok\nMB-{slot.name}-{a} | {reply}\n"
                    for a, reply in accounts))
            (slots / "20261227T20/receipts").write_text("MB-20261227T20-jleechan\nMB-20261227T20-jleechan · jlc-mini | 20:53Z\n")
            for hour, minute in [(20, 55), (21, 5)]:
                fresh = tick(hour, minute)
                for seat in ("TestDot", "jlc-wa", "jlc-mini"):
                    self.assertEqual(fresh["seats"][seat]["s"], "HEALTHY")
                    self.assertNotIn(f"{seat}:heartbeat_missing", fresh["alerts"])
            expired = tick(22, 18)
            self.assertEqual(expired["seats"]["TestDot"]["s"], "HEALTHY")
            self.assertIn("jlc-wa:heartbeat_missing", expired["alerts"])
            self.assertIn("jlc-mini:heartbeat_missing", expired["alerts"])

    def test_dot_request_or_wrong_account_cannot_confirm_reply(self):
        with tempfile.TemporaryDirectory() as d:
            slot = Path(d) / "20261227T20"
            slot.mkdir()
            (slot / "follow").write_text(
                "MB-20261227T20-test\nFrom Codex health MB-20261227T20-test\n"
                "MB-20261227T20-worldarchitect | Seat: jlc-wa\n"
                "MB-20261227T20-test | Seat: jlc-mini\n")
            (slot / "receipts").write_text("MB-20261227T20-test | Seat TestDot\n")
            now = datetime(2026, 12, 27, 21, 0, tzinfo=timezone.utc)
            self.assertEqual(cs.dot_heartbeats(Path(d), now), {})

    def test_run_once_merges_private_observation_into_primary_cloud_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            orch, gem = _state_dirs(Path(tmp))
            attestation = orch / "cloud-seat-observations.json"
            attestation.write_text(json.dumps({"version": 1, "observations": [{
                "seat": "jlc-wa", "provider": "Dot", "verified_at": int(datetime(2026, 12, 25, 2, 0, tzinfo=timezone.utc).timestamp()),
                "state": "HEALTHY", "source": "provider-activity", "evidence": "opaque-ref",
            }]}))
            attestation.chmod(0o600)
            now = datetime(2026, 12, 25, 2, 0, tzinfo=timezone.utc)
            _, payload, _ = cs.run_once(orch_dir=orch, gemini_dir=gem, now=now,
                                         run_helpers=False, runner=FakeRunner())
            saved = json.loads(payload)
            self.assertEqual(saved["seats"]["jlc-wa"]["s"], "HEALTHY")
            self.assertEqual(saved["seats"]["jlc-wa"]["provider"], "Dot")
            self.assertNotIn("opaque-ref", payload.decode())

    def test_run_once_writes_cloud_and_status(self):
        with tempfile.TemporaryDirectory() as d:
            orch, gem = _state_dirs(Path(d))
            snap, payload, code = cs.run_once(
                orch_dir=orch, gemini_dir=gem, now=datetime(2026, 12, 25, 2, 0, tzinfo=timezone.utc),
                run_helpers=False, runner=FakeRunner(),
            )
            self.assertTrue((orch / "cloud.json").is_file())
            self.assertTrue((orch / "cloud-sat-status.json").is_file())
            self.assertLess(len(payload), 1024)
            self.assertEqual(json.loads(payload)["gemini_approved_until"], "2026-12-25T07:15:58Z")

    def test_helper_timeout_does_not_crash_and_writes_cloud_json(self):
        helper_calls: list[str] = []

        def runner(cmd, **kwargs):
            if cmd and len(cmd) > 1 and (
                str(cmd[1]).endswith("mairon_watchdog.py")
                or str(cmd[1]).endswith("mairon_seats_collector.py")
            ):
                helper_calls.append(Path(str(cmd[1])).name)
                raise subprocess.TimeoutExpired(cmd=cmd, timeout=kwargs.get("timeout", 90))
            return FakeRunner()(cmd, **kwargs)

        with tempfile.TemporaryDirectory() as d:
            orch, gem = _state_dirs(Path(d))
            snap, payload, _ = cs.run_once(
                orch_dir=orch,
                gemini_dir=gem,
                now=datetime(2026, 12, 25, 2, 0, tzinfo=timezone.utc),
                run_helpers=True,
                runner=runner,
            )
            self.assertEqual(helper_calls, ["mairon_watchdog.py", "mairon_seats_collector.py"])
            self.assertTrue((orch / "cloud.json").is_file())
            self.assertTrue((orch / "cloud-sat-status.json").is_file())
            self.assertTrue(snap["tailscale_ok"])
            self.assertEqual(json.loads(payload)["updated_at"], "2026-12-25T02:00:00Z")


class PlistTemplateTests(unittest.TestCase):
    def test_plist_template(self):
        p = Path(__file__).resolve().parent.parent / "launchd" / "org.mairon.cloud-sat.plist"
        text = p.read_text(encoding="utf-8")
        self.assertIn("@HOME@", text)
        self.assertIn("mairon_cloud_sat.py", text)
        self.assertIn("StartInterval", text)
        self.assertNotIn("/Users/", text)


if __name__ == "__main__":
    unittest.main()


class LiveSeatsTests(unittest.TestCase):
    def test_live_seats_fresh_overrides_non_gemini_only(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            now = datetime(2026, 12, 25, 3, 0, tzinfo=timezone.utc)
            p = root / "cloud-seats-live.json"
            p.write_text(json.dumps({
                "updated_at": "2026-12-25T02:59:00Z",
                "seats": {"jlc-wa": {"s": "HEALTHY"}, "G1": {"s": "WRONG"}, "GrokAlerting": {"s": "HEALTHY"}},
            }))
            live = cs.read_live_seats(p, now)
            self.assertEqual(live, {"jlc-wa": "HEALTHY", "GrokAlerting": "HEALTHY"})
            self.assertNotIn("G1", live)

    def test_live_seats_90m_old_remains_valid(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            now = datetime(2026, 12, 25, 3, 0, tzinfo=timezone.utc)
            p = root / "cloud-seats-live.json"
            p.write_text(json.dumps({
                "updated_at": "2026-12-25T01:30:00Z",
                "seats": {"Muse": {"s": "HEALTHY"}, "TestDot": {"s": "HEALTHY"}},
            }))
            self.assertEqual(cs.read_live_seats(p, now), {"Muse": "HEALTHY", "TestDot": "HEALTHY"})

    def test_stale_live_seats_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            now = datetime(2026, 12, 25, 3, 0, tzinfo=timezone.utc)
            p = root / "cloud-seats-live.json"
            p.write_text(json.dumps({"updated_at": "2026-12-24T23:59:00Z", "seats": {"jlc-wa": {"s": "HEALTHY"}}}))
            self.assertEqual(cs.read_live_seats(p, now), {})

    def test_live_seats_per_seat_verified_at_and_updated_at(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            now = datetime(2026, 12, 25, 3, 0, tzinfo=timezone.utc)
            p = root / "cloud-seats-live.json"
            p.write_text(json.dumps({
                "updated_at": "2026-12-25T02:55:00Z",
                "seats": {
                    "Muse": {"s": "HEALTHY", "verified_at": "2026-12-25T02:50:00Z"},
                    "TestDot": {"s": "HEALTHY", "verified_at": "2026-12-24T23:59:00Z"},
                    "jlc-mini": {"s": "HEALTHY", "updated_at": "2026-12-24T23:59:00Z"},
                    "jlc-wa": {"s": "HEALTHY"},
                    "GrokMain": {"s": "HEALTHY", "verified_at": "not-a-timestamp"},
                },
            }))
            self.assertEqual(cs.read_live_seats(p, now), {"Muse": "HEALTHY", "jlc-wa": "HEALTHY"})

    def test_dot_door_stale_alerts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "audit.log"
            now = datetime(2026, 12, 25, 20, 0, 0, tzinfo=timezone.utc)
            log.write_text(
                "\n".join(
                    [
                        json.dumps({"ts": "2026-12-25T19:00:00Z", "key": "worldaidot", "auth": "ok"}),
                        json.dumps({"ts": "2026-12-25T05:00:00Z", "key": "testdot", "auth": "ok"}),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            self.assertEqual(
                cs.dot_door_stale_alerts(log, now, keys=("worldaidot", "testdot", "missing"), max_age_hours=6),
                ["dot_door_stale:testdot(15h)", "dot_door_stale:missing(none)"],
            )
            log.write_text(
                json.dumps({"ts": "2026-12-25T19:30:00Z", "key": "dot", "auth": "ok"}) + "\n",
                encoding="utf-8",
            )
            self.assertEqual(cs.dot_door_stale_alerts(log, now, max_age_hours=6), [])

    def test_derive_seat_liveness_from_audit_and_relay(self) -> None:
        import os

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            log = root / "audit.log"
            relay = root / "chat-relay.err.log"
            now = datetime(2026, 12, 26, 7, 0, 0, tzinfo=timezone.utc)
            log.write_text(
                "\n".join(
                    [
                        json.dumps({"ts": "2026-12-26T06:30:00Z", "key": "worldaidot", "auth": "ok"}),
                        json.dumps({"ts": "2026-12-25T10:00:00Z", "key": "testdot", "auth": "ok"}),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            relay.write_text("mairon_poll: tick matched=0 next=300\n", encoding="utf-8")
            os.utime(relay, (now.timestamp() - 60, now.timestamp() - 60))
            runner = FakeRunner(launchctl_out="83922\t0\torg.mairon.chat-relay\n")
            seats = {"jlc-wa": "UNVERIFIED", "TestDot": "UNVERIFIED", "jlc-mini": "DEGRADED", "Instinct": "UNVERIFIED"}
            derived = cs.derive_seat_liveness(log, relay, seats, now, runner=runner)
            # Zero-match relay tick proves local daemon liveness only, never Instinct ack.
            self.assertEqual(derived, {"jlc-wa": "HEALTHY"})
            # Un-superseded 404 blocks promotion even with matched=1 until newer verified ack arrives.
            babysit = root / "babysit"
            s20 = babysit / "20261226T20"
            s20.mkdir(parents=True)
            (s20 / "follow").write_text('MB-20261226T20-Instinct\n{"id":"x","http":404,"delivery":"unverified"}\n', encoding="utf-8")
            relay.write_text("mairon_poll: tick matched=1 next=5\n", encoding="utf-8")
            os.utime(relay, (now.timestamp() - 60, now.timestamp() - 60))
            self.assertNotIn("Instinct", cs.derive_seat_liveness(log, relay, {"Instinct": "UNVERIFIED"}, now, runner=runner, babysit_dir=babysit))
            s21 = babysit / "20261226T21"
            s21.mkdir(parents=True)
            (s21 / "follow").write_text("MB-20261226T21-Instinct\nVERIFIED relay=reachable delivery=confirmed ack=replied\n", encoding="utf-8")
            self.assertEqual(cs.derive_seat_liveness(log, relay, {"Instinct": "UNVERIFIED"}, now, runner=runner, babysit_dir=babysit), {"jlc-wa": "HEALTHY", "Instinct": "HEALTHY"})
            # Stale relay log must not promote Instinct.
            os.utime(relay, (now.timestamp() - 3600, now.timestamp() - 3600))
            self.assertNotIn("Instinct", cs.derive_seat_liveness(log, relay, {"Instinct": "UNVERIFIED"}, now, runner=runner, babysit_dir=babysit))

    def test_derive_seat_liveness_grokmain_fresh_and_stale(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            log = root / "audit.log"
            relay = root / "chat-relay.err.log"
            now = datetime(2026, 12, 26, 7, 0, 0, tzinfo=timezone.utc)
            runner = FakeRunner(launchctl_out="")
            # Fresh grokbot auth=ok promotes GrokMain from UNVERIFIED to HEALTHY.
            log.write_text(
                json.dumps({"ts": "2026-12-26T06:30:00Z", "key": "grokbot", "auth": "ok"}) + "\n",
                encoding="utf-8",
            )
            self.assertEqual(
                cs.derive_seat_liveness(log, relay, {"GrokMain": "UNVERIFIED"}, now, runner=runner),
                {"GrokMain": "HEALTHY"},
            )
            # Stale (>6h) grokbot auth=ok must not promote GrokMain.
            log.write_text(
                json.dumps({"ts": "2026-12-26T00:59:59Z", "key": "grokbot", "auth": "ok"}) + "\n",
                encoding="utf-8",
            )
            self.assertEqual(
                cs.derive_seat_liveness(log, relay, {"GrokMain": "UNVERIFIED"}, now, runner=runner),
                {},
            )

    def test_build_snapshot_reconciles_gemini_state_with_receipts(self) -> None:
        now = datetime(2026, 12, 26, 17, 28, 33, tzinfo=timezone.utc)
        snap = cs.build_snapshot(
            now=now,
            tailscale_ok=True,
            launchd={"dot_door": "ok"},
            approved_until="2026-12-26T22:21:36Z",
            receipts={
                "G1": {"time": "2026-12-26T17:28:00Z", "active": 0, "activeProgressing": 0, "needsApprovalRemaining": 0, "action": "sent"},
                "G2": {"time": "2026-12-26T17:28:00Z", "active": 1, "activeProgressing": 0, "needsApprovalRemaining": 1, "action": "sent"},
                "G3": {"time": "2026-12-26T17:28:00Z", "active": 7, "activeProgressing": 7, "needsApprovalRemaining": 0, "action": "observe"},
            },
            seats={"G1": "IDLE", "G2": "IDLE", "G3": "IDLE"},
            alerts=[],
        )
        self.assertEqual(snap["seats"]["G1"]["s"], "PENDING")
        self.assertEqual(snap["seats"]["G2"]["s"], "BUSY_BLOCKED")
        self.assertEqual(snap["seats"]["G3"]["s"], "HEALTHY")
        self.assertEqual(snap["util"], "G1:?,G2:1,G3:7")

    def test_sync_orch_telemetry_preserves_updated_at_and_mtime(self) -> None:
        import os

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            p0 = root / "p0.json"
            p1 = root / "p1.json"
            wd = root / "watchdog.json"
            old_ts = "2026-12-26T16:00:00Z"
            p0.write_text(json.dumps({"updated_at": old_ts, "holds": ["keep"]}), encoding="utf-8")
            p1.write_text(json.dumps({"updated_at": old_ts, "cloud": {"ts": old_ts, "G1": "DEGRADED"}}), encoding="utf-8")
            wd.write_text(json.dumps({"ok": True, "alerts": []}), encoding="utf-8")
            old_mtime = 1798300000.0
            os.utime(p0, (old_mtime, old_mtime))
            os.utime(p1, (old_mtime, old_mtime))
            snap = {
                "updated_at": "2026-12-26T18:05:00Z",
                "util": "G1:4,G2:6,G3:7",
                "alerts": [],
                "seats": {"G1": {"s": "HEALTHY"}, "G3": {"s": "HEALTHY"}},
            }
            cs.sync_orch_telemetry(root, snap)
            got_p0 = json.loads(p0.read_text(encoding="utf-8"))
            got_p1 = json.loads(p1.read_text(encoding="utf-8"))
            self.assertEqual(got_p0["updated_at"], old_ts)
            self.assertEqual(got_p0["holds"], ["keep"])
            self.assertEqual(got_p0["cloud_sat_synced_at"], "2026-12-26T18:05:00Z")
            self.assertTrue(got_p0["watchdog_ok"])
            self.assertEqual(got_p0["watchdog_alerts"], [])
            self.assertEqual(got_p1["updated_at"], old_ts)
            self.assertEqual(got_p1["cloud"]["ts"], "2026-12-26T18:05:00Z")
            self.assertEqual(got_p1["cloud"]["G1"], "HEALTHY")
            self.assertAlmostEqual(p0.stat().st_mtime, old_mtime, places=1)
            self.assertAlmostEqual(p1.stat().st_mtime, old_mtime, places=1)

    def test_stale_g2_beside_fresh_g1_stays_unverified(self) -> None:
        now = datetime(2026, 12, 26, 18, 0, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            rp = Path(tmp) / "receipts.jsonl"
            rp.write_text(
                json.dumps({"time": "2026-12-26T17:58:00Z", "agent": "G1", "action": "observe", "active": 4, "activeProgressing": 4, "needsApprovalRemaining": 0}) + "\n"
                + json.dumps({"time": "2026-12-26T16:00:00Z", "agent": "G1", "action": "unverified"}) + "\n"
                + json.dumps({"time": "2026-12-26T16:30:00Z", "agent": "G2", "action": "observe", "active": 6, "activeProgressing": 6, "needsApprovalRemaining": 0}) + "\n"
            )
            receipts = cs.read_receipts(rp)
        self.assertEqual(receipts["G1"]["action"], "observe")
        receipts["G3"] = dict(time=now.isoformat(), action="unverified", err="ETIMEDOUT")
        alerts = cs.receipt_alerts(receipts, now)
        self.assertIn("G2:stale_receipt(90m)", alerts)
        self.assertFalse(any(a.startswith("G1:") for a in alerts))
        snap = cs.build_snapshot(now=now, tailscale_ok=True, launchd={"dot_door": "ok"}, approved_until="2026-12-26T22:00:00Z", receipts=receipts, seats={"G1": "IDLE", "G2": "HEALTHY", "G3": "IDLE"}, alerts=alerts)
        self.assertEqual(snap["seats"]["G3"]["s"], "UNVERIFIED")
        self.assertEqual((snap["seats"]["G1"]["s"], snap["seats"]["G2"]["s"], snap["util"]), ("HEALTHY", "UNVERIFIED", "G1:4,G2:?,G3:?"))

    def test_sync_orch_telemetry_preserves_concurrent_coordinator_edit(self) -> None:
        import os
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            p0, p1 = root / "p0.json", root / "p1.json"
            old_ts, new_ts = "2026-12-26T16:00:00Z", "2026-12-26T18:02:00Z"
            old_m, new_m = 1798300000.0, 1798307200.0
            for p, extra in ((p0, {"decision": "old"}), (p1, {"note": "old"})):
                p.write_text(json.dumps({"updated_at": old_ts, **extra}), encoding="utf-8")
                os.utime(p, (old_m, old_m))
            injected = set()
            def inject_once(path: Path) -> None:
                if path.name not in injected:
                    injected.add(path.name)
                    path.write_text(json.dumps({"updated_at": new_ts, "decision": "keep-coord", "note": "keep-p1"}), encoding="utf-8")
                    os.utime(path, (new_m, new_m))
            snap = {"updated_at": "2026-12-26T18:05:00Z", "util": "G1:4", "alerts": [], "seats": {"G1": {"s": "HEALTHY"}}}
            cs.sync_orch_telemetry(root, snap, _before_replace=inject_once)
            got0, got1 = json.loads(p0.read_text()), json.loads(p1.read_text())
            self.assertEqual((got0["updated_at"], got0["decision"], got0["cloud_sat_synced_at"]), (new_ts, "keep-coord", "2026-12-26T18:05:00Z"))
            self.assertEqual((got1["updated_at"], got1["note"], got1["cloud_synced_at"]), (new_ts, "keep-p1", "2026-12-26T18:05:00Z"))
            self.assertAlmostEqual(p0.stat().st_mtime, new_m, places=1)
            self.assertAlmostEqual(p1.stat().st_mtime, new_m, places=1)
            seq = [0]
            def always_race(path: Path) -> None:
                if path.name == "p0.json":
                    seq[0] += 1
                    path.write_text(json.dumps({"updated_at": new_ts, "decision": f"race-{seq[0]}"}), encoding="utf-8")
            cs.sync_orch_telemetry(root, snap, _before_replace=always_race, max_retries=2)
            self.assertEqual(json.loads(p0.read_text())["decision"], f"race-{seq[0]}")


class TailscaleProbeTests(unittest.TestCase):
    def _snapshot(self, runner):
        with tempfile.TemporaryDirectory() as d:
            orch, gem = _state_dirs(Path(d))
            snap, _, _ = cs.run_once(orch_dir=orch, gemini_dir=gem, run_helpers=False,
                                     now=datetime(2026, 12, 25, 2, 0, tzinfo=timezone.utc), runner=runner)
            return snap

    def test_watchdog_sample_expires(self):
        with tempfile.TemporaryDirectory() as d:
            path, runner = Path(d) / "watchdog.json", FakeRunner()
            now = datetime(2026, 12, 27, 2, 0, tzinfo=timezone.utc)
            for status, alerts in [("ok", []), ("degraded", ["tailscale_self_offline"])]:
                path.write_text(json.dumps(dict(checked_at=now.isoformat(), checks=dict(tailscale=status), alerts=alerts)))
                self.assertEqual(cs.cloud_tailscale(path, now, runner), (alerts, status))
            self.assertFalse(runner.calls)
            self.assertEqual(cs.cloud_tailscale(path, now.replace(minute=11), runner), ([], "ok"))
            self.assertTrue(runner.calls)

    def test_transient_and_persistent_timeouts(self):
        for persistent in (False, True):
            timeouts = []
            def runner(cmd, **kwargs):
                if cmd[:2] == ["tailscale", "status"]:
                    timeouts.append(kwargs["timeout"])
                    if persistent or len(timeouts) == 1:
                        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
                return FakeRunner()(cmd, **kwargs)
            snap = self._snapshot(runner)
            self.assertEqual(timeouts, [15, 25])
            self.assertEqual(snap["tailscale_ok"], not persistent)
            self.assertEqual("tailscale_unavailable" in snap["alerts"], persistent)

    def test_health_warning_preserves_specific_watchdog_alert(self) -> None:
        warn_json = json.dumps(
            {"BackendState": "Running", "Self": {"Online": True}, "Health": ["DERP unreachable"]}
        )

        def runner(cmd, **kwargs):
            if cmd[:2] == ["tailscale", "status"]:
                return _proc(warn_json)
            return FakeRunner()(cmd, **kwargs)

        snap = self._snapshot(runner)

        self.assertFalse(snap["tailscale_ok"])
        self.assertIn("tailscale_health_warnings", snap["alerts"])
        self.assertNotIn("tailscale_unavailable", snap["alerts"])
