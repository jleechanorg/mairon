import base64
import hashlib
import stat
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
from mairon_upload import (
    LEGACY_MULTI_ATTACHMENT_LIMIT,
    MAX_ATTACHMENTS,
    MAX_ATTACHMENT_BYTES,
    UploadError,
    attachment_limit,
    decode_attachment,
    decode_attachments,
    private_file,
    supports_attachment_kinds,
    supports_attachments,
    supports_multiple_attachments,
    upload_signature,
)


class UploadTests(unittest.TestCase):
    def test_decodes_and_hashes_synthetic_image_without_repr_leak(self):
        raw = b"synthetic-image-bytes"
        upload = decode_attachment(
            {
                "name": "after.png",
                "kind": "image",
                "data": base64.b64encode(raw).decode("ascii"),
            }
        )
        self.assertEqual(upload.data, raw)
        self.assertEqual(upload.sha256, hashlib.sha256(raw).hexdigest())
        self.assertEqual(upload.mime, "image/png")
        self.assertNotIn(raw.decode(), repr(upload))
        self.assertEqual(upload.encoded, base64.b64encode(raw).decode("ascii"))

    def test_validates_filename_kind_base64_and_size(self):
        valid_data = base64.b64encode(b"synthetic").decode("ascii")
        for name in ("../image.png", "folder\\image.png", ".", "bad\nname.png"):
            with self.subTest(name=name), self.assertRaises(UploadError):
                decode_attachment({"name": name, "kind": "image", "data": valid_data})
        for kind in ("audio", [], None):
            with self.subTest(kind=kind), self.assertRaises(UploadError):
                decode_attachment(
                    {"name": "image.png", "kind": kind, "data": valid_data}
                )
        with self.assertRaises(UploadError):
            decode_attachment(
                {"name": "movie.mp4", "kind": "image", "data": valid_data}
            )
        for encoded in (
            "not-base64!",
            "",
            "A" * (4 * ((MAX_ATTACHMENT_BYTES + 2) // 3) + 1),
        ):
            with (
                self.subTest(encoded_length=len(encoded)),
                self.assertRaises(UploadError),
            ):
                decode_attachment(
                    {"name": "document.bin", "kind": "file", "data": encoded}
                )

    def test_private_file_is_scoped_private_and_removed(self):
        raw = b"temporary synthetic attachment"
        upload = decode_attachment(
            {
                "name": "before.jpg",
                "kind": "image",
                "data": base64.b64encode(raw).decode("ascii"),
            }
        )
        with tempfile.TemporaryDirectory() as root:
            with private_file(root, upload) as path:
                self.assertEqual(path.name, "before.jpg")
                self.assertEqual(path.read_bytes(), raw)
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
                self.assertEqual(path.parent.parent, Path(root))
                saved_path = path
            self.assertFalse(saved_path.exists())
            self.assertEqual(list(Path(root).iterdir()), [])

    def test_remote_capability_must_be_explicit(self):
        self.assertTrue(supports_attachments({"ok": True, "attachments": True}))
        for response in ({"ok": True}, {"attachments": False}, None, True):
            with self.subTest(response=response):
                self.assertFalse(supports_attachments(response))

    def test_ordered_multi_upload_preserves_hashes_and_aggregate_limit(self):
        uploads = decode_attachments([
            {"name": "one.png", "kind": "image",
             "data": base64.b64encode(b"first").decode("ascii")},
            {"name": "two.mp4", "kind": "video",
             "data": base64.b64encode(b"second").decode("ascii")},
        ])
        self.assertEqual([upload.name for upload in uploads], ["one.png", "two.mp4"])
        self.assertEqual(
            upload_signature(uploads),
            [
                ["one.png", "image", hashlib.sha256(b"first").hexdigest()],
                ["two.mp4", "video", hashlib.sha256(b"second").hexdigest()],
            ],
        )
        with self.assertRaises(UploadError):
            decode_attachments([])
        with self.assertRaises(UploadError):
            decode_attachments([{"name": "x.bin", "kind": "file", "data": "eA=="}]
                               * (MAX_ATTACHMENTS + 1))

    def test_multi_and_kind_capabilities_are_explicit(self):
        caps = {
            "attachments": True,
            "multiple_attachments": True,
            "attachment_kinds": ["image", "video"],
        }
        uploads = decode_attachments([
            {"name": "one.png", "kind": "image",
             "data": base64.b64encode(b"first").decode("ascii")},
            {"name": "two.mp4", "kind": "video",
             "data": base64.b64encode(b"second").decode("ascii")},
        ])
        self.assertTrue(supports_attachments(caps))
        self.assertTrue(supports_multiple_attachments(caps))
        self.assertTrue(supports_attachment_kinds(caps, uploads))
        self.assertFalse(supports_multiple_attachments({"attachments": True}))
        self.assertTrue(
            supports_attachment_kinds(
                {"attachments": True}, [uploads[0]]
            )
        )
        self.assertFalse(
            supports_attachment_kinds(
                {**caps, "attachment_kinds": ["image"]}, uploads
            )
        )
        for disabled in (
            {"attachment_kinds": ["image"]},
            {"attachments": False, "attachment_kinds": ["image"]},
            {"attachments": 1, "attachment_kinds": ["image"]},
        ):
            with self.subTest(disabled=disabled):
                self.assertFalse(supports_attachment_kinds(disabled, [uploads[0]]))

    def test_aggregate_size_limit_is_strict(self):
        import mairon_upload

        original_limit = mairon_upload.MAX_ATTACHMENT_BYTES
        try:
            mairon_upload.MAX_ATTACHMENT_BYTES = 8
            values = [
                {"name": "one.bin", "kind": "file",
                 "data": base64.b64encode(b"12345").decode("ascii")},
                {"name": "two.bin", "kind": "file",
                 "data": base64.b64encode(b"6789").decode("ascii")},
            ]
            with self.assertRaises(UploadError):
                decode_attachments(values)
        finally:
            mairon_upload.MAX_ATTACHMENT_BYTES = original_limit

    def test_attachment_limit_enforces_https_and_legacy_bounds(self):
        for response in (None, "yes", {}, {"attachments": False}, {"attachments": 1}):
            with self.subTest(response=response):
                self.assertEqual(attachment_limit(response, https=True), 0)
        for response in (
            {"attachments": True},
            {"attachments": True, "multiple_attachments": False},
            {"attachments": True, "multiple_attachments": 1},
        ):
            with self.subTest(response=response):
                self.assertEqual(attachment_limit(response, https=True), 1)
        multi = {"attachments": True, "multiple_attachments": True}
        self.assertEqual(
            attachment_limit({**multi, "max_attachments": MAX_ATTACHMENTS}, https=False),
            LEGACY_MULTI_ATTACHMENT_LIMIT,
        )
        self.assertEqual(attachment_limit(multi, https=True), LEGACY_MULTI_ATTACHMENT_LIMIT)
        for valid in (1, 12, MAX_ATTACHMENTS):
            with self.subTest(valid=valid):
                self.assertEqual(
                    attachment_limit({**multi, "max_attachments": valid}, https=True),
                    valid,
                )
        for invalid in (True, False, 0, -1, MAX_ATTACHMENTS + 1, "20", None, 3.5):
            with self.subTest(invalid=invalid):
                self.assertEqual(
                    attachment_limit({**multi, "max_attachments": invalid}, https=True),
                    1,
                )

    def test_upload_signature_empty_and_single(self):
        self.assertIsNone(upload_signature([]))
        raw = b"single-bytes"
        upload = decode_attachment(
            {
                "name": "solo.png",
                "kind": "image",
                "data": base64.b64encode(raw).decode("ascii"),
            }
        )
        self.assertEqual(
            upload_signature([upload]),
            ["solo.png", "image", hashlib.sha256(raw).hexdigest()],
        )

    def test_decode_attachment_edge_cases(self):
        valid_data = base64.b64encode(b"ok").decode("ascii")
        with self.assertRaises(UploadError):
            decode_attachment("not-a-dict")
        for bad_name in ("..", "bad.png ", "bad.png.", ""):
            with self.subTest(bad_name=bad_name), self.assertRaises(UploadError):
                decode_attachment({"name": bad_name, "kind": "image", "data": valid_data})
        for bad_data in (123, "éééé"):
            with self.subTest(bad_data=bad_data), self.assertRaises(UploadError):
                decode_attachment({"name": "doc.bin", "kind": "file", "data": bad_data})
        with self.assertRaises(UploadError):
            decode_attachment({"name": "note.txt", "kind": "video", "data": valid_data})
        with self.assertRaises(UploadError):
            decode_attachments("not-a-list")

    def test_supports_attachment_kinds_rejects_malformed_lists(self):
        upload = decode_attachment(
            {
                "name": "pic.png",
                "kind": "image",
                "data": base64.b64encode(b"img").decode("ascii"),
            }
        )
        for bad in ("image", [123], ["image", None], {}):
            with self.subTest(bad=bad):
                self.assertFalse(
                    supports_attachment_kinds(
                        {"attachments": True, "attachment_kinds": bad},
                        [upload],
                    )
                )

    def test_private_file_cleans_up_on_exception(self):
        upload = decode_attachment(
            {
                "name": "boom.bin",
                "kind": "file",
                "data": base64.b64encode(b"data").decode("ascii"),
            }
        )
        with tempfile.TemporaryDirectory() as root:
            saved_path = None
            with self.assertRaises(RuntimeError):
                with private_file(root, upload) as path:
                    saved_path = path
                    raise RuntimeError("boom")
            self.assertIsNotNone(saved_path)
            self.assertFalse(saved_path.exists())
            self.assertEqual(list(Path(root).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
