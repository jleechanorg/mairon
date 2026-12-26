"""Offline unit tests for .claude/skills/mairon-babysit/cloud.py."""

from contextlib import redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch


CLOUD_PATH = Path(__file__).resolve().parent.parent / ".claude/skills/mairon-babysit/cloud.py"


def load_cloud():
    spec = importlib.util.spec_from_file_location("mairon_babysit_cloud", CLOUD_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestParseCounts(unittest.TestCase):
    def setUp(self):
        self.cloud = load_cloud()

    def test_valid_payload(self):
        payload = {"Grok Main": 1, "Gemini Agent": 0, "Muse": 2, "Duet": 0}
        stdout = f"noise\n{self.cloud.REPL_MARKER}{json.dumps(payload)}\n"
        self.assertEqual(self.cloud.parse_counts(stdout), payload)

    def test_uses_last_marker_match(self):
        first = {"Grok Main": 0, "Gemini Agent": 0, "Muse": 0, "Duet": 0}
        last = {"Grok Main": 3, "Gemini Agent": 1, "Muse": 0, "Duet": 2}
        stdout = (
            f"{self.cloud.REPL_MARKER}{json.dumps(first)}\n"
            f"{self.cloud.REPL_MARKER}{json.dumps(last)}\n"
        )
        self.assertEqual(self.cloud.parse_counts(stdout), last)

    def test_missing_marker_returns_none(self):
        self.assertIsNone(self.cloud.parse_counts("no inventory line here"))

    def test_invalid_json_returns_none(self):
        self.assertIsNone(self.cloud.parse_counts(f"{self.cloud.REPL_MARKER}{{bad json"))

    def test_wrong_key_set_returns_none(self):
        missing = {"Grok Main": 1, "Gemini Agent": 0, "Muse": 0}
        extra = {"Grok Main": 1, "Gemini Agent": 0, "Muse": 0, "Duet": 0, "Other": 1}
        self.assertIsNone(self.cloud.parse_counts(f"{self.cloud.REPL_MARKER}{json.dumps(missing)}"))
        self.assertIsNone(self.cloud.parse_counts(f"{self.cloud.REPL_MARKER}{json.dumps(extra)}"))

    def test_bool_and_non_int_values_return_none(self):
        bool_payload = {"Grok Main": True, "Gemini Agent": 0, "Muse": 0, "Duet": 0}
        float_payload = {"Grok Main": 1.0, "Gemini Agent": 0, "Muse": 0, "Duet": 0}
        str_payload = {"Grok Main": "1", "Gemini Agent": 0, "Muse": 0, "Duet": 0}
        for bad in (bool_payload, float_payload, str_payload):
            with self.subTest(bad=bad):
                self.assertIsNone(
                    self.cloud.parse_counts(f"{self.cloud.REPL_MARKER}{json.dumps(bad)}")
                )


class TestCloudHelpers(unittest.TestCase):
    def setUp(self):
        self.cloud = load_cloud()

    def test_inventory_script_embeds_routes(self):
        routes = {
            "Grok Main": "https://grok.example/chat",
            "Gemini Agent": "https://gemini.example/app",
            "Muse": "https://muse.example/t/1",
            "Duet": "https://duet.example/room",
        }
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            routes_path = home / ".local/state/mairon-babysit/routes.json"
            routes_path.parent.mkdir(parents=True)
            routes_path.write_text(json.dumps(routes))
            with patch.object(self.cloud.Path, "home", return_value=home):
                script = self.cloud.inventory_script()
        self.assertIn(json.dumps(routes), script)
        self.assertIn(self.cloud.REPL_MARKER, script)
        self.assertIn("split(/[?#]/)[0] === routes[k]", script)

    def test_frontmost_app_returns_stripped_name_or_none(self):
        ok = subprocess.CompletedProcess(["osascript"], 0, "Terminal\n", "")
        blank = subprocess.CompletedProcess(["osascript"], 0, "   \n", "")
        fail = subprocess.CompletedProcess(["osascript"], 1, "Terminal\n", "err")
        with patch.object(self.cloud.subprocess, "run", return_value=ok):
            self.assertEqual(self.cloud.frontmost_app(), "Terminal")
        with patch.object(self.cloud.subprocess, "run", return_value=blank):
            self.assertIsNone(self.cloud.frontmost_app())
        with patch.object(self.cloud.subprocess, "run", return_value=fail):
            self.assertIsNone(self.cloud.frontmost_app())

    def test_aside_call_aborts_if_focus_unreadable_or_changed_before(self):
        with patch.object(self.cloud, "frontmost_app", return_value=None), patch.object(
            self.cloud.subprocess, "run"
        ) as run_mock:
            data, err = self.cloud.aside_call(["aside", "status"], "Terminal")
        self.assertIsNone(data)
        self.assertIn("could not be checked before", err)
        run_mock.assert_not_called()

        with patch.object(self.cloud, "frontmost_app", return_value="Safari"), patch.object(
            self.cloud.subprocess, "run"
        ) as run_mock:
            data, err = self.cloud.aside_call(["aside", "status"], "Terminal")
        self.assertIsNone(data)
        self.assertIn("changed before", err)
        run_mock.assert_not_called()

    def test_aside_call_handles_oserror_and_timeout(self):
        for exc in (OSError("missing"), subprocess.TimeoutExpired("aside", 25)):
            with self.subTest(exc=type(exc).__name__):
                with patch.object(self.cloud, "frontmost_app", return_value="Terminal"), patch.object(
                    self.cloud.subprocess, "run", side_effect=exc
                ):
                    data, err = self.cloud.aside_call(["aside", "status"], "Terminal")
                self.assertIsNone(data)
                self.assertEqual(err, "Aside CLI unavailable or timed out")

    def test_aside_call_touches_sentinel_when_focus_changes_during_call(self):
        ok = subprocess.CompletedProcess(["aside"], 0, "ok", "")
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            state_dir = home / ".local/state/mairon-babysit"
            state_dir.mkdir(parents=True)
            with patch.object(self.cloud.Path, "home", return_value=home), patch.object(
                self.cloud, "frontmost_app", side_effect=["Terminal", "Aside"]
            ), patch.object(self.cloud.subprocess, "run", return_value=ok):
                data, err = self.cloud.aside_call(["aside", "status"], "Terminal")
            self.assertIsNone(data)
            self.assertIn("changed during Aside interaction (Aside)", err)
            self.assertTrue((state_dir / "aside-focus-changed").exists())

    def test_aside_call_suppresses_cli_failure_details(self):
        fail = subprocess.CompletedProcess(["aside"], 2, "secret tab", "private url")
        with patch.object(self.cloud, "frontmost_app", return_value="Terminal"), patch.object(
            self.cloud.subprocess, "run", return_value=fail
        ):
            data, err = self.cloud.aside_call(["aside", "status"], "Terminal")
        self.assertIsNone(data)
        self.assertIn("details suppressed", err)
        self.assertNotIn("secret", err)
        self.assertNotIn("private", err)

    def test_aside_call_succeeds_with_stable_focus(self):
        ok = subprocess.CompletedProcess(["aside"], 0, "connected\n", "")
        with patch.object(self.cloud, "frontmost_app", return_value="Terminal"), patch.object(
            self.cloud.subprocess, "run", return_value=ok
        ):
            data, err = self.cloud.aside_call(["aside", "status"], "Terminal")
        self.assertEqual(data, "connected\n")
        self.assertIsNone(err)


class TestCloudMain(unittest.TestCase):
    def setUp(self):
        self.cloud = load_cloud()

    def _run_main(self, home: Path):
        buf = io.StringIO()
        with patch.object(self.cloud.Path, "home", return_value=home), redirect_stdout(buf):
            code = self.cloud.main()
        return code, buf.getvalue()

    def test_main_suspends_when_focus_sentinel_exists(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            sentinel = home / ".local/state/mairon-babysit/aside-focus-changed"
            sentinel.parent.mkdir(parents=True)
            sentinel.touch()
            code, out = self._run_main(home)
        self.assertEqual(code, 0)
        for name in self.cloud.ASSISTANTS:
            self.assertIn(f"{name}: UNVERIFIED (prior focus change", out)

    def test_main_returns_one_when_aside_is_frontmost(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(self.cloud, "frontmost_app", return_value="Aside"):
                code, out = self._run_main(Path(tmp))
        self.assertEqual(code, 1)
        self.assertIn("Aside foreground: background inventory unverified", out)

    def test_main_reports_unverified_when_profile_not_connected(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(self.cloud, "frontmost_app", return_value="Terminal"), patch.object(
                self.cloud, "aside_call", return_value=("u0 disconnected\n", None)
            ):
                code, out = self._run_main(Path(tmp))
        self.assertEqual(code, 0)
        for name in self.cloud.ASSISTANTS:
            self.assertIn(f"{name}: UNVERIFIED (Aside u0 profile is not confirmed connected)", out)

    def test_main_prints_inventory_counts_on_success(self):
        counts = {"Grok Main": 1, "Gemini Agent": 0, "Muse": 2, "Duet": 0}
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            with patch.object(self.cloud, "frontmost_app", return_value="Terminal"), patch.object(
                self.cloud, "inventory_script", return_value="const routes = {};"
            ), patch.object(
                self.cloud,
                "aside_call",
                side_effect=[
                    ("u0 connected\n", None),
                    (f"{self.cloud.REPL_MARKER}{json.dumps(counts)}\n", None),
                ],
            ):
                code, out = self._run_main(home)
        self.assertEqual(code, 0)
        self.assertIn("Grok Main: relevant existing tab found (tabs=1; page activity not inferred)", out)
        self.assertIn("Gemini Agent: no relevant existing tab found (tabs=0; page activity not inferred)", out)
        self.assertIn("Muse: relevant existing tab found (tabs=2; page activity not inferred)", out)
        self.assertIn("Duet: no relevant existing tab found (tabs=0; page activity not inferred)", out)


if __name__ == "__main__":
    unittest.main()
