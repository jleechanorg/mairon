import io
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import cmux_set_model as m  # noqa: E402

DIALOG = "Switch model?\n 1. Yes, switch to Sonnet 5.6\n 2. No, go back"


class SetModelTests(unittest.TestCase):
    def test_dialog_detected(self):
        self.assertTrue(m.needs_confirm(DIALOG))
        self.assertFalse(m.needs_confirm("all good"))
        self.assertFalse(m.needs_confirm("Switch model?\n 1. Cancel"))
        self.assertFalse(m.needs_confirm("Yes, switch to Sonnet 5.6"))

    def test_done_line_parsed_mid_screen(self):
        self.assertEqual(m.done_model("Set model to Sonnet 5.6 and saved as your default"), "Sonnet 5.6")
        self.assertEqual(m.done_model("Set model to Sonnet 5.6 (default)"), "Sonnet 5.6")
        self.assertEqual(m.done_model("Set model to Sonnet 5.6\n> "), "Sonnet 5.6")
        self.assertIsNone(m.done_model("nothing"))

    def test_earlier_switch_is_not_reported_as_this_one(self):
        screen = "/model opus\n Set model to Opus 5.6\n> /model sonnet\n"
        self.assertIsNone(m.done_model(m.since_command(screen, "sonnet")))

    def test_since_command_absent_and_repeated(self):
        self.assertEqual(m.since_command("no command here", "sonnet"), "")
        screen = "> /model sonnet\nSet model to old\n> /model sonnet\nnew tail"
        self.assertEqual(m.since_command(screen, "sonnet"), "\nnew tail")

    def test_failed_cmux_call_exits_nonzero(self):
        failed = m.subprocess.CompletedProcess([], 1, "", "no such surface")
        with patch.object(m.subprocess, "run", return_value=failed):
            with self.assertRaisesRegex(SystemExit, "no such surface"):
                m.main(["x", "surface:1", "sonnet"])

    def test_failed_cmux_call_without_stderr_includes_returncode(self):
        failed = m.subprocess.CompletedProcess([], 7, "", "   ")
        with patch.object(m.subprocess, "run", return_value=failed):
            with self.assertRaisesRegex(SystemExit, "cmux send failed: 7"):
                m.main(["x", "surface:1", "sonnet"])

    def test_main_wrong_arg_count_returns_2(self):
        for argv in (["cmux_set_model.py"], ["cmux_set_model.py", "surface:1"], ["cmux_set_model.py", "s", "m", "extra"]):
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = m.main(argv)
            self.assertEqual(rc, 2)
            self.assertIn("Usage:", buf.getvalue())

    def test_main_confirms_dialog_and_reports_model(self):
        calls = []
        screens = iter([
            f"> /model sonnet\n{DIALOG}",
            "> /model sonnet\nSet model to Sonnet 5.6 and saved as your default",
        ])

        def fake_run(cmd, **_kwargs):
            calls.append(cmd)
            out = next(screens) if cmd[1] == "read-screen" else ""
            return m.subprocess.CompletedProcess(cmd, 0, out, "")

        buf = io.StringIO()
        with patch.object(m.subprocess, "run", side_effect=fake_run), patch.object(m.time, "sleep"):
            with redirect_stdout(buf):
                rc = m.main(["cmux_set_model.py", "surface:99", "sonnet"])

        self.assertEqual(rc, 0)
        self.assertEqual(buf.getvalue().strip(), "surface:99: Set model to Sonnet 5.6")
        self.assertEqual(
            calls,
            [
                ["cmux", "send", "--force", "--surface", "surface:99", "/model sonnet"],
                ["cmux", "send-key", "--force", "--surface", "surface:99", "Return"],
                ["cmux", "read-screen", "--surface", "surface:99", "--lines", "30"],
                ["cmux", "send-key", "--force", "--surface", "surface:99", "Return"],
                ["cmux", "read-screen", "--surface", "surface:99", "--lines", "30"],
            ],
        )

    def test_main_succeeds_without_confirm_dialog(self):
        def fake_run(cmd, **_kwargs):
            out = "> /model opus\nSet model to Opus 5.6\n" if cmd[1] == "read-screen" else ""
            return m.subprocess.CompletedProcess(cmd, 0, out, "")

        buf = io.StringIO()
        with patch.object(m.subprocess, "run", side_effect=fake_run), patch.object(m.time, "sleep"):
            with redirect_stdout(buf):
                rc = m.main(["cmux_set_model.py", "surface:7", "opus"])

        self.assertEqual(rc, 0)
        self.assertEqual(buf.getvalue().strip(), "surface:7: Set model to Opus 5.6")

    def test_main_unconfirmed_after_max_polls_returns_1(self):
        read_count = 0

        def fake_run(cmd, **_kwargs):
            nonlocal read_count
            if cmd[1] == "read-screen":
                read_count += 1
            return m.subprocess.CompletedProcess(cmd, 0, "> /model haiku\nstill thinking...", "")

        err = io.StringIO()
        with patch.object(m.subprocess, "run", side_effect=fake_run), patch.object(m.time, "sleep") as sleep_mock:
            with redirect_stderr(err):
                rc = m.main(["cmux_set_model.py", "surface:5", "haiku"])

        self.assertEqual(rc, 1)
        self.assertEqual(read_count, 8)
        self.assertEqual(sleep_mock.call_count, 8)
        self.assertIn("model switch NOT confirmed", err.getvalue())


if __name__ == "__main__":
    unittest.main()
