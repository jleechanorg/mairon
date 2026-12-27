import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import mairon_owner as mo  # noqa: E402


class OwnerMapTests(unittest.TestCase):
    def test_map_is_valid_and_complete(self):
        self.assertEqual(mo.check(), [])

    def test_lookup_routes_known_areas_to_single_surface(self):
        self.assertEqual(list(mo.lookup("wa#12906").values())[0]["surface"], "wa-12906-zfc-slim")
        self.assertEqual(list(mo.lookup("saved-turn adoption").values())[0]["surface"], "ios-fe-testing")
        self.assertEqual(mo.lookup("2d-graphics")["2d-graphics"]["surface"], "2d-graphics (opus)")
        self.assertEqual(mo.lookup("2d-gameplay")["2d-gameplay"]["surface"], "2d-gameplay (opus)")
        self.assertNotIn("2d-coord (opus)", {v["surface"] for v in mo.load().values()})
        self.assertEqual(mo.lookup("fleet-orchestration-p1")["fleet-orchestration-p1"]["surface"], "mairon p1")
        self.assertEqual(mo.lookup("p0-coord")["p0-coord"]["surface"], "coord")
        self.assertEqual(mo.lookup("cloud-seat-health")["cloud-seat-health"]["surface"], "cloud sat")

    def test_check_flags_missing_fields(self):
        self.assertEqual(mo.check({"x": {"surface": "", "workspace": "w", "scope": "s"}}), ["x: missing surface"])

    def test_check_flags_non_string_and_none_fields(self):
        self.assertEqual(
            mo.check({"x": {"surface": None, "workspace": True, "scope": 123}}),
            ["x: missing surface", "x: missing workspace", "x: missing scope"],
        )
        self.assertEqual(
            mo.check({"y": {"surface": ["a"], "workspace": {"b": 1}, "scope": "   "}}),
            ["y: missing surface", "y: missing workspace", "y: missing scope"],
        )
        self.assertEqual(mo.check({"z": None}), ["z: invalid entry"])

    def test_load_custom_json_path(self):
        sample = {"areas": {"demo": {"surface": "s1", "workspace": "w1", "scope": "Demo scope"}}}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "owners.json"
            path.write_text(json.dumps(sample), encoding="utf-8")
            self.assertEqual(mo.load(path), sample["areas"])

    def test_lookup_case_insensitive_scope_and_no_match(self):
        areas = {
            "alpha": {"surface": "s-alpha", "workspace": "w1", "scope": "Cloud Billing"},
            "beta": {"surface": "s-beta", "workspace": "w2"},
        }
        self.assertEqual(list(mo.lookup("BILLING", areas)), ["alpha"])
        self.assertEqual(mo.lookup("nonexistent", areas), {})

    def test_main_usage_check_and_lookup_exit_codes(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(mo.main(["mairon_owner.py"]), 2)
        self.assertIn("Usage:", buf.getvalue())

        buf = io.StringIO()
        with mock.patch.object(mo, "check", return_value=[]), contextlib.redirect_stdout(buf):
            self.assertEqual(mo.main(["mairon_owner.py", "--check"]), 0)
        self.assertEqual(buf.getvalue().strip(), "ok")

        buf = io.StringIO()
        with mock.patch.object(mo, "check", return_value=["x: missing scope"]), contextlib.redirect_stdout(buf):
            self.assertEqual(mo.main(["mairon_owner.py", "--check"]), 1)
        self.assertEqual(buf.getvalue().strip(), "x: missing scope")

        sample = {"alpha": {"surface": "s-alpha", "workspace": "w1", "scope": "Cloud Billing"}}
        buf = io.StringIO()
        with mock.patch.object(mo, "lookup", return_value=sample), contextlib.redirect_stdout(buf):
            self.assertEqual(mo.main(["mairon_owner.py", "alpha"]), 0)
        self.assertEqual(buf.getvalue().strip(), "alpha: s-alpha [w1] - Cloud Billing")

        buf = io.StringIO()
        with mock.patch.object(mo, "lookup", return_value={}), contextlib.redirect_stdout(buf):
            self.assertEqual(mo.main(["mairon_owner.py", "missing"]), 1)
        self.assertEqual(buf.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
