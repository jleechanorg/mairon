import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import mairon_owner as mo  # noqa: E402


class OwnerMapTests(unittest.TestCase):
    def test_map_is_valid_and_complete(self):
        self.assertEqual(mo.check(), [])

    def test_lookup_routes_known_areas_to_single_surface(self):
        self.assertEqual(list(mo.lookup("wa#12906").values())[0]["surface"], "wa-12906-zfc-slim")
        self.assertEqual(list(mo.lookup("saved-turn adoption").values())[0]["surface"], "ios-fe-testing")
        self.assertEqual(mo.lookup("2d-graphics")["2d-graphics"]["surface"], "Battler Graphics · Opus")
        self.assertEqual(mo.lookup("2d-gameplay")["2d-gameplay"]["surface"], "battle coord")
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

    def test_lookup_skips_malformed_entries_and_non_string_scopes(self):
        areas = {
            "bad-none": None,
            "bad-list": ["not-a-dict"],
            123: {"surface": "s", "workspace": "w", "scope": "needle"},
            "none-scope": {"surface": "s1", "workspace": "w1", "scope": None},
            "bool-scope": {"surface": "s2", "workspace": "w2", "scope": True},
            "int-scope": {"surface": "s3", "workspace": "w3", "scope": 42},
            "good": {"surface": "s4", "workspace": "w4", "scope": "find needle here"},
        }
        self.assertEqual(mo.lookup("needle", areas), {"good": areas["good"]})
        self.assertEqual(mo.lookup("none-scope", areas), {"none-scope": areas["none-scope"]})
        self.assertEqual(mo.lookup("bad-none", areas), {})

    def test_load_rejects_invalid_json_shape(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "bad.json"
            for raw in ("[]", "{}", '{"areas": []}', '{"areas": null}'):
                p.write_text(raw, encoding="utf-8")
                with self.assertRaises(ValueError):
                    mo.load(p)

    def test_lookup_rejects_empty_or_whitespace_query(self):
        areas = {"good": {"surface": "s", "workspace": "w", "scope": "alpha"}}
        self.assertEqual(mo.lookup("", areas), {})
        self.assertEqual(mo.lookup("   ", areas), {})
        self.assertEqual(mo.lookup(None, areas), {})

    def test_main_prints_missing_placeholder_instead_of_keyerror(self):
        import io
        from contextlib import redirect_stdout
        from unittest.mock import patch
        buf = io.StringIO()
        with patch.object(mo, "lookup", return_value={"partial": {"surface": "s"}}):
            with redirect_stdout(buf):
                rc = mo.main(["mairon_owner.py", "partial"])
        self.assertEqual(rc, 0)
        self.assertIn("partial: s [<missing>] - <missing>", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
