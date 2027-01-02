"""Durable source-page ingestion, pagination recovery and cache coverage."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import mairon_idle_sources as sources


POLICY = {
    "version": 1,
    "hours": [48, 168],
    "order": ["incident.recent", "incident.older", "audit.recent", "audit.older", "rewrite"],
    "sources": {
        "incident": ["gmail", "slack"],
        "audit": ["pr", "main"],
        "rewrite": ["worldai"],
    },
}
NOW = 1_800_000_000


def job(provider_id, work_id, *, event=NOW - 30, target=None, key=None):
    return {
        "id": work_id,
        "owner": "coord",
        "target": target or f"case/{work_id}/v1",
        "eligible": ["G1"],
        "task": "Inspect the verified failure case",
        "first_action": "Compare the pinned behavior with its regression test",
        "stream": "incident",
        "evidence": f"evidence/{provider_id}",
        "source": "gmail",
        "event": event,
        "key": key or f"incident/{work_id}",
        "provider_id": provider_id,
    }


def page(rows, *, source="gmail", binding="authorized-mailbox", start=NOW - 604800,
         end=NOW, prior=None, next_cursor="p1", complete=False, snapshot_id="snapshot-1",
         inventory_ids=None, stable_snapshot=False):
    return {
        "source": source,
        "binding": binding,
        "from": start,
        "to": end,
        "prior": prior,
        "next": next_cursor,
        "rows": rows,
        "complete": complete,
        "snapshot_id": snapshot_id,
        "inventory_ids": inventory_ids,
        "stable_snapshot": stable_snapshot,
    }


class IdleSourceCacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_first_page_is_partial_and_atomically_persists_rows_with_cursor(self):
        result = sources.ingest(self.root, page([job("provider-A", "case-A")]), POLICY, NOW)
        self.assertEqual(result["status"], "partial")
        state_path = next((self.root / "idle-sources").glob("gmail-*.json"))
        state = json.loads(state_path.read_text())
        self.assertEqual(state["next"], "p1")
        self.assertEqual(state["prior"], None)
        self.assertEqual([r["provider_id"] for r in state["rows"]], ["provider-A"])
        self.assertNotIn("body", state["rows"][0])

    def test_cursor_mismatch_does_not_advance_or_drop_prior_rows(self):
        sources.ingest(self.root, page([job("provider-A", "case-A")]), POLICY, NOW)
        result = sources.ingest(
            self.root,
            page([job("provider-B", "case-B")], prior="wrong", next_cursor=None, complete=True),
            POLICY,
            NOW + 60,
        )
        self.assertEqual(result["status"], "partial")
        state_path = next((self.root / "idle-sources").glob("gmail-*.json"))
        state = json.loads(state_path.read_text())
        self.assertEqual(state["next"], "p1")
        self.assertEqual([r["provider_id"] for r in state["rows"]], ["provider-A"])

    def test_page_boundaries_are_pinned_and_complete_requires_stable_inventory(self):
        sources.ingest(self.root, page([job("provider-A", "case-A")]), POLICY, NOW)
        shifted = sources.ingest(
            self.root,
            page([job("provider-D", "case-D")], prior="p1", next_cursor=None, complete=True,
                 snapshot_id="snapshot-2", inventory_ids=["provider-B", "provider-C", "provider-D"]),
            POLICY,
            NOW + 60,
        )
        self.assertEqual(shifted["status"], "partial")
        self.assertIn("provider-A", {r["provider_id"] for r in shifted["rows"]})

    def test_shifted_offset_replay_recovers_skipped_middle_record_exactly_once(self):
        sources.ingest(self.root, page([job("A", "case-A"), job("B", "case-B")]), POLICY, NOW)
        # A disappears before offset two, so a naive second page would return only D.
        resumed = sources.ingest(
            self.root,
            page([job("D", "case-D")], prior="p1", next_cursor=None, complete=True,
                 snapshot_id="snapshot-2"), POLICY, NOW + 60,
        )
        self.assertEqual(resumed["status"], "partial")
        replayed = sources.ingest(
            self.root,
            page([job("B", "case-B"), job("C", "case-C"), job("D", "case-D")],
                 prior=None, next_cursor=None, complete=True, snapshot_id="snapshot-3",
                 inventory_ids=["B", "C", "D"], stable_snapshot=True), POLICY, NOW + 120,
        )
        self.assertEqual(replayed["status"], "complete")
        self.assertEqual([r["provider_id"] for r in replayed["rows"]], ["B", "C", "D"])

    def test_authorized_sources_are_cached_separately_and_collected(self):
        rows = {"gmail": job("mail-A", "case-A"), "slack": job("slack-A", "case-A")}
        for name, record in rows.items():
            sources.ingest(self.root, page([dict(record, source=name)], source=name,
                                           binding=f"configured-{name}", next_cursor=None,
                                           complete=True, inventory_ids=[record["provider_id"]],
                                           stable_snapshot=True), POLICY, NOW)
        jobs, coverage = sources.collect(self.root, POLICY, NOW)
        self.assertEqual(coverage["gmail"], "complete")
        self.assertEqual(coverage["slack"], "complete")
        self.assertEqual(sum(r["key"] == "incident/case-A" for r in jobs), 2)
        self.assertEqual({r["source"] for r in jobs}, {"gmail", "slack"})

    def test_stale_complete_cache_is_partial_and_not_reoffered(self):
        old_now = NOW - 601
        sources.ingest(self.root, page([job("mail-A", "case-A", event=old_now)],
                                       source="gmail", start=old_now - 604800, end=old_now,
                                       next_cursor=None, complete=True,
                                       inventory_ids=["mail-A"], stable_snapshot=True), POLICY, old_now)
        jobs, coverage = sources.collect(self.root, POLICY, NOW)
        self.assertEqual(coverage["gmail"], "partial")
        self.assertEqual(jobs, [])

    def test_unavailable_source_keeps_its_coverage_distinct_from_empty(self):
        jobs, coverage = sources.collect(self.root, POLICY, NOW)
        self.assertEqual(coverage["gmail"], "unavailable")
        self.assertEqual(coverage["slack"], "unavailable")
        sources.ingest(self.root, page([], source="gmail", binding="authorized-mailbox",
                                       next_cursor=None, complete=True, inventory_ids=[],
                                       stable_snapshot=True), POLICY, NOW)
        _, coverage = sources.collect(self.root, POLICY, NOW)
        self.assertEqual(coverage["gmail"], "complete")
        self.assertEqual(coverage["slack"], "unavailable")

    def test_future_and_expired_rows_are_not_candidates(self):
        sources.ingest(self.root, page([job("old", "old", event=NOW - 169 * 3600),
                                       job("future", "future", event=NOW + 1)],
                                      next_cursor=None, complete=True,
                                      inventory_ids=["old", "future"], stable_snapshot=True), POLICY, NOW)
        jobs, coverage = sources.collect(self.root, POLICY, NOW)
        self.assertEqual(coverage["gmail"], "complete")
        self.assertEqual(jobs, [])

    def test_atomic_replace_failure_preserves_prior_snapshot_and_cursor(self):
        sources.ingest(self.root, page([job("A", "case-A")]), POLICY, NOW)
        target = next((self.root / "idle-sources").glob("gmail-*.json"))
        prior = target.read_bytes()
        original = sources._replace_source_state

        def fail(*_args, **_kwargs):
            raise OSError("simulated replace failure")

        sources._replace_source_state = fail
        try:
            with self.assertRaises(OSError):
                sources.ingest(self.root, page([job("B", "case-B")], prior="p1"), POLICY, NOW + 60)
        finally:
            sources._replace_source_state = original
        self.assertEqual(target.read_bytes(), prior)


if __name__ == "__main__":
    unittest.main()
