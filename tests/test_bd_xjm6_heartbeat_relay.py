"""Offline unittest coverage for Instinct 404 handling and relay ACK verification (bd-xjm6)."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import mairon_cloud_sat as cloud_sat  # noqa: E402


def _load_heartbeat():
    path = ROOT / ".claude/skills/mairon-babysit/heartbeat.py"
    spec = importlib.util.spec_from_file_location("mairon_babysit_heartbeat_xjm6", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


class _FakeRunner:
    def __init__(self, launchctl_out: str, returncode: int = 0):
        self.launchctl_out = launchctl_out
        self.returncode = returncode

    def __call__(self, args, **kwargs):
        return subprocess.CompletedProcess(args, self.returncode, stdout=self.launchctl_out, stderr="")


class TestCloudSatRelayAck(unittest.TestCase):
    """Replay relay ticks against scripts/mairon_cloud_sat.py:derive_seat_liveness."""

    def _run_derive(self, relay_text: str | None, *, age_seconds: int = 60):
        now = datetime(2026, 12, 26, 22, 0, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            audit_log = base / "audit.log"
            relay_log = base / "chat-relay.err.log"
            if relay_text is not None:
                relay_log.write_text(relay_text, encoding="utf-8")
                mtime = now.timestamp() - age_seconds
                os.utime(relay_log, (mtime, mtime))
            runner = _FakeRunner("83922\t0\torg.mairon.chat-relay\n")
            seats = {"Instinct": "UNVERIFIED"}
            return cloud_sat.derive_seat_liveness(audit_log, relay_log, seats, now, runner=runner)

    @unittest.expectedFailure
    def test_zero_match_relay_tick_must_not_promote_instinct(self):
        """BUG (mairon_cloud_sat.py:293): substring 'tick matched=' matches matched=0."""
        derived = self._run_derive("mairon_poll: tick matched=0 next=300\n")
        self.assertNotIn("Instinct", derived)

    def test_matching_relay_tick_promotes_instinct(self):
        derived = self._run_derive("mairon_poll: tick matched=1 next=300\n")
        self.assertEqual(derived, {"Instinct": "HEALTHY"})

    def test_stale_relay_log_keeps_instinct_unverified(self):
        derived = self._run_derive("mairon_poll: tick matched=1 next=300\n", age_seconds=20 * 60)
        self.assertNotIn("Instinct", derived)

    def test_missing_relay_log_keeps_instinct_unverified(self):
        derived = self._run_derive(None)
        self.assertNotIn("Instinct", derived)


class TestHeartbeatInstinct404(unittest.TestCase):
    """Replay missing-message / 404 responses against heartbeat.py:instinct."""

    def test_status_mode_without_request_file_is_unverified(self):
        hb = _load_heartbeat()
        hb.STATUS = True
        with tempfile.TemporaryDirectory() as td:
            req_path = Path(td) / "MB-20261226T22-Instinct.request"
            result = hb.instinct("MB-20261226T22-Instinct", req_path)
        self.assertTrue(result.startswith("UNVERIFIED"))

    def test_empty_stdout_404_raises_runtime_error(self):
        hb = _load_heartbeat()
        hb.STATUS = True
        ident = str(uuid.uuid4())
        with tempfile.TemporaryDirectory() as td:
            req_path = Path(td) / "MB-20261226T22-Instinct.request"
            req_path.write_text(ident, encoding="utf-8")
            proc = subprocess.CompletedProcess(
                ["python3", "chat.py", "status", ident],
                returncode=1,
                stdout="",
                stderr="404 message not found",
            )
            with patch.object(hb.subprocess, "run", return_value=proc):
                with self.assertRaisesRegex(RuntimeError, "transport exit 1"):
                    hb.instinct("MB-20261226T22-Instinct", req_path)

    @unittest.expectedFailure
    def test_nonzero_status_with_404_json_body_must_stay_unverified(self):
        """BUG (heartbeat.py:26,128): non-empty stdout suppresses rc!=0 and rc is discarded."""
        hb = _load_heartbeat()
        hb.STATUS = True
        ident = str(uuid.uuid4())
        body = json.dumps({"error": "message not found", "status": 404})
        with tempfile.TemporaryDirectory() as td:
            req_path = Path(td) / "MB-20261226T22-Instinct.request"
            req_path.write_text(ident, encoding="utf-8")
            proc = subprocess.CompletedProcess(
                ["python3", "chat.py", "status", ident],
                returncode=1,
                stdout=body,
                stderr="",
            )
            with patch.object(hb.subprocess, "run", return_value=proc):
                result = hb.instinct("MB-20261226T22-Instinct", req_path)
        self.assertTrue(result.startswith("UNVERIFIED"), f"expected UNVERIFIED, got: {result!r}")

    @unittest.expectedFailure
    def test_mismatched_ack_id_must_stay_unverified(self):
        """BUG (heartbeat.py:128-129): reply is returned without checking matching id/state/ACK."""
        hb = _load_heartbeat()
        hb.STATUS = True
        ident = str(uuid.uuid4())
        other_id = str(uuid.uuid4())
        body = json.dumps({"id": other_id, "state": "pending"})
        with tempfile.TemporaryDirectory() as td:
            req_path = Path(td) / "MB-20261226T22-Instinct.request"
            req_path.write_text(ident, encoding="utf-8")
            proc = subprocess.CompletedProcess(
                ["python3", "chat.py", "status", ident],
                returncode=0,
                stdout=body,
                stderr="",
            )
            with patch.object(hb.subprocess, "run", return_value=proc):
                result = hb.instinct("MB-20261226T22-Instinct", req_path)
        self.assertTrue(result.startswith("UNVERIFIED"), f"expected UNVERIFIED, got: {result!r}")

    def test_matching_ack_returns_cleaned_reply(self):
        hb = _load_heartbeat()
        hb.STATUS = True
        ident = str(uuid.uuid4())
        tag = "MB-20261226T22-Instinct"
        body = json.dumps({"id": ident, "state": "replied", "reply": f"{tag} REMOTE_EXIT=0"})
        with tempfile.TemporaryDirectory() as td:
            req_path = Path(td) / "MB-20261226T22-Instinct.request"
            req_path.write_text(ident, encoding="utf-8")
            proc = subprocess.CompletedProcess(
                ["python3", "chat.py", "status", ident],
                returncode=0,
                stdout=body,
                stderr="",
            )
            with patch.object(hb.subprocess, "run", return_value=proc):
                result = hb.instinct(tag, req_path)
        self.assertIn(ident, result)
        self.assertIn(tag, result)
        self.assertIn("replied", result)


if __name__ == "__main__":
    unittest.main()
