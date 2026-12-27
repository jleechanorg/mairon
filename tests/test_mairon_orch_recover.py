import io
import subprocess
import sys
import tempfile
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

    def test_unavailable_checks_and_empty_areas(self):
        lines = rec.report(areas={}, live=None, launchd=None)
        text = "\n".join(lines)
        self.assertEqual(text.count("status=live_check_unavailable"), 2)
        self.assertIn("status=loaded_check_unavailable", text)
        self.assertIn("surface='' workspace=''", text)
        self.assertIn("owner=''", text)

    def test_missing_briefs_are_listed(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(rec, "ROOT", Path(tmp)):
                lines = rec.report(areas={}, live=set(), launchd=set())
        text = "\n".join(lines)
        missing_line = next(line for line in lines if line.startswith("missing_briefs: "))
        self.assertIn("docs/operations/p0-coord-brief.md", missing_line)
        self.assertIn("docs/operations/p1-orch-brief.md", missing_line)
        self.assertIn("docs/operations/cloud-sat-orch-brief.md", missing_line)
        self.assertEqual(text.count("brief_present=False"), 3)

    def test_live_surface_names_parses_terminal_lines_only(self):
        sample = "\n".join([
            'workspace:1 "main"',
            '  surface:1 [terminal] "coord"',
            '  surface:2 [browser] "ignored browser"',
            '  surface:3 [terminal] unquoted',
            '  surface:4 [terminal] "mairon p1" extra',
        ])
        with (
            mock.patch.object(rec.shutil, "which", return_value="/usr/local/bin/cmux"),
            mock.patch.object(rec.subprocess, "check_output", return_value=sample),
        ):
            self.assertEqual(rec.live_surface_names(), {"coord", "mairon p1"})

    def test_live_surface_names_returns_none_when_cmux_missing_or_fails(self):
        with mock.patch.object(rec.shutil, "which", return_value=None):
            self.assertIsNone(rec.live_surface_names())

        for exc in (OSError("boom"), subprocess.CalledProcessError(1, ["cmux"])):
            with (
                mock.patch.object(rec.shutil, "which", return_value="/usr/local/bin/cmux"),
                mock.patch.object(rec.subprocess, "check_output", side_effect=exc),
            ):
                self.assertIsNone(rec.live_surface_names())

    def test_live_launchd_labels_parses_tab_delimited_lines(self):
        proc = subprocess.CompletedProcess(
            ["launchctl", "list"],
            0,
            stdout="PID\tStatus\tLabel\n123\t0\torg.mairon.cloud-sat  \nno-tabs-here\n-\t0\tcom.example.other\n",
            stderr="",
        )
        with mock.patch.object(rec.subprocess, "run", return_value=proc):
            self.assertEqual(
                rec.live_launchd_labels(),
                {"Label", "org.mairon.cloud-sat", "com.example.other"},
            )

    def test_live_launchd_labels_returns_none_on_error_or_nonzero(self):
        nonzero = subprocess.CompletedProcess(["launchctl", "list"], 1, stdout="", stderr="err")
        with mock.patch.object(rec.subprocess, "run", return_value=nonzero):
            self.assertIsNone(rec.live_launchd_labels())

        for exc in (OSError("missing"), subprocess.TimeoutExpired(["launchctl", "list"], 10)):
            with mock.patch.object(rec.subprocess, "run", side_effect=exc):
                self.assertIsNone(rec.live_launchd_labels())

    def test_main_flags_and_exit_codes(self):
        buf = io.StringIO()
        with (
            mock.patch.object(rec, "live_surface_names") as mock_live,
            mock.patch.object(rec, "live_launchd_labels") as mock_launchd,
            redirect_stdout(buf),
        ):
            rc = rec.main(["--no-cmux", "--no-launchd"])
        self.assertEqual(rc, 0)
        mock_live.assert_not_called()
        mock_launchd.assert_not_called()
        self.assertIn("status=live_check_unavailable", buf.getvalue())
        self.assertIn("status=loaded_check_unavailable", buf.getvalue())

        buf = io.StringIO()
        with (
            mock.patch.object(rec, "live_surface_names", return_value={"coord"}),
            mock.patch.object(rec, "live_launchd_labels", return_value={"org.mairon.cloud-sat"}),
            redirect_stdout(buf),
        ):
            rc = rec.main([])
        self.assertEqual(rc, 2)
        self.assertIn("status=missing", buf.getvalue())

        buf = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch.object(rec, "ROOT", Path(tmp)),
                mock.patch.object(rec, "live_surface_names", return_value=set()),
                mock.patch.object(rec, "live_launchd_labels", return_value=set()),
                redirect_stdout(buf),
            ):
                rc = rec.main([])
        self.assertEqual(rc, 1)
        self.assertIn("missing_briefs:", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
