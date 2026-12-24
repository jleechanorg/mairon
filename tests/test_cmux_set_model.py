import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import cmux_set_model as m  # noqa: E402

DIALOG = "Switch model?\n 1. Yes, switch to Sonnet 5.6\n 2. No, go back"


def test_dialog_detected():
    assert m.needs_confirm(DIALOG)
    assert not m.needs_confirm("all good")


def test_done_line_parsed():
    assert m.done_model("Set model to Sonnet 5.6 and saved as your default") == "Sonnet 5.6"
    assert m.done_model("nothing") is None
