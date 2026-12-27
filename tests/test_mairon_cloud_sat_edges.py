#!/usr/bin/env python3
"""Offline edge-case unit tests for scripts/mairon_cloud_sat.py."""
from __future__ import annotations

import hashlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import mairon_cloud_sat as cloud_sat  # noqa: E402

NOW = datetime(2026, 12, 27, 19, 0, 0, tzinfo=timezone.utc)


def _proc(stdout: str = "", returncode: int = 0) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr="")


class CloudSatEdgeTests(unittest.TestCase):
    def test_parse_iso_utc_and_as_int_edges(self) -> None:
        self.assertIsNone(cloud_sat.parse_iso_utc(None))
        self.assertIsNone(cloud_sat.parse_iso_utc(123))
        self.assertIsNone(cloud_sat.parse_iso_utc("   "))
        self.assertIsNone(cloud_sat.parse_iso_utc("not-a-date"))

        self.assertEqual(cloud_sat.parse_iso_utc("2026-12-27T19:00:00Z"), NOW)
        self.assertEqual(cloud_sat.parse_iso_utc("2026-12-27T19:00:00"), NOW)
        self.assertEqual(cloud_sat.parse_iso_utc("2026-12-27T11:00:00-08:00"), NOW)

        self.assertIsNone(cloud_sat._as_int(True))
        self.assertIsNone(cloud_sat._as_int(False))
        self.assertIsNone(cloud_sat._as_int(1.0))
        self.assertIsNone(cloud_sat._as_int("1"))
        self.assertIsNone(cloud_sat._as_int(None))
        self.assertEqual(cloud_sat._as_int(0), 0)
        self.assertEqual(cloud_sat._as_int(4), 4)

    def test_read_approved_until_rejects_malformed_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.json"
            self.assertIsNone(cloud_sat.read_approved_until(cfg))
            for raw in ("{bad json", "[]", '{"approved_until": ""}', '{"approved_until": 123}'):
                cfg.write_text(raw, encoding="utf-8")
                with self.subTest(raw=raw):
                    self.assertIsNone(cloud_sat.read_approved_until(cfg))

    def test_read_receipts_filters_invalid_and_keeps_latest_timestamp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "receipts.jsonl"
            self.assertEqual(cloud_sat.read_receipts(path), {})
            lines = [
                "",
                "{not-json",
                json.dumps(["not", "a", "dict"]),
                json.dumps({"agent": "G9", "time": "2026-12-27T19:00:00Z"}),
                json.dumps({"agent": "G1", "time": "invalid"}),
                json.dumps({"agent": "G1", "time": "2026-12-27T18:50:00Z", "action": "newer"}),
                json.dumps({"agent": "G1", "time": "2026-12-27T18:40:00Z", "action": "older"}),
                json.dumps({"agent": "G2", "time": "2026-12-27T18:50:00Z", "seq": 1}),
                json.dumps({"agent": "G2", "time": "2026-12-27T18:50:00Z", "seq": 2}),
            ]
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            got = cloud_sat.read_receipts(path)
            self.assertEqual(set(got.keys()), {"G1", "G2"})
            self.assertEqual(got["G1"]["action"], "newer")
            self.assertEqual(got["G2"]["seq"], 2)

    def test_read_seats_ignores_invalid_shapes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "seats.json"
            self.assertEqual(cloud_sat.read_seats(path), {})
            for raw in ("{bad", "[]", '{"seats": []}'):
                path.write_text(raw, encoding="utf-8")
                with self.subTest(raw=raw):
                    self.assertEqual(cloud_sat.read_seats(path), {})

            path.write_text(
                json.dumps(
                    {
                        "seats": {
                            "G1": {"state": "HEALTHY"},
                            "G2": {"state": ""},
                            "G3": {"state": 99},
                            "G4": "HEALTHY",
                        }
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(cloud_sat.read_seats(path), {"G1": "HEALTHY"})

    def test_check_launchd_status_mapping_and_errors(self) -> None:
        expected_unavailable = {short: "unavailable" for _, short in cloud_sat.LAUNCHD_LABELS}
        expected_error = {short: "error" for _, short in cloud_sat.LAUNCHD_LABELS}

        def raise_timeout(*_args, **_kwargs):
            raise subprocess.TimeoutExpired(cmd="launchctl", timeout=10)

        self.assertEqual(cloud_sat.check_launchd(runner=raise_timeout), expected_unavailable)
        self.assertEqual(cloud_sat.check_launchd(runner=lambda *a, **kw: _proc("", 1)), expected_error)

        stdout = "\n".join(
            [
                "malformed-line-no-tabs",
                "-\t0\tcom.jleechanorg.dot-door",
                "-\t78\torg.jleechan.gemini-activity",
                "4242\t1\tother.service",
            ]
        )
        got = cloud_sat.check_launchd(runner=lambda *a, **kw: _proc(stdout, 0))
        self.assertEqual(
            got,
            {
                "dot_door": "ok",
                "gemini_activity": "exit_nonzero",
                "pr_stage5_scanner": "missing",
            },
        )

    def test_dot_door_last_ok_tail_seek_and_stale_alerts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            audit = Path(tmp) / "audit.log"
            self.assertEqual(cloud_sat.dot_door_last_ok(audit, ("dot",)), {})
            self.assertEqual(cloud_sat.dot_door_stale_alerts(audit, NOW, keys=("dot",)), [])

            old_ts = (NOW - timedelta(hours=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
            fresh_ts = (NOW - timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
            # Prefix > 512 KiB so early auth=ok record is outside the tail window.
            early = json.dumps({"key": "olddot", "auth": "ok", "ts": fresh_ts}) + "\n"
            padding = ("x" * 1024 + "\n") * 520
            tail = "\n".join(
                [
                    '{"key":"dot","auth":"ok","ts":bad',
                    json.dumps({"key": "dot", "auth": "denied", "ts": fresh_ts}),
                    json.dumps({"key": "dot", "auth": "ok", "ts": old_ts}),
                    json.dumps({"key": "jlc-mini", "auth": "ok", "ts": fresh_ts}),
                ]
            ) + "\n"
            audit.write_text(early + padding + tail, encoding="utf-8")

            last_ok = cloud_sat.dot_door_last_ok(audit, ("olddot", "dot", "jlc-mini"))
            self.assertNotIn("olddot", last_ok)
            self.assertEqual(last_ok["dot"], NOW - timedelta(hours=10))
            self.assertEqual(last_ok["jlc-mini"], NOW - timedelta(minutes=30))

            alerts = cloud_sat.dot_door_stale_alerts(
                audit, NOW, keys=("olddot", "dot", "jlc-mini"), max_age_hours=6
            )
            self.assertEqual(alerts, ["dot_door_stale:olddot(none)", "dot_door_stale:dot(10h)"])

    def test_latest_instinct_route_error_respects_newer_verified_slot(self) -> None:
        self.assertIsNone(cloud_sat.latest_instinct_route_error(None))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertIsNone(cloud_sat.latest_instinct_route_error(root / "missing"))
            (root / "not-a-slot").mkdir()
            (root / "20261227T10").mkdir()
            (root / "20261227T11").mkdir()
            (root / "20261227T12").mkdir()

            mapping = {
                "20261227T12": "verified",
                "20261227T11": "instinct_route_timeout",
                "20261227T10": "other_err",
            }
            with patch.object(cloud_sat, "_slot_instinct_route", side_effect=lambda p: mapping[p.name]):
                self.assertIsNone(cloud_sat.latest_instinct_route_error(root))

            mapping["20261227T12"] = None
            with patch.object(cloud_sat, "_slot_instinct_route", side_effect=lambda p: mapping[p.name]):
                self.assertEqual(cloud_sat.latest_instinct_route_error(root), "instinct_route_timeout")

    def test_handle_requests_scan_recheck_and_invalid_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            orch = Path(tmp)
            req_dir = orch / cloud_sat.REQUESTS_DIRNAME
            self.assertEqual(cloud_sat.count_pending_requests(orch), 0)
            self.assertEqual(cloud_sat.handle_requests(orch, now=NOW, receipts={}), [])

            req_dir.mkdir(parents=True)
            (req_dir / ".hidden.json").write_text('{"ask": "scan"}', encoding="utf-8")
            (req_dir / "note.txt").write_text("ignore", encoding="utf-8")
            (req_dir / "01_bad.json").write_text("{bad", encoding="utf-8")
            (req_dir / "02_list.json").write_text("[]", encoding="utf-8")
            (req_dir / "03_scan.json").write_text(json.dumps({"id": "r3", "ask": "scan"}), encoding="utf-8")
            (req_dir / "04_bad_seat.json").write_text(
                json.dumps({"id": "r4", "ask": "recheck", "seat": "G9"}), encoding="utf-8"
            )
            (req_dir / "05_stale.json").write_text(
                json.dumps({"id": "r5", "ask": "recheck", "seat": "G1"}), encoding="utf-8"
            )

            self.assertEqual(cloud_sat.count_pending_requests(orch), 5)
            stale_receipts = {"G1": {"time": (NOW - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ")}}
            results = cloud_sat.handle_requests(orch, now=NOW, receipts=stale_receipts)

            by_id = {r["id"]: r for r in results}
            self.assertEqual(by_id["r3"]["status"], "done")
            self.assertEqual(by_id["r3"]["reason"], "pass_is_the_scan")
            self.assertEqual(by_id["r4"]["status"], "rejected")
            self.assertEqual(by_id["r4"]["reason"], "seat_not_recheckable")
            self.assertEqual(by_id["r5"]["status"], "done")
            self.assertEqual(by_id["r5"]["reason"], "recheck_dispatched")

            handled = req_dir / cloud_sat.HANDLED_DIRNAME
            self.assertTrue((handled / "03_scan.result.json").is_file())
            self.assertTrue((handled / "03_scan.json").is_file())
            self.assertFalse((req_dir / "03_scan.json").exists())

    def test_fingerprint_and_load_previous_alerts(self) -> None:
        fp1 = cloud_sat.fingerprint(["b", "a", "a"])
        fp2 = cloud_sat.fingerprint(["a", "b"])
        self.assertEqual(fp1, fp2)
        expected = hashlib.sha256(b'["a","b"]').hexdigest()
        self.assertEqual(fp1, expected)

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cloud.json"
            self.assertEqual(cloud_sat.load_previous_alerts(path), [])
            path.write_text("{bad", encoding="utf-8")
            self.assertEqual(cloud_sat.load_previous_alerts(path), [])
            path.write_text(json.dumps({"alerts": "nope"}), encoding="utf-8")
            self.assertEqual(cloud_sat.load_previous_alerts(path), [])
            path.write_text(json.dumps({"alerts": ["ok", 123, "warn"]}), encoding="utf-8")
            self.assertEqual(cloud_sat.load_previous_alerts(path), ["ok", "warn"])

    def test_notify_cmux_and_main_dry_run(self) -> None:
        self.assertEqual(cloud_sat.notify_cmux("hi", runner=lambda *a, **kw: _proc("", 0)), 0)
        self.assertEqual(cloud_sat.notify_cmux("hi", runner=lambda *a, **kw: _proc("", 2)), 1)

        def raise_oserror(*_args, **_kwargs):
            raise OSError("cmux missing")

        self.assertEqual(cloud_sat.notify_cmux("hi", runner=raise_oserror), 1)

        with tempfile.TemporaryDirectory() as tmp:
            orch = Path(tmp) / "orch"
            gemini = Path(tmp) / "gemini"
            orch.mkdir()
            gemini.mkdir()
            buf = io.StringIO()
            with (
                patch.object(cloud_sat, "_watchdog_check_tailscale", return_value=([], "ok")),
                patch.object(
                    cloud_sat,
                    "check_launchd",
                    return_value={"dot_door": "ok", "gemini_activity": "ok", "pr_stage5_scanner": "ok"},
                ),
                patch.object(cloud_sat, "derive_seat_liveness", return_value={}),
                patch.object(cloud_sat, "dot_door_stale_alerts", return_value=[]),
                redirect_stdout(buf),
            ):
                code = cloud_sat.main(
                    ["--dry-run", "--skip-helpers", "--orch-dir", str(orch), "--gemini-dir", str(gemini)]
                )
            self.assertEqual(code, 1)  # G1/G2/G3 have no receipts
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload["role"], "cloud-sat-orch")
            self.assertFalse((orch / "cloud.json").exists())
            self.assertFalse((orch / cloud_sat.DEFAULT_STATUS_PATH).exists())


if __name__ == "__main__":
    unittest.main()
