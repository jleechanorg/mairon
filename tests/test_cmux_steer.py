"""Isolated fake-cmux tests for scripts/cmux_steer.py and its 3 migrated callers."""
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
            "surfaces": [{"surface_ref": "surface:300", "title": "worker"}],
        },
    ]
}


class FakeCmux:
    def __init__(self, *, tree=None, screens=None, post_send_mode=None, on_second_capture=None) -> None:
        self.tree = DEFAULT_TREE if tree is None else tree
        self.screens: dict[str, str] = dict(screens or {})
        self.post_send_mode: dict[str, str] = dict(post_send_mode or {})
        self.on_second_capture = on_second_capture
        self.commands: list[list[str]] = []
        self.last_sent: dict[str, str] = {}
        self.enter_count: dict[str, int] = {}
        self.capture_count: dict[str, int] = {}
        self.brief_modes: dict[str, int] = {}
        self.brief_paths: list[str] = []

    def __call__(self, cmd, **kwargs):
        cmd_list = list(cmd)
        self.commands.append(cmd_list)
        if cmd_list[:2] == ["tailscale", "status"]:
            return subprocess.CompletedProcess(
                cmd_list, 0, json.dumps({"BackendState": "Running", "Self": {"Online": True}, "Health": []}), ""
            )
        if cmd_list[:2] == ["launchctl", "list"]:
            out = "100\t0\tcom.jleechanorg.dot-door\n-\t0\torg.jleechan.gemini-activity\n-\t0\torg.prw.pr-stage5-scanner\n"
            return subprocess.CompletedProcess(cmd_list, 0, out, "")
        assert cmd_list[0] == "cmux" and "--force" not in cmd_list
        sub = cmd_list[1]
        assert sub not in ("select-workspace", "select-pane", "focus-pane", "focus-workspace", "agent")
        if sub == "tree":
            return subprocess.CompletedProcess(cmd_list, 0, json.dumps(self.tree), "")
        if sub == "capture-pane":
            sf = cmd_list[cmd_list.index("--surface") + 1]
            self.capture_count[sf] = self.capture_count.get(sf, 0) + 1
            if self.on_second_capture and self.capture_count[sf] == 2:
                self.on_second_capture(self, sf)
            if sf not in self.screens:
                return subprocess.CompletedProcess(cmd_list, 1, "", "surface unreadable")
            return subprocess.CompletedProcess(cmd_list, 0, self.screens[sf], "")
        if sub == "send":
            sf = cmd_list[cmd_list.index("--surface") + 1]
            payload = cmd_list[-1]
            self.last_sent[sf] = payload
            for tok in payload.split():
                if "brief-" in tok and tok.endswith(".txt"):
                    path = tok.rstrip(".,)")
                    self.brief_paths.append(path)
                    if os.path.exists(path):
                        self.brief_modes[path] = stat.S_IMODE(os.stat(path).st_mode)
            self.screens[sf] = f"❯ {payload}\n"
            return subprocess.CompletedProcess(cmd_list, 0, "OK", "")
        if sub == "send-key":
            assert cmd_list[-1].lower() != "tab"
            sf = cmd_list[cmd_list.index("--surface") + 1]
            if cmd_list[-1].lower() == "enter":
                self.enter_count[sf] = self.enter_count.get(sf, 0) + 1
                mode = self.post_send_mode.get(sf, "pickup")
                p = self.last_sent.get(sf, "")
                if mode == "pickup":
                    self.screens[sf] = f"❯ {p}\n● Handling request now.\n❯ \n"
                elif mode == "unchanged":
                    self.screens[sf] = "❯ \n"
                elif mode == "echo_only":
                    self.screens[sf] = f"❯ {p}\n❯ \n"
                elif mode == "composer_once":
                    self.screens[sf] = f"❯ {p}\n" if self.enter_count[sf] == 1 else f"❯ {p}\n● Picked up after retry.\n❯ \n"
                elif mode == "composer_always":
                    self.screens[sf] = f"❯ {p}\n"
                elif mode == "unrelated_draft":
                    self.screens[sf] = "❯ someone else draft\n"
            return subprocess.CompletedProcess(cmd_list, 0, "OK", "")
        raise AssertionError(f"Unexpected: {cmd_list}")

    def sends(self, sf: str | None = None) -> list[list[str]]:
        out = [c for c in self.commands if c[:2] == ["cmux", "send"]]
        return [c for c in out if c[c.index("--surface") + 1] == sf] if sf else out

    def enters(self, sf: str | None = None) -> list[list[str]]:
        out = [c for c in self.commands if c[:2] == ["cmux", "send-key"] and c[-1].lower() == "enter"]
        return [c for c in out if c[c.index("--surface") + 1] == sf] if sf else out


class CmuxSteerTests(unittest.TestCase):
    def test_correlated_pickup_rejects_false_positives(self) -> None:
        # Exact Jeffrey counterexamples from CMUX-STEER-2041:
        self.assertFalse(cs._has_correlated_pickup(">", "Clock tick 12:03\n>", "do a specific job"))
        self.assertFalse(cs._has_correlated_pickup(">", "Queued follow-up inputs\n>", "do a specific job"))
        # Additional non-evidence lines:
        for after in (
            "Queued\n>",
            "Heartbeat ok\n>",
            "12:03:45 UTC\n>",
            "status\n>",
            "❯ do a specific job\n❯ ",
            "❯ do a specific job\nQueued follow-up inputs\n❯ ",
            "❯ unrelated draft text\n",
            "Random unrelated banner\n>",
        ):
            with self.subTest(after=after):
                self.assertFalse(cs._has_correlated_pickup(">", after, "do a specific job"))
        # Valid correlated pickup:
        self.assertTrue(cs._has_correlated_pickup(
            "❯ \n", "❯ [cloud-sat] alert-42\n● Checked alert-42; investigating.\n❯ \n", "[cloud-sat] alert-42"
        ))
        self.assertTrue(cs._has_correlated_pickup(
            "❯ \n", "❯ deploy watchdog patch\nStarting the watchdog patch now.\n❯ \n", "deploy watchdog patch"
        ))

    def test_durable_brief_retained_on_uncertain_and_cleaned_on_delivery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bdir = Path(tmp) / "briefs"
            long_msg = "Line 1\n" + ("details " * 40)

            fake_unc = FakeCmux(screens={"surface:200": "❯ \n"}, post_send_mode={"surface:200": "unchanged"})
            res = cs.steer("surface:200", long_msg, workspace="workspace:100", expected_role="mairon p1",
                           brief_dir=bdir, runner=fake_unc, settle_seconds=0)
            self.assertEqual(res.status, "uncertain")
            self.assertEqual(res.reason, "submitted_uncertain")
            self.assertEqual(stat.S_IMODE(os.stat(bdir).st_mode), 0o700)
            self.assertEqual(fake_unc.brief_modes[res.brief_path], 0o600)
            self.assertTrue(os.path.exists(res.brief_path), "brief must be retained when uncertain")

            # Now reconcile once agent actually responds -> delivered and cleaned up.
            fake_unc.screens["surface:200"] = f"❯ {res.payload}\n● Read brief and handled it.\n❯ \n"
            rec = cs.reconcile("surface:200", res.payload, workspace="workspace:100", expected_role="mairon p1",
                               before_screen=res.before_screen, enter_sent=res.enter_sent,
                               brief_path=res.brief_path, runner=fake_unc, settle_seconds=0)
            self.assertTrue(rec.delivered)
            self.assertFalse(os.path.exists(res.brief_path), "brief cleaned up after confirmed pickup")
            self.assertEqual(len(fake_unc.sends()), 1, "reconcile must never retype")

    def test_stale_routes_and_alternate_tab_role_mismatch(self) -> None:
        # 1. Live "mairon p1" name absent
        tree_no_p1 = {"workspaces": [{"workspace_ref": "workspace:100", "surfaces": [{"surface_ref": "surface:201", "title": "coord"}]}]}
        fake1 = FakeCmux(tree=tree_no_p1, screens={"surface:201": "❯ \n"})
        r1 = cs.steer("mairon p1", "hi", runner=fake1, settle_seconds=0)
        self.assertEqual((r1.status, r1.reason), ("skipped", "target_missing"))
        self.assertEqual(fake1.sends(), [])

        # 2. Watchdog loaded stale 1000510275 vs plist coord 1000520190
        tree_coord = {"workspaces": [{"workspace_ref": "workspace:1000520002", "surfaces": [{"surface_ref": "surface:1000520190", "title": "coord"}]}]}
        fake2 = FakeCmux(tree=tree_coord, screens={"surface:1000520190": "❯ \n"})
        r2 = cs.steer("surface:1000510275", "hi", workspace="workspace:1000520002", expected_role="coord", runner=fake2, settle_seconds=0)
        self.assertEqual((r2.status, r2.reason), ("skipped", "stale_target"))
        self.assertEqual(fake2.sends(), [])

        # 3. Alternate-tab role mismatch
        fake3 = FakeCmux(screens={"surface:201": "❯ \n"})
        r3 = cs.steer("surface:201", "hi", workspace="workspace:100", expected_role="mairon p1", runner=fake3, settle_seconds=0)
        self.assertEqual((r3.status, r3.reason), ("skipped", "role_mismatch"))
        self.assertEqual(fake3.sends(), [])

    def test_toctou_reverification_blocks_typing_when_target_turns_busy(self) -> None:
        def turn_busy(fake: FakeCmux, sf: str) -> None:
            fake.screens[sf] = "⠋ Working on something else\n❯ \n"

        fake = FakeCmux(screens={"surface:200": "❯ \n"}, on_second_capture=turn_busy)
        res = cs.steer("surface:200", "ping", workspace="workspace:100", expected_role="mairon p1", runner=fake, settle_seconds=0)
        self.assertEqual((res.status, res.reason), ("pending_retry", "unsent_busy"))
        self.assertEqual(fake.sends(), [])

    def test_state_rejections_and_bounded_enter(self) -> None:
        for screen, status, reason in (
            ("⠋ Working (esc to interrupt)\n❯ \n", "pending_retry", "unsent_busy"),
            ("❯ existing operator draft\n", "skipped", "existing_draft"),
            ("❯ \nuser@host:~/mairon$ \n", "skipped", "shell_prompt"),
            ("Switch model?\nYes, switch\n", "skipped", "dialog_present"),
            ("unknown pane\n", "skipped", "uncertain_state"),
        ):
            with self.subTest(reason=reason):
                fake = FakeCmux(screens={"surface:200": screen})
                r = cs.steer("surface:200", "ping", workspace="workspace:100", runner=fake, settle_seconds=0)
                self.assertEqual((r.status, r.reason), (status, reason))
                self.assertEqual(fake.sends(), [])

        fake_once = FakeCmux(screens={"surface:200": "❯ \n"}, post_send_mode={"surface:200": "composer_once"})
        r_once = cs.steer("surface:200", "hello", workspace="workspace:100", runner=fake_once, settle_seconds=0)
        self.assertTrue(r_once.delivered)
        self.assertEqual((r_once.enter_sent, len(fake_once.sends())), (2, 1))

        fake_stuck = FakeCmux(screens={"surface:200": "❯ \n"}, post_send_mode={"surface:200": "composer_always"})
        r_stuck = cs.steer("surface:200", "hello", workspace="workspace:100", runner=fake_stuck, settle_seconds=0)
        self.assertEqual((r_stuck.status, r_stuck.reason, r_stuck.enter_sent, len(fake_stuck.sends())),
                         ("uncertain", "unsubmitted_after_retry", 2, 1))

        fake_draft = FakeCmux(screens={"surface:200": "❯ \n"}, post_send_mode={"surface:200": "unrelated_draft"})
        r_draft = cs.steer("surface:200", "hello", workspace="workspace:100", runner=fake_draft, settle_seconds=0)
        self.assertEqual((r_draft.status, r_draft.enter_sent, len(fake_draft.sends())), ("uncertain", 1, 1))

    def test_cloud_sat_unsent_busy_retries_and_uncertain_reconciles_without_retype(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            orch, gem = Path(tmp) / "orch", Path(tmp) / "gem"
            orch.mkdir(); gem.mkdir()
            now = datetime(2026, 12, 31, 12, 0, 0, tzinfo=timezone.utc)
            fake = FakeCmux(screens={"surface:200": "⠋ Working\n❯ \n"}, post_send_mode={"surface:200": "unchanged"})
            with mock.patch("cmux_steer.time.sleep", return_value=None):
                # Tick 1: busy -> unsent_busy, no send, no notified file.
                cloud_sat.run_once(orch_dir=orch, gemini_dir=gem, now=now, notify=True, run_helpers=False, runner=fake)
                self.assertEqual(len(fake.sends()), 0)
                notified = orch / cloud_sat.ALERTS_NOTIFIED_PATH
                self.assertFalse(notified.exists())

                # Tick 2: idle, but post-send unchanged -> typed once, saved as uncertain.
                fake.screens["surface:200"] = "❯ \n"
                cloud_sat.run_once(orch_dir=orch, gemini_dir=gem, now=now, notify=True, run_helpers=False, runner=fake)
                self.assertEqual(len(fake.sends()), 1)
                state = json.loads(notified.read_text(encoding="utf-8"))
                self.assertIn("uncertain", state)
                self.assertNotIn("alerts", state)

                # Tick 3: still inconclusive -> reconciles, does NOT retype!
                cloud_sat.run_once(orch_dir=orch, gemini_dir=gem, now=now, notify=True, run_helpers=False, runner=fake)
                self.assertEqual(len(fake.sends()), 1)

                # Tick 4: response appears -> reconciled to delivered without retype!
                payload = state["uncertain"]["payload"]
                fake.screens["surface:200"] = f"❯ {payload}\n● Checked alerts.\n❯ \n"
                cloud_sat.run_once(orch_dir=orch, gemini_dir=gem, now=now, notify=True, run_helpers=False, runner=fake)
                self.assertEqual(len(fake.sends()), 1)
                final = json.loads(notified.read_text(encoding="utf-8"))
                self.assertIn("alerts", final)
                self.assertNotIn("uncertain", final)

    def test_watchdog_multi_recipient_isolates_busy_and_uncertain(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            orch, gem = Path(tmp) / "orch", Path(tmp) / "gem"
            orch.mkdir(); gem.mkdir()
            now = datetime(2026, 12, 31, 12, 0, 0, tzinfo=timezone.utc)
            fake = FakeCmux(
                screens={"surface:200": "❯ \n", "surface:201": "❯ \n"},
                post_send_mode={"surface:200": "pickup", "surface:201": "unchanged"},
            )
            with mock.patch("cmux_steer.time.sleep", return_value=None):
                wd.run_watchdog(orch_dir=orch, gemini_dir=gem, cmux_targets=("surface:200", "surface:201"),
                                now=now, notify_cmux_enabled=True, runner=fake)
                self.assertEqual((len(fake.sends("surface:200")), len(fake.sends("surface:201"))), (1, 1))
                st = json.loads((orch / wd.WATCHDOG_NOTIFIED_NAME).read_text(encoding="utf-8"))
                self.assertIn("surface:200", st["targets"])
                self.assertIn("surface:201", st["uncertain"])

                # Next tick: surface:200 not duplicated, surface:201 reconciled (not retyped).
                p201 = st["uncertain"]["surface:201"]["payload"]
                fake.screens["surface:201"] = f"❯ {p201}\n● Acknowledged alert.\n❯ \n"
                wd.run_watchdog(orch_dir=orch, gemini_dir=gem, cmux_targets=("surface:200", "surface:201"),
                                now=now, notify_cmux_enabled=True, runner=fake)
                self.assertEqual((len(fake.sends("surface:200")), len(fake.sends("surface:201"))), (1, 1))
                st2 = json.loads((orch / wd.WATCHDOG_NOTIFIED_NAME).read_text(encoding="utf-8"))
                self.assertIn("surface:200", st2["targets"])
                self.assertIn("surface:201", st2["targets"])
                self.assertEqual(st2["uncertain"], {})


if __name__ == "__main__":
    unittest.main()
