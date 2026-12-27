import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import mairon_orch_recover as rec  # noqa: E402


class OrchRecoverTests(unittest.TestCase):
    def test_repo_roles_and_briefs_exist(self):
        areas = rec.load_areas()
        lines = rec.report(
            areas=areas,
            live={"coord", "mairon p1"},
            launchd={"org.mairon.cloud-sat"},
        )
        text = "\n".join(lines)
        self.assertIn("surface='coord'", text)
        self.assertIn("surface='mairon p1'", text)
        self.assertIn("cloud-seat-health: headless_launchd='org.mairon.cloud-sat'", text)
        self.assertIn("status=loaded", text)
        self.assertNotIn("missing_briefs:", text)
        self.assertEqual(text.count("status=alive"), 2)

    def test_missing_surface_is_reported(self):
        areas = rec.load_areas()
        lines = rec.report(areas=areas, live={"coord"}, launchd=set())
        text = "\n".join(lines)
        self.assertIn("status=missing", text)
        self.assertIn("status=alive", text)
        self.assertIn("status=not_loaded", text)

    def test_blank_or_non_string_surface_is_not_alive(self):
        areas = {
            "p0-coord": {"surface": ""},
            "fleet-orchestration-p1": {"surface": "   "},
            "cloud-seat-health": "malformed",
        }
        lines = rec.report(areas=areas, live={"", "   "}, launchd=set())
        text = "\n".join(lines)
        self.assertEqual(text.count("status=missing"), 2)
        self.assertNotIn("status=alive", text)
        self.assertIn("cloud-seat-health:", text)

    def test_non_dict_role_entry_defaults_to_missing(self):
        areas = {
            "p0-coord": ["not-a-dict"],
            "fleet-orchestration-p1": {"surface": 123},
        }
        lines = rec.report(areas=areas, live={"123", "not-a-dict"}, launchd=set())
        text = "\n".join(lines)
        self.assertEqual(text.count("status=missing"), 2)
        self.assertNotIn("status=alive", text)

    def test_live_surface_names_skips_unterminated_and_blank_quotes(self):
        sample = "\n".join([
            '[terminal] "coord" id=1',
            '[terminal] "mairon p1" id=2',
            '[terminal] "unterminated',
            '[terminal] "" id=3',
            '[terminal] "   " id=4',
            '[browser] "ignored" id=5',
        ])
        with (
            patch.object(rec.shutil, "which", return_value="/usr/local/bin/cmux"),
            patch.object(rec.subprocess, "check_output", return_value=sample),
        ):
            self.assertEqual(rec.live_surface_names(), {"coord", "mairon p1"})

    def test_live_launchd_labels_skips_blank_labels_and_handles_missing_stdout(self):
        sample = "\n".join([
            "PID\tStatus\tLabel",
            "123\t0\torg.mairon.cloud-sat",
            "456\t0\t",
            "789\t0\t   ",
            "no-tabs-here",
            "-\t0\tcom.example.agent  ",
        ])
        with patch.object(
            rec.subprocess,
            "run",
            return_value=SimpleNamespace(returncode=0, stdout=sample),
        ):
            self.assertEqual(
                rec.live_launchd_labels(),
                {"Label", "org.mairon.cloud-sat", "com.example.agent"},
            )
        with patch.object(
            rec.subprocess,
            "run",
            return_value=SimpleNamespace(returncode=0, stdout=None),
        ):
            self.assertEqual(rec.live_launchd_labels(), set())


    def test_load_areas_rejects_malformed_json_shapes(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name, payload in [
                ("list_root.json", "[]"),
                ("null_root.json", "null"),
                ("missing_areas.json", "{}"),
                ("non_dict_areas.json", '{"areas": []}'),
                ("null_areas.json", '{"areas": null}'),
            ]:
                p = Path(tmp) / name
                p.write_text(payload, encoding="utf-8")
                with self.subTest(name=name):
                    with self.assertRaises(ValueError):
                        rec.load_areas(p)

if __name__ == "__main__":
    unittest.main()
