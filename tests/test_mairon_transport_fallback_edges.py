"""Offline edge-case tests for scripts.mairon_transport_fallback."""

from dataclasses import replace
import json
import os
from pathlib import Path
import tempfile
import unittest
import uuid

from scripts.mairon_transport_fallback import (
    BridgeSample,
    Claim,
    FixtureRouter,
    SlackBinding,
    Transport,
    bridge_observation,
    choose_transport,
)


def _sample(state: str, at: float = 100.0, *, authenticated: bool = True, exact_origin: bool = True) -> BridgeSample:
    return BridgeSample(state=state, at=at, authenticated=authenticated, exact_origin=exact_origin)


class BridgeObservationEdgeTests(unittest.TestCase):
    def test_empty_samples_returns_unknown(self):
        self.assertEqual(bridge_observation([], 100.0), "unknown")

    def test_exact_30s_freshness_boundary_for_ready_and_unavailable(self):
        for state in ("ready", "unavailable"):
            with self.subTest(state=state):
                self.assertEqual(bridge_observation([_sample(state, 70.0)], 100.0), state)
                self.assertEqual(bridge_observation([_sample(state, 100.0)], 100.0), state)
                self.assertEqual(bridge_observation([_sample(state, 69.99)], 100.0), "unknown")
                self.assertEqual(bridge_observation([_sample(state, 100.01)], 100.0), "unknown")

    def test_route_loss_requires_trusted_ready_baseline_and_bounded_gap(self):
        # Valid exact boundaries: second - first == 10, now - first == 30, baseline == first
        valid = [
            _sample("ready", 70.0),
            _sample("route_unreachable", 70.0),
            _sample("route_unreachable", 80.0),
        ]
        self.assertEqual(bridge_observation(valid, 100.0), "bridge_route_unreachable")

        cases = {
            "gap_too_large": [
                _sample("ready", 69.0),
                _sample("route_unreachable", 70.0),
                _sample("route_unreachable", 80.01),
            ],
            "non_increasing_pair": [
                _sample("ready", 70.0),
                _sample("route_unreachable", 80.0),
                _sample("route_unreachable", 80.0),
            ],
            "reversed_pair": [
                _sample("ready", 70.0),
                _sample("route_unreachable", 85.0),
                _sample("route_unreachable", 80.0),
            ],
            "baseline_after_first": [
                _sample("ready", 76.0),
                _sample("route_unreachable", 75.0),
                _sample("route_unreachable", 80.0),
            ],
            "baseline_not_ready": [
                _sample("unavailable", 70.0),
                _sample("route_unreachable", 75.0),
                _sample("route_unreachable", 80.0),
            ],
            "untrusted_baseline": [
                _sample("ready", 70.0, authenticated=False),
                _sample("route_unreachable", 75.0),
                _sample("route_unreachable", 80.0),
            ],
            "untrusted_first": [
                _sample("ready", 70.0),
                _sample("route_unreachable", 75.0, exact_origin=False),
                _sample("route_unreachable", 80.0),
            ],
            "first_too_old": [
                _sample("ready", 60.0),
                _sample("route_unreachable", 69.9),
                _sample("route_unreachable", 79.0),
            ],
        }
        for name, samples in cases.items():
            with self.subTest(case=name):
                self.assertEqual(bridge_observation(samples, 100.0), "unknown")

    def test_route_loss_with_non_bool_truthy_auth_flags_rejected(self):
        samples = [
            _sample("ready", 90.0, authenticated=1),  # type: ignore[arg-type]
            _sample("route_unreachable", 95.0),
            _sample("route_unreachable", 100.0),
        ]
        self.assertEqual(bridge_observation(samples, 100.0), "unknown")


class ChooseTransportEdgeTests(unittest.TestCase):
    def test_empty_samples_returns_none(self):
        self.assertIsNone(choose_transport([], 100.0))

    def test_exact_30s_freshness_boundary(self):
        self.assertEqual(choose_transport([_sample("ready", 70.0)], 100.0), Transport.IMESSAGE)
        self.assertEqual(choose_transport([_sample("unavailable", 70.0)], 100.0), Transport.SLACK)
        self.assertIsNone(choose_transport([_sample("ready", 69.99)], 100.0))
        self.assertIsNone(choose_transport([_sample("ready", 100.01)], 100.0))

    def test_recovering_requires_fresh_trusted_spaced_previous_ready_sample(self):
        # Exact 15s spacing and 30s age for the previous sample passes.
        self.assertEqual(
            choose_transport([_sample("ready", 70.0), _sample("ready", 85.0)], 100.0, recovering=True),
            Transport.IMESSAGE,
        )
        # 14.99s spacing fails.
        self.assertIsNone(
            choose_transport([_sample("ready", 70.01), _sample("ready", 85.0)], 100.0, recovering=True)
        )
        # Previous sample older than 30s fails even if spaced >= 15s.
        self.assertIsNone(
            choose_transport([_sample("ready", 69.99), _sample("ready", 100.0)], 100.0, recovering=True)
        )
        # Previous sample untrusted fails.
        self.assertIsNone(
            choose_transport(
                [_sample("ready", 80.0, authenticated=False), _sample("ready", 100.0)],
                100.0,
                recovering=True,
            )
        )
        self.assertIsNone(
            choose_transport(
                [_sample("ready", 80.0, exact_origin=False), _sample("ready", 100.0)],
                100.0,
                recovering=True,
            )
        )
        # Unavailable still routes to Slack even when recovering=True.
        self.assertEqual(
            choose_transport([_sample("unavailable", 100.0)], 100.0, recovering=True),
            Transport.SLACK,
        )


class SlackBindingEdgeTests(unittest.TestCase):
    def test_expires_at_strictly_greater_than_now(self):
        binding = replace(SlackBinding(), expires_at=100.0)
        self.assertTrue(binding.valid(99.99))
        self.assertFalse(binding.valid(100.0))
        self.assertFalse(binding.valid(100.01))

    def test_non_bool_truthy_flags_rejected(self):
        for field in ("member", "active", "identity_verified"):
            with self.subTest(field=field):
                self.assertFalse(replace(SlackBinding(), **{field: 1}).valid(0.0))
        self.assertFalse(replace(SlackBinding(), revoked=0).valid(0.0))

    def test_extra_scope_rejected(self):
        binding = replace(SlackBinding(), scopes=frozenset({"chat:write", "channels:read"}))
        self.assertFalse(binding.valid(0.0))


class FixtureRouterEdgeTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.state = self.root / "state"
        self.state.mkdir(mode=0o700)
        self.state.chmod(0o700)

    def test_init_rejects_non_directory_and_loose_permissions(self):
        file_path = self.root / "not_a_dir"
        file_path.write_text("x", encoding="utf-8")
        file_path.chmod(0o600)
        with self.assertRaisesRegex(ValueError, "owner-only"):
            FixtureRouter(file_path)

        loose_dir = self.root / "loose"
        loose_dir.mkdir()
        loose_dir.chmod(0o755)
        with self.assertRaisesRegex(ValueError, "owner-only"):
            FixtureRouter(loose_dir)

        symlink_dir = self.root / "link"
        symlink_dir.symlink_to(self.state)
        with self.assertRaisesRegex(ValueError, "owner-only"):
            FixtureRouter(symlink_dir)

    def test_status_and_dispatch_reject_non_canonical_uuid(self):
        router = FixtureRouter(self.state)
        canonical = uuid.uuid4()
        non_canonical_ids = [
            canonical.hex,
            str(canonical).upper(),
            f"{{{canonical}}}",
            None,
            123,
        ]
        for bad in non_canonical_ids:
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(ValueError, "Expected canonical fixture UUID"):
                    router.status(bad)
                with self.assertRaisesRegex(ValueError, "Expected canonical fixture UUID"):
                    router.dispatch(bad, [_sample("ready")], 100.0, SlackBinding(), lambda _c: None, eligible=True)
        for bad in (f" {canonical} ", "../escape"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    router.status(bad)
                with self.assertRaises(ValueError):
                    router.dispatch(bad, [_sample("ready")], 100.0, SlackBinding(), lambda _c: None, eligible=True)

    def test_status_returns_none_for_missing_receipt(self):
        router = FixtureRouter(self.state)
        self.assertIsNone(router.status(str(uuid.uuid4())))

    def test_status_rejects_symlink_and_loose_mode_receipts(self):
        router = FixtureRouter(self.state)
        target = self.root / "target.json"
        rid = str(uuid.uuid4())
        target.write_text(
            json.dumps({"request_id": rid, "lane": "mac", "transport": "imessage", "destination": "fixture-imessage", "state": "dispatch_started"}),
            encoding="utf-8",
        )
        target.chmod(0o600)

        link_path = self.state / f"{rid}.json"
        link_path.symlink_to(target)
        with self.assertRaises(OSError):
            router.status(rid)

        rid2 = str(uuid.uuid4())
        loose = self.state / f"{rid2}.json"
        loose.write_text(
            json.dumps({"request_id": rid2, "lane": "mac", "transport": "imessage", "destination": "fixture-imessage", "state": "dispatch_started"}),
            encoding="utf-8",
        )
        loose.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "Unsafe fixture receipt"):
            router.status(rid2)

    def test_status_rejects_unknown_transport_and_tampered_fields(self):
        router = FixtureRouter(self.state)
        bad_records = [
            lambda rid: {"request_id": rid, "lane": "mac", "transport": "email", "destination": "fixture-imessage", "state": "dispatch_started"},
            lambda rid: {"request_id": rid, "lane": "linux", "transport": "imessage", "destination": "fixture-imessage", "state": "dispatch_started"},
            lambda rid: {"request_id": rid, "lane": "mac", "transport": "imessage", "destination": "other", "state": "dispatch_started"},
            lambda rid: {"request_id": rid, "lane": "mac", "transport": "imessage", "destination": "fixture-imessage", "state": "done"},
            lambda rid: {"request_id": str(uuid.uuid4()), "lane": "mac", "transport": "imessage", "destination": "fixture-imessage", "state": "dispatch_started"},
            lambda rid: {"request_id": rid, "lane": "mac", "transport": "imessage", "destination": "fixture-imessage", "state": "dispatch_started", "extra": 1},
        ]
        for idx, factory in enumerate(bad_records):
            with self.subTest(idx=idx):
                rid = str(uuid.uuid4())
                path = self.state / f"{rid}.json"
                path.write_text(json.dumps(factory(rid)), encoding="utf-8")
                path.chmod(0o600)
                with self.assertRaisesRegex(ValueError, "Invalid fixture receipt"):
                    router.status(rid)

    def test_dispatch_rejects_truthy_non_bool_eligible_and_fixture(self):
        router = FixtureRouter(self.state)
        called = []
        rid = str(uuid.uuid4())
        self.assertIsNone(
            router.dispatch(rid, [_sample("ready")], 100.0, SlackBinding(), called.append, eligible=1, fixture=True)  # type: ignore[arg-type]
        )
        self.assertIsNone(
            router.dispatch(rid, [_sample("ready")], 100.0, SlackBinding(), called.append, eligible=True, fixture=1)  # type: ignore[arg-type]
        )
        self.assertEqual(called, [])
        self.assertIsNone(router.status(rid))

    def test_dispatch_rejects_unsafe_lock_file(self):
        router = FixtureRouter(self.state)
        lock = self.state / ".claim.lock"
        lock.write_bytes(b"")
        lock.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "Unsafe fixture lock"):
            router.dispatch(str(uuid.uuid4()), [_sample("ready")], 100.0, SlackBinding(), lambda _c: None, eligible=True)

        lock.unlink()
        outside = self.root / "outside.lock"
        outside.write_bytes(b"")
        outside.chmod(0o600)
        lock.symlink_to(outside)
        with self.assertRaises(OSError):
            router.dispatch(str(uuid.uuid4()), [_sample("ready")], 100.0, SlackBinding(), lambda _c: None, eligible=True)

    def test_dispatch_swallows_oserror_and_leaves_pinned_claim_and_no_tempfiles(self):
        router = FixtureRouter(self.state)
        rid = str(uuid.uuid4())
        seen: list[Claim] = []

        def fail_os(claim: Claim):
            seen.append(claim)
            raise OSError("network unreachable")

        claim = router.dispatch(rid, [_sample("unavailable")], 100.0, SlackBinding(), fail_os, eligible=True)
        self.assertEqual(claim, Claim(rid, "linux", Transport.SLACK, "fixture-channel"))
        self.assertEqual(seen, [claim])
        self.assertEqual(router.status(rid), claim)
        # Only lock + receipt should remain in state dir.
        self.assertEqual(sorted(p.name for p in self.state.iterdir()), sorted([".claim.lock", f"{rid}.json"]))


if __name__ == "__main__":
    unittest.main()
