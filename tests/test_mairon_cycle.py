import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "mairon_cycle.sh"


def test_syntax():
    assert subprocess.run(["bash", "-n", str(SCRIPT)]).returncode == 0


def test_rejects_bad_window():
    r = subprocess.run(["bash", str(SCRIPT), "7"], capture_output=True, text=True)
    assert r.returncode == 2


def test_plists_valid():
    for h in (4, 12):
        p = SCRIPT.parent.parent / "launchd" / f"org.mairon.cycle-{h}h.plist"
        assert subprocess.run(["plutil", "-lint", str(p)]).returncode == 0
