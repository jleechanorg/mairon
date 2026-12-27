"""Offline unit tests for .claude/skills/mairon-babysit/surfaces.py."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import unittest
from unittest import mock

SURFACES_PATH = (
    Path(__file__).resolve().parent.parent
    / ".claude"
    / "skills"
    / "mairon-babysit"
    / "surfaces.py"
)


def load_surfaces():
    spec = importlib.util.spec_from_file_location("mairon_babysit_surfaces", SURFACES_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class SurfacesCommandTests(unittest.TestCase):
    def setUp(self):
        self.mod = load_surfaces()

    def test_command_returns_stdout_on_zero_exit(self):
        done = subprocess.CompletedProcess(args=("cmux", "tree"), returncode=0, stdout="ok\n", stderr="")
        with mock.patch.object(self.mod.subprocess, "run", return_value=done) as run_mock:
            out = self.mod.command("cmux", "tree", timeout=7)
        self.assertEqual(out, "ok\n")
        run_mock.assert_called_once_with(("cmux", "tree"), capture_output=True, text=True, timeout=7)

    def test_command_raises_stderr_stdout_or_exit_code(self):
        cases = [
            (subprocess.CompletedProcess(("cmux",), 2, stdout="out", stderr="  bad err \n"), "bad err"),
            (subprocess.CompletedProcess(("cmux",), 3, stdout="only out\n", stderr=""), "only out"),
            (subprocess.CompletedProcess(("cmux",), 4, stdout="", stderr=""), "exit 4"),
        ]
        for proc, expected in cases:
            with mock.patch.object(self.mod.subprocess, "run", return_value=proc):
                with self.assertRaises(RuntimeError) as ctx:
                    self.mod.command("cmux")
            self.assertEqual(str(ctx.exception), expected)


class SurfacesSanitizeTests(unittest.TestCase):
    def setUp(self):
        self.mod = load_surfaces()

    def test_sanitize_redacts_urls_secrets_emails_and_long_tokens(self):
        long_blob = "aB12_" * 9  # 45 chars
        raw = (
            "see https://example.com/path?a=1 and http://foo.bar/baz "
            "token=abc123 api_key: xyz789 password=pw secret: shh "
            "user.name+tag@example.org Bearer secretTok "
            f"raw={long_blob} ok"
        )
        cleaned = self.mod.sanitize(raw)
        self.assertNotIn("https://", cleaned)
        self.assertNotIn("http://", cleaned)
        self.assertNotIn("abc123", cleaned)
        self.assertNotIn("xyz789", cleaned)
        self.assertNotIn("pw", cleaned)
        self.assertNotIn("shh", cleaned)
        self.assertNotIn("user.name+tag@example.org", cleaned)
        self.assertNotIn("secretTok", cleaned)
        self.assertNotIn(long_blob, cleaned)
        self.assertIn("[link omitted]", cleaned)
        self.assertIn("[sensitive value omitted]", cleaned)
        self.assertIn("[account omitted]", cleaned)
        self.assertIn("[omitted]", cleaned)
        self.assertIn("ok", cleaned)

    def test_sanitize_leaves_plain_text_unchanged(self):
        text = "workspace:2 surface:3 unchanged"
        self.assertEqual(self.mod.sanitize(text), text)


class SurfacesInventoryTests(unittest.TestCase):
    def setUp(self):
        self.mod = load_surfaces()

    def test_inventory_before_p1_filters_sorts_counts_and_flags_unreadable(self):
        listing = {
            "workspaces": [
                {"ref": "w:2", "index": 2, "title": "P1", "custom_title": "Not marker"},
                {"ref": "w:3", "index": 3, "title": "P1 Marker"},
                {"ref": "w:1", "index": 1, "title": "Worker 1"},
                {"ref": "w:0", "index": 0, "title": "Worker 0"},
                {"ref": "w:4", "index": 4, "title": "After marker"},
            ]
        }
        tree = {
            "windows": [
                {
                    "workspaces": [
                        {
                            "ref": "w:0",
                            "panes": [
                                {
                                    "surfaces": [
                                        {"ref": "s:0a", "type": "terminal", "title": "shell"},
                                        {"ref": "s:0b", "type": "browser", "title": "web"},
                                    ]
                                }
                            ],
                        },
                        {
                            "ref": "w:2",
                            "panes": [
                                {
                                    "surfaces": [
                                        {"ref": "s:2a", "type": "terminal", "title": "agent"},
                                    ]
                                }
                            ],
                        },
                        {
                            "ref": "w:4",
                            "panes": [
                                {
                                    "surfaces": [
                                        {"ref": "s:4a", "type": "terminal", "title": "ignored"},
                                    ]
                                }
                            ],
                        },
                    ]
                }
            ]
        }
        with mock.patch.object(self.mod, "command", side_effect=[json.dumps(listing), json.dumps(tree)]):
            marker, total, included, scope, surfaces, other = self.mod.inventory(include_all=False)

        self.assertEqual(marker, "P1@index:3")
        self.assertEqual(total, 5)
        self.assertEqual(included, 3)
        self.assertEqual([w["ref"] for w in scope], ["w:0", "w:1", "w:2"])
        self.assertEqual(other, 1)
        self.assertEqual(
            surfaces,
            [
                {"index": 0, "workspace": "w:0", "surface": "s:0a", "title": "shell"},
                {"index": 1, "workspace": "w:1", "error": "tree workspace unreadable"},
                {"index": 2, "workspace": "w:2", "surface": "s:2a", "title": "agent"},
            ],
        )

    def test_inventory_default_requires_exactly_one_p1_marker(self):
        for workspaces, expected in [
            ([{"ref": "w:0", "index": 0, "title": "A"}], "expected one live P1 marker, found 0"),
            (
                [
                    {"ref": "w:0", "index": 0, "title": "P1 one"},
                    {"ref": "w:1", "index": 1, "title": "p1 two"},
                ],
                "expected one live P1 marker, found 2",
            ),
        ]:
            with mock.patch.object(
                self.mod,
                "command",
                side_effect=[json.dumps({"workspaces": workspaces}), json.dumps({"windows": []})],
            ):
                with self.assertRaises(RuntimeError) as ctx:
                    self.mod.inventory(include_all=False)
            self.assertEqual(str(ctx.exception), expected)

    def test_inventory_include_all_reports_none_or_ambiguous_markers(self):
        tree = {
            "windows": [
                {
                    "workspaces": [
                        {
                            "ref": "w:extra",
                            "title": "Extra",
                            "panes": [{"surfaces": [{"ref": "s:ex", "type": "terminal", "title": "t"}]}],
                        }
                    ]
                }
            ]
        }
        with mock.patch.object(self.mod, "command", side_effect=[json.dumps({"workspaces": []}), json.dumps(tree)]):
            marker, total, included, _, surfaces, _ = self.mod.inventory(include_all=True)
        self.assertEqual(marker, "none")
        self.assertEqual(total, 1)
        self.assertEqual(included, 1)
        self.assertEqual(surfaces[0]["surface"], "s:ex")

        ambiguous = {
            "workspaces": [
                {"ref": "w:0", "index": 0, "title": "P1 a"},
                {"ref": "w:1", "index": 1, "title": "P1 b"},
            ]
        }
        with mock.patch.object(self.mod, "command", side_effect=[json.dumps(ambiguous), json.dumps({"windows": []})]):
            marker, total, included, _, _, _ = self.mod.inventory(include_all=True)
        self.assertEqual(marker, "ambiguous:2")
        self.assertEqual(total, 2)
        self.assertEqual(included, 2)


class SurfacesCaptureAndExcerptsTests(unittest.TestCase):
    def setUp(self):
        self.mod = load_surfaces()

    def test_capture_raises_for_error_surface(self):
        with self.assertRaises(RuntimeError) as ctx:
            self.mod.capture({"error": "tree workspace unreadable"})
        self.assertEqual(str(ctx.exception), "tree workspace unreadable")

    def test_capture_invokes_cmux_capture_pane(self):
        with mock.patch.object(self.mod, "command", return_value="hello\n") as cmd_mock:
            out, err = self.mod.capture({"workspace": "w:1", "surface": "s:1"})
        self.assertEqual((out, err), ("hello\n", ""))
        cmd_mock.assert_called_once_with(
            "cmux",
            "capture-pane",
            "--workspace",
            "w:1",
            "--surface",
            "s:1",
            "--scrollback",
            "--lines",
            str(self.mod.LINES),
            timeout=20,
        )

    def test_read_all_skips_errors_and_sanitizes_exceptions(self):
        surfaces = [
            {"index": 0, "workspace": "w:0", "error": "tree workspace unreadable"},
            {"index": 1, "workspace": "w:1", "surface": "s:ok"},
            {"index": 2, "workspace": "w:2", "surface": "s:fail"},
        ]

        def fake_capture(surface):
            if surface["surface"] == "s:fail":
                raise RuntimeError("boom token=supersecret")
            return ("captured text", "")

        with mock.patch.object(self.mod, "capture", side_effect=fake_capture):
            results = self.mod.read_all(surfaces)

        self.assertEqual(set(results.keys()), {"s:ok", "s:fail"})
        self.assertEqual(results["s:ok"], ("captured text", ""))
        self.assertEqual(results["s:fail"][0], "")
        self.assertNotIn("supersecret", results["s:fail"][1])
        self.assertIn("[sensitive value omitted]", results["s:fail"][1])

    def test_excerpts_filters_history_and_caps_counts(self):
        lines = [
            "  ",
            "• Ran pytest -q",
            "● Ran ls -la",
            "• idle chatter",
            "› first goal token=hidden",
            "> second goal",
            "• Working on fix",
            "● Completed step 1",
            "• Active PR #12",
            "• Merged upstream",
            "• Pass 10/10",
            *[f"tail line {i}" for i in range(20)],
        ]
        history, tail = self.mod.excerpts("\n".join(lines))
        self.assertEqual(len(history), 5)
        self.assertEqual(
            history,
            [
                "• Working on fix",
                "● Completed step 1",
                "• Active PR #12",
                "• Merged upstream",
                "• Pass 10/10",
            ],
        )
        self.assertEqual(len(tail), 15)
        self.assertEqual(tail[0], "tail line 5")
        self.assertEqual(tail[-1], "tail line 19")


class SurfacesMainTests(unittest.TestCase):
    def setUp(self):
        self.mod = load_surfaces()

    def test_main_reports_changed_unchanged_and_unverified_and_respects_all_flag(self):
        surfaces = [
            {"index": 0, "workspace": "w:0", "surface": "s:chg"},
            {"index": 1, "workspace": "w:1", "surface": "s:same"},
            {"index": 2, "workspace": "w:2", "error": "tree workspace unreadable"},
        ]
        first = {"s:chg": ("line A\n› goal one\n", ""), "s:same": ("steady\n", "")}
        second = {"s:chg": ("line B\n› goal one\n", ""), "s:same": ("steady\n", "")}
        buf = io.StringIO()
        with (
            mock.patch.object(self.mod, "inventory", return_value=("none", 3, 3, [], surfaces, 1)) as inv_mock,
            mock.patch.object(self.mod, "read_all", side_effect=[first, second]),
            mock.patch.object(self.mod.time, "sleep") as sleep_mock,
            contextlib.redirect_stdout(buf),
        ):
            rc = self.mod.main(["--all"])

        self.assertEqual(rc, 0)
        inv_mock.assert_called_once_with(include_all=True)
        sleep_mock.assert_called_once_with(22)
        output = buf.getvalue()
        self.assertIn("scope=all marker=none non_terminal=1 workspaces_total=3", output)
        self.assertIn("CHANGED between samples", output)
        self.assertIn("unchanged in two samples; activity status unverified", output)
        self.assertIn("UNVERIFIED", output)
        self.assertIn("read_error=tree workspace unreadable", output)
        self.assertIn("CMUX_SURFACES_END utc=", output)


if __name__ == "__main__":
    unittest.main()
