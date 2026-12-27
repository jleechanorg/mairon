"""Edge-case offline unit tests for mairon.release.asc."""
import base64
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import plistlib
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from mairon.release import asc

DELIVERY = "96ef638e-9aa0-4220-ac79-504088561ca0"
DELIVERY_2 = "11111111-2222-3333-4444-555555555555"


class AscEdgeCasesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        env = patch.dict(
            os.environ,
            WORK=tmp.name,
            RECEIPTS=tmp.name,
            SOURCE_SHA="a" * 40,
            APP_VERSION="1.0",
            BUILD_NUMBER="43",
            BUNDLE="test.fixture",
            ASC_APP_ID="123",
            ASC_KEY_ID="fixture",
            ASC_ISSUER_ID="fixture",
            ASC_KEY_PATH="nonexistent",
            APPLE_TEAM_ID="TEAM",
            GITHUB_RUN_ID="1000",
        )
        env.start()
        self.addCleanup(env.stop)
        self.ipa = self.work / "Mairon.ipa"
        self.ipa.write_bytes(b"synthetic-ipa")
        self.proof = {
            "source_sha": "a" * 40,
            "build_number": "43",
            "version": "1.0",
            "bundle_id": "test.fixture",
            "get_task_allow": False,
            "ipa_sha256": hashlib.sha256(self.ipa.read_bytes()).hexdigest(),
        }
        (self.work / "verified.json").write_text(json.dumps(self.proof))
        self.manifest = self.work / "manifest.json"

    def _reserve(self):
        asc.record(upload_attempted=False, app_id="123", run_id="1000")
        with patch.object(asc, "builds", return_value=[]):
            asc.main("reserve")

    def _make_profile_b64(self, **overrides):
        profile = {
            "TeamIdentifier": ["TEAM"],
            "ExpirationDate": datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=5),
            "Entitlements": {
                "application-identifier": "TEAM.test.fixture",
                "get-task-allow": False,
            },
        }
        profile.update(overrides)
        return plistlib.dumps(profile)

    def test_no_redirect_always_returns_none(self):
        handler = asc.NoRedirect()
        self.assertIsNone(handler.redirect_request(None, None, 302, "Found", {}, "https://evil.invalid"))

    def test_token_extracts_single_jwt_and_rejects_missing_or_multiple(self):
        jwt1 = "eyJhbGciOiJFUzI1NiJ9.eyJpc3MiOiJ0ZXN0In0.sig_one"
        jwt2 = "eyJhbGciOiJFUzI1NiJ9.eyJpc3MiOiJ0d28ifQ.sig_two"
        with patch.object(asc.subprocess, "run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, stdout=b"", stderr=f"token: {jwt1}\n".encode())
            self.assertEqual(asc.token(), jwt1)

            run.return_value = subprocess.CompletedProcess([], 0, stdout=b"no token here", stderr=b"")
            with self.assertRaisesRegex(ValueError, "token generation failed"):
                asc.token()

            run.return_value = subprocess.CompletedProcess([], 0, stdout=jwt1.encode() + b"\n", stderr=jwt2.encode())
            with self.assertRaisesRegex(ValueError, "token generation failed"):
                asc.token()

    def test_pages_handles_single_object_pagination_and_rejects_bad_origins(self):
        page1 = json.dumps({
            "data": {"id": "1"},
            "links": {"next": "https://api.appstoreconnect.apple.com/v1/builds?cursor=2"},
        }).encode()
        page2 = json.dumps({"data": [{"id": "2"}], "links": {}}).encode()

        def make_resp(raw):
            cm = MagicMock()
            cm.__enter__.return_value = io.BytesIO(raw)
            cm.__exit__.return_value = False
            return cm

        with patch.object(asc, "token", return_value="jwt"), patch.object(asc, "build_opener") as opener:
            opener.return_value.open.side_effect = [make_resp(page1), make_resp(page2)]
            rows = list(asc.pages("builds", {"limit": 1}))
            self.assertEqual(rows, [{"id": "1"}, {"id": "2"}])
            self.assertEqual(opener.return_value.open.call_count, 2)

            for bad_url in (
                "http://api.appstoreconnect.apple.com/v1/builds",
                "https://api.appstoreconnect.apple.com/v2/builds",
            ):
                bad_page = json.dumps({"data": [], "links": {"next": bad_url}}).encode()
                opener.return_value.open.side_effect = [make_resp(bad_page)]
                with self.subTest(bad_url=bad_url), self.assertRaisesRegex(ValueError, "pagination URL"):
                    list(asc.pages("builds", {}))

    def test_check_app_fetches_missing_profile_content_and_skips_inactive_profiles(self):
        valid_plist = self._make_profile_b64()

        def fake_pages(path, _query):
            if path == "apps/123":
                return [{"id": "123", "attributes": {"bundleId": "test.fixture"}}]
            if path == "bundleIds":
                return [{"id": "bid", "attributes": {"identifier": "test.fixture"}}]
            if path == "bundleIds/bid/profiles":
                return [
                    {"id": "skip-type", "attributes": {"profileType": "IOS_APP_DEVELOPMENT", "profileState": "ACTIVE"}},
                    {"id": "skip-state", "attributes": {"profileType": "IOS_APP_STORE", "profileState": "INVALID"}},
                    {"id": "fetch-me", "attributes": {"profileType": "IOS_APP_STORE", "profileState": "ACTIVE"}},
                ]
            if path == "profiles/fetch-me":
                return [{"id": "fetch-me", "attributes": {"profileContent": base64.b64encode(valid_plist).decode()}}]
            raise AssertionError(f"unexpected path: {path}")

        with patch.object(asc, "pages", side_effect=fake_pages), patch.object(asc.subprocess, "run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, stdout=valid_plist)
            asc.check_app()
            run.assert_called_once()

    def test_check_app_rejects_expired_debuggable_or_device_scoped_profiles(self):
        past = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=1)
        bad_profiles = [
            self._make_profile_b64(ExpirationDate=past),
            self._make_profile_b64(Entitlements={"application-identifier": "TEAM.test.fixture", "get-task-allow": True}),
            self._make_profile_b64(ProvisionedDevices=["UDID-1"]),
            self._make_profile_b64(ProvisionsAllDevices=True),
        ]

        def fake_pages(path, _query):
            return {
                "apps/123": [{"id": "123", "attributes": {"bundleId": "test.fixture"}}],
                "bundleIds": [{"id": "bid", "attributes": {"identifier": "test.fixture"}}],
                "bundleIds/bid/profiles": [
                    {"id": "p1", "attributes": {"profileType": "IOS_APP_STORE", "profileState": "ACTIVE", "profileContent": "eA=="}}
                ],
            }[path]

        for plist_bytes in bad_profiles:
            with patch.object(asc, "pages", side_effect=fake_pages), patch.object(asc.subprocess, "run") as run:
                run.return_value = subprocess.CompletedProcess([], 0, stdout=plist_bytes)
                with self.subTest(plist_bytes=plist_bytes), self.assertRaisesRegex(ValueError, "No active App Store profile"):
                    asc.check_app()

    def test_linked_build_states_and_relationship_validation(self):
        receipt = {"delivery_id": DELIVERY.upper(), "app_id": "123", "build_number": "43", "version": "1.0"}

        with patch.object(asc, "pages", return_value=[]):
            self.assertIsNone(asc.linked_build(receipt))

        def row_with(state, link=None):
            return [{
                "id": DELIVERY.lower(),
                "type": "buildUploads",
                "attributes": {
                    "platform": "IOS",
                    "state": {"state": state},
                    "cfBundleVersion": "43",
                    "cfBundleShortVersionString": "1.0",
                },
                "relationships": {"build": {"data": link}},
            }]

        for pending in ("PROCESSING", "AWAITING_UPLOAD"):
            with patch.object(asc, "pages", return_value=row_with(pending)):
                self.assertIsNone(asc.linked_build(receipt))
                self.assertEqual(json.loads(self.manifest.read_text())["processing"], "UPLOAD_" + pending)

        with patch.object(asc, "pages", return_value=row_with("COMPLETE", link=None)):
            self.assertIsNone(asc.linked_build(receipt))

        with patch.object(asc, "pages", return_value=row_with("UNKNOWN_STATE")):
            with self.assertRaisesRegex(ValueError, "Unexpected Apple upload state"):
                asc.linked_build(receipt)

        with patch.object(asc, "pages", return_value=row_with("COMPLETE", link={"type": "wrong", "id": "100"})):
            with self.assertRaisesRegex(ValueError, "Wrong Apple build relationship"):
                asc.linked_build(receipt)

    def test_upload_dedupes_identical_delivery_ids_and_rejects_ambiguous_or_nonzero(self):
        self._reserve()
        with patch.object(asc.subprocess, "run") as run:
            run.return_value = subprocess.CompletedProcess(
                [], 0,
                stdout=f"Delivery UUID: {DELIVERY}\n".encode(),
                stderr=f"  Delivery ID: {DELIVERY.upper()}\n".encode(),
            )
            asc.main("upload")
        self.assertEqual(json.loads(self.manifest.read_text())["delivery_id"], DELIVERY)

        self._reserve()
        with patch.object(asc.subprocess, "run") as run:
            run.return_value = subprocess.CompletedProcess(
                [], 0,
                stdout=f"Delivery UUID: {DELIVERY}\nDelivery ID: {DELIVERY_2}\n".encode(),
                stderr=b"",
            )
            with self.assertRaisesRegex(ValueError, "Missing or ambiguous"):
                asc.main("upload")

        self._reserve()
        with patch.object(asc.subprocess, "run") as run:
            run.return_value = subprocess.CompletedProcess([], 2, stdout=b"err", stderr=b"")
            with self.assertRaisesRegex(ValueError, "Upload unconfirmed"):
                asc.main("upload")
        saved = json.loads(self.manifest.read_text())
        self.assertEqual(saved["upload_exit"], 2)
        self.assertEqual(saved["processing"], "SUBMISSION_UNCONFIRMED")

    def test_reconcile_original_run_override_ambiguous_builds_and_timeout_sleep(self):
        self._reserve()
        asc.record(
            run_id="999",
            upload_attempted=True,
            upload_exit=0,
            delivery_id=DELIVERY,
            upload_response_sha256="b" * 64,
        )
        valid_item = {
            "id": "100",
            "attributes": {"version": "43", "buildAudienceType": "INTERNAL_ONLY", "processingState": "VALID"},
        }
        with patch.dict(os.environ, ORIGINAL_RUN="999"), \
             patch.object(asc, "linked_build", return_value="100"), \
             patch.object(asc, "builds", return_value=[valid_item]):
            asc.reconcile(1)
        self.assertEqual(json.loads(self.manifest.read_text())["processing"], "VALID")

        with patch.dict(os.environ, ORIGINAL_RUN="999"), \
             patch.object(asc, "linked_build", return_value="100"), \
             patch.object(asc, "builds", return_value=[valid_item, valid_item]):
            with self.assertRaisesRegex(ValueError, "Ambiguous Apple build identity"):
                asc.reconcile(1)

        with patch.dict(os.environ, ORIGINAL_RUN="999"), \
             patch.object(asc, "linked_build", return_value=None), \
             patch.object(asc.time, "sleep") as sleep:
            with self.assertRaisesRegex(ValueError, "Processing unconfirmed"):
                asc.reconcile(2)
            sleep.assert_called_once_with(30)

    def test_main_preflight_reserve_mismatch_and_unknown_operation(self):
        with patch.object(asc, "check_app") as check_app, patch.object(asc, "builds", return_value=[]):
            asc.main("preflight")
            check_app.assert_called_once()
        saved = json.loads(self.manifest.read_text())
        self.assertTrue(saved["app_and_profile_verified"])
        self.assertEqual(saved["build_number"], "43")

        bad_proof = dict(self.proof, get_task_allow=True)
        (self.work / "verified.json").write_text(json.dumps(bad_proof))
        with patch.object(asc, "builds", return_value=[]), self.assertRaisesRegex(ValueError, "IPA receipt mismatch"):
            asc.main("reserve")

        with self.assertRaisesRegex(ValueError, "Unknown operation"):
            asc.main("bogus")


if __name__ == "__main__":
    unittest.main()
