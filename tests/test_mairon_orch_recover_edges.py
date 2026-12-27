"""Offline edge-case tests for scripts/mairon_orch_recover.py."""

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import mairon_orch_recover as rec  # noqa: E402


class OrchRecoverLoadAreasEdgesTests(unittest.TestCase):
    def test_load_areas_missing_file_raises_file_not_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "does-not-exist.json"
            with self.assertRaises(FileNotFoundError):
                rec.load_areas(missing)

    def test_load_areas_invalid_json_raises_decode_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.json"
            bad.write_text("{not valid json", encoding="utf-8")
            with self.assertRaises(json.JSONDecodeError):
                rec.load_areas(bad)

    def test_load_areas_valid_object_returns_areas_dict(self):
        with tempfile.TemporaryDirectory() as tmp:
            good = Path(tmp) / "good.json"
            good.write_text(
                json.dumps({"areas": {"p0-coord": {"surface": "coord"}}}),
                encoding="utf-8",
            )
            self.assertEqual(rec.load_areas(good), {"p0-coord": {"surface": "coord"}})


class OrchRecoverLiveChecksEdgesTests(unittest.TestCase):
    def test_live_surface_names_returns_none_when_cmux_missing(self):
        with (
            patch.object(rec.shutil, "which", return_value=None),
            patch.object(rec.subprocess, "check_output") as mock_check,
        ):
            self.assertIsNone(rec.live_surface_names())
            mock_check.assert_not_called()

    def test_live_surface_names_returns_none_on_oserror_or_called_process_error(self):
        for exc in (OSError("boom"), subprocess.CalledProcessError(1, ["cmux"])):
            with self.subTest(exc=type(exc).__name__):
                with (
                    patch.object(rec.shutil, "which", return_value="/usr/local/bin/cmux"),
                    patch.object(rec.subprocess, "check_output", side_effect=exc),
                ):
                    self.assertIsNone(rec.live_surface_names())

    def test_live_launchd_labels_returns_none_on_nonzero_exit(self):
        with patch.object(
            rec.subprocess,
            "run",
            return_value=SimpleNamespace(returncode=1, stdout="123\t0\torg.mairon.cloud-sat\n"),
        ):
            self.assertIsNone(rec.live_launchd_labels())

    def test_live_launchd_labels_returns_none_on_oserror_or_timeout(self):
        for exc in (
            OSError("launchctl missing"),
            subprocess.TimeoutExpired(cmd=["launchctl", "list"], timeout=10),
        ):
            with self.subTest(exc=type(exc).__name__):
                with patch.object(rec.subprocess, "run", side_effect=exc):
                    self.assertIsNone(rec.live_launchd_labels())

    def test_live_launchd_labels_empty_stdout_returns_empty_set(self):
        with patch.object(
            rec.subprocess,
            "run",
            return_value=SimpleNamespace(returncode=0, stdout=""),
        ):
            self.assertEqual(rec.live_launchd_labels(), set())


class OrchRecoverReportEdgesTests(unittest.TestCase):
    def test_report_marks_checks_unavailable_when_none_passed(self):
        areas = {
            "p0-coord": {"surface": "coord", "workspace": "ws-1"},
            "fleet-orchestration-p1": {"surface": "mairon p1", "workspace": "ws-2"},
            "cloud-seat-health": {"owner": "ops"},
        }
        lines = rec.report(areas=areas, live=None, launchd=None)
        text = "\n".join(lines)
        self.assertEqual(text.count("status=live_check_unavailable"), 2)
        self.assertIn("status=loaded_check_unavailable", text)
        self.assertIn("owner='ops'", text)
        self.assertEqual(lines[0], f"recovery_doc: {rec.RECOVERY_DOC}")
        self.assertTrue(lines[-1].startswith("next: "))

    def test_report_lists_missing_briefs_for_roles_and_headless(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            # Only create one of the role briefs so the others are missing.
            existing = tmp_root / rec.ROLES[0][1]
            existing.parent.mkdir(parents=True, exist_ok=True)
            existing.write_text("# brief\n", encoding="utf-8")

            areas = {
                "p0-coord": {"surface": "coord"},
                "fleet-orchestration-p1": {"surface": "mairon p1"},
                "cloud-seat-health": {"owner": "cloud"},
            }
            with patch.object(rec, "ROOT", tmp_root):
                lines = rec.report(
                    areas=areas,
                    live={"coord", "mairon p1"},
                    launchd={"org.mairon.cloud-sat"},
                )

            text = "\n".join(lines)
            self.assertIn("brief_present=True", text)
            self.assertIn("brief_present=False", text)
            missing_lines = [line for line in lines if line.startswith("missing_briefs:")]
            self.assertEqual(len(missing_lines), 1)
            self.assertNotIn(rec.ROLES[0][1], missing_lines[0])
            self.assertIn(rec.ROLES[1][1], missing_lines[0])
            self.assertIn(rec.HEADLESS[0][2], missing_lines[0])

    def test_report_calls_load_areas_when_areas_is_none(self):
        stub_areas = {"p0-coord": {"surface": "coord"}}
        with patch.object(rec, "load_areas", return_value=stub_areas) as mock_load:
            lines = rec.report(areas=None, live={"coord"}, launchd=set())
        mock_load.assert_called_once_with()
        self.assertIn("p0-coord: surface='coord'", "\n".join(lines))


class OrchRecoverMainEdgesTests(unittest.TestCase):
    def test_main_no_cmux_and_no_launchd_skips_live_probes_and_returns_zero(self):
        buf = io.StringIO()
        with (
            patch.object(rec, "live_surface_names") as mock_live,
            patch.object(rec, "live_launchd_labels") as mock_launchd,
            patch.object(
                rec,
                "report",
                return_value=[
                    "p0-coord: status=live_check_unavailable",
                    "cloud-seat-health: status=loaded_check_unavailable",
                ],
            ) as mock_report,
            contextlib.redirect_stdout(buf),
        ):
            rc = rec.main(["--no-cmux", "--no-launchd"])

        self.assertEqual(rc, 0)
        mock_live.assert_not_called()
        mock_launchd.assert_not_called()
        mock_report.assert_called_once_with(live=None, launchd=None)
        self.assertIn("status=live_check_unavailable", buf.getvalue())

    def test_main_returns_two_when_surface_missing_and_no_missing_briefs(self):
        buf = io.StringIO()
        with (
            patch.object(rec, "live_surface_names", return_value={"coord"}),
            patch.object(rec, "live_launchd_labels", return_value=set()),
            patch.object(
                rec,
                "report",
                return_value=[
                    "p0-coord: status=alive",
                    "fleet-orchestration-p1: status=missing",
                ],
            ),
            contextlib.redirect_stdout(buf),
        ):
            rc = rec.main([])
        self.assertEqual(rc, 2)

    def test_main_missing_briefs_exit_code_one_takes_precedence_over_missing_surface(self):
        buf = io.StringIO()
        with (
            patch.object(rec, "live_surface_names", return_value=set()),
            patch.object(rec, "live_launchd_labels", return_value=set()),
            patch.object(
                rec,
                "report",
                return_value=[
                    "p0-coord: status=missing",
                    "missing_briefs: docs/operations/p0-coord-brief.md",
                ],
            ),
            contextlib.redirect_stdout(buf),
        ):
            rc = rec.main([])
        self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()
