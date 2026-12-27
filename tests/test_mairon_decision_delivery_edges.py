"""Offline edge-case unit tests for scripts/mairon_decision_delivery.py."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import mairon_decision_delivery as dd  # noqa: E402

SHA40_LOWER = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"
SHA40_UPPER = SHA40_LOWER.upper()
SHA64_LOWER = "0123456789abcdef" * 4


def _sha40(n: int) -> str:
    return f"{n:040x}"


class DecisionDeliveryEdgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.state = Path(self._tmp.name) / "state"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_channel_status_partial_full_and_ignores_extra_keys(self) -> None:
        noop = lambda _payload: True  # noqa: E731
        self.assertEqual(
            dd.channel_status({"ios_push": noop}),
            {"ios_push": "configured", "instinct_imessage": "unconfigured"},
        )
        self.assertEqual(
            dd.channel_status({"ios_push": noop, "instinct_imessage": noop, "email": noop}),
            {"ios_push": "configured", "instinct_imessage": "configured"},
        )

    def test_decision_id_is_case_insensitive_on_head_and_sensitive_to_repo_and_number(self) -> None:
        self.assertEqual(
            dd.decision_id("org/repo", 7, SHA40_LOWER),
            dd.decision_id("org/repo", 7, SHA40_UPPER),
        )
        self.assertNotEqual(
            dd.decision_id("org/repo", 7, SHA40_LOWER),
            dd.decision_id("org/repo", 8, SHA40_LOWER),
        )
        self.assertNotEqual(
            dd.decision_id("org/repo", 7, SHA40_LOWER),
            dd.decision_id("org/other", 7, SHA40_LOWER),
        )

    def test_is_valid_identity_boundary_cases(self) -> None:
        self.assertTrue(dd._is_valid_identity("org/repo", 1, SHA40_LOWER))
        self.assertTrue(dd._is_valid_identity("org/repo", 1, SHA64_LOWER))
        for bad_repo, bad_num, bad_head in (
            (123, 1, SHA40_LOWER),
            ("", 1, SHA40_LOWER),
            ("   ", 1, SHA40_LOWER),
            ("org/repo", True, SHA40_LOWER),
            ("org/repo", False, SHA40_LOWER),
            ("org/repo", 0, SHA40_LOWER),
            ("org/repo", -3, SHA40_LOWER),
            ("org/repo", "1", SHA40_LOWER),
            ("org/repo", 1, "a" * 39),
            ("org/repo", 1, "a" * 41),
            ("org/repo", 1, "a" * 63),
            ("org/repo", 1, "a" * 65),
            ("org/repo", 1, "g" * 40),
        ):
            with self.subTest(repo=bad_repo, num=bad_num, head=bad_head):
                self.assertFalse(dd._is_valid_identity(bad_repo, bad_num, bad_head))

    def test_synchronize_rejects_unsupported_noncallable_transport_and_nondict_request(self) -> None:
        with self.assertRaisesRegex(ValueError, "Unsupported"):
            dd.synchronize(self.state, [], {"sms": lambda _p: True})
        with self.assertRaisesRegex(ValueError, "Unsupported"):
            dd.synchronize(self.state, [], {"ios_push": "not-callable"})  # type: ignore[dict-item]
        with self.assertRaisesRegex(ValueError, "Invalid active decision identity"):
            dd.synchronize(self.state, ["not-a-dict"], {})  # type: ignore[list-item]

    def test_sha256_head_lowercased_and_alert_excludes_extra_fields(self) -> None:
        seen: list[dict[str, str]] = []

        def transport(alert: dict[str, str]) -> bool:
            seen.append(dict(alert))
            return True

        req = {
            "repository": "org/repo",
            "number": 42,
            "head": SHA64_LOWER.upper(),
            "title": "Secret PR title",
            "body": "Secret body",
            "owner": "someone",
            "token": "ghp_secret",
        }
        items = dd.synchronize(self.state, [req], {"ios_push": transport})
        ident = dd.decision_id("org/repo", 42, SHA64_LOWER)
        dd.wait_for_deliveries(self.state, ident)

        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["head"], SHA64_LOWER)
        self.assertEqual(len(seen), 1)
        self.assertEqual(
            seen[0],
            {
                "decision_id": ident,
                "kind": "review_decision",
                "repository": "org/repo",
                "number": "42",
                "head": SHA64_LOWER,
            },
        )

    def test_refresh_budget_defers_whole_pair_until_next_refresh(self) -> None:
        sent: list[str] = []
        lock = threading.Lock()

        def transport(alert: dict[str, str]) -> bool:
            with lock:
                sent.append(alert["number"])
            return True

        requests = [
            {"repository": "org/repo", "number": i, "head": _sha40(i)}
            for i in range(1, 6)
        ]
        transports = {"ios_push": transport, "instinct_imessage": transport}

        first = dd.synchronize(self.state, requests, transports)
        for req in requests:
            dd.wait_for_deliveries(
                self.state, dd.decision_id(req["repository"], req["number"], req["head"])
            )

        by_num = {item["number"]: item for item in first}
        self.assertEqual(by_num[5]["channels"]["ios_push"]["state"], "not_attempted")
        self.assertEqual(by_num[5]["channels"]["instinct_imessage"]["state"], "not_attempted")
        self.assertEqual(sent.count("5"), 0)
        self.assertEqual(len(sent), 8)

        second = dd.synchronize(self.state, requests, transports)
        dd.wait_for_deliveries(self.state, dd.decision_id("org/repo", 5, _sha40(5)))
        by_num2 = {item["number"]: item for item in second}
        self.assertEqual(by_num2[5]["channels"]["ios_push"]["state"], "dispatching")
        self.assertEqual(by_num2[5]["channels"]["instinct_imessage"]["state"], "dispatching")
        self.assertEqual(sent.count("5"), 2)

    def test_slot_exhaustion_releases_reserved_slot_without_half_pair_send(self) -> None:
        calls: list[dict[str, str]] = []
        small_slots = threading.BoundedSemaphore(1)
        req = [{"repository": "org/repo", "number": 9, "head": _sha40(9)}]
        transports = {
            "ios_push": lambda p: (calls.append(p), True)[1],
            "instinct_imessage": lambda p: (calls.append(p), True)[1],
        }

        with patch.object(dd, "_SLOTS", small_slots):
            items = dd.synchronize(self.state, req, transports)

        self.assertEqual(calls, [])
        self.assertEqual(items[0]["channels"]["ios_push"]["state"], "not_attempted")
        self.assertEqual(items[0]["channels"]["instinct_imessage"]["state"], "not_attempted")
        # Reserved slot must have been released cleanly.
        self.assertTrue(small_slots.acquire(blocking=False))
        small_slots.release()

    def test_non_bool_truthy_and_raising_transports_persist_as_failed(self) -> None:
        req = [{"repository": "org/repo", "number": 11, "head": _sha40(11)}]

        def truthy_non_bool(_alert: dict[str, str]) -> int:  # type: ignore[return-value]
            return 1

        def boom(_alert: dict[str, str]) -> bool:
            raise RuntimeError("provider down")

        dd.synchronize(
            self.state,
            req,
            {"ios_push": truthy_non_bool, "instinct_imessage": boom},  # type: ignore[dict-item]
        )
        ident = dd.decision_id("org/repo", 11, _sha40(11))
        dd.wait_for_deliveries(self.state, ident)
        pending = dd.pending_decisions(self.state)
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["channels"]["ios_push"]["state"], "failed")
        self.assertEqual(pending[0]["channels"]["instinct_imessage"]["state"], "failed")

    def test_lock_symlink_fails_closed(self) -> None:
        self.state.mkdir(parents=True, exist_ok=True)
        target = self.state / "other.lock"
        target.write_text("", encoding="utf-8")
        (self.state / "decision-deliveries.lock").symlink_to(target)
        with self.assertRaises(dd.DecisionDeliveryError):
            dd.pending_decisions(self.state)

    def test_corrupt_and_malformed_journals_fail_closed(self) -> None:
        self.state.mkdir(parents=True, exist_ok=True)
        journal = self.state / "decision-deliveries.json"
        ident = dd.decision_id("org/repo", 3, _sha40(3))
        bad_payloads: list[bytes] = [
            b"{not json",
            b"\xff\xfe",
            json.dumps({"version": 1}).encode("utf-8"),
            json.dumps({"version": 1, "decisions": {}, "extra": 1}).encode("utf-8"),
            json.dumps(
                {
                    "version": 1,
                    "decisions": {
                        ident: {
                            "id": "mismatched-id",
                            "state": "pending",
                            "repository": "org/repo",
                            "number": 3,
                            "head": _sha40(3),
                            "channels": {
                                "ios_push": {"state": "not_attempted"},
                                "instinct_imessage": {"state": "not_attempted"},
                            },
                        }
                    },
                }
            ).encode("utf-8"),
            json.dumps(
                {
                    "version": 1,
                    "decisions": {
                        ident: {
                            "id": ident,
                            "state": "pending",
                            "repository": "org/repo",
                            "number": 3,
                            "head": _sha40(3),
                            "channels": {"ios_push": {"state": "not_attempted"}},
                        }
                    },
                }
            ).encode("utf-8"),
            json.dumps(
                {
                    "version": 1,
                    "decisions": {
                        ident: {
                            "id": ident,
                            "state": "pending",
                            "repository": "org/repo",
                            "number": 3,
                            "head": _sha40(3),
                            "channels": {
                                "ios_push": {"state": "bogus_state"},
                                "instinct_imessage": {"state": "not_attempted"},
                            },
                        }
                    },
                }
            ).encode("utf-8"),
        ]
        for raw in bad_payloads:
            with self.subTest(raw=raw[:40]):
                journal.write_bytes(raw)
                with self.assertRaises(dd.DecisionDeliveryError):
                    dd.pending_decisions(self.state)

    def test_pending_decisions_and_resolve_noop_on_fresh_or_resolved_records(self) -> None:
        self.assertEqual(dd.pending_decisions(self.state), [])
        self.assertFalse((self.state / "decision-deliveries.json").exists())

        reqs = [
            {"repository": "org/repo", "number": 1, "head": _sha40(1)},
            {"repository": "org/repo", "number": 2, "head": _sha40(2)},
        ]
        dd.synchronize(self.state, reqs, {})
        dd.resolve(self.state, "org/repo", 999, _sha40(999))
        dd.resolve(self.state, "org/repo", 1, _sha40(1))
        dd.resolve(self.state, "org/repo", 1, _sha40(1))

        remaining = dd.pending_decisions(self.state)
        self.assertEqual([item["number"] for item in remaining], [2])


if __name__ == "__main__":
    unittest.main()
