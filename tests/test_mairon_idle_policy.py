"""Policy ranking and admission filters for automatic idle work."""
from __future__ import annotations

import copy
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import mairon_idle_policy as policy


class PolicyTests(unittest.TestCase):
    def test_checked_in_default_is_valid_and_exact(self):
        expected = {
            "version": 1,
            "hours": [48, 168],
            "order": ["incident.recent", "incident.older", "audit.recent", "audit.older", "rewrite"],
            "sources": {"incident": ["gmail", "slack"], "audit": ["pr", "main"], "rewrite": ["worldai"]},
        }
        self.assertEqual(policy.validate(policy.DEFAULT), expected)
        self.assertEqual(json.loads((ROOT / "mairon" / "idle-work.json").read_text()), expected)

    def test_rejects_malformed_or_ambiguous_config(self):
        cases = [
            {"version": True, "hours": [48, 168], "order": [], "sources": {}},
            {"version": 1, "hours": [True, 168], "order": [], "sources": {}},
            {"version": 1, "hours": [48, 48], "order": [], "sources": {}},
            {"version": 1, "hours": [48, 168, 240], "order": [], "sources": {}},
            {"version": 1, "hours": [48, 168], "order": ["rewrite", "rewrite"], "sources": {"rewrite": ["worldai"]}},
            {"version": 1, "hours": [48, 168], "order": ["other"], "sources": {"other": ["gmail"]}},
            {"version": 1, "hours": [48, 168], "order": ["incident.recent"], "sources": {"incident": ["gmail", "gmail"]}},
            {"version": 1, "hours": [48, 168], "order": ["incident.recent", "incident.older", "audit.recent", "audit.older", "rewrite"], "sources": {"incident": ["gmail", "slack"], "audit": ["pr", "main"], "rewrite": ["worldai", "gmail"]}},
        ]
        for value in cases:
            with self.subTest(value=value), self.assertRaises(ValueError):
                policy.validate(value)
        with self.assertRaises(ValueError):
            policy.load(b'{"version":1,"version":1}')

    def test_priority_boundaries_dedup_and_future_events(self):
        now = 1_800_000_000
        rows = [
            ("rewrite", "worldai", now - 1_000_000),
            ("audit7", "main", now - 604_800),
            ("audit2", "pr", now - 1),
            ("incident7", "slack", now - 172_801),
            ("boundary48", "gmail", now - 172_800),
            ("incident2", "gmail", now - 40),
            ("incident2", "slack", now - 10),
            ("future", "pr", now + 1),
            ("expired", "gmail", now - 604_801),
        ]
        self.assertEqual(policy.rank(policy.DEFAULT, now, rows),
                         ["incident2", "boundary48", "incident7", "audit2", "audit7", "rewrite"])
        changed = copy.deepcopy(policy.DEFAULT)
        changed["order"] = list(reversed(changed["order"]))
        self.assertEqual(policy.rank(changed, now, rows),
                         ["rewrite", "audit7", "audit2", "incident7", "incident2", "boundary48"])
        self.assertEqual(policy.rank(policy.DEFAULT, now, [
            ("same", "gmail", now - 10), ("same", "slack", now - 20),
            ("different", "gmail", now - 10),
        ]), ["different", "same"])

    def test_partial_rows_are_excluded_without_suppressing_valid_rows(self):
        rows = [("good", "gmail", 1_800_000_000), ("bad", "unknown", 1_800_000_000),
                ("bool", "gmail", True), ("future", "pr", 1_800_000_001)]
        self.assertEqual(policy.rank(policy.DEFAULT, 1_800_000_000, rows), ["good"])

    def test_revision_changes_with_any_bound_input(self):
        window = {"owner": "cloud-sat", "revision": "w1", "until": 1_800_003_600}
        feed = {"generated_at": 1_800_000_000, "jobs": [{"id": "A"}], "coverage": {"gmail": "complete"}}
        digest = policy.revision(window, 1_800_000_000, policy.DEFAULT, feed)
        self.assertEqual(len(digest), 64)
        changed = copy.deepcopy(feed)
        changed["jobs"].append({"id": "B"})
        self.assertNotEqual(digest, policy.revision(window, 1_800_000_000, policy.DEFAULT, changed))

    def test_revision_is_stable_for_object_key_order(self):
        window = {"owner": "cloud-sat", "revision": "w1", "until": 1_800_003_600}
        a = {"generated_at": 1_800_000_000, "jobs": [{"id": "A", "eligible": ["G1"]}]}
        b = {"jobs": [{"eligible": ["G1"], "id": "A"}], "generated_at": 1_800_000_000}
        self.assertEqual(policy.revision(window, 1_800_000_000, policy.DEFAULT, a),
                         policy.revision(window, 1_800_000_000, policy.DEFAULT, b))

    def test_exact_undelivered_retry_token_is_required(self):
        job = {"id": "retry", "key": "case/1", "source": "gmail", "event": 1_800_000_000,
               "owner": "coord", "target": "case/1", "eligible": ["G1"], "task": "Inspect",
               "first_action": "Open trace", "stream": "incident", "evidence": "case/1",
               "retry_after_attempt": 8}
        selected, excluded = policy.select(policy.DEFAULT, 1_800_000_000, [job], {"G1"}, {}, set(),
                                           {"retry": 8}, {})
        self.assertEqual([item["id"] for item in selected], ["retry"])
        selected, excluded = policy.select(policy.DEFAULT, 1_800_000_000, [job], {"G1"}, {}, set(),
                                           {"retry": 7}, {})
        self.assertEqual(selected, [])
        self.assertEqual(excluded["retry"], 1)

    def test_malformed_sibling_does_not_suppress_valid_row(self):
        jobs = [
            {"id": "bad", "key": "bad", "source": "broken", "event": True, "owner": "coord",
             "target": "bad", "eligible": ["G1"], "task": "Bad", "first_action": "Bad",
             "stream": "incident", "evidence": "bad"},
            {"id": "good", "key": "good", "source": "gmail", "event": 1_800_000_000,
             "owner": "coord", "target": "good", "eligible": ["G1"], "task": "Good",
             "first_action": "Inspect", "stream": "incident", "evidence": "good"},
        ]
        selected, excluded = policy.select(policy.DEFAULT, 1_800_000_000, jobs, {"G1"}, {}, set(), {}, {})
        self.assertEqual([item["id"] for item in selected], ["good"])
        self.assertEqual(excluded["invalid"], 1)

    def test_select_prunes_roster_and_filters_reserved_stale_retry_and_duplicates(self):
        jobs = [
            {"id": "incident/1/v2", "key": "incident/1", "source": "gmail", "event": 1_800_000_000,
             "owner": "coord", "target": "incident/1", "eligible": ["G1", "G2", "Duet"], "task": "Investigate", "first_action": "Trace", "stream": "incident", "evidence": "case/1"},
            {"id": "incident/1/v2-copy", "key": "incident/1", "source": "slack", "event": 1_800_000_010,
             "owner": "coord", "target": "incident/1", "eligible": ["G1"], "task": "Duplicate", "first_action": "Trace", "stream": "incident", "evidence": "case/1"},
            {"id": "incident/1/audit", "key": "incident/1", "source": "pr", "event": 1_800_000_000,
             "owner": "coord", "target": "incident/1", "eligible": ["G1"], "task": "Audit", "first_action": "Inspect", "stream": "audit", "evidence": "pr/incident-1"},
            {"id": "reserved", "key": "reserved", "source": "pr", "event": 1_800_000_000, "owner": "coord", "target": "repo#1", "eligible": ["G1"], "task": "Review", "first_action": "Inspect", "stream": "audit", "evidence": "pr/1"},
            {"id": "active", "key": "active", "source": "pr", "event": 1_800_000_000, "owner": "coord", "target": "repo#0", "eligible": ["G2"], "task": "Review", "first_action": "Inspect", "stream": "audit", "evidence": "pr/0"},
            {"id": "stale", "key": "stale", "source": "pr", "event": 1_800_000_000, "owner": "coord", "target": "repo#old", "eligible": ["G1"], "task": "Review", "first_action": "Inspect", "stream": "audit", "evidence": "pr/old"},
            {"id": "bad", "key": "bad", "source": "pr", "event": 1_800_000_000, "owner": "coord", "target": "repo#2", "eligible": ["Missing"], "task": "Review", "first_action": "Inspect", "stream": "audit", "evidence": "pr/2"},
        ]
        selected, excluded = policy.select(policy.DEFAULT, 1_800_000_010, jobs, {"G1", "G2"},
                                           {4: {"job": "active", "seat": "G2"}}, {"reserved"},
                                           {"stale": 9}, {"stale": "repo#new"})
        self.assertEqual([j["id"] for j in selected], ["incident/1/v2-copy"])
        self.assertEqual(selected[0]["eligible"], ["G1"])
        self.assertEqual(excluded["reserved"], 1)
        self.assertEqual(excluded["active_seat"], 2)
        self.assertEqual(excluded["stale"], 1)
        self.assertEqual(excluded["no_eligible_seat"], 1)
        self.assertEqual(excluded["duplicate"], 2)

