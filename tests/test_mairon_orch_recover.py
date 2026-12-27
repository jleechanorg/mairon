import io
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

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

    def test_live_surface_names_parses_only_well_formed_quoted_terminals(self):
        sample = "\n".join([
            'workspace "main"',
            '  [terminal] "coord"',
            '  [terminal] "mairon p1" (active)',
            '  [terminal] "unclosed',
            '  [terminal] ""',
            '  [browser] "docs"',
            "  [terminal] no-quotes",
        ])
        with (
            mock.patch.object(rec.shutil, "which", return_value="/usr/local/bin/cmux"),
            mock.patch.object(rec.subprocess, "check_output", return_value=sample) as run_mock,
        ):
            self.assertEqual(rec.live_surface_names(), {"coord", "mairon p1"})
        run_mock.assert_called_once_with(
            ["cmux", "tree", "--all"],
            text=True,
            stderr=subprocess.STDOUT,
            timeout=10,
        )

    def test_live_surface_names_returns_none_on_missing_timeout_or_error(self):
        with mock.patch.object(rec.shutil, "which", return_value=None):
            self.assertIsNone(rec.live_surface_names())

        for exc in (
            subprocess.TimeoutExpired(["cmux", "tree", "--all"], 10),
            subprocess.CalledProcessError(1, ["cmux", "tree", "--all"]),
            OSError("boom"),
        ):
            with (
                mock.patch.object(rec.shutil, "which", return_value="/usr/local/bin/cmux"),
                mock.patch.object(rec.subprocess, "check_output", side_effect=exc),
            ):
                self.assertIsNone(rec.live_surface_names())

    def test_live_launchd_labels_ignores_empty_and_handles_failures(self):
        completed = subprocess.CompletedProcess(
            ["launchctl", "list"],
            0,
            stdout="PID\tStatus\tLabel\n123\t0\torg.mairon.cloud-sat\n-\t0\t   \nmalformed\n",
            stderr="",
        )
        with mock.patch.object(rec.subprocess, "run", return_value=completed):
            self.assertEqual(rec.live_launchd_labels(), {"Label", "org.mairon.cloud-sat"})

        failed = subprocess.CompletedProcess(["launchctl", "list"], 1, stdout="", stderr="err")
        with mock.patch.object(rec.subprocess, "run", return_value=failed):
            self.assertIsNone(rec.live_launchd_labels())

        for exc in (subprocess.TimeoutExpired(["launchctl", "list"], 10), OSError("missing")):
            with mock.patch.object(rec.subprocess, "run", side_effect=exc):
                self.assertIsNone(rec.live_launchd_labels())

    def test_report_unavailable_checks_and_main_exit_codes(self):
        areas = rec.load_areas()
        lines = rec.report(areas=areas, live=None, launchd=None)
        text = "\n".join(lines)
        self.assertEqual(text.count("status=live_check_unavailable"), 2)
        self.assertIn("status=loaded_check_unavailable", text)

        buf = io.StringIO()
        with redirect_stdout(buf):
            code = rec.main(["--no-cmux", "--no-launchd"])
        self.assertEqual(code, 0)

        with (
            mock.patch.object(rec, "report", return_value=["p0-coord: status=missing"]),
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(rec.main(["--no-cmux", "--no-launchd"]), 2)

        with (
            mock.patch.object(rec, "report", return_value=["missing_briefs: foo.md"]),
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(rec.main(["--no-cmux", "--no-launchd"]), 1)


if __name__ == "__main__":
    unittest.main()
