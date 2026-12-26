#!/usr/bin/env python3
"""Unit tests for mairon.release.verify_ipa (runs without macOS codesign/ditto)."""

from __future__ import annotations

import hashlib
import json
import os
import plistlib
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import verify_ipa


VALID_EXPECTED = {
    "source_sha": "a" * 40,
    "build_number": "42",
    "bundle": "com.example.mairon",
    "team_id": "TEAM123456",
    "version": "1.2.3",
}

ALL_ORIENTATIONS = [
    "UIInterfaceOrientationPortrait",
    "UIInterfaceOrientationPortraitUpsideDown",
    "UIInterfaceOrientationLandscapeLeft",
    "UIInterfaceOrientationLandscapeRight",
]

LEAF_CERT = b"fake-distribution-leaf-cert-bytes"


def _valid_info() -> dict:
    return {
        "CFBundleIdentifier": VALID_EXPECTED["bundle"],
        "CFBundleVersion": VALID_EXPECTED["build_number"],
        "CFBundleShortVersionString": VALID_EXPECTED["version"],
        "MaironSourceSHA": VALID_EXPECTED["source_sha"],
        "UISupportedInterfaceOrientations~ipad": list(ALL_ORIENTATIONS),
        "UIDeviceFamily": [1, 2],
    }


def _valid_entitlements() -> dict:
    return {
        "com.apple.developer.team-identifier": VALID_EXPECTED["team_id"],
        "application-identifier": f"{VALID_EXPECTED['team_id']}.{VALID_EXPECTED['bundle']}",
        "get-task-allow": False,
    }


def _valid_profile() -> dict:
    return {
        "Entitlements": {
            "application-identifier": f"{VALID_EXPECTED['team_id']}.{VALID_EXPECTED['bundle']}",
            "get-task-allow": False,
        },
        "TeamIdentifier": [VALID_EXPECTED["team_id"]],
        "DeveloperCertificates": [LEAF_CERT],
        "ExpirationDate": datetime.now(timezone.utc) + timedelta(days=30),
    }


class VerifyIpaTests(unittest.TestCase):
    def _run_verify(
        self,
        *,
        info: dict | None = None,
        entitlements: dict | None = None,
        profile: dict | None = None,
        leaf: bytes = LEAF_CERT,
        apps: tuple[str, ...] = ("Mairon.app",),
        create_profile_file: bool = True,
        expected: dict[str, str] | None = None,
    ) -> tuple[dict, str]:
        info_data = _valid_info() if info is None else info
        ent_data = _valid_entitlements() if entitlements is None else entitlements
        prof_data = _valid_profile() if profile is None else profile
        exp = VALID_EXPECTED if expected is None else expected

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ipa = root / "Mairon.ipa"
            payload_bytes = b"fake-ipa-archive-content"
            ipa.write_bytes(payload_bytes)
            sha256 = hashlib.sha256(payload_bytes).hexdigest()

            def fake_run(args: list[str]) -> bytes:
                tool = Path(args[0]).name
                if tool == "ditto":
                    extracted = Path(args[4])
                    payload_dir = extracted / "Payload"
                    payload_dir.mkdir(parents=True, exist_ok=True)
                    for name in apps:
                        app_dir = payload_dir / name
                        app_dir.mkdir(parents=True, exist_ok=True)
                        (app_dir / "Info.plist").write_bytes(plistlib.dumps(info_data))
                        if create_profile_file:
                            (app_dir / "embedded.mobileprovision").write_bytes(b"cms")
                    return b""
                if tool == "codesign":
                    if "--verify" in args:
                        return b""
                    if any(a.startswith("--extract-certificates=") for a in args):
                        prefix = next(a for a in args if a.startswith("--extract-certificates=")).split("=", 1)[1]
                        Path(f"{prefix}0").write_bytes(leaf)
                        return b""
                    raise AssertionError(f"Unexpected codesign args: {args}")
                if tool == "security":
                    return plistlib.dumps(prof_data)
                raise AssertionError(f"Unexpected tool call: {args}")

            with mock.patch.object(verify_ipa, "_run", side_effect=fake_run), mock.patch.object(
                verify_ipa, "_signed_entitlements", return_value=ent_data
            ):
                receipt = verify_ipa.verify(ipa, exp, root)
            return receipt, sha256

    def test_verify_valid_ipa_returns_receipt(self) -> None:
        receipt, sha256 = self._run_verify()
        self.assertEqual(
            receipt,
            {
                "ipa_sha256": sha256,
                "source_sha": VALID_EXPECTED["source_sha"],
                "build_number": VALID_EXPECTED["build_number"],
                "bundle_id": VALID_EXPECTED["bundle"],
                "version": VALID_EXPECTED["version"],
                "get_task_allow": False,
                "team_verified": True,
            },
        )

    def test_verify_rejects_missing_or_symlink_ipa(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with self.assertRaisesRegex(verify_ipa.VerificationError, "regular file"):
                verify_ipa.verify(root / "missing.ipa", VALID_EXPECTED, root)
            real = root / "real.ipa"
            real.write_bytes(b"x")
            link = root / "link.ipa"
            link.symlink_to(real)
            with self.assertRaisesRegex(verify_ipa.VerificationError, "regular file"):
                verify_ipa.verify(link, VALID_EXPECTED, root)

    def test_verify_requires_single_payload_app(self) -> None:
        with self.assertRaisesRegex(verify_ipa.VerificationError, "exactly one Payload app"):
            self._run_verify(apps=())
        with self.assertRaisesRegex(verify_ipa.VerificationError, "exactly one Payload app"):
            self._run_verify(apps=("A.app", "B.app"))

    def test_verify_rejects_mismatched_info_fields(self) -> None:
        for field in (
            "CFBundleIdentifier",
            "CFBundleVersion",
            "CFBundleShortVersionString",
            "MaironSourceSHA",
        ):
            info = _valid_info()
            info[field] = "wrong"
            with self.subTest(field=field):
                with self.assertRaisesRegex(verify_ipa.VerificationError, f"app {field}"):
                    self._run_verify(info=info)

    def test_verify_rejects_invalid_ipad_orientations(self) -> None:
        incomplete = _valid_info()
        incomplete["UISupportedInterfaceOrientations~ipad"] = ALL_ORIENTATIONS[:2]
        with self.assertRaisesRegex(verify_ipa.VerificationError, "iPad orientations"):
            self._run_verify(info=incomplete)

        unhashable = _valid_info()
        unhashable["UISupportedInterfaceOrientations~ipad"] = [{"bad": "entry"}]
        with self.assertRaisesRegex(verify_ipa.VerificationError, "iPad orientations"):
            self._run_verify(info=unhashable)

    def test_verify_rejects_invalid_device_family_including_bool(self) -> None:
        for bad_family in ([1], [2], [True, 2], "1,2"):
            info = _valid_info()
            info["UIDeviceFamily"] = bad_family
            with self.subTest(bad_family=bad_family):
                with self.assertRaisesRegex(verify_ipa.VerificationError, "device families"):
                    self._run_verify(info=info)

    def test_verify_rejects_bad_signed_entitlements(self) -> None:
        bad_team = _valid_entitlements()
        bad_team["com.apple.developer.team-identifier"] = "WRONGTEAM1"
        with self.assertRaisesRegex(verify_ipa.VerificationError, "signed team"):
            self._run_verify(entitlements=bad_team)

        bad_app_id = _valid_entitlements()
        bad_app_id["application-identifier"] = "TEAM123456.com.other.app"
        with self.assertRaisesRegex(verify_ipa.VerificationError, "signed application identifier"):
            self._run_verify(entitlements=bad_app_id)

        debug = _valid_entitlements()
        debug["get-task-allow"] = True
        with self.assertRaisesRegex(verify_ipa.VerificationError, "debugging"):
            self._run_verify(entitlements=debug)

    def test_verify_rejects_missing_profile(self) -> None:
        with self.assertRaisesRegex(verify_ipa.VerificationError, "provisioning profile is missing"):
            self._run_verify(create_profile_file=False)

    def test_verify_rejects_non_list_team_identifier_in_profile(self) -> None:
        for bad_team in (f"XX{VALID_EXPECTED['team_id']}YY", 12345, ["OTHERTEAM1"]):
            profile = _valid_profile()
            profile["TeamIdentifier"] = bad_team
            with self.subTest(bad_team=bad_team):
                with self.assertRaisesRegex(verify_ipa.VerificationError, "provisioning team"):
                    self._run_verify(profile=profile)

        missing = _valid_profile()
        del missing["TeamIdentifier"]
        with self.assertRaisesRegex(verify_ipa.VerificationError, "provisioning team"):
            self._run_verify(profile=missing)

    def test_verify_rejects_non_app_store_and_debug_profiles(self) -> None:
        adhoc = _valid_profile()
        adhoc["ProvisionedDevices"] = ["udid-1"]
        with self.assertRaisesRegex(verify_ipa.VerificationError, "App Store distribution"):
            self._run_verify(profile=adhoc)

        enterprise = _valid_profile()
        enterprise["ProvisionsAllDevices"] = True
        with self.assertRaisesRegex(verify_ipa.VerificationError, "App Store distribution"):
            self._run_verify(profile=enterprise)

        debug = _valid_profile()
        debug["Entitlements"]["get-task-allow"] = True
        with self.assertRaisesRegex(verify_ipa.VerificationError, "debugging"):
            self._run_verify(profile=debug)

    def test_verify_rejects_cert_mismatch_and_expired_profile(self) -> None:
        with self.assertRaisesRegex(verify_ipa.VerificationError, "signed certificate"):
            self._run_verify(leaf=b"other-cert")

        expired = _valid_profile()
        expired["ExpirationDate"] = datetime.now(timezone.utc) - timedelta(seconds=1)
        with self.assertRaisesRegex(verify_ipa.VerificationError, "expired"):
            self._run_verify(profile=expired)

        naive_future = _valid_profile()
        naive_future["ExpirationDate"] = datetime.utcnow() + timedelta(days=5)
        receipt, _ = self._run_verify(profile=naive_future)
        self.assertTrue(receipt["team_verified"])

    def test_main_validates_env_and_writes_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ipa = root / "Mairon.ipa"
            receipt_path = root / "out" / "receipt.json"
            env = {
                "SOURCE_SHA": VALID_EXPECTED["source_sha"],
                "BUILD_NUMBER": VALID_EXPECTED["build_number"],
                "BUNDLE": VALID_EXPECTED["bundle"],
                "APPLE_TEAM_ID": VALID_EXPECTED["team_id"],
                "APP_VERSION": VALID_EXPECTED["version"],
                "RUNNER_TEMP": str(root),
            }
            fake_receipt = {"ipa_sha256": "0" * 64, "team_verified": True}

            self.assertEqual(verify_ipa.main(["only-one-arg"]), 2)

            with mock.patch.dict(os.environ, {**env, "SOURCE_SHA": "NOT_A_SHA"}, clear=False):
                self.assertEqual(verify_ipa.main([str(ipa), str(receipt_path)]), 1)

            with mock.patch.dict(os.environ, env, clear=False), mock.patch.object(
                verify_ipa, "verify", return_value=fake_receipt
            ):
                self.assertEqual(verify_ipa.main([str(ipa), str(receipt_path)]), 0)
                self.assertEqual(json.loads(receipt_path.read_text(encoding="utf-8")), fake_receipt)
                # Refuses to overwrite existing receipt
                self.assertEqual(verify_ipa.main([str(ipa), str(receipt_path)]), 1)


if __name__ == "__main__":
    unittest.main()
