"""Unit tests for scripts/mairon_dispatch_receipt.py."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from unittest.mock import patch
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import mairon_dispatch_receipt as dr  # noqa: E402


class MaironDispatchReceiptTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.dispatches_dir = self.root / "dispatches"
        self.dispatches_dir.mkdir()
        self.seats_path = self.root / "seats.json"
        self.now = datetime(2026, 12, 24, 19, 30, 0, tzinfo=timezone.utc)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_write_creates_expected_receipt_and_enforces_window_end(self) -> None:
        out_buf = io.StringIO()
        with redirect_stdout(out_buf):
            rc = dr.main([
                "write", "--seat", "G1", "--task", "Drive wa#13040",
                "--expected-artifact", "pr:wa#13040", "--deadline", "2026-12-24T22:30:00Z",
                "--backlog-id", "orch-101", "--class", "gemini",
                "--dispatches-dir", str(self.dispatches_dir), "--now", "2026-12-24T19:30:00Z",
            ])
        self.assertEqual(rc, 0)
        written_path = Path(out_buf.getvalue().strip())
        self.assertTrue(written_path.is_file())
        self.assertEqual(written_path.name, "G1-20261224T193000Z.json")

        payload = json.loads(written_path.read_text(encoding="utf-8"))
        self.assertEqual(payload, {
            "seat": "G1", "task": "Drive wa#13040", "backlog_id": "orch-101",
            "expected_artifact": "pr:wa#13040", "dispatched_at": "2026-12-24T19:30:00Z",
            "deadline": "2026-12-24T22:30:00Z", "class": "gemini", "owner": "p1-orch",
        })

        # Deadline later than 2026-12-24T23:06:11Z must be refused
        err_buf = io.StringIO()
        with redirect_stderr(err_buf):
            rc_late = dr.main([
                "write", "--seat", "G2", "--task", "Too late",
                "--expected-artifact", "pr:wa#13041", "--deadline", "2026-12-24T23:06:12Z",
                "--dispatches-dir", str(self.dispatches_dir), "--now", "2026-12-24T19:30:00Z",
            ])
        self.assertEqual(rc_late, 1)
        self.assertIn("window end", err_buf.getvalue())

        # --window-end override allows later deadline
        out_buf2 = io.StringIO()
        with redirect_stdout(out_buf2):
            rc_override = dr.main([
                "write", "--seat", "G2", "--task", "Extended window",
                "--expected-artifact", "pr:wa#13041", "--deadline", "2026-12-25T01:00:00Z",
                "--window-end", "2026-12-25T02:00:00Z",
                "--dispatches-dir", str(self.dispatches_dir), "--now", "2026-12-24T19:30:00Z",
            ])
        self.assertEqual(rc_override, 0)

    def test_write_refuses_duplicate_open_backlog_id_but_allows_expired_or_completed(self) -> None:
        dr.write_dispatch_receipt(
            seat="jlc-wa",
            task="First",
            expected_artifact="commit:abc",
            deadline="2026-12-24T21:00:00Z",
            backlog_id="bd-dup",
            seat_class="dot",
            dispatches_dir=self.dispatches_dir,
            now=self.now,
        )

        # Open receipt exists -> refuse
        with self.assertRaises(ValueError):
            dr.write_dispatch_receipt(
                seat="jlc-mini",
                task="Duplicate",
                expected_artifact="commit:def",
                deadline="2026-12-24T22:00:00Z",
                backlog_id="bd-dup",
                seat_class="dot",
                dispatches_dir=self.dispatches_dir,
                now=self.now + timedelta(minutes=10),
            )

        # After deadline passes, same backlog_id is no longer open -> allowed
        dr.write_dispatch_receipt(
            seat="jlc-mini",
            task="Retry after deadline",
            expected_artifact="commit:def",
            deadline="2026-12-24T22:30:00Z",
            backlog_id="bd-dup",
            seat_class="dot",
            dispatches_dir=self.dispatches_dir,
            now=datetime(2026, 12, 24, 21, 5, 0, tzinfo=timezone.utc),
        )

    def test_concurrent_writers_preserve_attempts_and_reject_duplicates(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        start = Barrier(4, timeout=10)
        def write(key):
            start.wait()
            try:
                return dr.write_dispatch_receipt(
                    seat="TestDot", task=key, backlog_id=key, expected_artifact="review",
                    deadline="2026-12-24T22:00:00Z", dispatches_dir=self.dispatches_dir, now=self.now,
                    tracking=dict(expected="review", repo="org/repo", head="a"*40, finding_ref=None,
                                  check=int(self.now.timestamp() // 60)+10, hold=None))
            except ValueError as exc:
                self.assertIn("already has an open dispatch", str(exc))
                return None

        with ThreadPoolExecutor(max_workers=4) as pool:
            paths = list(filter(None, pool.map(write, ("one", "two", "dup", "dup"))))
        self.assertEqual((len(paths), len(set(paths))), (3, 3))
        work = [json.loads(p.read_text())["comparison"]["work"] for p in paths]
        self.assertCountEqual([w["id"] for w in work], ["one", "two", "dup"])
        self.assertEqual([w["attempt_id"] for w in work], [p.name for p in paths])

    def test_list_overdue_filters_by_class_timeout_and_seats_artifact(self) -> None:
        for seat, task, artifact, deadline, backlog, cls, age in (
            ("jlc-wa", "One-shot fix", "commit:fix1", 22, "bd-1", "dot", 95),
            ("jlc-mini", "One-shot with artifact", "pr:wa#13099", 22, "bd-2", "dot", 120),
            ("G1", "Long E2E", "pr:wa#13100", 23, "bd-3", "gemini", 120),
        ):
            dr.write_dispatch_receipt(
                seat=seat, task=task, expected_artifact=artifact, deadline=f"2026-12-24T{deadline}:00:00Z",
                backlog_id=backlog, seat_class=cls, dispatches_dir=self.dispatches_dir,
                now=self.now - timedelta(minutes=age),
            )

        self.seats_path.write_text(
            json.dumps(
                {
                    "updated_at": self.now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "seats": {
                        "jlc-wa": {"last_artifact": None},
                        "jlc-mini": {"last_artifact": {"kind": "pr", "ref": "wa#13099", "age_min": 20}},
                        "G1": {"last_artifact": None},
                    },
                }
            ),
            encoding="utf-8",
        )

        out_buf = io.StringIO()
        with redirect_stdout(out_buf):
            rc = dr.main([
                "list-overdue", "--dispatches-dir", str(self.dispatches_dir),
                "--seats-path", str(self.seats_path),
                "--now", self.now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            ])
        self.assertEqual(rc, 0)
        text = out_buf.getvalue()
        self.assertIn("OVERDUE jlc-wa [dot]", text)
        self.assertNotIn("jlc-mini", text)
        self.assertNotIn("G1", text)

    def test_list_overdue_rejects_stale_float_negative_and_missing_artifact_age(self) -> None:
        # All three dispatches are dot (90m timeout) dispatched 95m ago.
        for seat, backlog in (("jlc-float", "bd-f"), ("jlc-neg", "bd-n"), ("jlc-missing", "bd-m")):
            dr.write_dispatch_receipt(
                seat=seat,
                task=f"Task for {seat}",
                expected_artifact=f"commit:{backlog}",
                deadline="2026-12-24T22:00:00Z",
                backlog_id=backlog,
                seat_class="dot",
                dispatches_dir=self.dispatches_dir,
                now=self.now - timedelta(minutes=95),
            )

        self.seats_path.write_text(
            json.dumps(
                {
                    "updated_at": self.now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "seats": {
                        "jlc-float": {"last_artifact": {"kind": "commit", "ref": "abc", "age_min": 150.5}},
                        "jlc-neg": {"last_artifact": {"kind": "commit", "ref": "def", "age_min": -5}},
                        "jlc-missing": {"last_artifact": {"kind": "commit", "ref": "ghi"}},
                    },
                }
            ),
            encoding="utf-8",
        )

        overdue = dr.list_overdue_dispatches(
            dispatches_dir=self.dispatches_dir,
            seats_path=self.seats_path,
            now=self.now,
        )
        seats = {item["seat"] for item in overdue}
        self.assertEqual(seats, {"jlc-float", "jlc-neg", "jlc-missing"})

    def test_list_overdue_accepts_non_negative_float_artifact_age_within_window(self) -> None:
        dr.write_dispatch_receipt(
            seat="jlc-fresh-float",
            task="Fresh float artifact",
            expected_artifact="commit:fresh",
            deadline="2026-12-24T22:00:00Z",
            backlog_id="bd-ff",
            seat_class="dot",
            dispatches_dir=self.dispatches_dir,
            now=self.now - timedelta(minutes=95),
        )
        self.seats_path.write_text(
            json.dumps(
                {
                    "updated_at": self.now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "seats": {
                        "jlc-fresh-float": {"last_artifact": {"kind": "commit", "ref": "fresh", "age_min": 42.5}},
                    },
                }
            ),
            encoding="utf-8",
        )
        overdue = dr.list_overdue_dispatches(
            dispatches_dir=self.dispatches_dir,
            seats_path=self.seats_path,
            now=self.now,
        )
        self.assertEqual(overdue, [])

    def test_list_overdue_rejects_blank_or_non_string_artifact_kind_or_ref(self) -> None:
        cases = (
            ("jlc-blank-kind", "bd-bk", {"kind": "   ", "ref": "abc", "age_min": 10}),
            ("jlc-blank-ref", "bd-br", {"kind": "commit", "ref": "   ", "age_min": 10}),
            ("jlc-bool-kind", "bd-boolk", {"kind": True, "ref": "abc", "age_min": 10}),
            ("jlc-int-ref", "bd-intr", {"kind": "pr", "ref": 123, "age_min": 10}),
        )
        for seat, backlog, _ in cases:
            dr.write_dispatch_receipt(
                seat=seat,
                task=f"Task for {seat}",
                expected_artifact=f"commit:{backlog}",
                deadline="2026-12-24T22:00:00Z",
                backlog_id=backlog,
                seat_class="dot",
                dispatches_dir=self.dispatches_dir,
                now=self.now - timedelta(minutes=95),
            )
        self.seats_path.write_text(
            json.dumps(
                {
                    "updated_at": self.now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "seats": {seat: {"last_artifact": art} for seat, _, art in cases},
                }
            ),
            encoding="utf-8",
        )
        overdue = dr.list_overdue_dispatches(
            dispatches_dir=self.dispatches_dir,
            seats_path=self.seats_path,
            now=self.now,
        )
        self.assertEqual({item["seat"] for item in overdue}, {seat for seat, _, _ in cases})

    def test_write_rejects_blank_seat_task_or_expected_artifact(self) -> None:
        base = dict(
            seat="G1",
            task="Valid task",
            expected_artifact="pr:wa#1",
            deadline="2026-12-24T22:00:00Z",
            dispatches_dir=self.dispatches_dir,
            now=self.now,
        )
        for field in ("seat", "task", "expected_artifact"):
            kwargs = dict(base)
            kwargs[field] = "   "
            with self.assertRaises(ValueError, msg=f"expected ValueError for blank {field}"):
                dr.write_dispatch_receipt(**kwargs)

    def test_is_completed_rejects_blank_or_non_string_completed_at_and_non_string_status(self) -> None:
        self.assertFalse(dr._is_completed({"completed_at": "   "}))
        self.assertFalse(dr._is_completed({"completed_at": True}))
        self.assertFalse(dr._is_completed({"completed_at": 123}))
        self.assertFalse(dr._is_completed({"status": ["done"]}))
        self.assertTrue(dr._is_completed({"completed_at": "2026-12-24T20:00:00Z"}))
        self.assertTrue(dr._is_completed({"status": " DONE "}))

    def test_write_refuses_duplicate_with_blank_completed_at_or_padded_backlog_id(self) -> None:
        existing = self.dispatches_dir / "existing.json"
        existing.write_text(
            json.dumps(
                {
                    "seat": "jlc-wa",
                    "task": "Open with whitespace",
                    "backlog_id": "  bd-pad  ",
                    "expected_artifact": "commit:abc",
                    "dispatched_at": self.now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "deadline": "2026-12-24T22:00:00Z",
                    "completed_at": "   ",
                    "class": "dot",
                    "owner": "p1-orch",
                }
            ),
            encoding="utf-8",
        )
        with self.assertRaises(ValueError):
            dr.write_dispatch_receipt(
                seat="jlc-mini",
                task="Duplicate",
                expected_artifact="commit:def",
                deadline="2026-12-24T22:30:00Z",
                backlog_id="bd-pad",
                seat_class="dot",
                dispatches_dir=self.dispatches_dir,
                now=self.now + timedelta(minutes=5),
            )

    def test_list_overdue_skips_non_string_seat_and_falls_back_for_bad_class(self) -> None:
        dispatched_at = (self.now - timedelta(minutes=100)).strftime("%Y-%m-%dT%H:%M:%SZ")
        deadline = (self.now + timedelta(minutes=60)).strftime("%Y-%m-%dT%H:%M:%SZ")
        for fname, seat_val in (
            ("bad-int.json", 123),
            ("bad-bool.json", True),
            ("bad-list.json", ["jlc-wa"]),
            ("bad-blank.json", "   "),
        ):
            (self.dispatches_dir / fname).write_text(json.dumps({
                "seat": seat_val, "task": "Malformed seat", "expected_artifact": "commit:x",
                "dispatched_at": dispatched_at, "deadline": deadline, "class": "dot",
            }), encoding="utf-8")
        # Valid gemini seat (240m timeout) with malformed non-string/blank class
        # falls back to seat_class_for("G1") == "gemini" (not overdue at 100m);
        # valid dot seats fall back to "dot" (overdue at 100m).
        for fname, seat_val, cls_val in (
            ("cls-list-gemini.json", "G1", ["dot"]),
            ("cls-blank-dot.json", "jlc-wa", "   "),
            ("cls-int-dot.json", "jlc-mini", 42),
        ):
            (self.dispatches_dir / fname).write_text(json.dumps({
                "seat": seat_val, "task": "Malformed class", "expected_artifact": "commit:y",
                "dispatched_at": dispatched_at, "deadline": deadline, "class": cls_val,
            }), encoding="utf-8")

        overdue = dr.list_overdue_dispatches(
            dispatches_dir=self.dispatches_dir, seats_path=self.seats_path, now=self.now,
        )
        self.assertEqual(
            {item["seat"]: item["class"] for item in overdue},
            {"jlc-wa": "dot", "jlc-mini": "dot"},
        )

    def test_cli_list_overdue_invalid_now_returns_error(self) -> None:
        err_buf = io.StringIO()
        with redirect_stderr(err_buf):
            rc = dr.main(["list-overdue", "--dispatches-dir", str(self.dispatches_dir), "--seats-path", str(self.seats_path), "--now", "not-a-timestamp"])
        self.assertEqual(rc, 1)
        self.assertIn("ERROR: Invalid --now timestamp", err_buf.getvalue())


class WorkCases(unittest.TestCase):
    def sample(self) -> dict:
        identity = {
            "id": "coord/A", "attempt_id": "dispatch/A1", "seat": "TestDot",
            "repo": "jleechanorg/mairon",
            "head": "020084732ff7b3881e4e4f22e4ab2986ff2c9b9e", "finding_ref": None,
        }
        return {
            "now": 120,
            "work": {**identity, "owner": "coord", "sent": 0, "check": 90, "expected": "review"},
            "probe": {"at": 118, "status": "ok"},
            "hold": None,
            "events": [
                {**identity, "at": 2, "kind": "ack", "ev_ref": "receipt/101",
                 "verified_by": "coordinator", "outcome": None},
                {**identity, "id": "coord/B", "attempt_id": "dispatch/B1", "at": 115,
                 "kind": "review", "ev_ref": "review/201",
                 "verified_by": "artifact_verifier", "outcome": "withheld"},
            ],
        }

    def expected(self) -> dict:
        return {"id": "coord/A", "attempt_id": "dispatch/A1", "reachability": "observed",
                "last_step": "ack", "proof": "missing", "outcome": None,
                "owner": "coord", "check": 90, "hold": None, "action": "inspect_now"}


class TestWorkMatch(WorkCases):
    def test_other_task_artifact_does_not_match(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dispatches = root / "dispatches"
            dispatches.mkdir()
            (dispatches / "A1.json").write_text(json.dumps({
                "seat": "TestDot", "class": "dot", "task": "Review A", "backlog_id": "coord/A",
                "owner": "coord", "expected_artifact": "review",
                "dispatched_at": "2026-12-24T00:00:00Z", "deadline": "2026-12-24T01:30:00Z",
            }), encoding="utf-8")
            seats = root / "seats.json"
            seats.write_text(json.dumps({"seats": {"TestDot": {"last_artifact": {
                "kind": "review", "ref": "review/201", "age_min": 5,
            }}}}), encoding="utf-8")
            kwargs = {"dispatches_dir": dispatches, "seats_path": seats,
                      "now": "2026-12-24T02:00:00Z"}
            self.assertEqual(dr.list_overdue_dispatches(**kwargs), [])
            seats.write_text(json.dumps({"seats": {"TestDot": {"last_artifact": None}}}), encoding="utf-8")
            overdue = dr.list_overdue_dispatches(**kwargs)
            self.assertEqual(len(overdue), 1)
            self.assertEqual(overdue[0]["backlog_id"], "coord/A")
        self.assertEqual(dr.compare_work(self.sample()), self.expected())


class TestWorkEvidence(WorkCases):
    def test_identity_conflicts_holds_and_probe_boundaries(self) -> None:
        base = self.sample()
        result = dict(base["events"][1], id="coord/A", attempt_id="dispatch/A1")
        expected = {**self.expected(), "last_step": "review", "proof": "matched",
                    "outcome": "withheld", "action": "verify_outcome"}
        matched = {**base, "events": [base["events"][0], result]}
        self.assertEqual(dr.compare_work(matched), expected)

        for field, value in (("repo", "other/repo"), ("repo", None),
                             ("head", "ffffffffffffffffffffffffffffffffffffffff"),
                             ("attempt_id", "dispatch/old"), ("seat", "G1"),
                             ("id", "coord/other"), ("ev_ref", None),
                             ("verified_by", None), ("verified_by", "coordinator"), ("at", 121)):
            with self.subTest(field=field, value=value):
                bad = dict(result, **{field: value})
                self.assertEqual(dr.compare_work({**matched, "events": [base["events"][0], bad]}),
                                 self.expected())
        presend = dict(result, at=0)
        self.assertEqual(dr.compare_work({**matched, "work": {**base["work"], "sent": 1},
                                          "events": [base["events"][0], presend]}), self.expected())
        unbound = {**matched, "work": {**base["work"], "head": None}}
        self.assertEqual(dr.compare_work(unbound), {**self.expected(), "proof": "unbound", "last_step": "sent"})

        ack = base["events"][0]
        for events in ([ack, dict(ack, at=3)], [dict(ack, at=3), ack]):
            self.assertEqual(dr.compare_work({**base, "events": events}),
                             {**self.expected(), "proof": "conflict", "last_step": "sent"})
        repeated = {**matched, "events": [*matched["events"], result, dict(result, id="coord/B")]}
        self.assertEqual(dr.compare_work(repeated), expected)
        opposing = dict(result, ev_ref="review/202", outcome="approved")
        conflict_result = {**self.expected(), "proof": "conflict"}
        for events in ([base["events"][0], result, opposing],
                       [opposing, result, base["events"][0]],
                       [base["events"][0], result, dict(opposing, ev_ref="review/201")]):
            self.assertEqual(dr.compare_work({**matched, "events": events}), conflict_result)
        hold = {"reason": "quota", "release_condition": "owner confirms restored capacity"}
        self.assertEqual(dr.compare_work({**matched, "hold": hold}),
                         {**expected, "hold": hold, "action": "respect_hold"})
        self.assertEqual(dr.compare_work({**matched, "events": [base["events"][0], result, opposing], "hold": hold}),
                         {**conflict_result, "hold": hold, "action": "respect_hold"})

        started = dict(base["events"][0], kind="started", ev_ref="receipt/102")
        self.assertEqual(dr.compare_work({**base, "events": [started]}),
                         {**self.expected(), "last_step": "started"})
        approved = dict(result, outcome="approved")
        self.assertEqual(dr.compare_work({**matched, "events": [approved]}),
                         {**expected, "outcome": "approved"})
        finding_work = {**base["work"], "repo": None, "head": None,
                        "finding_ref": "research/cloud-supervision", "expected": "finding"}
        finding = {**result, "repo": None, "head": None,
                   "finding_ref": "research/cloud-supervision", "kind": "finding",
                   "ev_ref": "finding/301", "outcome": "delivered"}
        finding_expected = {**expected, "last_step": "finding", "proof": "matched",
                            "outcome": "delivered", "action": "verify_outcome"}
        self.assertEqual(dr.compare_work({**base, "work": finding_work, "events": [finding]}), finding_expected)
        self.assertEqual(dr.compare_work({**base, "work": finding_work,
                                          "events": [dict(finding, finding_ref="research/other")]}),
                         {**self.expected(), "last_step": "sent"})
        self.assertEqual(dr.compare_work({**base, "probe": {"at": 120, "status": "failed"}}),
                         {**self.expected(), "reachability": "failed", "action": "inspect_route"})
        self.assertEqual(dr.compare_work({**base, "probe": {"at": 75, "status": "ok"}})["reachability"], "observed")
        self.assertEqual(dr.compare_work({**base, "probe": {"at": 74, "status": "ok"}})["reachability"], "stale")
        self.assertEqual(dr.compare_work({**base, "probe": {"at": 121, "status": "ok"}})["reachability"], "unknown")
        self.assertEqual(dr.compare_work({**base, "probe": None})["reachability"], "unknown")
        self.assertEqual(dr.compare_work({**base, "work": {**base["work"], "check": 121}})["action"], "wait_for_check")


class TestCompareCLI(WorkCases):
    def test_json_cli_returns_exact_outputs_for_all_acceptance_cases(self) -> None:
        a = self.sample()
        a_out = self.expected()
        result = dict(a["events"][1], id="coord/A", attempt_id="dispatch/A1")
        b = {**a, "events": [a["events"][0], result]}
        b_out = {**a_out, "last_step": "review", "proof": "matched",
                 "outcome": "withheld", "action": "verify_outcome"}
        opposing = dict(result, ev_ref="review/202", outcome="approved")
        c = {**b, "events": [*b["events"], opposing]}
        c_out = {**a_out, "proof": "conflict"}
        hold = {"reason": "quota", "release_condition": "owner confirms restored capacity"}
        d = {**c, "hold": hold}
        d_out = {**c_out, "hold": hold, "action": "respect_hold"}
        for sample, expected in ((a, a_out), (b, b_out), (c, c_out), (d, d_out)):
            with self.subTest(expected=expected["proof"]):
                before = json.dumps(sample, sort_keys=True)
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err), patch("sys.stdin", io.StringIO(before)):
                    rc = dr.main(["compare-work"])
                self.assertEqual(rc, 0)
                self.assertEqual(json.loads(out.getvalue()), expected)
                self.assertEqual(err.getvalue(), "")
                self.assertEqual(json.dumps(sample, sort_keys=True), before)

    def test_json_cli_rejects_malformed_inputs(self) -> None:
        valid = self.sample()
        malformed = [
            ('{"now":1,"now":2}', "duplicate"),
            ("{", "json"),
            (json.dumps({**valid, "now": True}), "now"),
            (json.dumps({**valid, "work": {**valid["work"], "head": "h1"}}), "head"),
            (json.dumps({**valid, "work": {k: v for k, v in valid["work"].items() if k != "owner"}}), "owner"),
            (json.dumps({**valid, "work": {**valid["work"], "expected": "unknown"}}), "expected"),
        ]
        for raw, diagnostic in malformed:
            with self.subTest(diagnostic=diagnostic):
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err), patch("sys.stdin", io.StringIO(raw)):
                    rc = dr.main(["compare-work"])
                self.assertEqual(rc, 2)
                self.assertEqual(out.getvalue(), "")
                self.assertIn(diagnostic, err.getvalue().lower())


if __name__ == "__main__":
    unittest.main()
