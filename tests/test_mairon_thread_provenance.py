"""Wire contract probes over the production relay handler on synthetic loopback."""

import hashlib
import json
import sqlite3
import unittest
from pathlib import Path
from dataclasses import replace

from test_mairon_thread import BASE_MS, Fixture, OTHER, Runner, T1, T2, T3


class ThreadProvenanceNegotiationTests(Fixture):
    def test_unknown_version_cannot_change_legacy_history(self):
        self.turn(T1, "legacy ledger body")
        _, guid = self.header_row(T1, "native independent body")
        self.turn(T2, "unbound placeholder text", timeline={"accepted": BASE_MS / 1000})
        self.serve(thread_clock=lambda: 123.0)
        legacy = self.thread()
        self.assertEqual({row["guid"]: row["text"] for row in legacy["items"]}[guid], "legacy ledger body")
        self.assertTrue(any(row["guid"] == "turn:" + T2 for row in legacy["items"]))
        code, page = self.post({"op": "thread", "lane": "instinct", "transcript_contract": "not-implemented"})
        self.assertEqual(code, 200)
        self.assertNotIn("transcript_proof", page)
        self.assertEqual(page["items"], legacy["items"])

    def test_legacy_runner_cannot_claim_provenance_by_http_negotiation_alone(self):
        self.turn(T1, "legacy ledger body", message_guid="G00001", reply_guid="G00002")
        self.header_row(T1, "native independent body")
        self.chat.msg(f"MAIRON {T1} | unrelated reply that resembles a receipt")
        self.serve(thread_clock=lambda: 123.0)
        legacy = self.thread()
        code, page = self.post({"op": "thread", "lane": "instinct", "transcript_contract": "scope-receipts-v1"})
        self.assertEqual(code, 200)
        self.assertNotIn("transcript_proof", page)
        self.assertEqual(page["items"], legacy["items"])

    def test_stock_runner_does_not_advertise_proof_or_review_links(self):
        import subprocess
        from unittest.mock import patch
        from mairon_chat import create_handler
        from test_mairon_thread import TOKEN, PEER

        # Stock runner identity, with a synthetic chat DB and mocked read-only
        # chat lookup. No external imsg process or native message is touched.
        self.runner = subprocess.run
        self.chat.msg("https://github.com/fixture/review/pull/42 APPROVED")
        with patch("mairon_chat.Imessage.chat_id", return_value=1), \
                patch("mairon_reviews.handle", side_effect=AssertionError("no account-wide review fetch")):
            self.serve()
            code, lanes = self.post({"op": "lanes"})
            self.assertEqual(code, 200)
            self.assertNotIn("transcript_scope", next(lane for lane in lanes["lanes"] if lane["id"] == "instinct"))
            legacy = self.thread()
            page = self.thread(transcript_contract="scope-receipts-v1")
            self.assertEqual(page["items"], legacy["items"])
            self.assertNotIn("review_links", page)
            self.assertNotIn("transcript_proof", page)
        with self.assertRaisesRegex(ValueError, "stock imsg does not support transcript provenance"):
            create_handler(self.state, TOKEN, PEER, thread_provenance_source=ProviderFixture())

    def test_requester_cannot_self_attest_a_guid_or_scope(self):
        self.serve()
        code, _ = self.post({"op": "thread", "lane": "instinct", "transcript_contract": "scope-receipts-v1", "scope": {"verified": True}, "confirmed_guid": "G00001"})
        self.assertEqual(code, 400)
        code, _ = self.post({"op": "thread", "lane": "instinct", "transcript_contract": "scope-receipts-v1"}, token="not-the-authorized-pairing")
        self.assertEqual(code, 401)


class ProviderFixture:
    """Explicit typed observations; the relay sees no test attestations over HTTP."""

    def __init__(self):
        self.events = []
        self.verified_account = "synthetic-verified-account"
        self.available = True
        self.calls = []
        self.switch_on_observe = None

    def associations(self, scope, native_guids):
        # Discriminating control for the previous page-local implementation.
        return tuple(a for a in self.events if a.guid in native_guids)

    def snapshot(self, scope):
        from mairon_thread_provenance import ProviderSnapshot
        self.calls.append(scope)
        if self.switch_on_observe:
            self.verified_account = self.switch_on_observe
            self.switch_on_observe = None
        return ProviderSnapshot(scope, tuple(self.events)) if self.available else None


class CapableTranscriptTests(Fixture):
    protocol = {"transcript_contract": "scope-receipts-v1"}

    def see(self, **page):
        return self.thread(**self.protocol, **page)["transcript_proof"]

    def test_real_http_split_scope_and_positive_and_negative_receipts(self):
        from mairon_thread_provenance import ProviderAssociation, ProofScope, ledger_digest

        source = ProviderFixture()
        self.turn(T1, "attested ledger body", upload=[["follower.png", "image/png", 10, "a" * 64]])
        self.turn(T2, "stale unbound placeholder", timeline={"accepted": BASE_MS / 1000})
        self.turn(T3, "unattested ledger decoration", reply_guid="FORGED-REPLY")
        header, out = self.header_row(T1, "independent provider body")
        self.chat.attach(header, "independent.png")
        extra, follower = self.chat.msg(me=True)
        self.chat.attach(extra, "follower.png")
        _, incoming = self.chat.msg(f"MAIRON {T3} | Unproved canonical row", guid="FORGED-REPLY")
        _, wrong_peer = self.chat.msg("other account", sender=OTHER, chat=self.chat.chat(OTHER))
        self.serve(thread_provenance_source=source)
        legacy = self.thread()
        self.assertEqual(source.calls, [])
        self.assertIn("turn:" + T2, [row["guid"] for row in legacy["items"]])
        legacy_header = next(row for row in legacy["items"] if row["guid"] == out)
        self.assertEqual(legacy_header["text"], "attested ledger body")
        self.assertEqual([a["name"] for a in legacy_header["attachments"]], ["independent.png", "follower.png"])
        first = self.see()
        scope = ProofScope(first["scope"]["binding"], first["scope"]["epoch"])
        self.assertEqual(scope.epoch, legacy["epoch"])
        self.assertEqual(first["scope"]["destination"], "instinct")
        self.assertNotIn("transcript_proof", self.thread())
        self.assertNotIn("transcript_proof", self.thread(transcript_contract="different-client"))
        self.assertEqual(first["ledger_overlays"], [])
        self.assertEqual(first["same_row_receipts"], [])
        self.assertEqual(first["placeholders"], [])
        rows = {row["guid"]: row for row in first["native_rows"]}
        self.assertEqual(set(rows), {out, incoming, follower})
        self.assertTrue(rows[out]["native_text"].endswith("independent provider body"))
        self.assertEqual([a["name"] for a in rows[out]["native_attachments"]], ["independent.png"])
        self.assertEqual(rows[follower]["native_attachments"][0]["name"], "follower.png")
        self.assertNotIn("turn", rows[incoming])
        good = ProviderAssociation(scope, "out", T1, out, "dispatch-event", ledger_digest(self.ledger["instinct:" + T1]))
        source.events = [good,
                         ProviderAssociation(scope, "out", T2, "turn:" + T2, "synthetic"),
                         ProviderAssociation(scope, "out", T3, incoming, "wrong-direction"),
                         ProviderAssociation(scope, "in", T2, wrong_peer, "foreign-chat"),
                         ProviderAssociation(replace(scope, binding="a" * 64), "in", T3, incoming, "wrong-binding"),
                         ProviderAssociation(replace(scope, epoch="b" * 64), "in", T3, incoming, "wrong-epoch")]
        saved = self.see()
        (receipt,) = saved["same_row_receipts"]
        self.assertEqual((receipt["logical_id"], receipt["canonical_guid"], receipt["direction"]), (T1, out, "out"))
        (overlay,) = saved["ledger_overlays"]
        self.assertEqual((overlay["body"], overlay["receipt"]), ("attested ledger body", receipt["receipt"]))
        self.assertEqual(saved["placeholders"], [])
        source.events = [ProviderAssociation(scope, "in", T3, incoming, "actual-provider-parent-event")]
        linked = [r for r in self.see()["same_row_receipts"] if r["direction"] == "in"]
        self.assertEqual([(r["logical_id"], r["canonical_guid"]) for r in linked], [(T3, incoming)])
        source.verified_account = None
        self.assertNotIn("transcript_proof", self.thread(**self.protocol))
        source.verified_account = "new-verified-account"
        cross_account = self.see()
        self.assertNotEqual(cross_account["scope"]["binding"], scope.binding)
        self.assertEqual(cross_account["same_row_receipts"], [])
        source.available = False
        self.assertNotIn("transcript_proof", self.thread(**self.protocol))

    def test_ambiguous_first_claim_refuses_choice_then_durable_mapping_survives_relaunch_and_tombstone(self):
        from mairon_thread_provenance import ProviderAssociation, ProofScope, ledger_digest

        source = ProviderFixture()
        self.turn(T1, "initial ledger body")
        _, old = self.header_row(T1, "initial independent body")
        _, replacement = self.header_row(T1, "different independently sourced row")
        self.serve(thread_provenance_source=source)
        first = self.see()
        scope = ProofScope(first["scope"]["binding"], first["scope"]["epoch"])
        initial = ProviderAssociation(scope, "out", T1, old, "immutable-provider-1", ledger_digest(self.ledger["instinct:" + T1]))
        competing = replace(initial, guid=replacement, event="immutable-provider-2")
        source.events = [initial, competing]
        self.assertEqual(self.see()["same_row_receipts"], [])
        source.events = [initial]
        (recorded,) = self.see()["same_row_receipts"]
        journal = self.state / "thread-associations.sqlite3"
        self.assertEqual(journal.stat().st_mode & 0o777, 0o600)
        self.server.shutdown()
        self.server.server_close()
        self.ledger["instinct:" + T1]["text"] = "changed value must not use the old receipt"
        source2 = ProviderFixture()
        source2.events = [competing]
        self.serve(thread_provenance_source=source2)
        restarted = self.see()
        self.assertEqual(restarted["same_row_receipts"], [recorded])
        self.assertEqual(restarted["ledger_overlays"], [])
        newest = self.thread(**self.protocol, limit=1)
        self.assertEqual(newest["transcript_proof"]["same_row_receipts"], [])
        self.assertEqual(self.see(before=newest["prev_before"], limit=1)["same_row_receipts"], [recorded])
        self.chat.db.execute("UPDATE message SET date_retracted=1 WHERE guid=?", (old,))
        self.chat.db.commit()
        retired = self.see(after=newest["next_after"], limit=1)
        (tombstone,) = [row for row in retired["native_rows"] if row["guid"] == old]
        self.assertIsNone(tombstone["native_text"])
        self.assertEqual(tombstone["native_attachments"], [])
        self.assertTrue(tombstone["retracted"])
        self.assertEqual(retired["ledger_overlays"], [])
        self.assertEqual(retired["same_row_receipts"], [recorded])
        self.chat.db.execute("UPDATE chat SET guid='re-paired-thread' WHERE ROWID=?", (self.chat.chat_id,))
        self.chat.db.commit()
        new_epoch = self.see()
        self.assertNotEqual(new_epoch["scope"]["epoch"], scope.epoch)
        self.assertEqual(new_epoch["same_row_receipts"], [])

    def test_negotiated_cache_does_not_serve_old_account_or_availability(self):
        source = ProviderFixture()
        self.chat.msg("same canonical row across account generations")
        self.serve(thread_provenance_source=source, thread_clock=lambda: 123.0)
        first = self.see()
        source.verified_account = "new-provider-account"
        second = self.see()
        self.assertNotEqual(first["scope"]["binding"], second["scope"]["binding"])
        source.available = False
        self.assertNotIn("transcript_proof", self.thread(**self.protocol))

    def test_account_switch_during_provider_observation_drops_proof(self):
        source = ProviderFixture()
        self.chat.msg("same canonical row while account changes")
        self.serve(thread_provenance_source=source)
        self.assertIn("transcript_proof", self.thread(**self.protocol))
        source.switch_on_observe = "provider-account-during-request"
        self.assertNotIn("transcript_proof", self.thread(**self.protocol))
        self.assertIn("transcript_proof", self.thread(**self.protocol))

    def test_loopback_send_produces_durable_receipt_from_transport_event(self):
        from mairon_thread_provenance import ProviderAssociation, ProofScope, ledger_digest

        source = ProviderFixture()
        db = self.chat

        class ConfirmingRunner(Runner):
            def __init__(self):
                super().__init__()
                self.scope = None

            def __call__(self, command, **kwargs):
                result = super().__call__(command, **kwargs)
                if command[1] != "send":
                    return result
                if self.scope is None or command[command.index("--chat-id") + 1] != str(db.chat_id):
                    raise AssertionError("unbound mock transport")
                sent = command[command.index("--text") + 1]
                logical = sent.splitlines()[0].split()[1]
                body = sent.split("\n\n", 1)[1]
                _, guid = db.msg(sent, me=True, chat=db.chat_id)
                source.events.append(ProviderAssociation(self.scope, "out", logical, guid, "recorded-send-event",
                    ledger_digest({"text": body, "upload": None})))
                return result

        self.runner = ConfirmingRunner()
        self.serve(thread_provenance_source=source)
        empty = self.see()
        self.runner.scope = ProofScope(empty["scope"]["binding"], empty["scope"]["epoch"])
        req = {"op": "send", "lane": "instinct", "id": T1, "text": "Fixture send body"}
        self.assertEqual(self.post(req)[0], 200)
        self.assertEqual(self.post(req)[0], 200)
        self.assertEqual(self.runner.calls.count("send"), 1)
        (event,) = source.events
        proof = self.see()
        (receipt,) = proof["same_row_receipts"]
        self.assertEqual((receipt["logical_id"], receipt["canonical_guid"]), (T1, event.guid))
        self.assertEqual(proof["ledger_overlays"][0]["body"], req["text"])
        source.events.clear()
        self.assertEqual(self.see()["same_row_receipts"], [receipt])

    def check_first_ambiguity_across_pages(self, older_first):
        from mairon_thread_provenance import ProviderAssociation, ProofScope

        source = ProviderFixture()
        _, old = self.header_row(T1, "one claimed row on the earlier page")
        _, new = self.header_row(T1, "different claimed row on the newest page")
        self.serve(thread_provenance_source=source)
        handshake = self.see(limit=1)
        scope = ProofScope(handshake["scope"]["binding"], handshake["scope"]["epoch"])
        cursor = self.thread(limit=1)["prev_before"]
        source.events = [ProviderAssociation(scope, "out", T1, old, "older-provider-event"),
                         ProviderAssociation(scope, "out", T1, new, "newer-provider-event")]
        first = self.see(limit=1, **({"before": cursor} if older_first else {}))
        second = self.see(limit=1, **({} if older_first else {"before": cursor}))
        self.assertEqual(first["same_row_receipts"], [], "first page chose an ambiguous scoped receipt")
        self.assertEqual(second["same_row_receipts"], [], "second page chose an ambiguous scoped receipt")

    def test_earlier_first_cannot_pin_a_cross_page_ambiguity(self):
        self.check_first_ambiguity_across_pages(older_first=True)

    def test_newest_first_cannot_pin_a_cross_page_ambiguity(self):
        self.check_first_ambiguity_across_pages(older_first=False)

    def test_server_key_and_altered_persisted_receipt_are_private_and_fail_closed(self):
        from mairon_thread_provenance import ProviderAssociation, ProofScope

        source = ProviderFixture()
        _, guid = self.header_row(T1, "independently observed row")
        self.serve(thread_provenance_source=source)
        first = self.see()
        scope = ProofScope(first["scope"]["binding"], first["scope"]["epoch"])
        source.events = [ProviderAssociation(scope, "out", T1, guid, "issued-event")]
        (receipt,) = self.see()["same_row_receipts"]
        dbpath = self.state / "thread-associations.sqlite3"
        with sqlite3.connect(dbpath) as db:
            db.execute("UPDATE associations SET logical_id=?", (T2,))
        source.events.clear()
        self.assertNotIn("transcript_proof", self.thread(**self.protocol))
        key = self.state / "thread-proof-integrity.key"
        self.assertEqual(key.stat().st_size, 32)
        self.assertEqual(key.stat().st_mode & 0o777, 0o600)
        self.assertEqual(receipt["logical_id"], T1)


    def test_duplicate_provider_event_and_replay_cannot_rebind_new_row(self):
        from mairon_thread_provenance import ProviderAssociation, ProofScope

        source = ProviderFixture()
        _, first_guid = self.header_row(T1, "Synthesised first native row")
        _, second_guid = self.header_row(T2, "Synthesised second native row")
        self.serve(thread_provenance_source=source)
        proof = self.see()
        scope = ProofScope(proof["scope"]["binding"], proof["scope"]["epoch"])
        first = ProviderAssociation(scope, "out", T1, first_guid, "one-event")
        replay = ProviderAssociation(scope, "out", T2, second_guid, "one-event")
        # Neither an exact duplicated observation nor one event claiming two
        # distinct rows is an unambiguous first receipt.
        for observations in ((first, first), (first, replay)):
            source.events = list(observations)
            self.assertEqual(self.see()["same_row_receipts"], [])
        source.events = [first]
        (recorded,) = self.see()["same_row_receipts"]
        self.assertEqual(recorded["canonical_guid"], first_guid)
        self.server.shutdown()
        self.server.server_close()
        again = ProviderFixture()
        again.events = [replay]
        self.serve(thread_provenance_source=again)
        # The durable original is retained; the new GUID cannot borrow its event.
        self.assertEqual(self.see()["same_row_receipts"], [recorded])
        with sqlite3.connect(self.state / "thread-associations.sqlite3") as db:
            self.assertEqual(db.execute("SELECT count(*) FROM associations").fetchone()[0], 1)
        self.assertNotIn("send", self.runner.calls)

    def test_malformed_provider_snapshot_is_not_a_complete_tuple(self):
        from mairon_thread_provenance import ProviderSnapshot

        source = ProviderFixture()
        self.chat.msg("Synthetic no-proof row")
        source.snapshot = lambda scope: ProviderSnapshot(scope, [])
        self.serve(thread_provenance_source=source)
        page = self.thread(**self.protocol)
        self.assertNotIn("transcript_proof", page)
        self.assertNotIn("review_links", page)
        self.assertNotIn("send", self.runner.calls)

    def test_tampered_event_cannot_release_reservation_for_replay_after_restart(self):
        from mairon_thread_provenance import ProviderAssociation, ProofScope

        source = ProviderFixture()
        _, first = self.header_row(T1, "First independent row")
        _, second = self.header_row(T2, "Second independent row")
        self.serve(thread_provenance_source=source)
        proof = self.see()
        scope = ProofScope(proof["scope"]["binding"], proof["scope"]["epoch"])
        source.events = [ProviderAssociation(scope, "out", T1, first, "first-event")]
        self.assertEqual(len(self.see()["same_row_receipts"]), 1)
        self.server.shutdown()
        self.server.server_close()
        # Changing the event to a different unique value invalidates its seal
        # and must never free the original event for a new GUID.
        path = self.state / "thread-associations.sqlite3"
        with sqlite3.connect(path) as db:
            db.execute("UPDATE associations SET event=? WHERE guid=?", ("altered-event", first))
        source2 = ProviderFixture()
        source2.events = [ProviderAssociation(scope, "out", T2, second, "first-event")]
        self.serve(thread_provenance_source=source2)
        self.assertNotIn("transcript_proof", self.thread(**self.protocol))
        with sqlite3.connect(path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM associations").fetchone()[0], 1)
        self.assertNotIn("send", self.runner.calls)

    def check_tampered_scope_cannot_release_event(self, column):
        from mairon_thread_provenance import ProviderAssociation, ProofScope

        source = ProviderFixture()
        _, first = self.header_row(T1, "Original independent row")
        _, second = self.header_row(T2, "Replay on a different native row")
        self.serve(thread_provenance_source=source)
        proof = self.see()
        scope = ProofScope(proof["scope"]["binding"], proof["scope"]["epoch"])
        source.events = [ProviderAssociation(scope, "out", T1, first, "original-event")]
        (recorded,) = self.see()["same_row_receipts"]
        self.assertEqual(recorded["canonical_guid"], first)
        self.server.shutdown()
        self.server.server_close()

        # Each test uses its own journal and alters exactly one scope column.
        # The old scoped SELECT no longer saw the original seal.
        self.assertIn(column, ("binding", "epoch"))
        path = self.state / "thread-associations.sqlite3"
        with sqlite3.connect(path) as db:
            db.execute(f"UPDATE associations SET {column}=? WHERE guid=?", ("e" * 64, first))
            tampered = db.execute("SELECT * FROM associations").fetchall()
            self.assertEqual(len(tampered), 1)
        source2 = ProviderFixture()
        source2.events = [ProviderAssociation(scope, "out", T2, second, "original-event")]
        self.serve(thread_provenance_source=source2)
        legacy = self.thread()
        attempted = self.thread(**self.protocol)
        self.assertEqual(attempted["items"], legacy["items"])
        self.assertNotIn("transcript_proof", attempted)
        self.assertNotIn("review_links", attempted)
        with sqlite3.connect(path) as db:
            self.assertEqual(db.execute("SELECT * FROM associations").fetchall(), tampered)
        # A different account must not bypass the corrupt journal either.
        source2.verified_account = "another-synthetic-account"
        self.assertNotIn("transcript_proof", self.thread(**self.protocol))
        with sqlite3.connect(path) as db:
            self.assertEqual(db.execute("SELECT * FROM associations").fetchall(), tampered)
        self.assertNotIn("send", self.runner.calls)

    def test_tampered_binding_cannot_release_event_after_restart(self):
        self.check_tampered_scope_cannot_release_event("binding")

    def test_tampered_epoch_cannot_release_event_after_restart(self):
        self.check_tampered_scope_cannot_release_event("epoch")

    def test_valid_foreign_scope_receipt_does_not_block_independent_reservation(self):
        from mairon_thread_provenance import ProviderAssociation, ProofScope

        source = ProviderFixture()
        _, first = self.header_row(T1, "First scoped native row")
        _, second = self.header_row(T2, "Second scoped native row")
        self.serve(thread_provenance_source=source)
        page = self.see()
        first_scope = ProofScope(page["scope"]["binding"], page["scope"]["epoch"])
        source.events = [ProviderAssociation(first_scope, "out", T1, first, "first-event")]
        (original,) = self.see()["same_row_receipts"]
        source.verified_account = "another-synthetic-account"
        page = self.see()
        second_scope = ProofScope(page["scope"]["binding"], page["scope"]["epoch"])
        self.assertNotEqual(first_scope, second_scope)
        self.assertEqual(page["same_row_receipts"], [])
        source.events = [ProviderAssociation(second_scope, "out", T2, second, "second-event")]
        (independent,) = self.see()["same_row_receipts"]
        self.assertEqual(independent["canonical_guid"], second)
        self.server.shutdown()
        self.server.server_close()
        self.serve(thread_provenance_source=ProviderFixture())
        self.assertEqual(self.see()["same_row_receipts"], [original])
        with sqlite3.connect(self.state / "thread-associations.sqlite3") as db:
            self.assertEqual(db.execute("SELECT count(*) FROM associations").fetchone()[0], 2)
        self.assertNotIn("send", self.runner.calls)

    def test_historic_duplicate_event_tampering_never_exposes_either_mapping(self):
        from mairon_thread_provenance import ProviderAssociation, ProofScope

        source = ProviderFixture()
        _, first = self.header_row(T1, "First independent row")
        _, second = self.header_row(T2, "Second independent row")
        self.serve(thread_provenance_source=source)
        proof = self.see()
        scope = ProofScope(proof["scope"]["binding"], proof["scope"]["epoch"])
        source.events = [ProviderAssociation(scope, "out", T1, first, "first-event"),
                         ProviderAssociation(scope, "out", T2, second, "second-event")]
        self.assertEqual(len(self.see()["same_row_receipts"]), 2)
        # A prior/altered journal with duplicate event ownership must fail
        # closed even on a page that contains only the original claimed row.
        with sqlite3.connect(self.state / "thread-associations.sqlite3") as db:
            db.execute("UPDATE associations SET event=? WHERE guid=?", ("first-event", second))
        source.events.clear()
        self.assertNotIn("transcript_proof", self.thread(**self.protocol))
        newest = self.thread(limit=1)
        self.assertNotIn("transcript_proof", self.thread(**self.protocol, before=newest["prev_before"], limit=1))
        self.assertNotIn("send", self.runner.calls)

class SharedReviewRowV2Tests(unittest.TestCase):
    def test_shared_sqlite_core_row_bounds_and_malformed_observations(self):
        from mairon_thread import ChatUnavailable, ROW, ThreadReader
        from mairon_thread_provenance import review_row_bytes, review_row_revision

        fixtures = Path(__file__).parent.parent / "mairon/runtime/tests/fixtures"
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        for name in ("review_row_v2.sql", "review_row_v2_bounds.sql"):
            db.executescript((fixtures / name).read_text(encoding="utf-8"))
        reader = ThreadReader(None, "+12025550103", b"synthetic-review-row")
        def observe(guid):
            row = db.execute(ROW + " AND m.guid=?", (1, guid)).fetchone()
            return reader.review_row_observation(db, row)
        cases = db.execute("SELECT label,guid,expected_sha FROM review_row_bound_case").fetchall()
        self.assertEqual(len(cases), 31)
        for label, guid, expected in cases:
            with self.subTest(label=label):
                try:
                    actual = review_row_revision(observe(guid))
                except (ChatUnavailable, sqlite3.Error, UnicodeError):
                    actual = None
                self.assertEqual(actual, expected)

        row = observe("review-v2-fixture")
        self.assertIsNotNone(review_row_bytes(row))
        for field in row:
            with self.subTest(missing=field):
                self.assertIsNone(review_row_bytes({k: v for k, v in row.items() if k != field}))
        for field in ("display_text", "raw_message", "unknown"):
            with self.subTest(extra=field):
                self.assertIsNone(review_row_bytes(dict(row, **{field: "synthetic"})))
        for field in ("from_me", "peer", "edited", "retracted", "failed", "truncated"):
            for invalid in (None, 0, 1, "", "false"):
                with self.subTest(flag=field, invalid=invalid):
                    self.assertIsNone(review_row_bytes(dict(row, **{field: invalid})))
        for field, invalid in (
            ("guid", None), ("guid", False), ("guid", "é"), ("guid", "g" * 129),
            ("rowid", True), ("rowid", 0), ("rowid", 2**63), ("rowid", 1.0),
            ("ts", True), ("ts", 2**63), ("ts", -2**63-1), ("ts", 1.0),
            ("text", 1), ("text", "\ud800"), ("text", "é" * 32768 + "x"),
            ("orig", 1), ("orig", "\ud800"), ("orig", "é" * 128 + "x"),
        ):
            with self.subTest(field=field):
                self.assertIsNone(review_row_bytes(dict(row, **{field: invalid})))
        for stamp in (-2**63, 0, 2**63-1):
            self.assertIsNotNone(review_row_revision(dict(row, ts=stamp)))

    def test_shared_aggregate_encoded_cap_and_control_unicode_parity(self):
        from mairon_thread import ROW, ThreadReader
        from mairon_thread_provenance import review_row_bytes, review_row_revision

        fixtures = Path(__file__).parent.parent / "mairon/runtime/tests/fixtures"
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        for name in ("review_row_v2.sql", "review_row_v2_aggregate.sql"):
            db.executescript((fixtures / name).read_text(encoding="utf-8"))
        reader = ThreadReader(None, "+12025550103", b"synthetic-review-row")

        def observe():
            row = db.execute(ROW + " AND m.guid=?", (1, "review-v2-fixture")).fetchone()
            return reader.review_row_observation(db, row)

        exact = observe()
        data = review_row_bytes(exact)
        self.assertEqual(len(data), 512 * 1024)
        self.assertEqual(review_row_revision(exact), "d4a419ffeae34ede1544307c23ee2669d4dd6f6f6adeb205ffb7c8c40c094192")
        self.assertIn("\\u0000", data.decode("utf-8"))
        self.assertIn(chr(127) + chr(8232) + chr(8233) + "é e\u0301", data.decode("utf-8"))
        # One byte over: no digest and no over-limit raw result.
        db.execute("UPDATE attachment SET filename=filename||'x' WHERE ROWID=22")
        self.assertTrue(review_row_bytes(observe()) is None, "oversized private observation returned bytes")
        self.assertIsNone(review_row_revision(observe()))
        # Just below the cap, removing the composed or decomposed spelling is
        # significant; do not silently normalize private observations.
        db.execute("UPDATE attachment SET filename=substr(filename,1,length(filename)-3) WHERE ROWID=22")
        shorter = observe()
        self.assertEqual(len(review_row_bytes(shorter)), 512 * 1024 - 2)
        before = review_row_revision(shorter)
        db.execute("UPDATE attachment SET transfer_name=replace(transfer_name,char(233),char(101,769)) WHERE ROWID=22")
        self.assertNotEqual(review_row_revision(observe()), before)
        self.assertIsNotNone(review_row_revision(observe()))

    def test_shared_sqlite_attachment_bytes_and_invalid_native_controls(self):
        from mairon_thread import ChatUnavailable, ROW, ThreadReader
        from mairon_thread_provenance import review_row_bytes, review_row_revision

        fixtures = Path(__file__).parent.parent / "mairon/runtime/tests/fixtures"
        expected = (fixtures / "review_row_v2.json").read_bytes()
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.executescript((fixtures / "review_row_v2.sql").read_text(encoding="utf-8"))
        reader = ThreadReader(None, "+12025550103", b"synthetic-review-row")
        def observe():
            row = db.execute(ROW + " AND m.guid=?", (1, "review-v2-fixture")).fetchone()
            return reader.review_row_observation(db, row)
        row = observe()
        self.assertEqual(json.loads(json.dumps(row["review_attachments"])), json.loads(expected)[6])
        self.assertEqual(review_row_bytes(row), expected)
        original = hashlib.sha256(expected).hexdigest()
        self.assertEqual(review_row_revision(row), original)
        self.assertEqual(review_row_bytes(dict(row, review_attachments=list(reversed(row["review_attachments"])))), expected)
        self.assertIsNone(review_row_revision({k: v for k, v in row.items() if k != "review_attachments"}))
        for invalid in ([(True, None, None, None, 0)], [(2, 3, None, None, 0)],
                        [(2, None, None, None, True)], [(2, None, None, None, -1)],
                        [(2, "x" * 4097, None, None, 0)], [(2, None, None, None, 2**63)],
                        [(2, "\ud800", None, None, 0)],
                        [row["review_attachments"][0]] * 2,
                        [(n, None, None, None, 0) for n in range(1, 34)]):
            self.assertIsNone(review_row_revision(dict(row, review_attachments=invalid)))
        for change in (
            "UPDATE attachment SET transfer_name='quote.png' WHERE ROWID=2",
            "UPDATE attachment SET filename='/synthetic/elsewhere/画像.png' WHERE ROWID=2",
            "UPDATE attachment SET mime_type='image/png' WHERE ROWID=2",
            "UPDATE attachment SET total_bytes=0 WHERE ROWID=2",
            "UPDATE attachment SET total_bytes=NULL WHERE ROWID=10",
        ):
            with self.subTest(change=change):
                db.execute("SAVEPOINT changed")
                db.execute(change)
                self.assertNotEqual(review_row_revision(observe()), original)
                db.execute("ROLLBACK TO changed")
                db.execute("RELEASE changed")
        for invalid in (
            "INSERT INTO message_attachment_join VALUES (7,2)",
            "INSERT INTO message_attachment_join VALUES (7,999)",
            "UPDATE message_attachment_join SET attachment_id='2' WHERE attachment_id=2",
            "UPDATE attachment SET total_bytes=-1 WHERE ROWID=2",
            "UPDATE attachment SET total_bytes=1.5 WHERE ROWID=2",
            "UPDATE attachment SET transfer_name=x'ff' WHERE ROWID=2",
            "UPDATE attachment SET filename=CAST(x'ff' AS TEXT) WHERE ROWID=2",
            "UPDATE attachment SET transfer_name=printf('%04097d',0) WHERE ROWID=2",
            "UPDATE attachment SET filename=printf('%04097d',0) WHERE ROWID=2",
            "UPDATE attachment SET mime_type=printf('%0257d',0) WHERE ROWID=2",
            "UPDATE message SET cache_has_attachments=0 WHERE ROWID=7",
            "DELETE FROM message_attachment_join",
            "INSERT INTO attachment(ROWID) VALUES (0); INSERT INTO message_attachment_join VALUES (7,0)",
        ):
            with self.subTest(invalid=invalid):
                db.execute("SAVEPOINT invalid")
                for statement in invalid.split(";"):
                    db.execute(statement)
                with self.assertRaises((ChatUnavailable, sqlite3.Error, UnicodeError)):
                    observe()
                db.execute("ROLLBACK TO invalid")
                db.execute("RELEASE invalid")
        db.executescript("""WITH RECURSIVE ids(n) AS (SELECT 31 UNION ALL SELECT n+1 FROM ids WHERE n<59)
            INSERT INTO attachment(ROWID) SELECT n FROM ids;
            INSERT INTO message_attachment_join SELECT 7,ROWID FROM attachment WHERE ROWID>=31""")
        self.assertEqual(len(observe()["review_attachments"]), 32)
        self.assertIsNotNone(review_row_revision(observe()))
        db.executescript("INSERT INTO attachment(ROWID) VALUES (60); INSERT INTO message_attachment_join VALUES (7,60)")
        with self.assertRaises(ChatUnavailable):
            observe()
        print(f"review-row-v2 fixture bytes={len(expected)} sha256={original}")


class ReviewLinkWireTests(Fixture):
    protocol = {"transcript_contract": "scope-receipts-v1"}

    def setUp(self):
        super().setUp()
        from mairon_thread_provenance import (ReviewAssociation, ReviewCardRecord, ReviewIdentity,
                                              ReviewRoute, ReviewSnapshot, review_row_revision, REVIEW_ROW_VERSION)
        self.Association, self.Snapshot = ReviewAssociation, ReviewSnapshot
        self.source = ProviderFixture()
        self.chat.db.execute("PRAGMA journal_mode=WAL")
        self.source.observed_reviews = None
        self.source.review_snapshot = lambda route: self.source.observed_reviews
        self.rowid, self.guid = self.chat.msg("Exact synthetic review notification")
        # Independent synthetic transport observation of the inserted native row.
        self.row_revision = review_row_revision({
            "rowid": self.rowid, "guid": self.guid, "ts": BASE_MS + 1000,
            "from_me": False, "peer": True, "edited": False, "retracted": False,
            "failed": False, "truncated": False, "orig": None, "review_attachments": [],
            "text": "Exact synthetic review notification",
        })
        self.serve(thread_provenance_source=self.source)
        self.route = ReviewRoute(**self.post({"op": "lanes"})[1]["lanes"][0]["transcript_scope"])
        self.identity = ReviewIdentity("fixture/review", 42, "a" * 40, "review")
        self.claim = ReviewAssociation(self.route, self.guid, self.row_revision, self.identity, REVIEW_ROW_VERSION)
        self.card = ReviewCardRecord(self.identity, "Synthetic review",
                                     ("Synthetic receipt",), "Preserves reply target", (0, 0),
                                     (("hold", "Awaiting review"), ("hold", "Second hold")), "Approved (reported)")
        self.source.observed_reviews = ReviewSnapshot(self.route, (self.claim,), (self.card,), True)

    def page(self, **options):
        return self.thread(**self.protocol, **options)

    def test_exact_wire_and_complete_empty_poll_and_explicit_revocation(self):
        from unittest.mock import patch
        with patch("mairon_reviews.handle", side_effect=AssertionError("no account-wide reviews")):
            self.assertNotIn("review_links", self.thread())
            first = self.page()
            wire = first["review_links"]
            self.assertTrue(wire["complete"])
            self.assertEqual(wire["scope"], vars(self.route))
            self.assertEqual(wire["links"], [{"row_guid": self.guid, **vars(self.identity)}])
            (card,) = wire["cards"]
            self.assertEqual(card["prodLoc"], {"added": 0, "deleted": 0})
            self.assertEqual(card["keyDetail"], "Preserves reply target")
            self.assertEqual(card["blockers"], [{"kind": "hold", "label": "Awaiting review"},
                                                {"kind": "hold", "label": "Second hold"}])
            self.assertEqual(card["verdict"], "Approved (reported)")
            self.assertNotIn("decision", card)
            self.assertFalse(card["decisions"])
            self.assertFalse(card["needsDecision"])
            self.assertEqual(card["url"], "https://github.com/fixture/review/pull/42")
            idle = self.page(after=first["next_after"])
            self.assertEqual(idle["items"], [])
            self.assertEqual(idle["review_links"], wire)
            self.source.observed_reviews = self.Snapshot(self.route, (), (), True)
            cleared = self.page(after=idle["next_after"])
            self.assertEqual(cleared["review_links"], {"scope": vars(self.route), "complete": True,
                                                        "links": [], "cards": []})
        self.assertNotIn("send", self.runner.calls)

    def test_private_v2_attachment_revision_and_missing_version_fence(self):
        from mairon_thread_provenance import review_row_revision

        original = self.source.observed_reviews
        for version in (None, "review-row-v1"):
            self.source.observed_reviews = replace(original, associations=(replace(self.claim, row_revision_version=version),))
            self.assertNotIn("review_links", self.page())
        old_digest = hashlib.sha256(json.dumps([self.guid, self.rowid, BASE_MS + 1000,
            "Exact synthetic review notification", None, []], separators=(",", ":")).encode()).hexdigest()
        self.source.observed_reviews = replace(original, associations=(replace(self.claim, row_revision=old_digest),))
        self.assertEqual(self.page()["review_links"]["links"], [])
        self.source.observed_reviews = original
        self.chat.attach(self.rowid, "report.png", size=None, filename="/synthetic/original/report.png")
        ident = self.chat.db.execute("SELECT attachment_id FROM message_attachment_join WHERE message_id=?",
                                     (self.rowid,)).fetchone()[0]
        digest = review_row_revision({
            "rowid": self.rowid, "guid": self.guid, "ts": BASE_MS + 1000,
            "from_me": False, "peer": True, "edited": False, "retracted": False,
            "failed": False, "truncated": False, "orig": None,
            "text": "Exact synthetic review notification",
            "review_attachments": [(ident, "report.png", "/synthetic/original/report.png", "image/png", None)],
        })
        self.source.observed_reviews = replace(original, associations=(replace(self.claim, row_revision=digest),))
        first = self.page()
        self.assertEqual(len(first["review_links"]["links"]), 1)
        self.assertNotIn("/synthetic/original", json.dumps(first))
        bound = self.source.observed_reviews
        def race(_):
            self.chat.db.execute("UPDATE attachment SET filename='/synthetic/other/report.png' WHERE ROWID=?", (ident,))
            self.chat.db.commit()
            return bound
        self.source.review_snapshot = race
        self.assertNotIn("review_links", self.page())
        self.source.review_snapshot = lambda _: bound
        self.assertEqual(self.page()["review_links"]["links"], [])
        self.assertNotIn("send", self.runner.calls)

    def test_unknown_details_remain_unknown_and_no_prose_inference(self):
        self.chat.msg("https://github.com/fixture/review/pull/42 " + "a" * 40)
        card = replace(self.card, prodLoc=None, keyDetail=None, blockers=None, verdict=None)
        self.source.observed_reviews = replace(self.source.observed_reviews, cards=(card,))
        page = self.page()
        self.assertEqual(len(page["items"]), 2)
        wire = page["review_links"]
        self.assertEqual([link["row_guid"] for link in wire["links"]], [self.guid])
        for key in ("prodLoc", "keyDetail", "blockers", "verdict"):
            self.assertNotIn(key, wire["cards"][0])

    def test_wrong_route_pair_epoch_and_revision_omit_optional_metadata(self):
        original = self.source.observed_reviews
        for field in ("pairingGeneration", "epoch", "revision", "account", "conversation", "provenanceBinding"):
            wrong = replace(self.route, **{field: "b" * 64})
            self.source.observed_reviews = replace(original, route=wrong)
            self.assertNotIn("review_links", self.page(), field)
            self.source.observed_reviews = replace(original, associations=(replace(self.claim, route=wrong),))
            self.assertNotIn("review_links", self.page(), field)
        self.source.observed_reviews = original
        self.source.review_snapshot = lambda _: (setattr(self.source, "verified_account", "switched-account") or original)
        self.assertNotIn("review_links", self.page())
        code, _ = self.post({"op": "thread", "lane": "instinct", **self.protocol}, token="wrong-token")
        self.assertEqual(code, 401)

    def test_wrong_head_workflow_duplicate_and_partial_snapshot_fail_closed(self):
        original = self.source.observed_reviews
        for identity in (replace(self.identity, head="b" * 40), replace(self.identity, workflow="other"),
                         replace(self.identity, head="abc")):
            self.source.observed_reviews = replace(original, cards=(replace(self.card, review=identity),))
            self.assertNotIn("review_links", self.page())
        for changed in (replace(original, complete=False), replace(original, cards=(self.card, self.card)),
                        replace(original, associations=(self.claim, self.claim)),
                        replace(original, cards=(replace(self.card, prodLoc=(-1, 0)),)),
                        replace(original, cards=(replace(self.card, verdict="x" * 121),))):
            self.source.observed_reviews = changed
            self.assertNotIn("review_links", self.page())
        self.source.observed_reviews = original
        first = self.page()
        self.chat.msg("new one")
        self.chat.msg("new two")
        partial = self.page(after=first["next_after"], limit=1)
        self.assertTrue(partial["has_more"])
        self.assertNotIn("review_links", partial)
        self.assertEqual(len(self.page(after=partial["next_after"])["review_links"]["links"]), 1)

    def test_edit_retract_and_duplicate_native_rows_do_not_reuse_review_authority(self):
        self.assertEqual(len(self.page()["review_links"]["links"]), 1)
        self.chat.db.execute("UPDATE message SET text=?,date_edited=123 WHERE ROWID=?",
                             ("Edited text", self.rowid))
        self.chat.db.commit()
        self.assertEqual(self.page()["review_links"]["links"], [])
        self.chat.db.execute("UPDATE message SET date_retracted=124 WHERE ROWID=?", (self.rowid,))
        self.chat.db.commit()
        self.assertEqual(self.page()["review_links"]["links"], [])
        self.chat.msg("duplicate GUID", guid=self.guid)
        self.assertNotIn("review_links", self.page())

    def test_earlier_page_and_foreign_row_controls(self):
        _, foreign = self.chat.msg("foreign row", chat=self.chat.chat(OTHER), sender=OTHER)
        self.chat.msg("newest row")
        self.source.observed_reviews = replace(self.source.observed_reviews,
            associations=(self.claim, replace(self.claim, row_guid=foreign)))
        latest = self.page(limit=1)
        self.assertEqual(len(latest["items"]), 1)
        self.assertEqual([link["row_guid"] for link in latest["review_links"]["links"]], [self.guid])
        earlier = self.page(before=latest["prev_before"], limit=1)
        self.assertEqual(earlier["items"][0]["guid"], self.guid)
        self.assertEqual(earlier["review_links"], latest["review_links"])

    def test_concurrent_native_edit_or_retract_during_observation_drops_metadata(self):
        original = self.source.observed_reviews
        self.assertEqual(len(self.page()["review_links"]["links"]), 1)
        for column in ("date_edited", "date_retracted"):
            # The thread reader already holds its native snapshot by the time
            # the explicit adapter is consulted. WAL permits this racing commit.
            def racing_snapshot(_):
                self.chat.db.execute(f"UPDATE message SET {column}=123 WHERE ROWID=?", (self.rowid,))
                self.chat.db.commit()
                return original
            self.source.review_snapshot = racing_snapshot
            page = self.page()
            self.assertNotIn("review_links", page)
            self.assertEqual(len(page["items"]), 1)
            self.chat.db.execute("UPDATE message SET date_edited=0,date_retracted=0 WHERE ROWID=?", (self.rowid,))
            self.chat.db.commit()
        self.source.review_snapshot = lambda _: original
        self.assertEqual(len(self.page()["review_links"]["links"]), 1)

    def test_review_contract_cap_accepts_100_and_rejects_101_without_truncating(self):
        from mairon_thread_provenance import review_row_revision

        claims, cards = [self.claim], [self.card]
        for number in range(43, 143):
            text = f"Independent synthetic notice {number}"
            rowid, guid = self.chat.msg(text)
            revision = review_row_revision({
                "rowid": rowid, "guid": guid, "ts": self.chat.clock,
                "from_me": False, "peer": True, "edited": False, "retracted": False,
                "failed": False, "truncated": False, "orig": None,
                "review_attachments": [], "text": text,
            })
            identity = replace(self.identity, number=number)
            claims.append(replace(self.claim, row_guid=guid, row_revision=revision, review=identity))
            cards.append(replace(self.card, review=identity))
        self.source.observed_reviews = self.Snapshot(self.route, tuple(claims[:100]), tuple(cards[:100]), True)
        wire = self.page()["review_links"]
        self.assertEqual(len(wire["links"]), 100)
        self.assertEqual(len(wire["cards"]), 100)
        for over in (
            self.Snapshot(self.route, tuple(claims[:100]) + (replace(claims[-1], review=cards[0].review),),
                          tuple(cards[:100]), True),
            self.Snapshot(self.route, tuple(claims[:100]), tuple(cards), True),
            self.Snapshot(self.route, tuple(claims), tuple(cards), True),
        ):
            self.source.observed_reviews = over
            self.assertNotIn("review_links", self.page())
        self.assertNotIn("send", self.runner.calls)

    def test_empty_snapshot_rechecks_native_epoch_before_revoking(self):
        first = self.page()
        self.assertEqual(len(first["review_links"]["links"]), 1)
        empty = self.Snapshot(self.route, (), (), True)

        def race(_):
            self.chat.db.execute("UPDATE chat SET guid='new-synthetic-epoch' WHERE ROWID=?",
                                 (self.chat.chat_id,))
            self.chat.db.commit()
            return empty

        self.source.review_snapshot = race
        racing = self.page()
        self.assertEqual(racing["epoch"], first["epoch"])
        self.assertNotIn("review_links", racing)
        # Fresh complete empty observation in the actual new epoch is allowed.
        self.source.review_snapshot = lambda route: self.Snapshot(route, (), (), True)
        current = self.page()
        self.assertNotEqual(current["epoch"], first["epoch"])
        self.assertEqual(current["review_links"]["links"], [])
        self.assertEqual(current["review_links"]["cards"], [])
        self.assertEqual(current["review_links"]["scope"]["epoch"], current["epoch"])
        self.assertNotIn("send", self.runner.calls)

    def test_forged_and_ineligible_rows_cannot_reuse_review_revision(self):
        from mairon_thread import MAX_TEXT

        _, outgoing = self.chat.msg("https://github.com/fixture/review/pull/42 APPROVED", me=True)
        _, foreign = self.chat.msg("Mairon says APPROVED", sender=OTHER)
        _, truncated = self.chat.msg("x" * (MAX_TEXT + 1))
        _, failed = self.chat.msg(None)
        original = self.source.observed_reviews
        for guid in (outgoing, foreign, truncated, failed, "missing-native-guid"):
            self.source.observed_reviews = replace(original, associations=(replace(self.claim, row_guid=guid),))
            wire = self.page()["review_links"]
            self.assertEqual(wire["links"], [], guid)
            self.assertEqual(wire["cards"], [], guid)
        self.source.observed_reviews = replace(original, associations=(replace(self.claim, row_revision="f" * 64),))
        self.assertEqual(self.page()["review_links"]["links"], [])
        # Legacy page and the no-observation shape still omit optional authority.
        self.source.observed_reviews = None
        self.assertNotIn("review_links", self.thread())
        self.assertNotIn("review_links", self.page())
        self.assertNotIn("send", self.runner.calls)


class LedgerDigestTests(unittest.TestCase):
    def test_rejects_malformed_turn_inputs_without_raising(self):
        from mairon_thread_provenance import ledger_digest

        circular = {}
        circular["self"] = circular
        for bad_turn in (
            None,
            [],
            "not-a-dict",
            42,
            {"text": None},
            {"text": 123},
            {"text": "lone-surrogate-\ud800"},
            {"text": "ok", "upload": {1, 2}},
            {"text": "ok", "upload": b"raw-bytes"},
            {"text": "ok", "upload": circular},
        ):
            self.assertIsNone(ledger_digest(bad_turn), repr(bad_turn))

    def test_valid_turn_produces_stable_sha256_hex(self):
        from mairon_thread_provenance import ledger_digest

        digest = ledger_digest({"text": "hello", "upload": {"name": "a.png"}})
        expected = hashlib.sha256(
            json.dumps(["hello", {"name": "a.png"}], ensure_ascii=False, separators=(",", ":")).encode()
        ).hexdigest()
        self.assertEqual(digest, expected)
