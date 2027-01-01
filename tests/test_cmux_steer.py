"""Isolated fake-cmux tests for scripts/cmux_steer.py and its 3 callers."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import cmux_steer as cs  # noqa: E402
import mairon_cloud_sat as cloud_sat  # noqa: E402
import mairon_watchdog as wd  # noqa: E402


DEFAULT_TREE = {
    "workspaces": [
        {
            "workspace_ref": "workspace:100",
            "title": "orch",
            "surfaces": [
                {"surface_ref": "surface:200", "title": "mairon p1"},
                {"surface_ref": "surface:201", "title": "coord"},
            ],
        },
        {
            "workspace_ref": "workspace:101",
            "title": "other",
            "surfaces": [
                {"surface_ref": "surface:300", "title": "worker"},
            ],
        },
    ]
}


class FakeCmux:
    """Stateful in-memory fake cmux runner (zero real cmux calls)."""

    def __init__(
        self,
        *,
        tree: dict | str | None = None,
        screens: dict[str, str] | None = None,
        post_send_mode: dict[str, str] | None = None,
    ) -> None:
        self.tree = DEFAULT_TREE if tree is None else tree
        self.screens: dict[str, str] = dict(screens or {})
        self.post_send_mode: dict[str, str] = dict(post_send_mode or {})
        self.commands: list[list[str]] = []
        self.last_sent: dict[str, str] = {}
        self.enter_count: dict[str, int] = {}
        self.brief_modes_seen: dict[str, int] = {}
        self.brief_paths_seen: list[str] = []

    def _assert_safe_cmd(self, cmd: list[str]) -> None:
        if cmd[:1] != ["cmux"]:
            return
        sub = cmd[1] if len(cmd) > 1 else ""
        if sub in (
            "select-workspace",
            "select-pane",
            "select-surface",
            "focus-workspace",
            "focus-pane",
            "focus-surface",
            "switch-workspace",
            "reorder-workspace",
            "reorder-surface",
            "agent",
        ):
            raise AssertionError(f"Prohibited cmux subcommand emitted: {cmd}")
        if "--force" in cmd:
            raise AssertionError(f"Prohibited --force flag emitted: {cmd}")
        if sub == "send-key" and cmd[-1].lower() == "tab":
            raise AssertionError(f"Prohibited Tab key emitted: {cmd}")

    def __call__(self, cmd, **kwargs):
        cmd_list = list(cmd)
        self.commands.append(cmd_list)
        if cmd_list[:2] == ["tailscale", "status"]:
            return subprocess.CompletedProcess(
                cmd_list, 0, json.dumps({"BackendState": "Running", "Self": {"Online": True}, "Health": []}), ""
            )
        if cmd_list[:2] == ["launchctl", "list"]:
            out = (
                "100\t0\tcom.jleechanorg.dot-door\n"
                "-\t0\torg.jleechan.gemini-activity\n"
                "-\t0\torg.prw.pr-stage5-scanner\n"
            )
            return subprocess.CompletedProcess(cmd_list, 0, out, "")
        self._assert_safe_cmd(cmd_list)
        sub = cmd_list[1]
        if sub == "tree":
            raw = self.tree if isinstance(self.tree, str) else json.dumps(self.tree)
            return subprocess.CompletedProcess(cmd_list, 0, raw, "")
        if sub == "capture-pane":
            sf = cmd_list[cmd_list.index("--surface") + 1]
            if sf not in self.screens:
                return subprocess.CompletedProcess(cmd_list, 1, "", "surface unreadable")
            return subprocess.CompletedProcess(cmd_list, 0, self.screens[sf], "")
        if sub == "send":
            sf = cmd_list[cmd_list.index("--surface") + 1]
            payload = cmd_list[-1]
            self.last_sent[sf] = payload
            # Record permissions of any referenced brief file during send.
            for token in payload.split():
                if "cmux-steer-brief-" in token:
                    path = token.rstrip(".,)")
                    self.brief_paths_seen.append(path)
                    if os.path.exists(path):
                        self.brief_modes_seen[path] = stat.S_IMODE(os.stat(path).st_mode)
            self.screens[sf] = f"❯ {payload}\n"
            return subprocess.CompletedProcess(cmd_list, 0, "OK", "")
        if sub == "send-key":
            sf = cmd_list[cmd_list.index("--surface") + 1]
            key = cmd_list[-1].lower()
            if key == "enter":
                self.enter_count[sf] = self.enter_count.get(sf, 0) + 1
                mode = self.post_send_mode.get(sf, "pickup")
                payload = self.last_sent.get(sf, "")
                if mode == "pickup":
                    self.screens[sf] = f"❯ {payload}\n● Working on your request.\n❯ \n"
                elif mode == "unchanged":
                    self.screens[sf] = "❯ \n"
                elif mode == "echo_only":
                    self.screens[sf] = f"❯ {payload}\n❯ \n"
                elif mode == "composer_once":
                    if self.enter_count[sf] == 1:
                        self.screens[sf] = f"❯ {payload}\n"
                    else:
                        self.screens[sf] = f"❯ {payload}\n● Picked up after retry enter.\n❯ \n"
                elif mode == "composer_always":
                    self.screens[sf] = f"❯ {payload}\n"
                elif mode == "unrelated_draft_after_send":
                    self.screens[sf] = "❯ someone else draft text\n"
            return subprocess.CompletedProcess(cmd_list, 0, "OK", "")
        raise AssertionError(f"Unexpected command: {cmd_list}")

    def send_calls(self, surface: str | None = None) -> list[list[str]]:
        out = [c for c in self.commands if c[:2] == ["cmux", "send"]]
        if surface is not None:
            out = [c for c in out if c[c.index("--surface") + 1] == surface]
        return out

    def enter_calls(self, surface: str | None = None) -> list[list[str]]:
        out = [c for c in self.commands if c[:2] == ["cmux", "send-key"] and c[-1].lower() == "enter"]
        if surface is not None:
            out = [c for c in out if c[c.index("--surface") + 1] == surface]
        return out


class CmuxSteerTests(unittest.TestCase):
    def test_happy_path_verifies_workspace_surface_and_pickup(self) -> None:
        fake = FakeCmux(screens={"surface:200": "❯ \n"})
        res = cs.steer(
            "surface:200",
            "status check ok",
            workspace="workspace:100",
            sender="cloud-sat",
            runner=fake,
            settle_seconds=0,
        )
        self.assertTrue(res.delivered)
        self.assertEqual(res.status, "delivered")
        self.assertEqual(res.reason, "pickup_verified")
        self.assertEqual(res.workspace, "workspace:100")
        self.assertEqual(res.surface, "surface:200")
        self.assertEqual(res.enter_sent, 1)
        self.assertEqual(len(fake.send_calls()), 1)
        self.assertEqual(len(fake.enter_calls()), 1)
        self.assertIn("--workspace", fake.send_calls()[0])
        self.assertIn("workspace:100", fake.send_calls()[0])
        self.assertIn("--surface", fake.send_calls()[0])
        self.assertIn("surface:200", fake.send_calls()[0])

    def test_long_brief_uses_private_0600_file_and_cleans_up(self) -> None:
        fake = FakeCmux(screens={"surface:200": "❯ \n"})
        long_msg = "Alert line 1\n" + ("details " * 40)
        res = cs.steer(
            "surface:200",
            long_msg,
            workspace="workspace:100",
            sender="cloud-sat",
            runner=fake,
            settle_seconds=0,
        )
        self.assertTrue(res.delivered)
        self.assertEqual(len(fake.brief_paths_seen), 1)
        brief_path = fake.brief_paths_seen[0]
        self.assertEqual(fake.brief_modes_seen[brief_path], 0o600)
        self.assertFalse(os.path.exists(brief_path), "private brief file must be cleaned up")
        sent_payload = fake.last_sent["surface:200"]
        self.assertNotIn("\n", sent_payload)
        self.assertIn(brief_path, sent_payload)

    def test_destination_safety_rejections_do_not_type(self) -> None:
        fake = FakeCmux(screens={"surface:200": "❯ \n"})
        # Stale/mismatched workspace + surface
        res_stale = cs.steer("surface:200", "hi", workspace="workspace:101", runner=fake, settle_seconds=0)
        self.assertEqual(res_stale.status, "skipped")
        self.assertEqual(res_stale.reason, "stale_target")
        # Missing surface
        res_missing = cs.steer("surface:999", "hi", runner=fake, settle_seconds=0)
        self.assertEqual(res_missing.status, "skipped")
        self.assertEqual(res_missing.reason, "target_missing")
        # Ambiguous surface title across two workspaces
        ambig_tree = {
            "workspaces": [
                {"workspace_ref": "workspace:1", "surfaces": [{"surface_ref": "surface:10", "title": "dup"}]},
                {"workspace_ref": "workspace:2", "surfaces": [{"surface_ref": "surface:20", "title": "dup"}]},
            ]
        }
        fake_ambig = FakeCmux(tree=ambig_tree, screens={"surface:10": "❯ \n", "surface:20": "❯ \n"})
        res_ambig = cs.steer("dup", "hi", runner=fake_ambig, settle_seconds=0)
        self.assertEqual(res_ambig.status, "skipped")
        self.assertEqual(res_ambig.reason, "target_ambiguous")
        self.assertEqual(fake.send_calls(), [])
        self.assertEqual(fake_ambig.send_calls(), [])

    def test_state_safety_rejections_do_not_type(self) -> None:
        cases = [
            ("⠋ Working on build (esc to interrupt)\n❯ \n", "pending_retry", "target_busy"),
            ("❯ unfinished draft from operator\n", "skipped", "existing_draft"),
            ("❯ \nuser@host:~/mairon$ \n", "skipped", "shell_prompt"),
            ("Switch model?\nYes, switch\n", "skipped", "dialog_present"),
            ("random output without prompt\n", "skipped", "uncertain_state"),
        ]
        for screen, expected_status, expected_reason in cases:
            with self.subTest(reason=expected_reason):
                fake = FakeCmux(screens={"surface:200": screen})
                res = cs.steer("surface:200", "ping", workspace="workspace:100", runner=fake, settle_seconds=0)
                self.assertFalse(res.delivered)
                self.assertEqual(res.status, expected_status)
                self.assertEqual(res.reason, expected_reason)
                self.assertEqual(fake.send_calls(), [])
                self.assertEqual(fake.enter_calls(), [])

    def test_unreadable_screen_does_not_type(self) -> None:
        fake = FakeCmux(screens={})
        res = cs.steer("surface:200", "ping", workspace="workspace:100", runner=fake, settle_seconds=0)
        self.assertEqual(res.status, "failed")
        self.assertEqual(res.reason, "screen_unreadable")
        self.assertEqual(fake.send_calls(), [])

    def test_single_extra_enter_recovers_exact_unsent_composer(self) -> None:
        fake = FakeCmux(
            screens={"surface:200": "❯ \n"},
            post_send_mode={"surface:200": "composer_once"},
        )
        res = cs.steer("surface:200", "hello", workspace="workspace:100", runner=fake, settle_seconds=0)
        self.assertTrue(res.delivered)
        self.assertEqual(res.reason, "pickup_verified_after_retry_enter")
        self.assertEqual(res.enter_sent, 2)
        self.assertEqual(len(fake.send_calls()), 1)
        self.assertEqual(len(fake.enter_calls()), 2)

    def test_composer_stuck_stops_after_one_extra_enter_no_retype(self) -> None:
        fake = FakeCmux(
            screens={"surface:200": "❯ \n"},
            post_send_mode={"surface:200": "composer_always"},
        )
        res = cs.steer("surface:200", "hello", workspace="workspace:100", runner=fake, settle_seconds=0)
        self.assertFalse(res.delivered)
        self.assertEqual(res.status, "failed")
        self.assertEqual(res.reason, "unsubmitted_after_retry")
        self.assertEqual(res.enter_sent, 2)
        self.assertEqual(len(fake.send_calls()), 1)

    def test_unrelated_draft_after_send_gets_zero_extra_enter(self) -> None:
        fake = FakeCmux(
            screens={"surface:200": "❯ \n"},
            post_send_mode={"surface:200": "unrelated_draft_after_send"},
        )
        res = cs.steer("surface:200", "hello", workspace="workspace:100", runner=fake, settle_seconds=0)
        self.assertFalse(res.delivered)
        self.assertEqual(res.reason, "unverified_pickup")
        self.assertEqual(res.enter_sent, 1)
        self.assertEqual(len(fake.enter_calls()), 1)
        self.assertEqual(len(fake.send_calls()), 1)

    def test_cli_ok_or_echo_alone_not_treated_as_delivered(self) -> None:
        for mode in ("unchanged", "echo_only"):
            with self.subTest(mode=mode):
                fake = FakeCmux(
                    screens={"surface:200": "❯ \n"},
                    post_send_mode={"surface:200": mode},
                )
                res = cs.steer("surface:200", "hello", workspace="workspace:100", runner=fake, settle_seconds=0)
                self.assertFalse(res.delivered)
                self.assertEqual(res.status, "failed")

    def test_forbidden_primitives_rejected_at_helper_boundary(self) -> None:
        fake = FakeCmux()
        with self.assertRaises(ValueError):
            cs._run_cmux(["select-workspace", "workspace:100"], runner=fake)
        with self.assertRaises(ValueError):
            cs._run_cmux(["send", "--force", "--surface", "surface:200", "x"], runner=fake)
        with self.assertRaises(ValueError):
            cs._run_cmux(["send-key", "--surface", "surface:200", "Tab"], runner=fake)

    def test_cloud_sat_busy_preserves_dedup_and_retries_next_tick(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            orch = root / "orch"
            gem = root / "gem"
            orch.mkdir()
            gem.mkdir()
            now = datetime(2026, 12, 31, 12, 0, 0, tzinfo=timezone.utc)
            fake = FakeCmux(screens={"surface:200": "⠋ Working\n❯ \n"})
            with mock.patch("cmux_steer.time.sleep", return_value=None):
                # Tick 1: mairon p1 is busy -> alert NOT marked notified.
                cloud_sat.run_once(
                    orch_dir=orch,
                    gemini_dir=gem,
                    now=now,
                    notify=True,
                    run_helpers=False,
                    runner=fake,
                )
                notified_file = orch / cloud_sat.ALERTS_NOTIFIED_PATH
                self.assertFalse(notified_file.exists())
                self.assertEqual(fake.send_calls(), [])

                # Tick 2: mairon p1 becomes idle -> retries and marks notified after pickup.
                fake.screens["surface:200"] = "❯ \n"
                cloud_sat.run_once(
                    orch_dir=orch,
                    gemini_dir=gem,
                    now=now,
                    notify=True,
                    run_helpers=False,
                    runner=fake,
                )
                self.assertTrue(notified_file.exists())
                self.assertEqual(len(fake.send_calls()), 1)

                # Tick 3: same alerts -> suppressed.
                cloud_sat.run_once(
                    orch_dir=orch,
                    gemini_dir=gem,
                    now=now,
                    notify=True,
                    run_helpers=False,
                    runner=fake,
                )
                self.assertEqual(len(fake.send_calls()), 1)

    def test_watchdog_multi_recipient_isolates_busy_and_retries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            orch = root / "orch"
            gem = root / "gem"
            orch.mkdir()
            gem.mkdir()
            now = datetime(2026, 12, 31, 12, 0, 0, tzinfo=timezone.utc)
            fake = FakeCmux(
                screens={
                    "surface:200": "❯ \n",  # idle -> succeeds
                    "surface:201": "⠋ Working\n❯ \n",  # busy -> pending_retry
                }
            )
            with mock.patch("cmux_steer.time.sleep", return_value=None):
                # Tick 1: surface:200 succeeds, surface:201 deferred.
                wd.run_watchdog(
                    orch_dir=orch,
                    gemini_dir=gem,
                    cmux_targets=("surface:200", "surface:201"),
                    now=now,
                    notify_cmux_enabled=True,
                    runner=fake,
                )
                self.assertEqual(len(fake.send_calls("surface:200")), 1)
                self.assertEqual(len(fake.send_calls("surface:201")), 0)
                state = json.loads((orch / wd.WATCHDOG_NOTIFIED_NAME).read_text(encoding="utf-8"))
                self.assertIn("surface:200", state["targets"])
                self.assertNotIn("surface:201", state["targets"])

                # Tick 2: surface:201 is now idle -> retried; surface:200 NOT duplicated.
                fake.screens["surface:201"] = "❯ \n"
                wd.run_watchdog(
                    orch_dir=orch,
                    gemini_dir=gem,
                    cmux_targets=("surface:200", "surface:201"),
                    now=now,
                    notify_cmux_enabled=True,
                    runner=fake,
                )
                self.assertEqual(len(fake.send_calls("surface:200")), 1)
                self.assertEqual(len(fake.send_calls("surface:201")), 1)
                state2 = json.loads((orch / wd.WATCHDOG_NOTIFIED_NAME).read_text(encoding="utf-8"))
                self.assertEqual(state2["targets"]["surface:200"], state2["targets"]["surface:201"])


if __name__ == "__main__":
    unittest.main()
