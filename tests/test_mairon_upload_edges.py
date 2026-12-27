"""Offline edge-case unit tests for scripts/mairon_upload.py."""

import base64
import hashlib
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
import mairon_upload
from mairon_upload import (
    LEGACY_MULTI_ATTACHMENT_LIMIT,
    MAX_ATTACHMENTS,
    UploadError,
    attachment_limit,
    decode_attachment,
    decode_attachments,
    private_file,
    supports_attachment_kinds,
    upload_signature,
)


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


class UploadDecodeEdgeTests(unittest.TestCase):
    def test_rejects_non_dict_payloads(self):
        for bad in (None, [], "attachment", 42, True):
            with self.subTest(bad=bad), self.assertRaises(UploadError):
                decode_attachment(bad)

    def test_filename_boundary_and_invalid_chars(self):
        data = _b64(b"x")
        invalid_names = (
            None,
            123,
            "",
            ".",
            "..",
            "trailing-space.png ",
            "trailing-dot.png.",
            "a/b.png",
            "a\\b.png",
            "nul\x00.png",
            "del\x7f.png",
            "a" * 252 + ".png",  # 256 chars
        )
        for name in invalid_names:
            with self.subTest(name=name), self.assertRaises(UploadError):
                decode_attachment({"name": name, "kind": "image", "data": data})

        max_name = "a" * 251 + ".png"  # 255 chars
        self.assertEqual(len(max_name), 255)
        upload = decode_attachment({"name": max_name, "kind": "image", "data": data})
        self.assertEqual(upload.name, max_name)

    def test_data_encoding_and_size_boundaries(self):
        for bad_data in (None, 123, b"YWJj", "é===", "YW Jj", "YWJj\n"):
            with self.subTest(bad_data=bad_data), self.assertRaises(UploadError):
                decode_attachment({"name": "note.txt", "kind": "file", "data": bad_data})

        with mock.patch.object(mairon_upload, "MAX_ATTACHMENT_BYTES", 5):
            ok = decode_attachment({"name": "ok.bin", "kind": "file", "data": _b64(b"12345")})
            self.assertEqual(ok.data, b"12345")
            with self.assertRaises(UploadError):
                decode_attachment({"name": "big.bin", "kind": "file", "data": _b64(b"123456")})

    def test_video_and_unknown_file_mime_rules(self):
        data = _b64(b"bytes")
        for bad_name in ("photo.png", "readme.txt", "blob.maironunknown"):
            with self.subTest(bad_name=bad_name), self.assertRaises(UploadError):
                decode_attachment({"name": bad_name, "kind": "video", "data": data})

        video = decode_attachment({"name": "clip.mp4", "kind": "video", "data": data})
        self.assertTrue(video.mime.startswith("video/"))

        unknown = decode_attachment(
            {"name": "archive.maironunknown", "kind": "file", "data": data}
        )
        self.assertEqual(unknown.mime, "application/octet-stream")


class DecodeAttachmentsAndSignatureEdgeTests(unittest.TestCase):
    def test_rejects_non_list_and_accepts_max_count(self):
        item = {"name": "a.bin", "kind": "file", "data": _b64(b"a")}
        for bad in (None, {}, "items", (item,)):
            with self.subTest(bad=type(bad).__name__), self.assertRaises(UploadError):
                decode_attachments(bad)

        uploads = decode_attachments([item] * MAX_ATTACHMENTS)
        self.assertEqual(len(uploads), MAX_ATTACHMENTS)

    def test_aggregate_size_exact_boundary_is_accepted(self):
        with mock.patch.object(mairon_upload, "MAX_ATTACHMENT_BYTES", 8):
            uploads = decode_attachments([
                {"name": "one.bin", "kind": "file", "data": _b64(b"12345")},
                {"name": "two.bin", "kind": "file", "data": _b64(b"678")},
            ])
            self.assertEqual(sum(len(u.data) for u in uploads), 8)

    def test_upload_signature_empty_and_single(self):
        self.assertIsNone(upload_signature([]))
        raw = b"single-item"
        upload = decode_attachment({"name": "one.png", "kind": "image", "data": _b64(raw)})
        self.assertEqual(
            upload_signature([upload]),
            ["one.png", "image", hashlib.sha256(raw).hexdigest()],
        )


class PrivateFileEdgeTests(unittest.TestCase):
    def test_creates_nested_state_dir_and_cleans_up_on_exception(self):
        upload = decode_attachment({"name": "doc.txt", "kind": "file", "data": _b64(b"secret")})
        with tempfile.TemporaryDirectory() as root:
            nested = Path(root) / "a" / "b"
            with self.assertRaisesRegex(RuntimeError, "boom"):
                with private_file(nested, upload) as path:
                    self.assertTrue(path.exists())
                    self.assertEqual(stat.S_IMODE(nested.stat().st_mode), 0o700)
                    saved_path = path
                    raise RuntimeError("boom")
            self.assertFalse(saved_path.exists())
            self.assertEqual(list(nested.iterdir()), [])

    def test_tolerates_pre_deleted_file_on_exit(self):
        upload = decode_attachment({"name": "gone.txt", "kind": "file", "data": _b64(b"temp")})
        with tempfile.TemporaryDirectory() as root:
            with private_file(root, upload) as path:
                path.unlink()
                saved_dir = path.parent
            self.assertFalse(saved_dir.exists())


class CapabilityEdgeTests(unittest.TestCase):
    def test_attachment_limit_disabled_and_single(self):
        for resp in (None, "yes", {}, {"attachments": False}, {"attachments": 1}):
            with self.subTest(resp=resp):
                self.assertEqual(attachment_limit(resp, https=True), 0)
                self.assertEqual(attachment_limit(resp, https=False), 0)

        for resp in (
            {"attachments": True},
            {"attachments": True, "multiple_attachments": False},
            {"attachments": True, "multiple_attachments": 1},
            {"attachments": True, "max_attachments": 20},
        ):
            with self.subTest(resp=resp):
                self.assertEqual(attachment_limit(resp, https=True), 1)
                self.assertEqual(attachment_limit(resp, https=False), 1)

    def test_attachment_limit_https_and_legacy_caps(self):
        multi = {"attachments": True, "multiple_attachments": True}
        self.assertEqual(attachment_limit(multi, https=True), LEGACY_MULTI_ATTACHMENT_LIMIT)
        self.assertEqual(attachment_limit(multi, https=False), LEGACY_MULTI_ATTACHMENT_LIMIT)

        advertised = {**multi, "max_attachments": MAX_ATTACHMENTS}
        self.assertEqual(attachment_limit(advertised, https=True), MAX_ATTACHMENTS)
        self.assertEqual(attachment_limit(advertised, https=False), LEGACY_MULTI_ATTACHMENT_LIMIT)

        self.assertEqual(attachment_limit({**multi, "max_attachments": 1}, https=True), 1)
        self.assertEqual(attachment_limit({**multi, "max_attachments": 15}, https=True), 15)

        for bad_max in (0, -1, MAX_ATTACHMENTS + 1, True, False, "10", 10.0, None):
            with self.subTest(bad_max=bad_max):
                self.assertEqual(
                    attachment_limit({**multi, "max_attachments": bad_max}, https=True),
                    1,
                )

    def test_supports_attachment_kinds_malformed_and_empty_lists(self):
        upload = decode_attachment({"name": "a.png", "kind": "image", "data": _b64(b"img")})
        for bad_kinds in ("image", 123, {}, ["image", 1], []):
            with self.subTest(bad_kinds=bad_kinds):
                self.assertFalse(
                    supports_attachment_kinds(
                        {"attachments": True, "attachment_kinds": bad_kinds},
                        [upload],
                    )
                )
        self.assertTrue(
            supports_attachment_kinds({"attachments": True, "attachment_kinds": []}, [])
        )


if __name__ == "__main__":
    unittest.main()
