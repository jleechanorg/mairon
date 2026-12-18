import re
import unittest
from pathlib import Path

from scripts.mairon_routing import SYSTEM_HEADER


class MaironRoutingTests(unittest.TestCase):
    def test_swift_draft_and_python_relay_use_the_same_public_header(self):
        root = Path(__file__).resolve().parents[1]
        swift_path = root / "mairon/Sources/MaironCore/InstinctClient.swift"
        swift = swift_path.read_text()
        block = re.search(r'let body = """\n([\s\S]+?)\n\s*"""', swift)
        self.assertIsNotNone(block)
        swift_lines = [line.strip() for line in block[1].splitlines()]
        separator = swift_lines.index("")
        self.assertEqual(swift_lines[separator + 1:], [r"\(message)"])
        swift_header = "\n".join(swift_lines[:separator]).replace(r"\(id)", "work-42")
        expected = ["MAIRON work-42",
                    "Mairon message format: https://github.com/jleechanorg/mairon/blob/main/mairon/SOUL.md",
                    "Reply with exactly one first line: MAIRON work-42 | <your reply>"]
        self.assertEqual(swift_header.splitlines(), expected)
        self.assertEqual(SYSTEM_HEADER.format(id="work-42").splitlines(), expected)
        self.assertTrue((root / "mairon/SOUL.md").is_file())
