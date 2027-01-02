import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import cmux_set_model as m  # noqa: E402

DIALOG = "Switch model?\n 1. Yes, switch to Sonnet 5.6\n 2. No, go back"


class SetModelTests(unittest.TestCase):
    def test_dialog_detected(self):
        self.assertTrue(m.needs_confirm(DIALOG))
        self.assertFalse(m.needs_confirm("all good"))

    def test_done_line_parsed_mid_screen(self):
        self.assertEqual(m.done_model("Set model to Sonnet 5.6 and saved as your default"), "Sonnet 5.6")
        self.assertEqual(m.done_model("Set model to Sonnet 5.6\n> "), "Sonnet 5.6")
        self.assertIsNone(m.done_model("nothing"))

    def test_earlier_switch_is_not_reported_as_this_one(self):
        screen = "/model opus\n Set model to Opus 5.6\n> /model sonnet\n"
        self.assertIsNone(m.done_model(m.since_command(screen, "sonnet")))

    def test_failed_cmux_call_exits_nonzero(self):
        failed = m.subprocess.CompletedProcess([], 1, "", "no such surface")
        with patch.object(m.subprocess, "run", return_value=failed):
            with self.assertRaisesRegex(SystemExit, "no such surface"):
                m.main(["x", "surface:1", "sonnet"])


    def test_since_command_requires_model_token_boundary(self):
        screen = "> /model opus-4\n Set model to Opus 4\n"
        self.assertEqual(m.since_command(screen, "opus"), "")
        self.assertIsNone(m.done_model(m.since_command(screen, "opus")))


if __name__ == "__main__":
    unittest.main()
