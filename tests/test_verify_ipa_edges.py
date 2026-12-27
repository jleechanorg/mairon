"""Offline stdlib edge-case unit tests for mairon.release.verify_ipa."""

from __future__ import annotations

import datetime
import io
import json
import os
import plistlib
import subprocess
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from mairon.release import verify_ipa

EXPECTED = {
    "source_sha": "a" * 40,
    "build_number": "42",
    "bundle": "local.mairon.prototype",
    "team_id": "ABCDE12345",
    "version": "1.2.3",
}
ORIENTATIONS = [
    "UIInterfaceOrientationPortrait",
    "UIInterfaceOrientationPortraitUpsideDown",
    "UIInterfaceOrientationLandscapeLeft",
    "UIInterfaceOrientationLandscapeRight",
]
LEAF_CERT = b"synthetic-leaf-der"
VALID_ENTITLEMENTS = {
    "application-identifier": f"{EXPECTED['team_id']}.{EXPECTED['bundle']}",
    "com.apple.developer.team-identifier": EXPECTED["team_id"],
    "get-task-allow": False,
}


def _valid_profile(**overrides) -> dict:
    profile = {
        "ExpirationDate": datetime.datetime.now(datetime.timezone.utc)
        + datetime.timedelta(days=10),
        "TeamIdentifier": [EXPECTED["team_id"]],
        "DeveloperCertificates": [LEAF_CERT],
        "Entitlements": {
            "application-identifier": f"{EXPECTED['team_id']}.{EXPECTED['bundle']}",
            "get-task-allow": False,
        },
    }
    profile.update(overrides)
    return profile


def _make_fake_run(info_overrides=None, *, profile=None, app_names=("Mairon.app",), symlink_app=False, omit_profile=False):
    info = {
        "CFBundleIdentifier": EXPECTED["bundle"],
        "CFBundleVersion": EXPECTED["build_number"],
        "CFBundleShortVersionString": EXPECTED["version"],
        "MaironSourceSHA": EXPECTED["source_sha"],
        "UISupportedInterfaceOrientations~ipad": ORIENTATIONS,
        "UIDeviceFamily": [1, 2],
    }
    info.update(info_overrides or {})
    chosen_profile = _valid_profile() if profile is None else profile

    def run(args: list[str]) -> bytes:
        tool = Path(args[0]).name
        if tool == "ditto":
            payload = Path(args[-1]) / "Payload"
            payload.mkdir(parents=True, exist_ok=True)
            for name in app_names:
                app = payload / name
                if symlink_app:
                    target = payload.parent / f"_target_{name}"
                    target.mkdir(parents=True, exist_ok=True)
                    app.symlink_to(target)
                else:
                    app.mkdir(parents=True, exist_ok=True)
                    (app / "Info.plist").write_bytes(plistlib.dumps(info))
                    if not omit_profile:
                        (app / "embedded.mobileprovision").write_bytes(b"cms")
            return b""
        if tool == "codesign" and args[-2].startswith("--extract-certificates="):
            Path(args[-2].split("=", 1)[1] + "0").write_bytes(LEAF_CERT)
            return b""
        if tool == "security":
            return plistlib.dumps(chosen_profile)
        return b""

    return run


class VerifyIpaHelpersEdgeTest(unittest.TestCase):
    def test_run_wraps_oserror_and_subprocess_error(self):
        with patch("subprocess.run", side_effect=FileNotFoundError("no binary")):
            with self.assertRaisesRegex(verify_ipa.VerificationError, "verification tool failed: ditto"):
                verify_ipa._run(["/usr/bin/ditto", "a", "b"])
        with patch(
            "subprocess.run",
            side_effect=subprocess.CalledProcessError(1, ["/usr/bin/security"]),
        ):
            with self.assertRaisesRegex(verify_ipa.VerificationError, "verification tool failed: security"):
                verify_ipa._run(["/usr/bin/security", "cms"])

    def test_plist_rejects_invalid_and_non_dict_payloads(self):
        with self.assertRaisesRegex(verify_ipa.VerificationError, "invalid test plist"):
            verify_ipa._plist(b"not a plist", "test")
        with self.assertRaisesRegex(verify_ipa.VerificationError, "invalid test plist"):
            verify_ipa._plist(plistlib.dumps(["list", "not", "dict"]), "test")

    def test_signed_entitlements_falls_back_to_stderr_and_wraps_errors(self):
        completed = subprocess.CompletedProcess(
            args=["codesign"],
            returncode=0,
            stdout=b"",
            stderr=plistlib.dumps({"get-task-allow": False}),
        )
        with patch("subprocess.run", return_value=completed):
            self.assertEqual(verify_ipa._signed_entitlements(Path("/fake/Mairon.app")), {"get-task-allow": False})
        with patch("subprocess.run", side_effect=subprocess.TimeoutExpired(["codesign"], 60)):
            with self.assertRaisesRegex(verify_ipa.VerificationError, "could not inspect signed entitlements"):
                verify_ipa._signed_entitlements(Path("/fake/Mairon.app"))

    def test_extract_leaf_raises_when_certificate_file_missing(self):
        with tempfile.TemporaryDirectory() as td:
            with patch.object(verify_ipa, "_run", return_value=b""):
                with self.assertRaisesRegex(verify_ipa.VerificationError, "could not be extracted"):
                    verify_ipa._extract_leaf(Path("/fake/Mairon.app"), Path(td))


class VerifyIpaPolicyEdgeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.ipa = self.root / "app.ipa"
        with zipfile.ZipFile(self.ipa, "w") as archive:
            archive.writestr("Payload/Mairon.app/Info.plist", b"x")

    def tearDown(self):
        self.tmp.cleanup()

    def test_rejects_missing_and_symlink_ipa(self):
        with self.assertRaisesRegex(verify_ipa.VerificationError, "regular file"):
            verify_ipa.verify(self.root / "missing.ipa", EXPECTED, self.root)
        link = self.root / "link.ipa"
        link.symlink_to(self.ipa)
        with self.assertRaisesRegex(verify_ipa.VerificationError, "regular file"):
            verify_ipa.verify(link, EXPECTED, self.root)

    def test_rejects_zero_multiple_and_symlink_payload_apps(self):
        for app_names, symlink_app in [((), False), (("A.app", "B.app"), False), (("Mairon.app",), True)]:
            with self.subTest(app_names=app_names, symlink_app=symlink_app):
                with patch.object(
                    verify_ipa,
                    "_run",
                    side_effect=_make_fake_run(app_names=app_names, symlink_app=symlink_app),
                ):
                    with self.assertRaisesRegex(verify_ipa.VerificationError, "exactly one Payload app"):
                        verify_ipa.verify(self.ipa, EXPECTED, self.root)

    def test_rejects_incomplete_ipad_orientations(self):
        with patch.object(
            verify_ipa,
            "_run",
            side_effect=_make_fake_run({"UISupportedInterfaceOrientations~ipad": ORIENTATIONS[:3]}),
        ):
            with self.assertRaisesRegex(verify_ipa.VerificationError, "orientations are incomplete"):
                verify_ipa.verify(self.ipa, EXPECTED, self.root)

    def test_rejects_signed_team_and_app_id_mismatch(self):
        with patch.object(verify_ipa, "_run", side_effect=_make_fake_run()):
            bad_team = dict(VALID_ENTITLEMENTS, **{"com.apple.developer.team-identifier": "OTHER99999"})
            with patch.object(verify_ipa, "_signed_entitlements", return_value=bad_team):
                with self.assertRaisesRegex(verify_ipa.VerificationError, "signed team does not match"):
                    verify_ipa.verify(self.ipa, EXPECTED, self.root)

            bad_app = dict(VALID_ENTITLEMENTS, **{"application-identifier": "OTHER99999.local.mairon.prototype"})
            with patch.object(verify_ipa, "_signed_entitlements", return_value=bad_app):
                with self.assertRaisesRegex(verify_ipa.VerificationError, "signed application identifier"):
                    verify_ipa.verify(self.ipa, EXPECTED, self.root)

    def test_rejects_non_app_store_and_invalid_profiles(self):
        cases = [
            (_valid_profile(Entitlements="bad"), "provisioning entitlements are missing"),
            (
                _valid_profile(Entitlements={"application-identifier": "X.Y", "get-task-allow": False}),
                "provisioning application identifier mismatch",
            ),
            (
                _valid_profile(Entitlements={"application-identifier": VALID_ENTITLEMENTS["application-identifier"]}),
                "provisioning profile permits debugging",
            ),
            (_valid_profile(ProvisionedDevices=["udid-1"]), "not App Store distribution"),
            (_valid_profile(ProvisionsAllDevices=True), "not App Store distribution"),
            (_valid_profile(TeamIdentifier=["OTHER12345"]), "provisioning team does not match"),
            (_valid_profile(DeveloperCertificates=[]), "distribution certificate list is missing"),
            (_valid_profile(DeveloperCertificates=["not-bytes"]), "distribution certificate list is missing"),
            (_valid_profile(ExpirationDate="2099-01-01"), "provisioning expiration is missing"),
        ]
        for profile, pattern in cases:
            with self.subTest(pattern=pattern):
                with patch.object(verify_ipa, "_run", side_effect=_make_fake_run(profile=profile)):
                    with patch.object(verify_ipa, "_signed_entitlements", return_value=VALID_ENTITLEMENTS):
                        with self.assertRaisesRegex(verify_ipa.VerificationError, pattern):
                            verify_ipa.verify(self.ipa, EXPECTED, self.root)

    def test_accepts_naive_future_expiration_date_as_utc(self):
        naive_future = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) + datetime.timedelta(days=5)
        with patch.object(verify_ipa, "_run", side_effect=_make_fake_run(profile=_valid_profile(ExpirationDate=naive_future))):
            with patch.object(verify_ipa, "_signed_entitlements", return_value=VALID_ENTITLEMENTS):
                receipt = verify_ipa.verify(self.ipa, EXPECTED, self.root)
        self.assertTrue(receipt["team_verified"])


class VerifyIpaMainCliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.ipa = self.root / "app.ipa"
        self.ipa.write_bytes(b"zip")
        self.receipt = self.root / "out" / "receipt.json"
        self.env = {
            "SOURCE_SHA": EXPECTED["source_sha"],
            "BUILD_NUMBER": EXPECTED["build_number"],
            "BUNDLE": EXPECTED["bundle"],
            "APPLE_TEAM_ID": EXPECTED["team_id"],
            "APP_VERSION": EXPECTED["version"],
            "RUNNER_TEMP": str(self.root),
        }

    def tearDown(self):
        self.tmp.cleanup()

    def test_wrong_arg_count_returns_2(self):
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            code = verify_ipa.main(["only-one"])
        self.assertEqual(code, 2)
        self.assertIn("usage: verify_ipa.py", stderr.getvalue())

    def test_invalid_env_inputs_return_1(self):
        cases = [
            ("SOURCE_SHA", "A" * 40, "lowercase Git SHA"),
            ("BUILD_NUMBER", "0", "positive integer"),
            ("BUNDLE", "singlelabel", "BUNDLE is invalid"),
            ("APPLE_TEAM_ID", "bad", "APPLE_TEAM_ID is invalid"),
            ("APP_VERSION", "1.2.3.4", "APP_VERSION is invalid"),
            ("RUNNER_TEMP", str(self.root / "nope"), "RUNNER_TEMP must exist"),
        ]
        for key, bad_val, message in cases:
            with self.subTest(key=key):
                env = dict(self.env, **{key: bad_val})
                stderr = io.StringIO()
                with patch.dict(os.environ, env, clear=True), redirect_stderr(stderr):
                    code = verify_ipa.main([str(self.ipa), str(self.receipt)])
                self.assertEqual(code, 1)
                self.assertIn(message, stderr.getvalue())

    def test_writes_receipt_exclusively_and_rejects_overwrite(self):
        stdout = io.StringIO()
        fake_receipt = {"ipa_sha256": "0" * 64, "team_verified": True}
        with patch.dict(os.environ, self.env, clear=True):
            with patch.object(verify_ipa, "verify", return_value=fake_receipt), redirect_stdout(stdout):
                code = verify_ipa.main([str(self.ipa), str(self.receipt)])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(self.receipt.read_text(encoding="utf-8")), fake_receipt)
        self.assertEqual(json.loads(stdout.getvalue()), fake_receipt)

        stderr = io.StringIO()
        with patch.dict(os.environ, self.env, clear=True):
            with patch.object(verify_ipa, "verify", return_value=fake_receipt), redirect_stderr(stderr):
                code = verify_ipa.main([str(self.ipa), str(self.receipt)])
        self.assertEqual(code, 1)
        self.assertIn("receipt path already exists", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
