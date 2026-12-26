"""Unit tests for Mairon release validation parity (asc.py vs verify_ipa.py)."""

from __future__ import annotations

import datetime as dt
import importlib.util
import plistlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

RELEASE_DIR = Path(__file__).resolve().parent


def _load_module(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, RELEASE_DIR / filename)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


asc = _load_module("mairon_release_asc", "asc.py")
verify_ipa = _load_module("mairon_release_verify_ipa", "verify_ipa.py")


def _base_profile(
    *,
    team: str = "ABCDE12345",
    bundle: str = "com.example.mairon",
    expiration: object = None,
    get_task_allow: object = False,
    include_get_task_allow: bool = True,
    extra_profile: dict | None = None,
) -> dict:
    entitlements: dict = {"application-identifier": f"{team}.{bundle}"}
    if include_get_task_allow:
        entitlements["get-task-allow"] = get_task_allow
    profile: dict = {
        "TeamIdentifier": [team],
        "ExpirationDate": (
            dt.datetime(2027, 6, 1, 0, 0, 0) if expiration is None else expiration
        ),
        "Entitlements": entitlements,
    }
    if extra_profile:
        profile.update(extra_profile)
    return profile


class AscDistributionProfileParityTests(unittest.TestCase):
    NOW = dt.datetime(2026, 12, 26, 12, 0, 0, tzinfo=dt.timezone.utc)
    TEAM = "ABCDE12345"
    BUNDLE = "com.example.mairon"

    def test_accepts_valid_profile_with_naive_utc_expiration(self):
        profile = _base_profile(expiration=dt.datetime(2027, 1, 1, 0, 0, 0))
        self.assertTrue(
            asc._is_valid_distribution_profile(profile, self.TEAM, self.BUNDLE, now=self.NOW)
        )

    def test_accepts_valid_profile_with_timezone_aware_expiration(self):
        pacific = dt.timezone(dt.timedelta(hours=-8))
        profile = _base_profile(expiration=dt.datetime(2026, 12, 26, 5, 0, 0, tzinfo=pacific))
        # 05:00 -08:00 == 13:00 UTC > 12:00 UTC
        self.assertTrue(
            asc._is_valid_distribution_profile(profile, self.TEAM, self.BUNDLE, now=self.NOW)
        )

    def test_rejects_expired_profile_naive_and_aware(self):
        naive_expired = _base_profile(expiration=dt.datetime(2026, 12, 26, 11, 59, 59))
        aware_expired = _base_profile(
            expiration=dt.datetime(2026, 12, 26, 12, 0, 0, tzinfo=dt.timezone.utc)
        )
        self.assertFalse(
            asc._is_valid_distribution_profile(naive_expired, self.TEAM, self.BUNDLE, now=self.NOW)
        )
        self.assertFalse(
            asc._is_valid_distribution_profile(aware_expired, self.TEAM, self.BUNDLE, now=self.NOW)
        )

    def test_rejects_missing_or_non_datetime_expiration(self):
        missing = _base_profile()
        del missing["ExpirationDate"]
        bad_type = _base_profile(expiration="2027-01-01T00:00:00Z")
        self.assertFalse(
            asc._is_valid_distribution_profile(missing, self.TEAM, self.BUNDLE, now=self.NOW)
        )
        self.assertFalse(
            asc._is_valid_distribution_profile(bad_type, self.TEAM, self.BUNDLE, now=self.NOW)
        )

    def test_requires_explicit_false_get_task_allow(self):
        missing = _base_profile(include_get_task_allow=False)
        truthy = _base_profile(get_task_allow=True)
        zero = _base_profile(get_task_allow=0)
        for profile in (missing, truthy, zero):
            self.assertFalse(
                asc._is_valid_distribution_profile(profile, self.TEAM, self.BUNDLE, now=self.NOW)
            )

    def test_rejects_non_dict_entitlements(self):
        profile = _base_profile(extra_profile={"Entitlements": None})
        self.assertFalse(
            asc._is_valid_distribution_profile(profile, self.TEAM, self.BUNDLE, now=self.NOW)
        )

    def test_rejects_team_or_application_id_mismatch(self):
        wrong_team = _base_profile(extra_profile={"TeamIdentifier": ["ZZZZZ99999"]})
        wrong_app = _base_profile(bundle="com.example.other")
        self.assertFalse(
            asc._is_valid_distribution_profile(wrong_team, self.TEAM, self.BUNDLE, now=self.NOW)
        )
        self.assertFalse(
            asc._is_valid_distribution_profile(wrong_app, self.TEAM, self.BUNDLE, now=self.NOW)
        )

    def test_rejects_adhoc_and_enterprise_profiles(self):
        adhoc = _base_profile(extra_profile={"ProvisionedDevices": ["UDID-1"]})
        enterprise = _base_profile(extra_profile={"ProvisionsAllDevices": True})
        self.assertFalse(
            asc._is_valid_distribution_profile(adhoc, self.TEAM, self.BUNDLE, now=self.NOW)
        )
        self.assertFalse(
            asc._is_valid_distribution_profile(enterprise, self.TEAM, self.BUNDLE, now=self.NOW)
        )


class AscNextNumberTests(unittest.TestCase):
    def test_accepts_strictly_greater_ordinal(self):
        rows = [{"attributes": {"version": "41"}}, {"attributes": {"version": "42.1"}}]
        self.assertEqual(asc.next_number(rows, "43"), "43")

    def test_rejects_non_fresh_ordinal(self):
        rows = [{"attributes": {"version": "42"}}]
        with self.assertRaises(ValueError):
            asc.next_number(rows, "42")


class VerifyIpaValidationTests(unittest.TestCase):
    VALID_ENV = {
        "SOURCE_SHA": "a" * 40,
        "BUILD_NUMBER": "42",
        "BUNDLE": "com.example.mairon",
        "APPLE_TEAM_ID": "ABCDE12345",
        "APP_VERSION": "1.2.3",
    }

    def test_main_rejects_wrong_argument_count(self):
        self.assertEqual(verify_ipa.main([]), 2)
        self.assertEqual(verify_ipa.main(["only-one"]), 2)

    def test_main_rejects_invalid_env_fields(self):
        bad_cases = {
            "SOURCE_SHA": "A" * 40,
            "BUILD_NUMBER": "0",
            "BUNDLE": "mairon",
            "APPLE_TEAM_ID": "abcde12345",
            "APP_VERSION": "1.2.3.4",
        }
        for key, bad_value in bad_cases.items():
            env = dict(self.VALID_ENV, **{key: bad_value})
            with mock.patch.dict(verify_ipa.os.environ, env, clear=True):
                self.assertEqual(verify_ipa.main(["app.ipa", "receipt.json"]), 1, msg=key)

    def test_verify_accepts_valid_and_rejects_missing_get_task_allow(self):
        expected = {
            "source_sha": "a" * 40,
            "build_number": "42",
            "bundle": "com.example.mairon",
            "team_id": "ABCDE12345",
            "version": "1.2.3",
        }
        info = {
            "CFBundleIdentifier": expected["bundle"],
            "CFBundleVersion": expected["build_number"],
            "CFBundleShortVersionString": expected["version"],
            "MaironSourceSHA": expected["source_sha"],
            "UISupportedInterfaceOrientations~ipad": [
                "UIInterfaceOrientationPortrait",
                "UIInterfaceOrientationPortraitUpsideDown",
                "UIInterfaceOrientationLandscapeLeft",
                "UIInterfaceOrientationLandscapeRight",
            ],
            "UIDeviceFamily": [1, 2],
        }
        signed_entitlements = {
            "com.apple.developer.team-identifier": expected["team_id"],
            "application-identifier": f"{expected['team_id']}.{expected['bundle']}",
            "get-task-allow": False,
        }
        leaf = b"leaf-cert-bytes"
        future = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=30)

        def make_fake_run(profile_dict: dict):
            def fake_run(args: list[str]) -> bytes:
                if args[0] == "/usr/bin/ditto":
                    app = Path(args[-1]) / "Payload" / "Mairon.app"
                    app.mkdir(parents=True)
                    (app / "Info.plist").write_bytes(plistlib.dumps(info))
                    (app / "embedded.mobileprovision").write_bytes(b"cms")
                    return b""
                if args[0] == "/usr/bin/security":
                    return plistlib.dumps(profile_dict)
                return b""

            return fake_run

        with tempfile.TemporaryDirectory() as td:
            ipa = Path(td) / "Mairon.ipa"
            ipa.write_bytes(b"fake-ipa-bytes")

            valid_profile = _base_profile(
                team=expected["team_id"],
                bundle=expected["bundle"],
                expiration=future,
                extra_profile={"DeveloperCertificates": [leaf]},
            )
            with (
                mock.patch.object(verify_ipa, "_run", side_effect=make_fake_run(valid_profile)),
                mock.patch.object(verify_ipa, "_signed_entitlements", return_value=signed_entitlements),
                mock.patch.object(verify_ipa, "_extract_leaf", return_value=leaf),
            ):
                receipt = verify_ipa.verify(ipa, expected, Path(td))
            self.assertFalse(receipt["get_task_allow"])
            self.assertTrue(receipt["team_verified"])

            missing_gta_profile = _base_profile(
                team=expected["team_id"],
                bundle=expected["bundle"],
                expiration=future,
                include_get_task_allow=False,
                extra_profile={"DeveloperCertificates": [leaf]},
            )
            with (
                mock.patch.object(verify_ipa, "_run", side_effect=make_fake_run(missing_gta_profile)),
                mock.patch.object(verify_ipa, "_signed_entitlements", return_value=signed_entitlements),
                mock.patch.object(verify_ipa, "_extract_leaf", return_value=leaf),
            ):
                with self.assertRaises(verify_ipa.VerificationError):
                    verify_ipa.verify(ipa, expected, Path(td))


if __name__ == "__main__":
    unittest.main()
