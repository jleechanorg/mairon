"""Acceptance tests for the serialized live refill claim journal."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
SCRIPT = ROOT / "scripts" / "mairon_refill_live.py"


class LiveRefill(unittest.TestCase):
    def setUp(self):
        output_root = os.environ.get("OUTPUT_ROOT")
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory(dir=output_root)))
        self.journal = self.work / "journal.jsonl"

    def claim(self, sample):
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "--journal", str(self.journal), "claim"],
            input=json.dumps(sample).encode(), capture_output=True, cwd=ROOT,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )

    def sample(self, jobs=None):
        now = int(time.time() // 60)
        return {
            "pass": now - 1, "check": now + 10, "complete": True,
            "seats": {"G1": "free", "G2": "held"},
            "jobs": jobs or [{"id": "audit-102", "owner": "coord",
                               "target": "worldai_rewrite#review-102@abc123",
                               "eligible": ["G1"]}],
        }

    def test_claim(self):
        sample = self.sample()
        result = self.claim(sample)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        row = json.loads(result.stdout)
        self.assertEqual(row["attempt"], 1)
        self.assertEqual(row["job"], "audit-102")
        self.assertEqual(row["seat"], "G1")
        self.assertEqual(row["owner"], "coord")
        self.assertEqual(row["target"], "worldai_rewrite#review-102@abc123")
        self.assertEqual(row["pass"], sample["pass"])
        self.assertEqual(self.journal.read_text(), json.dumps(row, separators=(",", ":")) + "\n")

    def test_stale_projection_cannot_double_claim_same_pr(self):
        first, other = self.sample(), self.sample()
        first["jobs"][0]["target"] = "org/repo#7@abc"
        other["seats"]["G2"] = "free"
        other["jobs"][0].update(id="new", eligible=["G2"], target="org/repo#7@def")
        self.assertEqual(json.loads(self.claim(first).stdout)["seat"], "G1")
        self.assertEqual(json.loads(self.claim(other).stdout), {})
        self.assertEqual(len(self.journal.read_text().splitlines()), 1)
        other["jobs"][0]["target"] = "org/repo#8@def"
        self.assertEqual(json.loads(self.claim(other).stdout)["seat"], "G2")

    def test_parallel_claims_do_not_duplicate_job_or_seat(self):
        raw = json.dumps(self.sample()).encode()
        command = [sys.executable, "-B", str(SCRIPT), "--journal", str(self.journal), "claim"]
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        def run_one():
            return subprocess.run(command, input=raw, capture_output=True, cwd=ROOT, env=env)

        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = [future.result() for future in
                             [pool.submit(run_one), pool.submit(run_one)]]
        self.assertEqual((first.returncode, second.returncode), (0, 0),
                         (first.stderr, second.stderr))
        results = [json.loads(result.stdout) for result in (first, second)]
        self.assertEqual(sum(bool(row) for row in results), 1, results)
        winner = next(row for row in results if row)
        loser = next(row for row in results if not row)
        self.assertEqual((winner["job"], winner["seat"]), ("audit-102", "G1"))
        self.assertEqual(loser, {})
        self.assertEqual(len(self.journal.read_text().splitlines()), 1)

    def test_finish_binding(self):
        claim = self.claim(self.sample())
        self.assertEqual(claim.returncode, 0, claim.stderr.decode())
        row = json.loads(claim.stdout)
        proof = self.work / "verified.json"
        proof.write_text(json.dumps({
            "attempt": row["attempt"], "job": row["job"], "seat": row["seat"],
            "owner": row["owner"], "target": row["target"], "pass": row["pass"], "verifier": "coord",
            "source": "review-102-at-head", "disposition": "completed",
        }))
        result = subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "--journal", str(self.journal), "finish",
             str(row["attempt"]), str(proof)], capture_output=True, cwd=ROOT,
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual(json.loads(result.stdout), {"finish": row["attempt"], "evidence": str(proof)})
        self.assertEqual(len(self.journal.read_text().splitlines()), 2)
        replay = self.claim(self.sample())
        self.assertEqual(replay.returncode, 0, replay.stderr.decode())
        self.assertEqual(json.loads(replay.stdout), {})

    def test_finish_target_mismatch_keeps_claim_open(self):
        claim = self.claim(self.sample())
        self.assertEqual(claim.returncode, 0, claim.stderr.decode())
        row = json.loads(claim.stdout)
        proof = self.work / "wrong-target.json"
        proof.write_text(json.dumps({
            "attempt": row["attempt"], "job": row["job"], "seat": row["seat"],
            "owner": row["owner"], "target": "different-target", "pass": row["pass"],
            "verifier": "coord", "source": "review-102-at-head", "disposition": "completed",
        }))
        result = subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "--journal", str(self.journal), "finish",
             str(row["attempt"]), str(proof)], capture_output=True, cwd=ROOT,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(self.journal.read_text().splitlines()), 1)

    def test_retry_same_target(self):
        result = self.claim(self.sample())
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        row = json.loads(result.stdout)
        proof = self.work / "undelivered.json"
        proof.write_text(json.dumps({
            "attempt": row["attempt"], "job": row["job"], "seat": row["seat"],
            "owner": row["owner"], "target": row["target"], "pass": row["pass"], "verifier": "coord",
            "source": "provider-marker-check-1", "disposition": "undelivered",
        }))
        finish = subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "--journal", str(self.journal), "finish",
             str(row["attempt"]), str(proof), "--undelivered"], capture_output=True, cwd=ROOT,
        )
        self.assertEqual(finish.returncode, 0, finish.stderr.decode())
        retry = self.claim(self.sample())
        self.assertEqual(retry.returncode, 0, retry.stderr.decode())
        retried = json.loads(retry.stdout)
        self.assertEqual((retried["job"], retried["seat"], retried["attempt"]),
                         (row["job"], row["seat"], row["attempt"] + 1))
        self.assertEqual(retried["target"], row["target"])

    def test_tracked_receipt_can_retry_only_after_matching_undelivered_proof(self):
        import mairon_dispatch_receipt as dispatch

        sample = self.sample()
        result = self.claim(sample)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        row = json.loads(result.stdout)
        dispatch_dir = self.work / "dispatches"
        sent = datetime.fromtimestamp(row["pass"] * 60, timezone.utc)

        def write_receipt(attempt, minute_offset):
            return dispatch.write_dispatch_receipt(
                seat=row["seat"], task=f"review attempt {attempt}",
                expected_artifact="Independent review", deadline=(sent + timedelta(hours=1)).isoformat(),
                backlog_id=row["job"], dispatches_dir=dispatch_dir, now=sent + timedelta(minutes=minute_offset),
                window_end=(sent + timedelta(hours=2)).isoformat(),
                owner=row["owner"], source_file="manifest.json",
                tracking={"expected": "finding", "repo": None, "head": None,
                          "finding_ref": row["target"], "check": row["pass"] + 10, "hold": None},
            )

        first_receipt = write_receipt(1, 1)
        unrelated = dispatch.write_dispatch_receipt(
            seat="G2", task="unrelated", expected_artifact="Review",
            deadline=(sent + timedelta(hours=1)).isoformat(), backlog_id="other-job",
            dispatches_dir=dispatch_dir, now=sent + timedelta(minutes=1), owner="coord",
            window_end=(sent + timedelta(hours=2)).isoformat(),
        )
        proof = self.work / "verified-undelivered.json"
        proof.write_text(json.dumps({
            **row, "verifier": "coord", "source": str(first_receipt), "disposition": "undelivered",
        }))
        # Reproduce a process exit between receipt closure and the journal append.
        import mairon_refill_live as live
        from types import SimpleNamespace
        unmodified = unrelated.read_bytes()
        live.finish(SimpleNamespace(journal=self.journal, proof=proof, attempt=1,
                                    undelivered=True), {1: row})
        self.assertTrue(json.loads(first_receipt.read_text())["completed"])
        self.assertEqual(json.loads(self.claim(sample).stdout), {})
        finished = subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "--journal", str(self.journal), "finish",
             str(row["attempt"]), str(proof), "--undelivered"], capture_output=True, cwd=ROOT,
        )
        self.assertEqual(finished.returncode, 0, finished.stderr.decode())
        original = json.loads(first_receipt.read_text())
        self.assertTrue(original.get("completed"), original)
        self.assertIn("undelivered", str(original).lower())
        self.assertEqual(unrelated.read_bytes(), unmodified)

        retried = self.claim(sample)
        self.assertEqual(retried.returncode, 0, retried.stderr.decode())
        next_row = json.loads(retried.stdout)
        self.assertEqual(next_row["attempt"], row["attempt"] + 1)
        second_receipt = write_receipt(2, 2)
        self.assertNotEqual(first_receipt, second_receipt)
        self.assertEqual(json.loads(second_receipt.read_text())["backlog_id"], row["job"])

    def test_retry_with_different_target_requires_new_job_id(self):
        result = self.claim(self.sample())
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        row = json.loads(result.stdout)
        proof = self.work / "undelivered.json"
        proof.write_text(json.dumps({
            "attempt": row["attempt"], "job": row["job"], "seat": row["seat"],
            "owner": row["owner"], "target": row["target"], "pass": row["pass"],
            "verifier": "coord", "source": "provider-marker-check-1", "disposition": "undelivered",
        }))
        finish = subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "--journal", str(self.journal), "finish",
             str(row["attempt"]), str(proof), "--undelivered"], capture_output=True, cwd=ROOT,
        )
        self.assertEqual(finish.returncode, 0, finish.stderr.decode())
        changed = self.sample()
        changed["jobs"][0]["target"] = "worldai_rewrite#different@def456"
        retry = self.claim(changed)
        self.assertNotEqual(retry.returncode, 0)

    def test_held_and_incomplete_coverage_do_not_claim(self):
        sample = self.sample()
        sample["seats"] = {"G1": "held"}
        sample["jobs"][0]["eligible"] = ["G1"]
        result = self.claim(sample)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual(json.loads(result.stdout), {})
        self.assertFalse(self.journal.exists())
        sample["seats"] = {"G1": "free"}
        sample["complete"] = False
        result = self.claim(sample)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual(json.loads(result.stdout), {})
        self.assertFalse(self.journal.exists())

    def test_stale_projection_and_malformed_journal_rejected(self):
        sample = self.sample()
        sample["pass"] = int(time.time() // 60) - 30
        sample["check"] = int(time.time() // 60)
        result = self.claim(sample)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.journal.exists())
        self.journal.write_text('{"attempt":1}\npartial')
        result = self.claim(self.sample())
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.journal.read_text(), '{"attempt":1}\npartial')

    def test_priority_uses_first_ranked_match(self):
        jobs = [{"id": "first", "owner": "coord", "target": "repo#first@abc123", "eligible": ["G1"]},
                {"id": "second", "owner": "coord", "target": "repo#second@def456", "eligible": ["G1"]}]
        result = self.claim(self.sample(jobs))
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual(json.loads(result.stdout)["job"], "first")

    def test_restart_keeps_open_job_and_seat_pending(self):
        result = self.claim(self.sample())
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        again = self.claim(self.sample())
        self.assertEqual(again.returncode, 0, again.stderr.decode())
        self.assertEqual(json.loads(again.stdout), {})

    def test_finish_rejects_mismatched_attempt_evidence(self):
        claim = self.claim(self.sample())
        self.assertEqual(claim.returncode, 0, claim.stderr.decode())
        row = json.loads(claim.stdout)
        proof = self.work / "wrong.json"
        proof.write_text(json.dumps({
            "attempt": row["attempt"] + 1, "job": row["job"], "seat": row["seat"],
            "owner": row["owner"], "target": row["target"], "pass": row["pass"], "verifier": "coord",
            "source": "review-102-at-head", "disposition": "completed",
        }))
        result = subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "--journal", str(self.journal), "finish",
             str(row["attempt"]), str(proof)], capture_output=True, cwd=ROOT,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(self.journal.read_text().splitlines()), 1)

    def test_finish_rejects_boolean_and_non_integer_claim_fields(self):
        claim = self.claim(self.sample())
        self.assertEqual(claim.returncode, 0, claim.stderr.decode())
        row = json.loads(claim.stdout)
        for name, value in (("attempt", True), ("pass", str(row["pass"]))):
            with self.subTest(field=name):
                proof = self.work / f"wrong-{name}.json"
                candidate = {
                    "attempt": row["attempt"], "job": row["job"], "seat": row["seat"],
                    "owner": row["owner"], "target": row["target"], "pass": row["pass"], "verifier": "coord",
                    "source": "review-102-at-head", "disposition": "completed",
                }
                candidate[name] = value
                proof.write_text(json.dumps(candidate))
                result = subprocess.run(
                    [sys.executable, "-B", str(SCRIPT), "--journal", str(self.journal),
                     "finish", str(row["attempt"]), str(proof)], capture_output=True, cwd=ROOT,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(len(self.journal.read_text().splitlines()), 1)

    def test_finish_rejects_missing_proof(self):
        claim = self.claim(self.sample())
        self.assertEqual(claim.returncode, 0, claim.stderr.decode())
        row = json.loads(claim.stdout)
        missing = self.work / "missing.json"
        result = subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "--journal", str(self.journal), "finish",
             str(row["attempt"]), str(missing)], capture_output=True, cwd=ROOT,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(self.journal.read_text().splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
