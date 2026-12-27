"""Offline stdlib edge-case tests for scripts/mairon_thread_provenance.py."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
import uuid

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import mairon_thread_provenance as tp


def _valid_row(**overrides):
    row = {
        "guid": "msg-abc-123",
        "rowid": 1,
        "ts": 1_700_000_000_000,
        "text": "hello",
        "orig": None,
        "review_attachments": [],
        "from_me": False,
        "peer": True,
        "edited": False,
        "retracted": False,
        "failed": False,
        "truncated": False,
    }
    row.update(overrides)
    return row


def _valid_identity(**overrides):
    kwargs = {
        "repository": "jleechanorg/mairon",
        "number": 42,
        "head": "a" * 40,
        "workflow": "ci",
    }
    kwargs.update(overrides)
    return tp.ReviewIdentity(**kwargs)


class _StubSource:
    def __init__(self, verified_account="acct_1", snapshot_fn=None):
        self.verified_account = verified_account
        self._snapshot_fn = snapshot_fn

    def snapshot(self, scope):
        if self._snapshot_fn is None:
            return tp.ProviderSnapshot(scope=scope, associations=())
        return self._snapshot_fn(scope)


class LedgerDigestEdgeTests(unittest.TestCase):
    def test_upload_changes_digest_and_non_serializable_returns_none(self):
        d_none = tp.ledger_digest({"text": "hi"})
        d_explicit_none = tp.ledger_digest({"text": "hi", "upload": None})
        d_dict = tp.ledger_digest({"text": "hi", "upload": {"name": "a.png"}})
        self.assertEqual(d_none, d_explicit_none)
        self.assertNotEqual(d_none, d_dict)
        self.assertIsNone(tp.ledger_digest({"text": "hi", "upload": {1, 2}}))
        self.assertIsNone(tp.ledger_digest({"text": "\ud800"}))
        self.assertIsNone(tp.ledger_digest({"upload": None}))
        self.assertIsNone(tp.ledger_digest({"text": b"bytes"}))


class ValidClaimEdgeTests(unittest.TestCase):
    def setUp(self):
        self.scope = tp.ProofScope(binding="a" * 64, epoch="b" * 64)
        self.lid = str(uuid.uuid4())

    def _claim(self, **overrides):
        kwargs = {
            "scope": self.scope,
            "direction": "out",
            "logical_id": self.lid,
            "guid": "row-1",
            "event": "evt-1",
            "ledger_digest": None,
        }
        kwargs.update(overrides)
        return tp.ProviderAssociation(**kwargs)

    def test_accepts_valid_out_and_in_claims(self):
        self.assertTrue(tp._valid_claim(self._claim(ledger_digest="c" * 64), self.scope))
        self.assertTrue(tp._valid_claim(self._claim(direction="in", ledger_digest=None), self.scope))

    def test_rejects_bad_uuid_scope_direction_guid_and_digest(self):
        bad_cases = [
            self._claim(scope=tp.ProofScope(binding="d" * 64, epoch="b" * 64)),
            self._claim(logical_id=self.lid.upper()),
            self._claim(logical_id=self.lid.replace("-", "")),
            self._claim(logical_id=f" {self.lid}"),
            self._claim(guid="turn:123"),
            self._claim(guid="bad guid with spaces"),
            self._claim(guid="x" * 257),
            self._claim(direction="both"),
            self._claim(direction="in", ledger_digest="c" * 64),
            self._claim(direction="out", ledger_digest="C" * 64),
            self._claim(direction="out", ledger_digest="c" * 63),
            {"not": "a dataclass"},
        ]
        for claim in bad_cases:
            with self.subTest(claim=claim):
                self.assertFalse(tp._valid_claim(claim, self.scope))


class ReviewIdentityEdgeTests(unittest.TestCase):
    def test_accepts_sha1_and_sha256_heads(self):
        self.assertTrue(tp._valid_review_identity(_valid_identity(head="a" * 40)))
        self.assertTrue(tp._valid_review_identity(_valid_identity(head="F" * 64)))

    def test_rejects_traversal_bad_number_bad_head_and_blank_workflow(self):
        for bad in (
            _valid_identity(repository="../mairon"),
            _valid_identity(repository="org/."),
            _valid_identity(repository="no-slash"),
            _valid_identity(repository="a/b/c"),
            _valid_identity(number=True),
            _valid_identity(number=0),
            _valid_identity(number=2**63),
            _valid_identity(head="a" * 39),
            _valid_identity(head="a" * 41),
            _valid_identity(head="g" * 40),
            _valid_identity(workflow=""),
            _valid_identity(workflow="   "),
            _valid_identity(workflow="w" * 121),
        ):
            with self.subTest(bad=bad):
                self.assertFalse(tp._valid_review_identity(bad))


class ReviewRowV2EdgeTests(unittest.TestCase):
    def test_attachment_order_does_not_change_bytes_or_revision(self):
        a1 = (2, "b", "b.txt", "text/plain", 10)
        a2 = (1, "a", "a.txt", "text/plain", None)
        b1 = tp.review_row_bytes(_valid_row(review_attachments=[a1, a2]))
        b2 = tp.review_row_bytes(_valid_row(review_attachments=[a2, a1]))
        self.assertIsNotNone(b1)
        self.assertEqual(b1, b2)
        r1 = tp.review_row_revision(_valid_row(review_attachments=[a1, a2]))
        self.assertEqual(r1, hashlib.sha256(b1).hexdigest())

    def test_rejects_invalid_keys_flags_guids_bounds_and_attachments(self):
        missing_key = _valid_row()
        del missing_key["orig"]
        extra_key = _valid_row(extra=1)
        dup_att = [(1, "a", "a", "text/plain", 0), (1, "b", "b", "text/plain", 0)]
        too_many_att = [(i, "n", "f", "text/plain", 1) for i in range(1, 34)]
        bad_rows = [
            missing_key,
            extra_key,
            _valid_row(guid="turn:1"),
            _valid_row(guid="placeholder:1"),
            _valid_row(from_me=True),
            _valid_row(peer=False),
            _valid_row(edited=True),
            _valid_row(retracted=True),
            _valid_row(failed=True),
            _valid_row(truncated=True),
            _valid_row(rowid=0),
            _valid_row(rowid=True),
            _valid_row(rowid=2**63),
            _valid_row(ts=-2**63 - 1),
            _valid_row(ts=2**63),
            _valid_row(review_attachments=dup_att),
            _valid_row(review_attachments=too_many_att),
            _valid_row(review_attachments=[(1, "a", "b", "text/plain")]),
            _valid_row(review_attachments=[(1, "a", "b", "text/plain", -1)]),
            _valid_row(review_attachments=[(1, "a", "b", "text/plain", True)]),
        ]
        for row in bad_rows:
            with self.subTest(row=row):
                self.assertIsNone(tp.review_row_bytes(row))
                self.assertIsNone(tp.review_row_revision(row))

    def test_ts_int64_boundaries_are_accepted(self):
        self.assertIsNotNone(tp.review_row_bytes(_valid_row(ts=-2**63)))
        self.assertIsNotNone(tp.review_row_bytes(_valid_row(ts=2**63 - 1)))


class ReviewCardEdgeTests(unittest.TestCase):
    def test_valid_minimal_card_and_invalid_shapes(self):
        ident = _valid_identity()
        card = tp._review_card(tp.ReviewCardRecord(review=ident, title="Fix edge"))
        self.assertIsNotNone(card)
        self.assertEqual(card["url"], "https://github.com/jleechanorg/mairon/pull/42")
        self.assertFalse(card["decisions"])
        self.assertFalse(card["needsDecision"])

        bad_records = [
            tp.ReviewCardRecord(review=_valid_identity(workflow=" ci "), title="T"),
            tp.ReviewCardRecord(review=ident, title="x" * 201),
            tp.ReviewCardRecord(review=ident, title="T", evidence=("e",) * 51),
            tp.ReviewCardRecord(review=ident, title="T", evidence=("e" * 801,)),
            tp.ReviewCardRecord(review=ident, title="T", prodLoc=(1, 2, 3)),
            tp.ReviewCardRecord(review=ident, title="T", blockers=(("only-one",),)),
        ]
        for rec in bad_records:
            with self.subTest(rec=rec):
                self.assertIsNone(tp._review_card(rec))


class TranscriptProofEdgeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.state = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_key_creation_mode_and_tamper_rejection(self):
        proof = tp.TranscriptProof(self.state, "pair-1", _StubSource())
        key1 = proof._key()
        key2 = proof._key()
        self.assertEqual(key1, key2)
        self.assertEqual(len(key1), 32)
        self.assertEqual(os.stat(proof.key_path).st_mode & 0o077, 0)

        proof.key_path.write_bytes(b"short")
        with self.assertRaises(PermissionError):
            proof._key()

        proof.key_path.write_bytes(b"k" * 32)
        os.chmod(proof.key_path, 0o644)
        with self.assertRaises(PermissionError):
            proof._key()

    def test_negotiation_rejects_bad_account_and_revision_and_is_deterministic(self):
        bad_acct = tp.TranscriptProof(self.state, "pair-1", _StubSource(verified_account="bad account"))
        self.assertIsNone(bad_acct.negotiation("peer-1", "a" * 64, "b" * 64))

        good = tp.TranscriptProof(self.state, "pair-1", _StubSource())
        self.assertIsNone(good.negotiation("peer-1", "a" * 64, "not-hex"))
        n1 = good.negotiation("peer-1", "a" * 64, "b" * 64)
        n2 = good.negotiation("peer-1", "a" * 64, "b" * 64)
        self.assertEqual(n1, n2)
        self.assertEqual(n1["contract"], tp.CONTRACT)
        self.assertEqual(n1["lane"], "instinct")

    def test_render_filters_turn_guids_and_retracted_rows_and_rejects_duplicates(self):
        proof = tp.TranscriptProof(self.state, "pair-1", _StubSource())
        epoch = "a" * 64
        native_rows = [
            {"guid": "turn:skip", "ts": 1, "from_me": True, "peer": False, "text": "x", "attachments": [], "orig": None, "reactions": [], "edited": False, "truncated": False, "retracted": False},
            {"guid": "neither", "ts": 2, "from_me": False, "peer": False, "text": "x", "attachments": [], "orig": None, "reactions": [], "edited": False, "truncated": False, "retracted": False},
            {"guid": "orig-retracted", "ts": 3, "from_me": False, "peer": True, "text": "secret", "attachments": ["a"], "orig": None, "reactions": ["+1"], "edited": False, "truncated": False, "retracted": True},
            {"guid": "reply-1", "ts": 4, "from_me": True, "peer": False, "text": "reply", "attachments": [], "orig": "orig-retracted", "reactions": [], "edited": False, "truncated": False, "retracted": False},
        ]
        rendered = proof.render("peer-1", epoch, native_rows, {}, lambda guids: {})
        self.assertIsNotNone(rendered)
        self.assertEqual([r["guid"] for r in rendered["native_rows"]], ["orig-retracted", "reply-1"])
        first, second = rendered["native_rows"]
        self.assertIsNone(first["native_text"])
        self.assertEqual(first["native_attachments"], [])
        self.assertEqual(first["reactions"], [])
        self.assertIsNone(second["native_reply_guid"])

        dup = [native_rows[2], dict(native_rows[2])]
        self.assertIsNone(proof.render("peer-1", epoch, dup, {}, lambda guids: {}))

    def test_render_rejects_snapshot_over_max_scope_associations(self):
        def _oversized(scope):
            lid = str(uuid.uuid4())
            claims = tuple(
                tp.ProviderAssociation(scope=scope, direction="in", logical_id=lid, guid=f"g-{i}", event=f"e-{i}")
                for i in range(tp.MAX_SCOPE_ASSOCIATIONS + 1)
            )
            return tp.ProviderSnapshot(scope=scope, associations=claims)

        proof = tp.TranscriptProof(self.state, "pair-1", _StubSource(snapshot_fn=_oversized))
        self.assertIsNone(proof.render("peer-1", "a" * 64, [], {}, lambda guids: {}))


if __name__ == "__main__":
    unittest.main()
