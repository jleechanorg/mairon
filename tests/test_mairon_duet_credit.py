"""Contract tests for scripts/mairon_duet_credit.py (design §Pinned examples)."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import mairon_duet_credit as credit  # noqa: E402

BASE = {
    "enabled": True,
    "held": False,
    "automatic": True,
    "sameAccount": True,
    "ageSeconds": 0,
    "spentCents": 50000,
    "grantCents": 50000,
    "capCents": 49500,
    "planFallback": True,
}


def patch(**kwargs):
    out = dict(BASE)
    out.update(kwargs)
    return out


class DuetCreditContractTests(unittest.TestCase):
    def test_pinned_base_exhausted(self):
        self.assertEqual(credit.evaluate_credit(BASE), {"allow": False, "reason": "exhausted"})

    def test_pinned_matrix(self):
        cases = [
            ("below cap", {"spentCents": 49499, "planFallback": False}, {"allow": True, "reason": "available"}),
            ("at cap", {"spentCents": 49500, "planFallback": False}, {"allow": False, "reason": "exhausted"}),
            ("plan fallback 0 spend", {"spentCents": 0, "planFallback": True}, {"allow": False, "reason": "exhausted"}),
            ("lower grant", {"spentCents": 1000, "grantCents": 1000, "planFallback": False}, {"allow": False, "reason": "exhausted"}),
            ("lower cap", {"spentCents": 3000, "capCents": 3000, "planFallback": False}, {"allow": False, "reason": "exhausted"}),
            ("stale age 60", {"spentCents": 0, "planFallback": False, "ageSeconds": 60}, {"allow": False, "reason": "unknown"}),
            ("spent null", {"spentCents": None, "planFallback": False}, {"allow": False, "reason": "unknown"}),
            ("sameAccount false", {"sameAccount": False}, {"allow": False, "reason": "unknown"}),
            ("held true", {"held": True}, {"allow": False, "reason": "held"}),
            ("enabled false", {"enabled": False}, {"allow": False, "reason": "paused"}),
            ("manual bypasses pause", {"enabled": False, "automatic": False, "spentCents": 0, "planFallback": False}, {"allow": True, "reason": "available"}),
        ]
        for name, overrides, expected in cases:
            with self.subTest(name=name):
                self.assertEqual(credit.evaluate_credit(patch(**overrides)), expected)

    def test_invalid_money_and_time_fail_closed(self):
        invalids = [
            ("grant 0", {"spentCents": 0, "grantCents": 0, "planFallback": False}),
            ("grant negative", {"spentCents": 0, "grantCents": -1, "planFallback": False}),
            ("spent negative", {"spentCents": -1, "planFallback": False}),
            ("spent > grant", {"spentCents": 50001, "grantCents": 50000, "planFallback": False}),
            ("future age", {"spentCents": 0, "planFallback": False, "ageSeconds": -5}),
            ("nan age", {"spentCents": 0, "planFallback": False, "ageSeconds": float("nan")}),
            ("inf age", {"spentCents": 0, "planFallback": False, "ageSeconds": float("inf")}),
            ("bool spent", {"spentCents": False, "planFallback": False}),
            ("float spent", {"spentCents": 12.5, "planFallback": False}),
            ("invalid cap", {"spentCents": 0, "capCents": -1, "planFallback": False}),
        ]
        for name, overrides in invalids:
            with self.subTest(name=name):
                res = credit.evaluate_credit(patch(**overrides))
                self.assertFalse(res["allow"])
                self.assertEqual(res["reason"], "unknown")

    def test_precedence(self):
        self.assertEqual(
            credit.evaluate_credit(patch(held=True, enabled=False, sameAccount=False)),
            {"allow": False, "reason": "held"},
        )
        self.assertEqual(
            credit.evaluate_credit(patch(held=False, enabled=False, automatic=True, sameAccount=False)),
            {"allow": False, "reason": "paused"},
        )
        self.assertEqual(
            credit.evaluate_credit(patch(held=False, enabled=False, automatic=False, sameAccount=False, spentCents=0, planFallback=False)),
            {"allow": False, "reason": "unknown"},
        )

    def test_identity_independent_account_and_workspace(self):
        self.assertTrue(credit.same_identity({"account": "a", "workspace": "w1"}, {"account": "a", "workspace": "w1"}))
        self.assertFalse(credit.same_identity({"account": "a", "workspace": "w1"}, {"account": "b", "workspace": "w1"}))
        self.assertFalse(credit.same_identity({"account": "a", "workspace": "w1"}, {"account": "a", "workspace": "w2"}))
        self.assertFalse(credit.same_identity({"account": "", "workspace": "w1"}, {"account": "", "workspace": "w1"}))
        self.assertFalse(credit.same_identity({"account": "a", "workspace": ""}, {"account": "a", "workspace": ""}))

    def test_parse_usage_section(self):
        exhausted = "\n".join([
            "Claude Duet credit",
            "Used up · Resets Mon 7:00 PM",
            "Claude Duet is using your plan",
            "$500 / $500 used",
        ])
        self.assertEqual(credit.parse_usage_section(exhausted), {
            "found": True,
            "spentCents": 50000,
            "grantCents": 50000,
            "planFallback": True,
        })
        positive = "Claude Duet credit\n$494.99 / $500 used"
        self.assertEqual(credit.parse_usage_section(positive), {
            "found": True,
            "spentCents": 49499,
            "grantCents": 50000,
            "planFallback": False,
        })
        self.assertFalse(credit.parse_usage_section("Weekly usage\n75% used")["found"])
        self.assertFalse(credit.parse_usage_section("Claude Duet credit\n$100 / $500 used\n$500 / $500 used")["found"])


if __name__ == "__main__":
    unittest.main()


class DuetSeatStateTests(unittest.TestCase):
    def test_exhausted_maps_to_held_without_rewriting_human_hold(self):
        self.assertEqual(credit.duet_seat_state(BASE, held=False), "held")
        self.assertEqual(credit.duet_seat_state(patch(spentCents=49499, planFallback=False), held=True), "held")
        self.assertEqual(credit.duet_seat_state(patch(spentCents=49499, planFallback=False), held=False), "idle")
        self.assertEqual(credit.duet_seat_state(patch(sameAccount=False), held=False), "unknown")
        self.assertEqual(credit.duet_seat_state(None, held=False), "unknown")


class DuetCreditReviewRegressionTests(unittest.TestCase):
    def test_p0_3_observed_at_overrides_static_age_and_rejects_bad_timestamps(self):
        now = 1_798_741_200.0
        # Fresh ISO observedAt allows.
        iso_fresh = "2026-12-31T18:19:30Z"
        p_fresh = patch(spentCents=49499, planFallback=False, observedAt=iso_fresh)
        self.assertEqual(credit.evaluate_credit(p_fresh, now=now), {"allow": True, "reason": "available"})
        # Stale observedAt denies even with forged static ageSeconds=0.
        iso_stale = "2026-12-31T18:18:59Z"
        p_stale = patch(spentCents=0, planFallback=False, ageSeconds=0, observedAt=iso_stale)
        self.assertEqual(credit.evaluate_credit(p_stale, now=now), {"allow": False, "reason": "unknown"})
        # Future observedAt denies even with ageSeconds=0.
        iso_future = "2026-12-31T18:20:05Z"
        p_future = patch(spentCents=0, planFallback=False, ageSeconds=0, observedAt=iso_future)
        self.assertEqual(credit.evaluate_credit(p_future, now=now), {"allow": False, "reason": "unknown"})
        # Missing observedAt when now is supplied denies (no static ageSeconds trust).
        p_missing = patch(spentCents=0, planFallback=False, ageSeconds=0)
        self.assertEqual(credit.evaluate_credit(p_missing, now=now), {"allow": False, "reason": "unknown"})
        # Malformed observedAt denies.
        p_bad = patch(spentCents=0, planFallback=False, observedAt="not-a-timestamp")
        self.assertEqual(credit.evaluate_credit(p_bad, now=now), {"allow": False, "reason": "unknown"})

    def test_p1_3_duet_seat_state_preserves_probe_held_true(self):
        p = patch(spentCents=49499, planFallback=False, held=True)
        self.assertEqual(credit.duet_seat_state(p, held=False), "held")

    def test_p1_4_parse_stops_at_next_heading_without_money_line(self):
        text = "\n".join([
            "Claude Duet credit",
            "Loading balance...",
            "Weekly usage",
            "$100 / $500 used",
        ])
        self.assertFalse(credit.parse_usage_section(text)["found"])
