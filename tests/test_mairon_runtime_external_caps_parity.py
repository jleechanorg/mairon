"""Parity tests between mairon/runtime external_caps.rs and scripts/mairon_upload.py."""

import base64
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from mairon_upload import (  # noqa: E402
    LEGACY_MULTI_ATTACHMENT_LIMIT,
    MAX_ATTACHMENTS,
    decode_attachment,
    supports_attachment_kinds,
    supports_attachments,
    supports_multiple_attachments,
    attachment_limit,
)

EXTERNAL_CAPS_RS = ROOT / "mairon" / "runtime" / "src" / "chat_relay" / "external_caps.rs"


def _sample_uploads():
    data = base64.b64encode(b"synthetic").decode("ascii")
    return [
        decode_attachment({"name": "a.png", "kind": "image", "data": data}),
        decode_attachment({"name": "b.mp4", "kind": "video", "data": data}),
        decode_attachment({"name": "c.bin", "kind": "file", "data": data}),
    ]


class ExternalCapsRuntimeParityTests(unittest.TestCase):
    def setUp(self):
        self.rust_source = EXTERNAL_CAPS_RS.read_text(encoding="utf-8")

    def test_rust_constants_match_python_upload_contract(self):
        kinds_match = re.search(
            r'const\s+KINDS:\s*\[&str;\s*3\]\s*=\s*\["([^"]+)",\s*"([^"]+)",\s*"([^"]+)"\];',
            self.rust_source,
        )
        self.assertIsNotNone(kinds_match, "KINDS constant missing from external_caps.rs")
        self.assertEqual(list(kinds_match.groups()), ["image", "video", "file"])

        default_match = re.search(r"\.map_or\((\d+),", self.rust_source)
        self.assertIsNotNone(default_match, "legacy default map_or missing from external_caps.rs")
        self.assertEqual(int(default_match.group(1)), LEGACY_MULTI_ATTACHMENT_LIMIT)

        range_match = re.search(r"\((\d+)\.\.=(\d+)\)\.contains\(n\)", self.rust_source)
        self.assertIsNotNone(range_match, "max_attachments bounds check missing from external_caps.rs")
        self.assertEqual(int(range_match.group(1)), 1)
        self.assertEqual(int(range_match.group(2)), MAX_ATTACHMENTS)

        self.assertIn("Value::is_string", self.rust_source)
        for field in (
            "busy",
            "threaded_replies",
            "attachments",
            "multiple_attachments",
            "max_attachments",
            "attachment_kinds",
        ):
            with self.subTest(field=field):
                self.assertIn(f'"{field}"', self.rust_source)

    def test_attachment_limit_matches_rust_legacy_and_bounds_rules(self):
        cases = [
            ({}, True, 0),
            ({"attachments": False, "multiple_attachments": True, "max_attachments": 5}, True, 0),
            ({"attachments": "true"}, True, 0),
            ({"attachments": True}, True, 1),
            ({"attachments": True, "multiple_attachments": False, "max_attachments": 5}, True, 1),
            ({"attachments": True, "multiple_attachments": True}, True, LEGACY_MULTI_ATTACHMENT_LIMIT),
            ({"attachments": True, "multiple_attachments": True, "max_attachments": 1}, True, 1),
            ({"attachments": True, "multiple_attachments": True, "max_attachments": 12}, True, 12),
            ({"attachments": True, "multiple_attachments": True, "max_attachments": MAX_ATTACHMENTS}, True, MAX_ATTACHMENTS),
            ({"attachments": True, "multiple_attachments": True, "max_attachments": MAX_ATTACHMENTS}, False, LEGACY_MULTI_ATTACHMENT_LIMIT),
        ]
        for raw, https, expected in cases:
            with self.subTest(raw=raw, https=https):
                self.assertEqual(attachment_limit(raw, https=https), expected)

    def test_malformed_max_attachments_never_gains_capability(self):
        for bad_limit in ("many", True, False, 0, -1, MAX_ATTACHMENTS + 1, 2.5, None, [5], {"n": 5}):
            raw = {
                "attachments": True,
                "multiple_attachments": True,
                "max_attachments": bad_limit,
            }
            with self.subTest(max_attachments=bad_limit):
                self.assertEqual(attachment_limit(raw, https=True), 1)
                self.assertTrue(supports_attachments(raw))
                self.assertTrue(supports_multiple_attachments(raw))

    def test_attachment_kinds_fail_closed_on_non_string_entries(self):
        uploads = _sample_uploads()
        self.assertTrue(supports_attachment_kinds({"attachments": True}, uploads))
        self.assertTrue(
            supports_attachment_kinds(
                {"attachments": True, "attachment_kinds": ["image", "video", "file"]},
                uploads,
            )
        )
        for bad_kinds in (["image", True], ["image", 1], "image", {"image": True}, []):
            raw = {"attachments": True, "attachment_kinds": bad_kinds}
            with self.subTest(attachment_kinds=bad_kinds):
                self.assertFalse(supports_attachment_kinds(raw, [uploads[0]]))


if __name__ == "__main__":
    unittest.main()
