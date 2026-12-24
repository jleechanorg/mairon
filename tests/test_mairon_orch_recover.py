import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import mairon_orch_recover as rec  # noqa: E402


class OrchRecoverTests(unittest.TestCase):
    def test_repo_roles_and_briefs_exist(self):
        areas = rec.load_areas()
        lines = rec.report(areas=areas, live={"coord", "mairon p1", "cloud sat"})
        text = "\n".join(lines)
        self.assertIn("surface='coord'", text)
        self.assertIn("surface='mairon p1'", text)
        self.assertIn("surface='cloud sat'", text)
        self.assertNotIn("missing_briefs:", text)
        self.assertEqual(text.count("status=alive"), 3)

    def test_missing_surface_is_reported(self):
        areas = rec.load_areas()
        lines = rec.report(areas=areas, live={"coord"})
        text = "\n".join(lines)
        self.assertIn("status=missing", text)
        self.assertIn("status=alive", text)


if __name__ == "__main__":
    unittest.main()
