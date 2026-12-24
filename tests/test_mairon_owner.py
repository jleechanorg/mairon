import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import mairon_owner as mo  # noqa: E402


def test_map_is_valid_and_complete():
    assert mo.check() == []


def test_lookup_routes_known_areas_to_single_surface():
    assert list(mo.lookup("wa#12906").values())[0]["surface"] == "wa-12906-zfc-slim"
    assert list(mo.lookup("saved-turn adoption").values())[0]["surface"] == "ios-fe-testing"


def test_check_flags_missing_fields():
    assert mo.check({"x": {"surface": "", "workspace": "w", "scope": "s"}}) == ["x: missing surface"]


def test_json_loads():
    json.loads(mo.MAP.read_text())
