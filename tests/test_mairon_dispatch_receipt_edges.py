"""Edge-case offline unit tests for scripts/mairon_dispatch_receipt.py."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import mairon_dispatch_receipt as dr  # noqa: E402


class MaironDispatchReceiptEdgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.dispatches_dir = self.root / "dispatches"
        self.dispatches_dir.mkdir()
        self.seats_path = self.root / "seats.json"
        self.now = datetime(2026, 12, 24, 19, 30, 0, tzinfo=timezone.utc)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_safe_filename_part_sanitizes_and_falls_back(self) -> None:
        self.assertEqual(dr._safe_filename_part("  seat/foo bar:1  "), "seat_foo_bar_1")
        self.assertEqual(dr._safe_filename_part("G1.ok_2-3"), "G1.ok_2-3")
        self.assertEqual(dr._safe_filename_part("   "), "seat")
        self.assertEqual(dr._safe_filename_part("///"), "_")

    def test_iter_dispatches_skips_missing_dir_dotfiles_corrupt_and_non_dict(self) -> None:
        missing = self.root / "does-not-exist"
        self.assertEqual(dr._iter_dispatches(missing), [])

        (self.dispatches_dir / ".hidden.json").write_text(
            json.dumps({"seat": "G1"}), encoding="utf-8"
        )
        (self.dispatches_dir / "bad.json").write_text("{not-json", encoding="utf-8")
        (self.dispatches_dir / "list.json").write_text("[1, 2, 3]", encoding="utf-8")
        (self.dispatches_dir / "b.json").write_text(
            json.dumps({"seat": "B"}), encoding="utf-8"
        )
        (self.dispatches_dir / "a.json").write_text(
            json.dumps({"seat": "A"}), encoding="utf-8"
        )

        items = dr._iter_dispatches(self.dispatches_dir)
        self.assertEqual([p.name for p, _ in items], ["a.json", "b.json"])
        self.assertEqual([d["seat"] for _, d in items], ["A", "B"])

    def test_write_collision_appends_numeric_suffixes(self) -> None:
        p0 = dr.write_dispatch_receipt(
            seat="G1",
            task="First",
            expected_artifact="commit:1",
            deadline="2026-12-24T22:00:00Z",
            seat_class="gemini",
            dispatches_dir=self.dispatches_dir,
            now=self.now,
        )
        p1 = dr.write_dispatch_receipt(
            seat="G1",
            task="Second",
            expected_artifact="commit:2",
            deadline="2026-12-24T22:00:00Z",
            seat_class="gemini",
            dispatches_dir=self.dispatches_dir,
            now=self.now,
        )
        p2 = dr.write_dispatch_receipt(
            seat="G1",
            task="Third",
            expected_artifact="commit:3",
            deadline="2026-12-24T22:00:00Z",
            seat_class="gemini",
            dispatches_dir=self.dispatches_dir,
            now=self.now,
        )
        self.assertEqual(p0.name, "G1-20261224T193000Z.json")
        self.assertEqual(p1.name, "G1-20261224T193000Z-1.json")
        self.assertEqual(p2.name, "G1-20261224T193000Z-2.json")

    def test_write_rejects_invalid_timestamps_and_unsupported_class(self) -> None:
        base = dict(
            seat="G1",
            task="Validate",
            expected_artifact="commit:x",
            deadline="2026-12-24T22:00:00Z",
            dispatches_dir=self.dispatches_dir,
            now=self.now,
        )
        for bad_kw in (
            {"now": "not-a-timestamp"},
            {"deadline": "2026-13-99"},
            {"window_end": "invalid"},
            {"seat_class": "unknown-class"},
        ):
            kwargs = dict(base, **bad_kw)
            with self.assertRaises(ValueError, msg=f"expected ValueError for {bad_kw}"):
                dr.write_dispatch_receipt(**kwargs)

    def test_write_strips_fields_and_normalizes_blank_backlog_id(self) -> None:
        p = dr.write_dispatch_receipt(
            seat="  G1  ",
            task="  Clean up  ",
            expected_artifact="  pr:mairon#99  ",
            deadline="2026-12-24T22:00:00Z",
            backlog_id="   ",
            seat_class="gemini",
            dispatches_dir=self.dispatches_dir,
            now=self.now,
        )
        data = json.loads(p.read_text(encoding="utf-8"))
        self.assertEqual(data["seat"], "G1")
        self.assertEqual(data["task"], "Clean up")
        self.assertEqual(data["expected_artifact"], "pr:mairon#99")
        self.assertIsNone(data["backlog_id"])

    def test_write_duplicate_check_boundaries_and_completed_or_malformed_existing(self) -> None:
        # Completed via boolean flag -> does not block re-dispatch.
        (self.dispatches_dir / "done_bool.json").write_text(
            json.dumps(
                {
                    "seat": "jlc-wa",
                    "backlog_id": "bd-done",
                    "completed": True,
                    "deadline": "2026-12-24T22:00:00Z",
                }
            ),
            encoding="utf-8",
        )
        # Closed status -> does not block re-dispatch.
        (self.dispatches_dir / "done_status.json").write_text(
            json.dumps(
                {
                    "seat": "jlc-wa",
                    "backlog_id": "bd-closed",
                    "status": "Closed",
                    "deadline": "2026-12-24T22:00:00Z",
                }
            ),
            encoding="utf-8",
        )
        # Unparseable deadline -> does not block re-dispatch.
        (self.dispatches_dir / "bad_deadline.json").write_text(
            json.dumps(
                {
                    "seat": "jlc-wa",
                    "backlog_id": "bd-bad-dl",
                    "deadline": "not-a-date",
                }
            ),
            encoding="utf-8",
        )
        for bid in ("bd-done", "bd-closed", "bd-bad-dl"):
            p = dr.write_dispatch_receipt(
                seat="jlc-mini",
                task=f"Redispatch {bid}",
                expected_artifact=f"commit:{bid}",
                deadline="2026-12-24T22:00:00Z",
                backlog_id=bid,
                seat_class="dot",
                dispatches_dir=self.dispatches_dir,
                now=self.now,
            )
            self.assertTrue(p.is_file())

        # Exact deadline boundary (now == existing_deadline) is still open.
        (self.dispatches_dir / "exact.json").write_text(
            json.dumps(
                {
                    "seat": "jlc-wa",
                    "backlog_id": "bd-exact",
                    "deadline": self.now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                }
            ),
            encoding="utf-8",
        )
        with self.assertRaises(ValueError):
            dr.write_dispatch_receipt(
                seat="jlc-mini",
                task="Exact boundary duplicate",
                expected_artifact="commit:dup",
                deadline="2026-12-24T22:00:00Z",
                backlog_id="bd-exact",
                seat_class="dot",
                dispatches_dir=self.dispatches_dir,
                now=self.now,
            )

    def test_list_overdue_invalid_now_raises(self) -> None:
        with self.assertRaises(ValueError):
            dr.list_overdue_dispatches(
                dispatches_dir=self.dispatches_dir,
                seats_path=self.seats_path,
                now="not-a-timestamp",
            )

    def test_list_overdue_timeout_boundary_and_corrupt_seats(self) -> None:
        # Exactly 90m elapsed for dot (timeout 90m) -> NOT overdue.
        dr.write_dispatch_receipt(
            seat="dot-exact",
            task="At boundary",
            expected_artifact="commit:1",
            deadline="2026-12-24T22:00:00Z",
            seat_class="dot",
            dispatches_dir=self.dispatches_dir,
            now=self.now - timedelta(minutes=90),
        )
        # 90.1m elapsed for dot -> OVERDUE.
        dr.write_dispatch_receipt(
            seat="dot-over",
            task="Past boundary",
            expected_artifact="commit:2",
            deadline="2026-12-24T22:00:00Z",
            seat_class="dot",
            dispatches_dir=self.dispatches_dir,
            now=self.now - timedelta(minutes=90, seconds=6),
        )
        # Unknown class falls back to 90m default timeout.
        (self.dispatches_dir / "unknown_cls.json").write_text(
            json.dumps(
                {
                    "seat": "mystery-seat",
                    "task": "Unknown class",
                    "expected_artifact": "commit:3",
                    "dispatched_at": (self.now - timedelta(minutes=95)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "deadline": "2026-12-24T22:00:00Z",
                    "class": "experimental",
                }
            ),
            encoding="utf-8",
        )
        # Invalid dispatched_at and missing seat are skipped.
        (self.dispatches_dir / "no_seat.json").write_text(
            json.dumps({"seat": "  ", "dispatched_at": "2026-12-24T15:00:00Z"}),
            encoding="utf-8",
        )
        (self.dispatches_dir / "bad_disp.json").write_text(
            json.dumps({"seat": "ghost", "dispatched_at": "bad-ts"}),
            encoding="utf-8",
        )
        # Completed receipt is skipped even if very old.
        (self.dispatches_dir / "completed_old.json").write_text(
            json.dumps(
                {
                    "seat": "done-seat",
                    "dispatched_at": "2026-12-24T10:00:00Z",
                    "completed": True,
                }
            ),
            encoding="utf-8",
        )
        # Corrupt seats.json should be tolerated.
        self.seats_path.write_text("{corrupt", encoding="utf-8")

        overdue = dr.list_overdue_dispatches(
            dispatches_dir=self.dispatches_dir,
            seats_path=self.seats_path,
            now=self.now,
        )
        by_seat = {item["seat"]: item for item in overdue}
        self.assertEqual(set(by_seat), {"dot-over", "mystery-seat"})
        self.assertEqual(by_seat["mystery-seat"]["timeout_min"], 90)
        self.assertEqual(by_seat["dot-over"]["elapsed_min"], 90.1)

    def test_list_overdue_artifact_age_bool_non_finite_and_exact_bounds(self) -> None:
        seats = {
            "seat-bool": {"last_artifact": {"kind": "pr", "ref": "1", "age_min": True}},
            "seat-inf": {"last_artifact": {"kind": "pr", "ref": "2", "age_min": float("inf")}},
            "seat-nan": {"last_artifact": {"kind": "pr", "ref": "3", "age_min": float("nan")}},
            "seat-zero": {"last_artifact": {"kind": "pr", "ref": "4", "age_min": 0}},
            "seat-edge": {"last_artifact": {"kind": "pr", "ref": "5", "age_min": 100.0}},
        }
        for seat in seats:
            dr.write_dispatch_receipt(
                seat=seat,
                task=f"Task {seat}",
                expected_artifact=f"pr:{seat}",
                deadline="2026-12-24T22:00:00Z",
                seat_class="dot",
                dispatches_dir=self.dispatches_dir,
                now=self.now - timedelta(minutes=100),
            )
        # Write seats.json manually because stdlib json.dumps accepts NaN/Infinity by default.
        self.seats_path.write_text(
            json.dumps({"updated_at": self.now.strftime("%Y-%m-%dT%H:%M:%SZ"), "seats": seats}),
            encoding="utf-8",
        )

        overdue = dr.list_overdue_dispatches(
            dispatches_dir=self.dispatches_dir,
            seats_path=self.seats_path,
            now=self.now,
        )
        self.assertEqual({item["seat"] for item in overdue}, {"seat-bool", "seat-inf", "seat-nan"})

    def test_cli_list_overdue_json_and_write_error_exit_code(self) -> None:
        dr.write_dispatch_receipt(
            seat="dot-cli",
            task="CLI JSON test",
            expected_artifact="commit:cli",
            deadline="2026-12-24T22:00:00Z",
            backlog_id="bd-cli",
            seat_class="dot",
            dispatches_dir=self.dispatches_dir,
            now=self.now - timedelta(minutes=120),
        )

        out_buf = io.StringIO()
        with redirect_stdout(out_buf):
            rc = dr.main(
                [
                    "list-overdue",
                    "--dispatches-dir",
                    str(self.dispatches_dir),
                    "--seats-path",
                    str(self.seats_path),
                    "--now",
                    self.now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "--json",
                ]
            )
        self.assertEqual(rc, 0)
        parsed = json.loads(out_buf.getvalue())
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["seat"], "dot-cli")
        self.assertEqual(parsed[0]["backlog_id"], "bd-cli")
        self.assertEqual(parsed[0]["elapsed_min"], 120.0)

        err_buf = io.StringIO()
        with redirect_stderr(err_buf):
            rc_err = dr.main(
                [
                    "write",
                    "--seat",
                    "dot-cli",
                    "--task",
                    "Duplicate via CLI",
                    "--expected-artifact",
                    "commit:dup",
                    "--deadline",
                    "2026-12-24T22:00:00Z",
                    "--backlog-id",
                    "bd-cli",
                    "--dispatches-dir",
                    str(self.dispatches_dir),
                    "--now",
                    self.now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                ]
            )
        self.assertEqual(rc_err, 1)
        self.assertTrue(err_buf.getvalue().startswith("ERROR: "))


if __name__ == "__main__":
    unittest.main()
