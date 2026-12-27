"""Offline stdlib edge-case unit tests for scripts.mairon_reviews."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import mairon_reviews
from scripts.mairon_reviews import (
    ReviewError,
    _body_evidence,
    _card_details,
    _check_evidence,
    _decision_requests,
    _history_path,
    _read_history,
    _recorded_decision,
    _repositories,
    _required_check_evidence,
    _run_gh,
    _safe_text,
    _unique_json_object,
    _valid_rules,
    _validated_details,
    handle,
)

REPO = "example-org/mairon"
HEAD = "a" * 40
OTHER_HEAD = "b" * 40


class SafeTextAndRulesTests(unittest.TestCase):
    def test_safe_text_redacts_secrets_urls_paths_and_controls(self):
        self.assertEqual(_safe_text(None), "")
        self.assertEqual(_safe_text(123), "")

        raw = (
            "tok=ghp_" + "A" * 24
            + " Bearer secretvalue"
            + " api_key=mysecret"
            + " https://example.com/private"
            + " /Users/alice/secret.txt"
            + " /home/bob/id_rsa"
            + r" C:\Windows\System32\config"
            + " line1\x00\n\tline2"
        )
        cleaned = _safe_text(raw, limit=240)
        self.assertNotIn("ghp_", cleaned)
        self.assertNotIn("secretvalue", cleaned)
        self.assertNotIn("mysecret", cleaned)
        self.assertNotIn("https://example.com", cleaned)
        self.assertNotIn("/Users/alice", cleaned)
        self.assertNotIn("/home/bob", cleaned)
        self.assertNotIn(r"C:\Windows", cleaned)
        self.assertNotIn("\x00", cleaned)
        self.assertIn("[redacted]", cleaned)
        self.assertIn("[link]", cleaned)
        self.assertIn("[path]", cleaned)
        self.assertTrue(cleaned.endswith("line1 line2"))

    def test_safe_text_truncates_to_limit(self):
        self.assertEqual(_safe_text("x" * 50, limit=12), "x" * 12)

    def test_valid_rules_boundaries(self):
        self.assertTrue(_valid_rules(None))
        self.assertTrue(_valid_rules({"requiredChecks": []}))
        self.assertTrue(_valid_rules({"requiredChecks": ["ci", "lint"]}))
        self.assertTrue(_valid_rules({"requiredChecks": [f"c{i}" for i in range(20)]}))

        self.assertFalse(_valid_rules([]))
        self.assertFalse(_valid_rules({}))
        self.assertFalse(_valid_rules({"requiredChecks": ["ci"], "extra": 1}))
        self.assertFalse(_valid_rules({"requiredChecks": "ci"}))
        self.assertFalse(_valid_rules({"requiredChecks": [f"c{i}" for i in range(21)]}))
        self.assertFalse(_valid_rules({"requiredChecks": [""]}))
        self.assertFalse(_valid_rules({"requiredChecks": ["a" * 81]}))


class DetailsAndBodyEvidenceTests(unittest.TestCase):
    def test_validated_details_accepts_typed_fields_and_rejects_bad_inputs(self):
        valid = {
            "keyDetail": "Added timeout guard https://example.com",
            "verdict": "ready",
            "prodLoc": {"added": 12, "deleted": 0},
            "blockers": [{"kind": "ci", "label": "flaky suite"}],
        }
        cleaned = _validated_details(valid)
        self.assertIsNotNone(cleaned)
        assert cleaned is not None
        self.assertIn("[link]", cleaned["keyDetail"])
        self.assertEqual(cleaned["verdict"], "ready")
        self.assertEqual(cleaned["prodLoc"], {"added": 12, "deleted": 0})
        self.assertEqual(cleaned["blockers"], [{"kind": "ci", "label": "flaky suite"}])

        self.assertIsNone(_validated_details("not-a-dict"))
        self.assertIsNone(_validated_details({"totalLoc": 100}))
        self.assertIsNone(_validated_details({"keyDetail": "   "}))
        self.assertIsNone(_validated_details({"keyDetail": "x" * 801}))
        self.assertIsNone(_validated_details({"verdict": "x" * 121}))
        self.assertIsNone(_validated_details({"prodLoc": {"added": True, "deleted": 0}}))
        self.assertIsNone(_validated_details({"prodLoc": {"added": -1, "deleted": 0}}))
        self.assertIsNone(_validated_details({"prodLoc": {"added": 1}}))
        self.assertIsNone(_validated_details({"blockers": [{"kind": "ci"}] * 101}))
        self.assertIsNone(_validated_details({"blockers": [{"kind": " ", "label": "x"}]}))
        self.assertIsNone(_validated_details({"blockers": [{"kind": "k" * 81, "label": "x"}]}))

    def test_unique_json_object_and_card_details_security_guards(self):
        with self.assertRaises(ValueError):
            _unique_json_object([("a", 1), ("a", 2)])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            details_path = root / "review-card-details.json"

            # Duplicate JSON key is rejected.
            details_path.write_text(
                '[{"repository":"example-org/mairon","repository":"other/repo",'
                f'"number":1,"head":"{HEAD}","workflow":"wf"}}]'
            )
            os.chmod(details_path, 0o600)
            self.assertEqual(_card_details(root), {})

            # Group-readable mode is rejected.
            row = [{"repository": REPO, "number": 1, "head": HEAD, "workflow": "wf", "verdict": "ok"}]
            details_path.write_text(json.dumps(row))
            os.chmod(details_path, 0o644)
            self.assertEqual(_card_details(root), {})

            # Symlink is rejected.
            target = root / "target.json"
            target.write_text(json.dumps(row))
            os.chmod(target, 0o600)
            details_path.unlink()
            details_path.symlink_to(target)
            self.assertEqual(_card_details(root), {})

            # Valid owner-only regular file succeeds.
            details_path.unlink()
            details_path.write_text(json.dumps(row))
            os.chmod(details_path, 0o600)
            loaded = _card_details(root)
            self.assertEqual(loaded[(REPO, 1, HEAD, "wf")]["verdict"], "ok")

    def test_body_evidence_handles_blank_exact_limit_and_truncation(self):
        self.assertEqual(_body_evidence(None), [])
        self.assertEqual(_body_evidence("   \n\t  "), [])

        exact = _body_evidence("a" * 800)
        self.assertEqual(len(exact), 1)
        self.assertNotIn("[PR body excerpt truncated]", exact[0])

        long_body = _body_evidence("a" * 801)
        self.assertEqual(len(long_body), 1)
        self.assertTrue(long_body[0].endswith(" [PR body excerpt truncated]"))


class CheckEvidenceTests(unittest.TestCase):
    def test_check_evidence_malformed_empty_and_omission_note(self):
        fallback, err = _check_evidence({"not": "a list"}, HEAD)
        self.assertEqual(fallback, ["Checks unavailable for this commit"])
        self.assertEqual(err, "GitHub returned invalid check data")

        empty, err = _check_evidence([], HEAD)
        self.assertIsNone(err)
        self.assertEqual(empty, [f"No check runs reported for {HEAD}"])

        checks = ["malformed"] + [
            {"name": f"pass-{i}", "conclusion": "success", "headSha": HEAD}
            for i in range(32)
        ] + [
            {"name": "boom", "conclusion": "failure", "headSha": HEAD}
        ]
        evidence, err = _check_evidence(checks, HEAD)
        self.assertIsNone(err)
        self.assertTrue(evidence[0].startswith("Check boom: failure"))
        self.assertTrue(any("2 additional non-failing check records omitted" in line for line in evidence))
        self.assertTrue(any("1 malformed check records could not be interpreted" in line for line in evidence))

    def test_required_check_evidence_states(self):
        runs = [
            {"name": "ci", "conclusion": "success", "headSha": HEAD},
            {"name": "ci", "conclusion": "failure", "headSha": HEAD},
            {"name": "lint", "conclusion": "skipped", "headSha": HEAD},
            {"name": "e2e", "status": "in_progress", "headSha": HEAD},
            {"name": "other", "conclusion": "success", "headSha": OTHER_HEAD},
        ]
        lines = _required_check_evidence(runs, HEAD, ["ci", "lint", "e2e", "other", "absent"])
        self.assertEqual(
            lines,
            [
                f"Required check ci: failed at {HEAD}",
                f"Required check lint: passed at {HEAD}",
                f"Required check e2e: pending at {HEAD}",
                f"Required check other: missing at {HEAD}",
                f"Required check absent: missing at {HEAD}",
            ],
        )

        # Non-list input marks all required checks missing.
        self.assertEqual(
            _required_check_evidence(None, HEAD, ["ci"]),
            [f"Required check ci: missing at {HEAD}"],
        )


class StorageAndDecisionEdgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)
        self.repos = {REPO: {"workflow": "wf-1", "decisions": True}}
        (self.state / "repositories.json").write_text(json.dumps(self.repos))

    def _write_requests(self, rows):
        (self.state / "decision-requests.json").write_text(json.dumps(rows))

    def test_decision_requests_validation_and_ambiguity(self):
        path = self.state / "decision-requests.json"
        target = self.state / "other.json"
        target.write_text("[]")
        path.symlink_to(target)
        reqs, errs = _decision_requests(self.state, self.repos)
        self.assertEqual(reqs, set())
        self.assertEqual(errs, ["Explicit decision request records are invalid"])
        path.unlink()

        path.write_text("{bad json")
        reqs, errs = _decision_requests(self.state, self.repos)
        self.assertEqual(reqs, set())
        self.assertEqual(errs, ["Explicit decision request records are unavailable"])

        # Ambiguous duplicate (case-insensitive head).
        self._write_requests([
            {"repository": REPO, "number": 7, "head": HEAD.lower(), "ownerType": "human", "owner": "alice", "state": "unresolved"},
            {"repository": REPO, "number": 7, "head": HEAD.upper(), "ownerType": "human", "owner": "bob", "state": "resolved"},
        ])
        reqs, errs = _decision_requests(self.state, self.repos)
        self.assertEqual(reqs, set())
        self.assertEqual(errs, ["Explicit decision request records are ambiguous"])

        # Resolved and cancelled are excluded from active unresolved set.
        self._write_requests([
            {"repository": REPO, "number": 7, "head": HEAD, "ownerType": "human", "owner": "alice", "state": "resolved"},
            {"repository": REPO, "number": 8, "head": OTHER_HEAD, "ownerType": "human", "owner": "alice", "state": "cancelled"},
        ])
        reqs, errs = _decision_requests(self.state, self.repos)
        self.assertEqual(reqs, set())
        self.assertEqual(errs, [])

    def test_history_symlink_and_invalid_fields(self):
        hpath = _history_path(self.state)
        hpath.write_text(json.dumps([{"repository": REPO, "number": True, "head": HEAD, "action": "approve", "at": 1}]))
        with self.assertRaises(ReviewError) as ctx:
            _read_history(hpath)
        self.assertEqual(ctx.exception.status, 500)

        hpath.write_text(json.dumps([{"repository": REPO, "number": 1, "head": HEAD, "action": "approve", "at": -5}]))
        with self.assertRaises(ReviewError) as ctx:
            _read_history(hpath)
        self.assertEqual(ctx.exception.status, 500)

        target = self.state / "real_history.json"
        target.write_text("[]")
        hpath.unlink()
        hpath.symlink_to(target)
        with self.assertRaises(ReviewError) as ctx:
            _history_path(self.state)
        self.assertEqual(ctx.exception.status, 500)

    def test_recorded_decision_matches_head_case_insensitively(self):
        history = [
            {"repository": REPO, "number": 3, "head": HEAD.upper(), "workflow": "wf-1", "action": "approve", "at": 10},
            {"repository": REPO, "number": 3, "head": HEAD.lower(), "workflow": "wf-1", "action": "request changes", "at": 20},
        ]
        found = _recorded_decision(history, REPO, 3, HEAD, "wf-1")
        self.assertIsNotNone(found)
        assert found is not None
        self.assertEqual(found["action"], "request changes")
        self.assertIsNone(_recorded_decision(history, REPO, 3, HEAD, "wf-2"))

    def test_run_gh_error_paths(self):
        with patch("scripts.mairon_reviews.subprocess.run", side_effect=subprocess.TimeoutExpired(["gh"], 25)):
            with self.assertRaises(ReviewError) as ctx:
                _run_gh("pr", "list")
            self.assertEqual(ctx.exception.status, 503)
            self.assertIn("unavailable", str(ctx.exception))

        proc = subprocess.CompletedProcess(["gh"], returncode=1, stdout="", stderr="err")
        with patch("scripts.mairon_reviews.subprocess.run", return_value=proc):
            with self.assertRaises(ReviewError) as ctx:
                _run_gh("pr", "list")
            self.assertEqual(ctx.exception.status, 503)

        bad_json = subprocess.CompletedProcess(["gh"], returncode=0, stdout="{nope", stderr="")
        with patch("scripts.mairon_reviews.subprocess.run", return_value=bad_json):
            with self.assertRaises(ReviewError) as ctx:
                _run_gh("pr", "list")
            self.assertEqual(ctx.exception.status, 503)

    def test_repositories_rejects_dot_segments(self):
        (self.state / "repositories.json").write_text(
            json.dumps({"../repo": {"workflow": "wf", "decisions": True}})
        )
        with self.assertRaises(ReviewError) as ctx:
            _repositories(self.state)
        self.assertEqual(ctx.exception.status, 500)

    def test_handle_rejects_malformed_envelopes(self):
        self.assertEqual(handle(self.state, "bad")[0], 400)  # type: ignore[arg-type]
        self.assertEqual(handle(self.state, {"op": "unknown"})[0], 400)
        self.assertEqual(handle(self.state, {"op": "reviews", "extra": 1})[0], 400)
        self.assertEqual(
            handle(
                self.state,
                {"op": "decide", "repository": REPO, "number": 1, "head": HEAD, "action": "approve", "extra": 1},
            )[0],
            400,
        )

    def test_decide_workflow_mismatch_and_second_check_race(self):
        self._write_requests([
            {"repository": REPO, "number": 9, "head": HEAD, "ownerType": "human", "owner": "alice", "state": "unresolved"}
        ])
        status, payload = handle(
            self.state,
            {"op": "decide", "repository": REPO, "number": 9, "head": HEAD, "action": "approve", "workflow": "stale-wf"},
        )
        self.assertEqual(status, 409)
        self.assertIn("Workflow changed", payload["error"])

        # First gh api call returns open non-draft PR; second returns draft=True.
        responses = [
            {"state": "open", "draft": False, "head": {"sha": HEAD}},
            {"state": "open", "draft": True, "head": {"sha": HEAD}},
        ]
        with patch.object(mairon_reviews, "_run_gh", side_effect=responses):
            status, payload = handle(
                self.state,
                {"op": "decide", "repository": REPO, "number": 9, "head": HEAD, "action": "approve"},
            )
        self.assertEqual(status, 409)
        self.assertIn("draft", payload["error"])

    def test_decide_already_recorded_and_best_effort_resolve(self):
        self._write_requests([
            {"repository": REPO, "number": 10, "head": HEAD, "ownerType": "human", "owner": "alice", "state": "unresolved"}
        ])
        pr_ok = {"state": "open", "draft": False, "head": {"sha": HEAD}}
        with (
            patch.object(mairon_reviews, "_run_gh", return_value=pr_ok),
            patch.object(mairon_reviews, "resolve", side_effect=OSError("journal unavailable")),
        ):
            status, payload = handle(
                self.state,
                {"op": "decide", "repository": REPO, "number": 10, "head": HEAD, "action": "approve"},
            )
        self.assertEqual((status, payload), (200, {"ok": True}))

        # Calling decide again after request is resolved returns already_recorded.
        status, payload = handle(
            self.state,
            {"op": "decide", "repository": REPO, "number": 10, "head": HEAD, "action": "approve"},
        )
        self.assertEqual(status, 200)
        self.assertTrue(payload["already_recorded"])
        self.assertEqual(payload["decision"], "approve")


if __name__ == "__main__":
    unittest.main()
