"""Offline stdlib unit tests for .claude/skills/mairon-babysit/cloud.py."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock


CLOUD_PATH = Path(__file__).resolve().parent.parent / ".claude" / "skills" / "mairon-babysit" / "cloud.py"


def _load_cloud_module():
    spec = importlib.util.spec_from_file_location("mairon_babysit_cloud", CLOUD_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


cloud = _load_cloud_module()


class FrontmostAppTests(unittest.TestCase):
    def test_returns_stripped_app_name_on_success(self):
        completed = subprocess.CompletedProcess(args=["osascript"], returncode=0, stdout="Terminal\n", stderr="")
        with mock.patch.object(cloud.subprocess, "run", return_value=completed):
            self.assertEqual(cloud.frontmost_app(), "Terminal")

    def test_returns_none_on_nonzero_exit_or_blank_output(self):
        for returncode, stdout in ((1, "Terminal\n"), (0, "   \n")):
            completed = subprocess.CompletedProcess(args=["osascript"], returncode=returncode, stdout=stdout, stderr="")
            with mock.patch.object(cloud.subprocess, "run", return_value=completed):
                self.assertIsNone(cloud.frontmost_app())


class AsideCallTests(unittest.TestCase):
    def test_returns_error_when_focus_missing_or_changed_before(self):
        with mock.patch.object(cloud, "frontmost_app", return_value=None):
            out, err = cloud.aside_call(["aside", "host"], "Terminal")
        self.assertIsNone(out)
        self.assertEqual(err, "frontmost app could not be checked before Aside interaction")

        with mock.patch.object(cloud, "frontmost_app", return_value="Safari"):
            out, err = cloud.aside_call(["aside", "host"], "Terminal")
        self.assertIsNone(out)
        self.assertEqual(err, "frontmost app changed before Aside interaction (Safari)")

    def test_returns_error_on_oserror_or_timeout(self):
        for exc in (OSError("missing"), subprocess.TimeoutExpired(cmd="aside", timeout=25)):
            with (
                mock.patch.object(cloud, "frontmost_app", return_value="Terminal"),
                mock.patch.object(cloud.subprocess, "run", side_effect=exc),
            ):
                out, err = cloud.aside_call(["aside", "host"], "Terminal")
            self.assertIsNone(out)
            self.assertEqual(err, "Aside CLI unavailable or timed out")

    def test_returns_error_when_focus_missing_after(self):
        completed = subprocess.CompletedProcess(args=["aside"], returncode=0, stdout="ok", stderr="")
        with (
            mock.patch.object(cloud, "frontmost_app", side_effect=["Terminal", None]),
            mock.patch.object(cloud.subprocess, "run", return_value=completed),
        ):
            out, err = cloud.aside_call(["aside", "host"], "Terminal")
        self.assertIsNone(out)
        self.assertEqual(err, "frontmost app could not be checked after Aside interaction")

    def test_touches_sentinel_when_focus_changes_after(self):
        completed = subprocess.CompletedProcess(args=["aside"], returncode=0, stdout="ok", stderr="")
        with tempfile.TemporaryDirectory() as tmpdir:
            home = Path(tmpdir)
            sentinel = home / ".local/state/mairon-babysit/aside-focus-changed"
            sentinel.parent.mkdir(parents=True, exist_ok=True)
            with (
                mock.patch.object(cloud.Path, "home", return_value=home),
                mock.patch.object(cloud, "frontmost_app", side_effect=["Terminal", "Aside"]),
                mock.patch.object(cloud.subprocess, "run", return_value=completed),
            ):
                out, err = cloud.aside_call(["aside", "host"], "Terminal")
            self.assertIsNone(out)
            self.assertEqual(err, "frontmost app changed during Aside interaction (Aside)")
            self.assertTrue(sentinel.exists())

    def test_suppresses_stderr_details_on_nonzero_exit(self):
        completed = subprocess.CompletedProcess(args=["aside"], returncode=2, stdout="", stderr="secret-tab-url")
        with (
            mock.patch.object(cloud, "frontmost_app", side_effect=["Terminal", "Terminal"]),
            mock.patch.object(cloud.subprocess, "run", return_value=completed),
        ):
            out, err = cloud.aside_call(["aside", "host"], "Terminal")
        self.assertIsNone(out)
        self.assertEqual(err, "Aside CLI failed (details suppressed to avoid unrelated tab data)")
        self.assertNotIn("secret-tab-url", err)

    def test_returns_stdout_on_success(self):
        completed = subprocess.CompletedProcess(args=["aside"], returncode=0, stdout="u0 connected\n", stderr="")
        with (
            mock.patch.object(cloud, "frontmost_app", side_effect=["Terminal", "Terminal"]),
            mock.patch.object(cloud.subprocess, "run", return_value=completed),
        ):
            out, err = cloud.aside_call(["aside", "host"], "Terminal")
        self.assertEqual(out, "u0 connected\n")
        self.assertIsNone(err)


class InventoryScriptAndParseCountsTests(unittest.TestCase):
    def test_inventory_script_embeds_configured_routes(self):
        routes = {"Grok Main": "https://example.com/grok", "Muse": "https://example.com/muse"}
        with tempfile.TemporaryDirectory() as tmpdir:
            home = Path(tmpdir)
            routes_file = home / ".local/state/mairon-babysit/routes.json"
            routes_file.parent.mkdir(parents=True, exist_ok=True)
            routes_file.write_text(json.dumps(routes))
            with mock.patch.object(cloud.Path, "home", return_value=home):
                script = cloud.inventory_script()
        self.assertIn(f"const routes = {json.dumps(routes)} ;", script)
        self.assertIn("MAIRON_CLOUD_INVENTORY=", script)
        self.assertIn("listBrowserTabs()", script)

    def test_parse_counts_uses_last_valid_marker(self):
        first = {"Grok Main": 0, "Gemini Agent": 0, "Muse": 0, "Duet": 0}
        last = {"Grok Main": 2, "Gemini Agent": 1, "Muse": 0, "Duet": 3}
        stdout = (
            f"log line\n{cloud.REPL_MARKER}{json.dumps(first)}\n"
            f"noise\n{cloud.REPL_MARKER}{json.dumps(last)}\n"
        )
        self.assertEqual(cloud.parse_counts(stdout), last)

    def test_parse_counts_rejects_missing_malformed_or_wrong_schema(self):
        bad_payloads = [
            "no marker here",
            f"{cloud.REPL_MARKER}{{not json}}",
            f"{cloud.REPL_MARKER}{json.dumps({'Grok Main': 1})}",
            f"{cloud.REPL_MARKER}{json.dumps({'Grok Main': True, 'Gemini Agent': 0, 'Muse': 0, 'Duet': 0})}",
            f"{cloud.REPL_MARKER}{json.dumps({'Grok Main': 1.5, 'Gemini Agent': 0, 'Muse': 0, 'Duet': 0})}",
            f"{cloud.REPL_MARKER}{json.dumps({'Grok Main': '1', 'Gemini Agent': 0, 'Muse': 0, 'Duet': 0})}",
            f"{cloud.REPL_MARKER}{json.dumps({'Grok Main': 0, 'Gemini Agent': 0, 'Muse': 0, 'Duet': 0, 'Extra': 1})}",
        ]
        for payload in bad_payloads:
            with self.subTest(payload=payload):
                self.assertIsNone(cloud.parse_counts(payload))


class MainTests(unittest.TestCase):
    def _run_main(self, home: Path, **patches) -> tuple[int, str]:
        buf = io.StringIO()
        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.object(cloud.Path, "home", return_value=home))
        for name, kwargs in patches.items():
            stack.enter_context(mock.patch.object(cloud, name, **kwargs))
        with stack, contextlib.redirect_stdout(buf):
            code = cloud.main()
        return code, buf.getvalue()

    def test_main_suspends_when_focus_change_sentinel_exists(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            home = Path(tmpdir)
            sentinel = home / ".local/state/mairon-babysit/aside-focus-changed"
            sentinel.parent.mkdir(parents=True, exist_ok=True)
            sentinel.touch()
            code, output = self._run_main(home)
        self.assertEqual(code, 0)
        for name in cloud.ASSISTANTS:
            self.assertIn(f"{name}: UNVERIFIED (prior focus change, browser checks suspended)", output)

    def test_main_handles_missing_initial_focus_and_aside_foreground(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            home = Path(tmpdir)
            code, output = self._run_main(home, frontmost_app={"return_value": None})
            self.assertEqual(code, 0)
            self.assertIn("Grok Main: UNVERIFIED (frontmost app could not be checked)", output)

            code, output = self._run_main(home, frontmost_app={"return_value": "Aside"})
            self.assertEqual(code, 1)
            self.assertIn("Focus before: Aside", output)
            self.assertIn("Aside foreground: background inventory unverified", output)

    def test_main_handles_profile_and_repl_errors_and_disconnected_profile(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            home = Path(tmpdir)
            code, output = self._run_main(
                home,
                frontmost_app={"return_value": "Terminal"},
                aside_call={"return_value": (None, "boom")},
            )
            self.assertEqual(code, 0)
            self.assertIn("Muse: UNVERIFIED (boom)", output)

            code, output = self._run_main(
                home,
                frontmost_app={"return_value": "Terminal"},
                aside_call={"return_value": ("u0 disconnected\n", None)},
            )
            self.assertEqual(code, 0)
            self.assertIn("Duet: UNVERIFIED (Aside u0 profile is not confirmed connected)", output)

            code, output = self._run_main(
                home,
                frontmost_app={"return_value": "Terminal"},
                inventory_script={"return_value": "script"},
                aside_call={"side_effect": [("u0   connected\n", None), (None, "repl failed")]},
            )
            self.assertEqual(code, 0)
            self.assertIn("Gemini Agent: UNVERIFIED (repl failed)", output)

    def test_main_handles_invalid_and_valid_inventory_counts(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            home = Path(tmpdir)
            code, output = self._run_main(
                home,
                frontmost_app={"return_value": "Terminal"},
                inventory_script={"return_value": "script"},
                aside_call={"side_effect": [("u0 connected\n", None), ("bad output", None)]},
            )
            self.assertEqual(code, 0)
            self.assertIn("Focus after: Terminal", output)
            self.assertIn("Grok Main: UNVERIFIED (Aside returned no valid inventory)", output)

            counts = {"Grok Main": 1, "Gemini Agent": 0, "Muse": 2, "Duet": 0}
            code, output = self._run_main(
                home,
                frontmost_app={"return_value": "Terminal"},
                inventory_script={"return_value": "script"},
                aside_call={
                    "side_effect": [
                        ("u0 connected\n", None),
                        (f"{cloud.REPL_MARKER}{json.dumps(counts)}\n", None),
                    ]
                },
            )
            self.assertEqual(code, 0)
            self.assertIn("Grok Main: relevant existing tab found (tabs=1; page activity not inferred)", output)
            self.assertIn("Gemini Agent: no relevant existing tab found (tabs=0; page activity not inferred)", output)
            self.assertIn("Muse: relevant existing tab found (tabs=2; page activity not inferred)", output)
            self.assertIn("Duet: no relevant existing tab found (tabs=0; page activity not inferred)", output)


if __name__ == "__main__":
    unittest.main()
