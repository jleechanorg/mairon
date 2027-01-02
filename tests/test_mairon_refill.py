"""Tests for scripts/mairon_refill.py: the pure cloud refill board."""
import itertools
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "mairon_refill.py"
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

A = {"pass": 100, "check": 110, "complete": True,
     "seats": {"G1": "free", "TestDot": "free", "G2": "approval"},
     "jobs": [{"id": "F", "owner": "coord", "eligible": ["G1", "TestDot"]},
              {"id": "R", "owner": "coord", "eligible": ["G1"]},
              {"id": "W", "owner": "P1", "eligible": ["G1"]}]}
A_OUT = {"check": 110, "pass": 100,
         "seats": {"G1": ["propose", "R"], "G2": ["approval"], "TestDot": ["propose", "F"]},
         "waiting": {"W": "capacity"}}
B = {"pass": 101, "check": 110, "complete": True,
     "seats": {"G1": "pending", "TestDot": "free"},
     "jobs": [{"id": "F", "owner": "coord", "eligible": ["TestDot"]},
              {"id": "R", "owner": "coord", "eligible": ["G1"]},
              {"id": "W", "owner": "P1", "eligible": []}]}
B_OUT = {"check": 110, "pass": 101,
         "seats": {"G1": ["pending"], "TestDot": ["propose", "F"]},
         "waiting": {"R": "unavailable", "W": "incompatible"}}
C = {"pass": 102, "check": 110, "complete": False,
     "seats": {"G1": "free"},
     "jobs": [{"id": "R", "owner": "coord", "eligible": ["G1"]}]}
C_OUT = {"check": 110, "pass": 102,
         "seats": {"G1": ["refresh"]}, "waiting": {"R": "refresh"}}


def run_cli(raw, cwd=None):
    data = raw if isinstance(raw, bytes) else json.dumps(raw).encode()
    return subprocess.run([sys.executable, "-B", str(SCRIPT)], input=data,
                          capture_output=True, cwd=cwd, env={"PYTHONDONTWRITEBYTECODE": "1"})


def compact(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":")) + "\n"


class Evidence(unittest.TestCase):
    def assert_ok(self, inp, expected):
        work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        sentinel = work / "sentinel.txt"
        sentinel.write_text("keep")
        before = sorted(p.name for p in work.iterdir())
        result = run_cli(inp, cwd=work)
        after = sorted(p.name for p in work.iterdir())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.decode(), compact(expected))
        self.assertEqual(result.stderr, b"")
        self.assertEqual((before, sentinel.read_text()), (after, "keep"))

    def assert_invalid(self, inp):
        result = run_cli(inp, cwd=self.enterContext(tempfile.TemporaryDirectory()))
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertEqual(result.stdout, b"")
        self.assertEqual(result.stderr, b"invalid refill input\n")

    def test_c_verbatim(self):
        self.assert_ok(C, C_OUT)

    def test_a_verbatim(self):
        self.assert_ok(A, A_OUT)

    def test_partial_coverage_with_waiting_jobs(self):
        inp = {"pass": 5, "check": 9, "complete": False,
               "seats": {"S1": "free", "S2": "held", "S3": "unknown"},
               "jobs": [{"id": "J1", "owner": "P1", "eligible": ["S1", "S2"]},
                        {"id": "J2", "owner": "coord", "eligible": ["S3"]}]}
        self.assert_ok(inp, {"check": 9, "pass": 5,
                             "seats": {"S1": ["refresh"], "S2": ["held"], "S3": ["unknown"]},
                             "waiting": {"J1": "refresh", "J2": "refresh"}})

    def test_pending_overrides_empty_panel_and_holds_and_expired_source(self):
        inp = {"pass": 10, "check": 20, "complete": True,
               "seats": {"P": "pending", "H": "held", "X": "unknown", "B": "busy",
                         "A": "approval", "Q": "quota", "R": "route", "F": "free"},
               "jobs": [{"id": "J1", "owner": "coord", "eligible": ["P"]},
                        {"id": "J2", "owner": "coord", "eligible": ["H", "X"]},
                        {"id": "J3", "owner": "coord", "eligible": ["F"]}]}
        self.assert_ok(inp, {"check": 20, "pass": 10,
                             "seats": {"A": ["approval"], "B": ["busy"], "F": ["propose", "J3"],
                                       "H": ["held"], "P": ["pending"], "Q": ["quota"],
                                       "R": ["route"], "X": ["unknown"]},
                             "waiting": {"J1": "unavailable", "J2": "unavailable"}})

    def test_empty_complete_list(self):
        self.assert_ok({"pass": 1, "check": 2, "complete": True, "seats": {}, "jobs": []},
                       {"check": 2, "pass": 1, "seats": {}, "waiting": {}})

    def test_free_seat_without_jobs_reports_no_eligible_work(self):
        self.assert_ok({"pass": 1, "check": 2, "complete": True,
                        "seats": {"G1": "free"}, "jobs": []},
                       {"check": 2, "pass": 1, "seats": {"G1": ["no_eligible_work"]},
                        "waiting": {}})

    def test_invalid_inputs(self):
        bad = [
            b"{", b"[]", b'{"pass":1,"pass":2}', b"null",
            json.dumps({"pass": True, "check": 2, "complete": True, "seats": {}, "jobs": []}).encode(),
            json.dumps({"pass": -1, "check": 2, "complete": True, "seats": {}, "jobs": []}).encode(),
            json.dumps({"pass": 2, "check": 2, "complete": True, "seats": {}, "jobs": []}).encode(),
            json.dumps({"pass": 2, "check": 1, "complete": True, "seats": {}, "jobs": []}).encode(),
            json.dumps({"pass": 1, "check": 2, "complete": True, "seats": {}, "jobs": [], "extra": 1}).encode(),
            json.dumps({"pass": 1, "check": 2, "complete": "yes", "seats": {}, "jobs": []}).encode(),
            json.dumps({"pass": 1, "check": 2, "complete": True, "seats": {"bad name": "free"}, "jobs": []}).encode(),
            json.dumps({"pass": 1, "check": 2, "complete": True, "seats": {"S": "sleepy"}, "jobs": []}).encode(),
            json.dumps({"pass": 1, "check": 2, "complete": True, "seats": {"S": "free"},
                        "jobs": [{"id": "J", "owner": "coord", "eligible": ["NOPE"]}]}).encode(),
            json.dumps({"pass": 1, "check": 2, "complete": True, "seats": {"S": "free"},
                        "jobs": [{"id": "J", "owner": "coord", "eligible": ["S"], "x": 1}]}).encode(),
            json.dumps({"pass": 1, "check": 2, "complete": True, "seats": {"S": "free"},
                        "jobs": [{"id": "J", "owner": "coord", "eligible": ["S", "S"]}]}).encode(),
            json.dumps({"pass": 1, "check": 2, "complete": True, "seats": {"S": "free"},
                        "jobs": [{"id": "J", "owner": "coord", "eligible": []},
                                 {"id": "J", "owner": "coord", "eligible": []}]}).encode(),
            b'{"pass": NaN, "check": 2, "complete": true, "seats": {}, "jobs": []}',
            b'{"pass": 1, "check": 2, "complete": true, "seats": {}, "jobs": [], "x": 1}',
        ]
        for raw in bad:
            with self.subTest(raw=raw[:60]):
                self.assert_invalid(raw)


def greedy_first_fit(seats, jobs):
    """Baseline from the design: first free seat in ASCII order, never moves."""
    free = {s for s, st in seats.items() if st == "free"}
    taken, matched = set(), set()
    for job in jobs:
        for seat in sorted(s for s in job["eligible"] if s in free and s not in taken):
            taken.add(seat)
            matched.add(job["id"])
            break
    return matched


class Matching(unittest.TestCase):
    def board(self, seats, jobs, complete=True, pass_min=100):
        inp = {"pass": pass_min, "check": 110, "complete": complete, "seats": seats, "jobs": jobs}
        result = run_cli(inp)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_a_baseline_one_job_allocator_two_jobs(self):
        self.assertEqual(len(greedy_first_fit(A["seats"], A["jobs"])), 1)
        self.assertEqual(self.board(A["seats"], A["jobs"]), A_OUT)
        self.assertEqual(self.board(A["seats"], A["jobs"]), A_OUT)

    def test_b_exact(self):
        self.assertEqual(self.board(B["seats"], B["jobs"], pass_min=101), B_OUT)

    def test_chain_displacement(self):
        out = self.board({"A": "free", "B": "free", "C": "free"},
                       [{"id": "X", "owner": "coord", "eligible": ["A", "B"]},
                        {"id": "Y", "owner": "coord", "eligible": ["B", "C"]},
                        {"id": "Z", "owner": "coord", "eligible": ["A"]}])
        self.assertEqual(out["seats"], {"A": ["propose", "Z"], "B": ["propose", "X"],
                                        "C": ["propose", "Y"]})

    def test_flexible_two_by_two_tie_ascii_order(self):
        out = self.board({"A": "free", "B": "free"},
                       [{"id": "J1", "owner": "coord", "eligible": ["A", "B"]},
                        {"id": "J2", "owner": "coord", "eligible": ["A", "B"]}])
        # Augmenting-path relocation: J2 takes A, J1 relocates to B.
        self.assertEqual(out["seats"], {"A": ["propose", "J2"], "B": ["propose", "J1"]})

    def test_identical_candidates_capacity(self):
        out = self.board({"A": "free"},
                       [{"id": "J1", "owner": "coord", "eligible": ["A"]},
                        {"id": "J2", "owner": "coord", "eligible": ["A"]}])
        self.assertEqual(out["seats"], {"A": ["propose", "J1"]})
        self.assertEqual(out["waiting"], {"J2": "capacity"})

    def test_no_edges_and_unsatisfied_capacity(self):
        out = self.board({"A": "pending", "B": "free"},
                       [{"id": "J1", "owner": "coord", "eligible": []},
                        {"id": "J2", "owner": "coord", "eligible": ["A"]},
                        {"id": "J3", "owner": "coord", "eligible": ["B"]},
                        {"id": "J4", "owner": "coord", "eligible": ["B"]}])
        self.assertEqual(out["waiting"], {"J1": "incompatible", "J2": "unavailable",
                                          "J4": "capacity"})
        self.assertEqual(out["seats"], {"A": ["pending"], "B": ["propose", "J3"]})

    def test_permuted_seat_and_edge_order_same_match(self):
        base = self.board(A["seats"], A["jobs"])
        perm = self.board({"G2": "approval", "TestDot": "free", "G1": "free"},
                        [{"id": "F", "owner": "coord", "eligible": ["TestDot", "G1"]},
                         {"id": "R", "owner": "coord", "eligible": ["G1"]},
                         {"id": "W", "owner": "P1", "eligible": ["G1"]}])
        self.assertEqual(base, perm)

    def test_changed_job_rank_changes_winner(self):
        jobs = [{"id": "F", "owner": "coord", "eligible": ["G1", "TestDot"]},
                {"id": "R", "owner": "coord", "eligible": ["G1"]},
                {"id": "W", "owner": "P1", "eligible": ["G1"]}]
        out = self.board({"G1": "free", "TestDot": "free"}, list(reversed(jobs)))
        self.assertEqual(out["waiting"], {"R": "capacity"})
        self.assertEqual(out["seats"]["G1"], ["propose", "W"])
        self.assertEqual(out["seats"]["TestDot"], ["propose", "F"])

    def test_exhaustive_small_boards_match_optimum(self):
        seats = ("A", "B", "C")
        options = [list(c) for r in range(4) for c in itertools.combinations(seats, r)]
        for n_jobs in range(0, 4):
            for combo in itertools.product(options, repeat=n_jobs):
                jobs = [{"id": f"J{i}", "owner": "coord", "eligible": list(c)}
                        for i, c in enumerate(combo)]
                seat_states = {s: "free" for s in seats}
                out = self.board(seat_states, jobs)
                best = None
                for assign in itertools.product([None, *seats], repeat=n_jobs):
                    used = [s for s in assign if s]
                    if len(used) != len(set(used)):
                        continue
                    ok = all(s is None or s in jobs[i]["eligible"] for i, s in enumerate(assign))
                    if not ok:
                        continue
                    matched = sum(1 for s in assign if s)
                    bits = tuple(1 if s else 0 for s in assign)
                    score = (matched, bits)
                    if best is None or score > best:
                        best = score
                want_bits = best[1]
                want_matched = {f"J{i}" for i, b in enumerate(want_bits) if b}
                got_matched = {val[1] for val in out["seats"].values()
                               if val and val[0] == "propose"}
                self.assertEqual(got_matched, want_matched, (combo, out))
                for i, c in enumerate(combo):
                    jid = f"J{i}"
                    if jid in got_matched:
                        continue
                    free_edges = [s for s in c if s in seats]
                    reason = ("incompatible" if not c else
                              "capacity" if free_edges else "unavailable")
                    self.assertEqual(out["waiting"][jid], reason, (combo, out))
                for sid in seats:
                    val = out["seats"][sid]
                    self.assertTrue(val == ["no_eligible_work"] or val[0] == "propose")


class MatchingLongChain(unittest.TestCase):
    def test_long_chain_iterative_no_recursion_error(self):
        seats = {f"S{i:04d}": "free" for i in range(1101)}
        jobs = [{"id": f"J{i}", "owner": "coord",
                 "eligible": [f"S{i:04d}", f"S{i+1:04d}"]} for i in range(1100)]
        jobs.append({"id": "J1100", "owner": "coord", "eligible": ["S0000"]})
        inp = {"pass": 1, "check": 2, "complete": True, "seats": seats, "jobs": jobs}
        result = run_cli(inp)
        self.assertEqual(result.returncode, 0, result.stderr[-300:])
        out = json.loads(result.stdout)
        proposed = {v[1] for v in out["seats"].values() if v and v[0] == "propose"}
        self.assertEqual(len(proposed), 1101)
        self.assertEqual(out["seats"]["S0000"], ["propose", "J1100"])
        self.assertEqual(out["waiting"], {})


class MatchingLedgerMerge(unittest.TestCase):
    def test_ledger_merges_evidence_per_attempt_both_orders(self):
        import mairon_refill as refill
        first = [{"attempt_id": "A1"}, {"attempt_id": "A1", "transport_receipt": "r/1"}]
        second = list(reversed(first))
        for rows in (first, second):
            out = refill.action_ledger_counts(rows)
            self.assertEqual(out, {"sent": 1, "starts": 0, "unresolved_intents": 0})

    def test_malformed_or_missing_evidence_is_not_proven(self):
        import mairon_refill as refill
        rows = [
            {"attempt_id": "A1", "transport_receipt": True},
            {"attempt_id": "A1", "verified_start": 1},
            {"attempt_id": "A1", "transport_receipt": "   "},
            {"attempt_id": "A2", "verified_start": {}},
            {"attempt_id": "A3", "transport_receipt": "r/1"},
            {"attempt_id": "A3", "verified_start": "s/1"},
            {"attempt_id": "A4", "transport_receipt": "r/2", "verified_start": None},
            {"attempt_id": ""}, {"attempt_id": None}, "junk", {"attempt_id": 5},
            {"attempt_id": "A5", "transport_receipt": "r/3", "verified_start": " "},
        ]
        out = refill.action_ledger_counts(rows)
        # A1 malformed receipt/start only -> unresolved; A2 malformed start -> unresolved
        # (no receipt so unresolved); A3 both verified -> sent+start; A4 receipt only -> sent;
        # A5 blank start not proven -> sent. A3 is resolved (not unresolved).
        self.assertEqual(out, {"sent": 3, "starts": 1, "unresolved_intents": 2})


class HandoffProjection(unittest.TestCase):
    def test_missing_r1_via_actual_projection_to_cli(self):
        manifest = {"complete": True, "seats": {"G1": "free", "TestDot": "free"},
                    "jobs": ["F", "R", "W"]}
        rows = {"F1": {"job": "F"}, "R1": {"job": "R"}, "W1": {"job": "W"}}
        self.assertTrue(refill_complete(manifest, rows))
        rows.pop("R1")
        complete = refill_complete(manifest, rows)
        inp = {"pass": 100, "check": 110, "complete": complete,
               "seats": manifest["seats"],
               "jobs": [{"id": "F", "owner": "coord", "eligible": ["G1", "TestDot"]},
                        {"id": "R", "owner": "coord", "eligible": ["G1"]},
                        {"id": "W", "owner": "P1", "eligible": ["G1"]}]}
        result = run_cli(inp)
        self.assertEqual(result.returncode, 0, result.stderr)
        out = json.loads(result.stdout)
        self.assertEqual(out["waiting"], {"F": "refresh", "R": "refresh", "W": "refresh"})
        self.assertEqual(out["seats"], {"G1": ["refresh"], "TestDot": ["refresh"]})

    def test_handoff_states_restart_held_unknown_fast_result_overlap(self):
        import mairon_refill as refill
        # held + unknown seats stay non-free; no proposal is made to them.
        inp = {"pass": 100, "check": 110, "complete": True,
               "seats": {"G1": "held", "G2": "unknown", "TestDot": "free"},
               "jobs": [{"id": "R", "owner": "coord", "eligible": ["G1", "G2", "TestDot"]}]}
        out = json.loads(run_cli(inp).stdout)
        self.assertEqual(out["seats"], {"G1": ["held"], "G2": ["unknown"],
                                        "TestDot": ["propose", "R"]})
        self.assertEqual(out["waiting"], {})
        # overlapping sender: pilot removes G1 edges before recomputing.
        overlap = {"pass": 100, "check": 110, "complete": True,
                   "seats": {"G1": "free", "TestDot": "free"},
                   "jobs": [{"id": "F", "owner": "coord", "eligible": ["TestDot"]},
                            {"id": "R", "owner": "coord", "eligible": []},
                            {"id": "W", "owner": "P1", "eligible": []}]}
        out = json.loads(run_cli(overlap).stdout)
        self.assertEqual(out["seats"], {"G1": ["no_eligible_work"],
                                        "TestDot": ["propose", "F"]})
        self.assertEqual(out["waiting"], {"R": "incompatible", "W": "incompatible"})
        # restart: unresolved intent survives; later receipt for same attempt resolves it.
        restart_rows = [{"attempt_id": "A1", "transport_receipt": None},
                        {"attempt_id": "A2", "transport_receipt": "r/9"}]
        self.assertEqual(refill.action_ledger_counts(restart_rows),
                         {"sent": 1, "starts": 0, "unresolved_intents": 1})
        # fast result: review matched without any started event proves delivery only.
        h = Handoff()
        ident = h.identity()
        review = {**ident, "at": 105, "kind": "review", "ev_ref": "review/fast",
                  "verified_by": "artifact_verifier", "outcome": "approved"}
        r = h.compare(h.sample(106, [review]))
        self.assertEqual((r["last_step"], r["proof"], r["outcome"], r["action"]),
                         ("review", "matched", "approved", "verify_outcome"))
        self.assertEqual(refill.action_ledger_counts(
            [{"attempt_id": "dispatch/A1", "transport_receipt": "receipt/101"}])["starts"], 0)


class Handoff(unittest.TestCase):
    def compare(self, sample):
        import mairon_dispatch_receipt as receipt
        return receipt.compare_work(sample)

    def sample(self, now, events):
        identity = {"id": "coord/A", "attempt_id": "dispatch/A1", "seat": "TestDot",
                    "repo": "jleechanorg/mairon",
                    "head": "020084732ff7b3881e4e4f22e4ab2986ff2c9b9e", "finding_ref": None}
        return {"now": now,
                "work": {**identity, "owner": "coord", "sent": 100, "check": 110,
                         "expected": "review"},
                "probe": None, "hold": None, "events": events}

    def identity(self):
        return {"id": "coord/A", "attempt_id": "dispatch/A1", "seat": "TestDot",
                "repo": "jleechanorg/mairon",
                "head": "020084732ff7b3881e4e4f22e4ab2986ff2c9b9e", "finding_ref": None}

    def test_timeline_pending_pending_ack_withheld(self):
        ack = {**self.identity(), "at": 103, "kind": "ack", "ev_ref": "receipt/101",
               "verified_by": "coordinator", "outcome": None}
        review = {**self.identity(), "at": 110, "kind": "review", "ev_ref": "review/201",
                  "verified_by": "artifact_verifier", "outcome": "withheld"}
        rows = []
        for now, events in ((100, []), (101, []), (103, [ack]), (110, [ack, review])):
            r = self.compare(self.sample(now, events))
            rows.append((r["last_step"], r["proof"], r["outcome"], r["action"]))
        self.assertEqual(rows, [("sent", "missing", None, "wait_for_check"),
                                ("sent", "missing", None, "wait_for_check"),
                                ("ack", "missing", None, "wait_for_check"),
                                ("review", "matched", "withheld", "verify_outcome")])
        wrong_head = {**review, "head": "1" * 40}
        r = self.compare(self.sample(110, [ack, wrong_head]))
        self.assertEqual((r["last_step"], r["proof"], r["outcome"], r["action"]),
                         ("ack", "missing", None, "inspect_now"))

    def test_action_ledger_counts(self):
        import mairon_refill as refill
        self.assertEqual(refill.action_ledger_counts([]),
                         {"sent": 0, "starts": 0, "unresolved_intents": 0})
        self.assertEqual(refill.action_ledger_counts(None),
                         {"sent": "unknown", "starts": "unknown", "unresolved_intents": "unknown"})
        rows = [{"attempt_id": "A1", "transport_receipt": "r/1", "verified_start": "s/1"},
                {"attempt_id": "A1", "transport_receipt": "r/2", "verified_start": "s/2"},
                {"attempt_id": "A2", "transport_receipt": "r/3", "verified_start": None},
                {"attempt_id": "A3", "transport_receipt": None, "verified_start": None}]
        self.assertEqual(refill.action_ledger_counts(rows),
                         {"sent": 2, "starts": 1, "unresolved_intents": 1})

    def test_docs_link_procedure_and_story(self):
        p0 = (ROOT / "docs/operations/p0-coord-brief.md").read_text()
        for needle in ("mairon_refill.py", "SHADOW", "PILOT", "propose F", "evidence D1",
                       "manifest", "one at a time", "intent", "check", "R1"):
            self.assertIn(needle, p0)
        for rel in ("docs/operations/p1-orch-brief.md", "docs/operations/cloud-sat-orch-brief.md",
                    ".claude/skills/mairon-hourly-loop/SKILL.md"):
            self.assertIn("p0-coord-brief.md", (ROOT / rel).read_text())
        report = (ROOT / ".claude/skills/mairon-babysit/cloud-report.md").read_text()
        for needle in ("waiting", "no eligible work", "exceptions"):
            self.assertIn(needle, report.lower())
        story = (ROOT / "mairon/stories/MAI-007.md").read_text()
        for needle in ("A", "B", "C", "SHADOW", "propose F", "hold", "restart"):
            self.assertIn(needle, story)
        self.assertIn("MAI-007", (ROOT / "mairon/stories/README.md").read_text())

    def test_trimmed_attempt_id_merges_evidence_into_single_attempt(self):
        import mairon_refill as refill
        rows = [
            {"attempt_id": "a1", "transport_receipt": "rcpt-1"},
            {"attempt_id": " a1 ", "verified_start": "start-1"},
        ]
        self.assertEqual(
            refill.action_ledger_counts(rows),
            {"sent": 1, "starts": 1, "unresolved_intents": 0},
        )

    def test_missing_r1_coverage_is_incomplete(self):
        manifest_ok = {"complete": True, "jobs": ["F", "R", "W"]}
        rows = {"F1": {"job": "F"}, "R1": {"job": "R"}, "W1": {"job": "W"}}
        self.assertTrue(refill_complete(manifest_ok, rows))
        rows.pop("R1")
        self.assertFalse(refill_complete(manifest_ok, rows))


def refill_complete(manifest, rows):
    """The operator's coverage check: every job has a positive source row."""
    return manifest["complete"] and set(manifest["jobs"]) <= {
        row.get("job") for row in rows.values()}
