"""Offline edge-case unit tests for scripts/mairon_decision_delivery.py."""

from __future__ import annotations

import json
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import mairon_decision_delivery as dd

HEAD_40 = "a" * 40
HEAD_64 = "B" * 64


def _req(
    repo: str = "jleechanorg/mairon",
    number: int = 1,
    head: str = HEAD_40,
    **extra: object,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "repository": repo,
        "number": number,
        "head": head,
    }
    payload.update(extra)
    return payload


def _journal_with_record(
    key: str,
    *,
    state: str = "pending",
    repository: str = "jleechanorg/mairon",
    number: int = 1,
    head: str = HEAD_40,
    channels: dict[str, dict[str, object]] | None = None,
) -> dict[str, object]:
    return {
        "version": 1,
        "decisions": {
            key: {
                "id": key,
                "state": state,
                "repository": repository,
                "number": number,
                "head": head,
                "channels": channels
                if channels is not None
                else {name: {"state": "not_attempted"} for name in dd.CHANNELS},
            }
        },
    }


class MaironDecisionDeliveryEdgeTests(unittest.TestCase):
    def test_is_valid_identity_accepts_40_and_64_char_hex_heads(self) -> None:
        self.assertTrue(dd._is_valid_identity("org/repo", 1, HEAD_40))
        self.assertTrue(dd._is_valid_identity("org/repo", 42, HEAD_64))

    def test_is_valid_identity_rejects_malformed_inputs(self) -> None:
        bad_cases = [
            ("", 1, HEAD_40),
            ("   ", 1, HEAD_40),
            (None, 1, HEAD_40),
            ("org/repo", True, HEAD_40),
            ("org/repo", False, HEAD_40),
            ("org/repo", 0, HEAD_40),
            ("org/repo", -5, HEAD_40),
            ("org/repo", 1.0, HEAD_40),
            ("org/repo", "1", HEAD_40),
            ("org/repo", 1, "a" * 39),
            ("org/repo", 1, "a" * 41),
            ("org/repo", 1, "a" * 63),
            ("org/repo", 1, "a" * 65),
            ("org/repo", 1, "z" * 40),
            ("org/repo", 1, None),
        ]
        for repo, number, head in bad_cases:
            with self.subTest(repo=repo, number=number, head=head):
                self.assertFalse(dd._is_valid_identity(repo, number, head))

    def test_decision_id_is_case_insensitive_for_head(self) -> None:
        lower_id = dd.decision_id("org/repo", 7, "ab" * 20)
        upper_id = dd.decision_id("org/repo", 7, "AB" * 20)
        other_id = dd.decision_id("org/repo", 8, "ab" * 20)
        self.assertEqual(lower_id, upper_id)
        self.assertNotEqual(lower_id, other_id)

    def test_channel_status_reports_partial_configuration(self) -> None:
        status = dd.channel_status({"ios_push": lambda _: True})
        self.assertEqual(
            status,
            {"ios_push": "configured", "instinct_imessage": "unconfigured"},
        )

    def test_paths_creates_private_nested_dir_and_rejects_symlink_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            nested = Path(tmp) / "a" / "b"
            journal, lock = dd._paths(nested)
            self.assertEqual(stat.S_IMODE(nested.stat().st_mode), 0o700)
            self.assertEqual(journal.name, "decision-deliveries.json")
            self.assertEqual(lock.name, "decision-deliveries.lock")

            lock.symlink_to(Path(tmp) / "target")
            with self.assertRaises(dd.DecisionDeliveryError):
                dd._paths(nested)

    def test_read_rejects_corrupt_or_invalid_journal_shapes(self) -> None:
        key = dd.decision_id("jleechanorg/mairon", 1, HEAD_40)
        bad_payloads = [
            "{not-json",
            json.dumps({"version": 1}),
            json.dumps({"version": 1, "decisions": {}, "extra": 1}),
            json.dumps({"version": True, "decisions": {}}),
            json.dumps({"version": 1, "decisions": []}),
            json.dumps(
                {
                    "version": 1,
                    "decisions": {
                        "wrong-key": {
                            "id": key,
                            "state": "pending",
                            "repository": "jleechanorg/mairon",
                            "number": 1,
                            "head": HEAD_40,
                            "channels": {
                                c: {"state": "not_attempted"} for c in dd.CHANNELS
                            },
                        }
                    },
                }
            ),
            json.dumps(_journal_with_record(key, state="unknown")),
            json.dumps(_journal_with_record(key, channels={"ios_push": {"state": "not_attempted"}})),
            json.dumps(
                _journal_with_record(
                    key,
                    channels={
                        "ios_push": {"state": "bogus"},
                        "instinct_imessage": {"state": "not_attempted"},
                    },
                )
            ),
        ]
        for idx, raw in enumerate(bad_payloads):
            with self.subTest(case=idx), tempfile.TemporaryDirectory() as tmp:
                journal_path = Path(tmp) / "decision-deliveries.json"
                journal_path.write_text(raw, encoding="utf-8")
                with self.assertRaises(dd.DecisionDeliveryError):
                    dd._read(journal_path)

    def test_synchronize_rejects_invalid_transports_and_non_dict_request(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            with self.assertRaises(ValueError):
                dd.synchronize(state, [_req()], transports={"sms": lambda _: True})
            with self.assertRaises(ValueError):
                dd.synchronize(state, [_req()], transports={"ios_push": "not-callable"})  # type: ignore[dict-item]
            with self.assertRaises(ValueError):
                dd.synchronize(state, ["not-a-dict"])  # type: ignore[list-item]

    def test_alert_omits_extra_fields_and_normalizes_head_case(self) -> None:
        captured: list[dict[str, str]] = []
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            req = _req(
                number=99,
                head=HEAD_64,
                title="Secret title",
                body="Secret body",
                owner="alice",
            )
            dd.synchronize(
                state,
                [req],
                transports={
                    "ios_push": lambda alert: captured.append(alert) or True,
                },
            )
            identifier = dd.decision_id("jleechanorg/mairon", 99, HEAD_64)
            dd.wait_for_deliveries(state, identifier)

            self.assertEqual(len(captured), 1)
            self.assertEqual(
                captured[0],
                {
                    "decision_id": identifier,
                    "kind": "review_decision",
                    "repository": "jleechanorg/mairon",
                    "number": "99",
                    "head": HEAD_64.lower(),
                },
            )

    def test_duplicate_requests_collapse_to_single_record(self) -> None:
        calls: list[str] = []
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            pending = dd.synchronize(
                state,
                [_req(number=12, head=HEAD_40.upper()), _req(number=12, head=HEAD_40.lower())],
                transports={"ios_push": lambda a: calls.append(a["decision_id"]) or True},
            )
            identifier = dd.decision_id("jleechanorg/mairon", 12, HEAD_40)
            dd.wait_for_deliveries(state, identifier)

            self.assertEqual(len(pending), 1)
            self.assertEqual(calls, [identifier])

    def test_truthy_non_bool_and_exception_transports_persist_as_failed(self) -> None:
        def raise_err(_: dict[str, str]) -> bool:
            raise RuntimeError("boom")

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            dd.synchronize(
                state,
                [_req(number=15)],
                transports={
                    "ios_push": lambda _: 1,  # type: ignore[return-value]
                    "instinct_imessage": raise_err,
                },
            )
            identifier = dd.decision_id("jleechanorg/mairon", 15, HEAD_40)
            dd.wait_for_deliveries(state, identifier)

            rows = dd.pending_decisions(state)
            self.assertEqual(len(rows), 1)
            self.assertEqual(
                rows[0]["channels"],
                {
                    "ios_push": {"state": "failed"},
                    "instinct_imessage": {"state": "failed"},
                },
            )

    def test_budget_cap_defers_full_pair_without_partial_send(self) -> None:
        sent: list[tuple[str, str]] = []

        def make_transport(name: str):
            def _send(alert: dict[str, str]) -> bool:
                sent.append((alert["number"], name))
                return True

            return _send

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            requests = [_req(number=i) for i in range(1, 6)]
            transports = {
                "ios_push": make_transport("ios_push"),
                "instinct_imessage": make_transport("instinct_imessage"),
            }
            with patch.object(dd, "_MAX_ATTEMPTS_PER_REFRESH", 8):
                dd.synchronize(state, requests, transports=transports)
            for i in range(1, 6):
                dd.wait_for_deliveries(state, dd.decision_id("jleechanorg/mairon", i, HEAD_40))

            by_num = {r["number"]: r["channels"] for r in dd.pending_decisions(state)}
            self.assertEqual(len(sent), 8)
            self.assertEqual(
                by_num[5],
                {
                    "ios_push": {"state": "not_attempted"},
                    "instinct_imessage": {"state": "not_attempted"},
                },
            )

    def test_cancelled_record_is_not_dispatched_and_pending_strips_process_id(self) -> None:
        called = False

        def _send(_: dict[str, str]) -> bool:
            nonlocal called
            called = True
            return True

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            self.assertEqual(dd.pending_decisions(state), [])
            self.assertFalse((state / "decision-deliveries.json").exists())

            cancelled_key = dd.decision_id("jleechanorg/mairon", 20, HEAD_40)
            journal = _journal_with_record(cancelled_key, state="cancelled")
            (state / "decision-deliveries.json").write_text(
                json.dumps(journal), encoding="utf-8"
            )
            pending = dd.synchronize(
                state,
                [_req(number=20)],
                transports={"ios_push": _send},
            )
            self.assertEqual(pending, [])
            self.assertFalse(called)

            # Resolving unknown or cancelled decisions is a quiet no-op.
            dd.resolve(state, "jleechanorg/mairon", 999, HEAD_40)
            dd.resolve(state, "jleechanorg/mairon", 20, HEAD_40)
            saved = dd._read(state / "decision-deliveries.json")
            self.assertEqual(saved["decisions"][cancelled_key]["state"], "cancelled")

    def test_pending_decisions_hides_internal_process_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            key = dd.decision_id("jleechanorg/mairon", 21, HEAD_40)
            journal = _journal_with_record(
                key,
                state="pending",
                channels={
                    "ios_push": {"state": "dispatching", "process_id": "secret-pid"},
                    "instinct_imessage": {"state": "not_attempted"},
                },
            )
            (state / "decision-deliveries.json").write_text(
                json.dumps(journal), encoding="utf-8"
            )
            rows = dd.pending_decisions(state)
            self.assertEqual(len(rows), 1)
            self.assertEqual(
                rows[0]["channels"],
                {
                    "ios_push": {"state": "dispatching"},
                    "instinct_imessage": {"state": "not_attempted"},
                },
            )


if __name__ == "__main__":
    unittest.main()
