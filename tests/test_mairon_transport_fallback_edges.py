import tempfile
import unittest
import uuid
from dataclasses import replace
from pathlib import Path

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
        self.assertEqual(bridge_observation([], 100), "unknown")

    def test_latest_ready_and_unavailable_respect_freshness_boundary(self):
        self.assertEqual(bridge_observation([_sample("ready", 100)], 100), "ready")
        self.assertEqual(bridge_observation([_sample("ready", 100)], 130), "ready")
        self.assertEqual(bridge_observation([_sample("ready", 100)], 130.01), "unknown")
        self.assertEqual(bridge_observation([_sample("unavailable", 100)], 130), "unavailable")
        self.assertEqual(bridge_observation([_sample("unavailable", 100)], 99.99), "unknown")

    def test_latest_untrusted_returns_unknown(self):
        self.assertEqual(bridge_observation([_sample("ready", 100, authenticated=False)], 101), "unknown")
        self.assertEqual(bridge_observation([_sample("unavailable", 100, exact_origin=False)], 101), "unknown")

    def test_route_unreachable_triple_boundaries(self):
        valid_boundary = [
            _sample("ready", 80),
            _sample("route_unreachable", 90),
            _sample("route_unreachable", 100),
        ]
        self.assertEqual(bridge_observation(valid_boundary, 120), "bridge_route_unreachable")
        self.assertEqual(bridge_observation(valid_boundary, 120.01), "unknown")

        zero_gap = [
            _sample("ready", 80),
            _sample("route_unreachable", 95),
            _sample("route_unreachable", 95),
        ]
        self.assertEqual(bridge_observation(zero_gap, 100), "unknown")

        too_wide_gap = [
            _sample("ready", 80),
            _sample("route_unreachable", 89),
            _sample("route_unreachable", 100),
        ]
        self.assertEqual(bridge_observation(too_wide_gap, 105), "unknown")

        reordered = [
            _sample("ready", 95),
            _sample("route_unreachable", 90),
            _sample("route_unreachable", 95),
        ]
        self.assertEqual(bridge_observation(reordered, 100), "unknown")

        bad_baseline = [
            _sample("unavailable", 80),
            _sample("route_unreachable", 90),
            _sample("route_unreachable", 95),
        ]
        self.assertEqual(bridge_observation(bad_baseline, 100), "unknown")

        bad_first = [
            _sample("ready", 80),
            _sample("unknown", 90),
            _sample("route_unreachable", 95),
        ]
        self.assertEqual(bridge_observation(bad_first, 100), "unknown")

        untrusted_baseline = [
            _sample("ready", 80, authenticated=False),
            _sample("route_unreachable", 90),
            _sample("route_unreachable", 95),
        ]
        self.assertEqual(bridge_observation(untrusted_baseline, 100), "unknown")

        untrusted_first = [
            _sample("ready", 80),
            _sample("route_unreachable", 90, exact_origin=False),
            _sample("route_unreachable", 95),
        ]
        self.assertEqual(bridge_observation(untrusted_first, 100), "unknown")


class ChooseTransportEdgeTests(unittest.TestCase):
    def test_empty_and_exact_freshness_boundary(self):
        self.assertIsNone(choose_transport([], 100))
        self.assertEqual(choose_transport([_sample("ready", 100)], 130), Transport.IMESSAGE)
        self.assertEqual(choose_transport([_sample("unavailable", 100)], 130), Transport.SLACK)
        self.assertIsNone(choose_transport([_sample("ready", 100)], 130.01))

    def test_recovering_boundaries(self):
        self.assertEqual(
            choose_transport([_sample("ready", 85), _sample("ready", 100)], 100, recovering=True),
            Transport.IMESSAGE,
        )
        self.assertIsNone(
            choose_transport([_sample("ready", 85.01), _sample("ready", 100)], 100, recovering=True)
        )
        self.assertIsNone(
            choose_transport([_sample("ready", 70), _sample("ready", 100)], 101, recovering=True)
        )
        self.assertIsNone(
            choose_transport(
                [_sample("ready", 85, authenticated=False), _sample("ready", 100)],
                100,
                recovering=True,
            )
        )


class SlackBindingEdgeTests(unittest.TestCase):
    def test_expires_at_strict_inequality(self):
        binding = replace(SlackBinding(), expires_at=100)
        self.assertTrue(binding.valid(99.99))
        self.assertFalse(binding.valid(100))
        self.assertFalse(binding.valid(101))
        self.assertTrue(SlackBinding().valid(1_000_000))


class FixtureRouterEdgeTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.state = Path(self._td.name)
        self.state.chmod(0o700)

    def test_init_rejects_non_owner_only_or_non_directory(self):
        for mode in (0o750, 0o705, 0o777):
            with self.subTest(mode=oct(mode)):
                bad_dir = self.state / f"d_{mode:o}"
                bad_dir.mkdir(mode=mode)
                bad_dir.chmod(mode)
                with self.assertRaisesRegex(ValueError, "Fixture directory must be owner-only"):
                    FixtureRouter(bad_dir)

        regular = self.state / "not_a_dir"
        regular.write_text("x", encoding="utf-8")
        regular.chmod(0o600)
        with self.assertRaisesRegex(ValueError, "Fixture directory must be owner-only"):
            FixtureRouter(regular)

        link = self.state / "link_dir"
        link.symlink_to(self.state)
        with self.assertRaisesRegex(ValueError, "Fixture directory must be owner-only"):
            FixtureRouter(link)

    def test_id_validation_rejects_non_canonical_uuids(self):
        router = FixtureRouter(self.state)
        valid = str(uuid.uuid4())
        for bad in (123, None, valid.upper(), valid.replace("-", ""), "not-a-uuid"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    router.status(bad)

    def test_status_missing_unsafe_and_invalid_receipts(self):
        router = FixtureRouter(self.state)
        self.assertIsNone(router.status(str(uuid.uuid4())))

        rid_perm = str(uuid.uuid4())
        p_perm = self.state / f"{rid_perm}.json"
        p_perm.write_text("{}", encoding="utf-8")
        p_perm.chmod(0o640)
        with self.assertRaisesRegex(ValueError, "Unsafe fixture receipt"):
            router.status(rid_perm)

        target = self.state / "target.json"
        target.write_text("{}", encoding="utf-8")
        target.chmod(0o600)
        rid_sym = str(uuid.uuid4())
        (self.state / f"{rid_sym}.json").symlink_to(target)
        with self.assertRaises(OSError):
            router.status(rid_sym)

        rid_bad = str(uuid.uuid4())
        bad_payloads = [
            f'{{"request_id": "{rid_bad}", "lane": "linux", "transport": "sms", "destination": "fixture-channel", "state": "dispatch_started"}}',
            f'{{"request_id": "{rid_bad}", "lane": "linux", "transport": "slack", "destination": "fixture-channel", "state": "dispatch_started", "extra": 1}}',
            f'{{"request_id": "{rid_bad}", "lane": "mac", "transport": "slack", "destination": "fixture-channel", "state": "dispatch_started"}}',
            f'{{"request_id": "{rid_bad}", "lane": "linux", "transport": "slack", "destination": "other", "state": "dispatch_started"}}',
            f'{{"request_id": "{rid_bad}", "lane": "linux", "transport": "slack", "destination": "fixture-channel", "state": "done"}}',
        ]
        for payload in bad_payloads:
            with self.subTest(payload=payload):
                p = self.state / f"{rid_bad}.json"
                p.write_text(payload, encoding="utf-8")
                p.chmod(0o600)
                with self.assertRaisesRegex(ValueError, "Invalid fixture receipt"):
                    router.status(rid_bad)

    def test_dispatch_guards_and_imessage_ignores_invalid_slack_binding(self):
        router = FixtureRouter(self.state)
        calls = []

        def record(claim: Claim):
            calls.append(claim)

        rid = str(uuid.uuid4())
        self.assertIsNone(
            router.dispatch(rid, [_sample("unavailable")], 101, SlackBinding(), record, eligible=1)
        )
        self.assertIsNone(
            router.dispatch(rid, [_sample("unavailable")], 101, SlackBinding(), record, eligible=True, fixture=1)
        )
        self.assertEqual(calls, [])

        invalid_slack = replace(SlackBinding(), revoked=True)
        self.assertIsNone(
            router.dispatch(rid, [_sample("unavailable")], 101, invalid_slack, record, eligible=True)
        )
        self.assertIsNone(router.status(rid))

        claim = router.dispatch(rid, [_sample("ready")], 101, invalid_slack, record, eligible=True)
        self.assertEqual(claim, Claim(rid, "mac", Transport.IMESSAGE, "fixture-imessage"))
        self.assertEqual(calls, [claim])

    def test_dispatch_rejects_unsafe_lock_file_permissions(self):
        lock = self.state / ".claim.lock"
        lock.write_bytes(b"")
        lock.chmod(0o644)
        router = FixtureRouter(self.state)
        with self.assertRaisesRegex(ValueError, "Unsafe fixture lock"):
            router.dispatch(str(uuid.uuid4()), [_sample("ready")], 101, SlackBinding(), lambda _: None, eligible=True)
