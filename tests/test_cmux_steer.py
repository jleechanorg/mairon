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
                    rid = cs.extract_receipt_id(p) or ""
                    self.screens[sf] = f"❯ {p}\n● ACK [steer-id:{rid}].\n❯ \n"
                elif mode == "unchanged":
                    self.screens[sf] = "❯ \n"
                elif mode == "echo_only":
                    self.screens[sf] = f"❯ {p}\n❯ \n"
                elif mode == "composer_once":
                    rid = cs.extract_receipt_id(p) or ""
                    self.screens[sf] = f"❯ {p}\n" if self.enter_count[sf] == 1 else f"❯ {p}\n● ACK [steer-id:{rid}].\n❯ \n"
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
        # Valid correlated pickup requires exact receipt_id in post-echo response line:
        self.assertTrue(cs._has_correlated_pickup(
            "❯ \n", "❯ [steer-id:aabbccdd11] [cloud-sat] alert-42\n● ACK [steer-id:aabbccdd11].\n❯ \n",
            "[steer-id:aabbccdd11] [cloud-sat] alert-42",
        ))
        self.assertTrue(cs._has_correlated_pickup(
            "❯ \n", "❯ [steer-id:1122334455] deploy watchdog patch\n● Done [steer-id:1122334455].\n❯ \n",
            "[steer-id:1122334455] deploy watchdog patch",
            receipt_id="1122334455",
        ))

    def test_durable_brief_retained_on_uncertain_and_cleaned_on_delivery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bdir = Path(tmp) / "briefs"
            long_msg = "Line 1\n" + ("details " * 40)

            fake_unc = FakeCmux(screens={"surface:200": "❯ \n"}, post_send_mode={"surface:200": "unchanged"})
            res = cs.steer("surface:200", long_msg, workspace="workspace:100", expected_role="mairon p1",
                           brief_dir=bdir, runner=fake_unc, settle_seconds=0)
            self.assertEqual(res.status, "uncertain")
            self.assertEqual(res.reason, "retry_blocked_composer_mismatch")
            self.assertEqual(stat.S_IMODE(os.stat(bdir).st_mode), 0o700)
            self.assertEqual(fake_unc.brief_modes[res.brief_path], 0o600)
            self.assertTrue(os.path.exists(res.brief_path), "brief must be retained when uncertain")

            # Now reconcile once agent actually responds -> delivered and cleaned up.
            fake_unc.screens["surface:200"] = f"❯ {res.payload}\n● Read brief [steer-id:{res.receipt_id}].\n❯ \n"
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
                fake.screens["surface:200"] = f"❯ {payload}\n● Checked alerts [steer-id:{state['uncertain']['receipt_id']}].\n❯ \n"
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
                fake.screens["surface:201"] = f"❯ {p201}\n● Acknowledged [steer-id:{st['uncertain']['surface:201']['receipt_id']}].\n❯ \n"
                wd.run_watchdog(orch_dir=orch, gemini_dir=gem, cmux_targets=("surface:200", "surface:201"),
                                now=now, notify_cmux_enabled=True, runner=fake)
                self.assertEqual((len(fake.sends("surface:200")), len(fake.sends("surface:201"))), (1, 1))
                st2 = json.loads((orch / wd.WATCHDOG_NOTIFIED_NAME).read_text(encoding="utf-8"))
                self.assertIn("surface:200", st2["targets"])
                self.assertIn("surface:201", st2["targets"])
                self.assertEqual(st2["uncertain"], {})


    def test_codex_empty_placeholder_with_footer_is_idle(self) -> None:
        codex_idle = (
            "› Ask Codex to do anything\n"
            " GPT-6.3-Astra medium · ~/projects/mairon\n"
            " ← for agents · ? for shortcuts"
        )
        self.assertEqual(cs.classify_screen(codex_idle)[0], "idle")
        # Real drafts must still be rejected as draft.
        self.assertEqual(cs.classify_screen("› finish the release notes\n")[0], "draft")
        self.assertEqual(cs.classify_screen("› Ask Codex to do anything extra\n")[0], "draft")

    def test_pickup_counterexamples_and_wrapped_ack(self) -> None:
        # CMUX-STEER-2116 failing counterexamples MUST return False:
        self.assertFalse(cs._has_correlated_pickup(
            "›", "› verify release 713\n• Unrelated job completed.\n›", "verify release 713"
        ))
        self.assertFalse(cs._has_correlated_pickup(
            "›", "› verify release 713\n• Working (1s • esc to interrupt)\n›", "verify release 713"
        ))
        self.assertFalse(cs._has_correlated_pickup(
            "›", "› verify release 713\n• Working (1s • esc to interrupt)", "verify release 713"
        ))
        # CMUX-STEER-2122 failing counterexamples MUST return False:
        self.assertFalse(cs._has_correlated_pickup(
            "›", "› verify release 713\n• ACK verify release 812.\n›", "verify release 713"
        ))
        self.assertFalse(cs._has_correlated_pickup(
            "›",
            "› [mairon-watchdog] check eligibility\n› Ask Codex to do anything\nGPT-6.3-Astra · ~/projects/mairon-watchdog",
            "[mairon-watchdog] check eligibility",
        ))
        # Wrong receipt ID & substring longer ID MUST return False:
        self.assertFalse(cs._has_correlated_pickup(
            "›", "› [steer-id:deadbeef01] verify release 713\n• ACK [steer-id:deadbeef02].\n›",
            "[steer-id:deadbeef01] verify release 713",
        ))
        self.assertFalse(cs._has_correlated_pickup(
            "›", "› [steer-id:deadbeef01] verify release 713\n• ACK [steer-id:deadbeef0199].\n›",
            "[steer-id:deadbeef01] verify release 713",
        ))
        # Sender tag in footer / noise lines / truncated wrapped echo MUST return False:
        self.assertFalse(cs._has_correlated_pickup(
            "›",
            "› [steer-id:deadbeef01] [mairon-watchdog] check\nGPT-6.3-Astra · ~/projects/mairon-watchdog deadbeef01\n← for agents · ? for shortcuts",
            "[steer-id:deadbeef01] [mairon-watchdog] check",
        ))
        self.assertFalse(cs._has_correlated_pickup(
            "›\n",
            "› [steer-id:deadbeef01] verify\n  release 713\n›\n",
            "[steer-id:deadbeef01] verify release 713",
        ))
        # Positive wrapped submission + genuine ACK echoing exact receipt_id MUST return True:
        self.assertTrue(cs._has_correlated_pickup(
            "›\n",
            "› [steer-id:deadbeef01] verify\n  release 713\n• Verified release 713 [steer-id:deadbeef01].\n›\n",
            "[steer-id:deadbeef01] verify release 713",
        ))

    def test_resolve_target_terminal_only_and_exact_role(self) -> None:
        tree_pet = (
            '├── workspace workspace:200 "------ P0"\n'
            '│   ├── surface surface:202 [terminal] "pet coord" tty=ttys004\n'
        )
        fake_pet = FakeCmux()
        with mock.patch.object(cs, "_run_cmux", return_value=subprocess.CompletedProcess([], 0, tree_pet, "")):
            tgt, why = cs.resolve_target("surface:202", workspace="workspace:200", expected_role="coord", runner=fake_pet)
        self.assertIsNone(tgt)
        self.assertEqual(why, "role_mismatch")

        tree_browser_only = (
            '├── workspace workspace:200 "------ P0"\n'
            '│   ├── surface surface:202 [browser] "coord" https://example.org/\n'
        )
        with mock.patch.object(cs, "_run_cmux", return_value=subprocess.CompletedProcess([], 0, tree_browser_only, "")):
            tgt2, why2 = cs.resolve_target("surface:202", workspace="workspace:200", expected_role="coord", runner=fake_pet)
        self.assertIsNone(tgt2)
        self.assertEqual(why2, "stale_target")

        tree_both = (
            '├── workspace workspace:200 "------ P0"\n'
            '│   ├── surface surface:202 [terminal] "coord" tty=ttys004\n'
            '│   ├── surface surface:203 [browser] "coord" https://example.org/\n'
        )
        with mock.patch.object(cs, "_run_cmux", return_value=subprocess.CompletedProcess([], 0, tree_both, "")):
            tgt3, why3 = cs.resolve_target("coord", workspace="workspace:200", expected_role="coord", runner=fake_pet)
        self.assertIsNotNone(tgt3)
        self.assertEqual((tgt3.surface, why3), ("surface:202", "ok"))

    def test_maybe_retry_enter_blocks_busy_queued_dialog_shell_and_role_change(self) -> None:
        target = cs.TargetRef("workspace:100", "surface:201", "orch", "coord")
        payload = "verify release 713"
        for screen, expected_reason in (
            (f"• Working (1s • esc to interrupt)\n› {payload}\n", "retry_blocked_target_busy"),
            (f"Queued follow-up inputs\n› {payload}\n", "retry_blocked_target_queued"),
            (f"Switch model?\nYes, switch\n› {payload}\n", "retry_blocked_dialog_present"),
            (f"› {payload}\nuser@host:~/mairon$ \n", "retry_blocked_shell_prompt"),
            ("› unrelated draft\n", "retry_blocked_composer_mismatch"),
        ):
            with self.subTest(reason=expected_reason):
                fake = FakeCmux(screens={"surface:201": screen})
                res = cs._maybe_retry_enter(
                    target, payload, "› \n", screen, enter_sent=1, brief_path=None,
                    expected_role="coord", cmux_bin="cmux", runner=fake, sleeper=None,
                    settle_seconds=0, capture_lines=100, timeout=5, cleanup_on_delivery=True,
                )
                self.assertEqual((res.status, res.reason), ("uncertain", expected_reason))
                self.assertEqual(fake.enters("surface:201"), [])

        # Role changed between initial send and retry enter -> ZERO extra enter.
        tree_changed = {"workspaces": [{"workspace_ref": "workspace:100", "title": "orch",
                                        "surfaces": [{"surface_ref": "surface:201", "title": "pet coord"}]}]}
        fake_role = FakeCmux(tree=tree_changed, screens={"surface:201": f"› {payload}\n"})
        res_role = cs._maybe_retry_enter(
            target, payload, "› \n", f"› {payload}\n", enter_sent=1, brief_path=None,
            expected_role="coord", cmux_bin="cmux", runner=fake_role, sleeper=None,
            settle_seconds=0, capture_lines=100, timeout=5, cleanup_on_delivery=True,
        )
        self.assertEqual((res_role.status, res_role.reason), ("uncertain", "role_mismatch"))
        self.assertEqual(fake_role.enters("surface:201"), [])

        # Positive retry: exact unsent owned text on idle verified terminal -> 1 extra enter -> delivered.
        fake_ok = FakeCmux(screens={"surface:201": f"› {payload}\n"}, post_send_mode={"surface:201": "pickup"})
        fake_ok.last_sent["surface:201"] = payload
        # Ensure pickup response correlates with payload:
        def pickup_corr(cmd, **kwargs):
            r = FakeCmux.__call__(fake_ok, cmd, **kwargs)
            if list(cmd)[:2] == ["cmux", "send-key"]:
                fake_ok.screens["surface:201"] = f"› {payload}\n• Verified [steer-id:cafebabe01].\n› \n"
            return r
        res_ok = cs._maybe_retry_enter(
            target, payload, "› \n", f"› {payload}\n", enter_sent=1, brief_path=None,
            expected_role="coord", receipt_id="cafebabe01", cmux_bin="cmux", runner=pickup_corr, sleeper=None,
            settle_seconds=0, capture_lines=100, timeout=5, cleanup_on_delivery=True,
        )
        self.assertTrue(res_ok.delivered)
        self.assertEqual(res_ok.enter_sent, 2)
        self.assertEqual(len(fake_ok.enters("surface:201")), 1)

    def test_routine_a_to_b_reconcile_applies_only_a_scope_and_keeps_uncertain_on_initial_write(self) -> None:
        import mairon_cloud_sat_routine as routine
        from contextlib import redirect_stdout
        from io import StringIO

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "orch"
            root.mkdir()
            stamp = root / "cloud-sat-routine.json"
            (root / "watchdog.json").write_text(json.dumps({"alerts": []}))
            (root / "cloud.json").write_text(json.dumps({"seats": {}, "alerts": ["ALERT_A"]}))
            unc_a = cs.DeliveryResult(
                status="uncertain", reason="submitted_uncertain",
                workspace=routine.COORD_WORKSPACE, surface=routine.COORD,
                payload="msg-A", before_screen="› \n", enter_sent=1,
            )
            deliv_a = cs.DeliveryResult(
                status="delivered", reason="pickup_verified_reconciled",
                workspace=routine.COORD_WORKSPACE, surface=routine.COORD,
                payload="msg-A", enter_sent=1, verified=True,
            )
            deliv_b = cs.DeliveryResult(
                status="delivered", reason="pickup_verified",
                workspace=routine.COORD_WORKSPACE, surface=routine.COORD,
                payload="msg-B", enter_sent=1, verified=True,
            )
            writes: list[dict] = []
            orig_write = routine.dispatch._write_json_atomic

            def spy_write(path, data):
                writes.append(json.loads(json.dumps(data)))
                return orig_write(path, data)

            with (
                mock.patch.multiple(routine, ORCH=root, STAMP=stamp),
                mock.patch.object(routine.dispatch, "_write_json_atomic", side_effect=spy_write),
                mock.patch.object(routine.cmux_steer, "steer", return_value=unc_a) as m_steer,
                mock.patch.object(routine.cmux_steer, "reconcile", return_value=deliv_a) as m_rec,
            ):
                # Tick 1: Alert A -> uncertain, scope stores ["ALERT_A"]
                with redirect_stdout(StringIO()):
                    routine.main()
                st1 = json.loads(stamp.read_text())
                self.assertEqual(st1["uncertain_delivery"]["scope"]["alarms"], ["ALERT_A"])

                # Tick 2: Alert B arrives alongside A; reconcile verifies ONLY A.
                (root / "cloud.json").write_text(json.dumps({"seats": {}, "alerts": ["ALERT_A", "ALERT_B"]}))
                writes.clear()
                with redirect_stdout(StringIO()):
                    routine.main()
                # Initial write BEFORE reconcile must retain uncertain_delivery (crash safety).
                self.assertIn("uncertain_delivery", writes[0])
                m_rec.assert_called_once()
                st2 = json.loads(stamp.read_text())
                # Only A's original scope is applied; ALERT_B stays pending!
                self.assertEqual(st2["alarms"], ["ALERT_A"])
                self.assertNotIn("uncertain_delivery", st2)

                # Tick 3: ALERT_B is now sent cleanly!
                m_steer.return_value = deliv_b
                m_steer.reset_mock()
                with redirect_stdout(StringIO()):
                    routine.main()
                m_steer.assert_called_once()
                self.assertIn("ALERT_B", m_steer.call_args.args[1])
                st3 = json.loads(stamp.read_text())
                self.assertEqual(st3["alarms"], ["ALERT_A", "ALERT_B"])

    def test_watchdog_a_to_b_reconciles_a_without_marking_b_notified(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            orch, gem = Path(tmp) / "orch", Path(tmp) / "gem"
            orch.mkdir(); gem.mkdir()
            now = datetime(2026, 12, 31, 12, 0, 0, tzinfo=timezone.utc)
            fake = FakeCmux(
                screens={"surface:200": "❯ \n"},
                post_send_mode={"surface:200": "unchanged"},
            )
            with mock.patch("cmux_steer.time.sleep", return_value=None):
                # Tick 1: Alert A -> uncertain (stores fp_A).
                snap_a, _, _ = wd.run_watchdog(orch_dir=orch, gemini_dir=gem, cmux_targets=("surface:200",),
                                               now=now, notify_cmux_enabled=True, runner=fake)
                fp_a = snap_a["fingerprint"]
                st1 = json.loads((orch / wd.WATCHDOG_NOTIFIED_NAME).read_text(encoding="utf-8"))
                self.assertEqual(st1["uncertain"]["surface:200"]["fingerprint"], fp_a)
                p_a = st1["uncertain"]["surface:200"]["payload"]

                # Tick 2: Alert B appears (new p0.json stale -> different fp_B) AND A responds.
                (orch / "p0.json").write_text(json.dumps({"updated_at": "2020-01-01T00:00:00Z"}))
                fake.screens["surface:200"] = f"❯ {p_a}\n● Acknowledged [steer-id:{st1['uncertain']['surface:200']['receipt_id']}].\n❯ \n"
                snap_b, _, _ = wd.run_watchdog(orch_dir=orch, gemini_dir=gem, cmux_targets=("surface:200",),
                                               now=now, notify_cmux_enabled=True, runner=fake)
                fp_b = snap_b["fingerprint"]
                self.assertNotEqual(fp_a, fp_b)
                st2 = json.loads((orch / wd.WATCHDOG_NOTIFIED_NAME).read_text(encoding="utf-8"))
                # Only fp_a is recorded as notified — fp_b is NOT marked notified!
                self.assertEqual(st2["targets"]["surface:200"], fp_a)
                self.assertNotEqual(st2["targets"]["surface:200"], fp_b)
                self.assertEqual(len(fake.sends("surface:200")), 1)

    def test_e2e_wrong_receipt_stays_uncertain_and_brief_reconciles_by_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bdir = Path(tmp) / "briefs"
            long_msg = "Release check\n" + ("details " * 40)
            fake = FakeCmux(screens={"surface:200": "❯ \n"})

            def wrong_ack(cmd, **kwargs):
                r = FakeCmux.__call__(fake, cmd, **kwargs)
                if list(cmd)[:2] == ["cmux", "send-key"]:
                    fake.screens["surface:200"] = f"❯ {fake.last_sent['surface:200']}\n● ACK [steer-id:0000000000].\n❯ \n"
                return r

            res = cs.steer(
                "surface:200", long_msg, workspace="workspace:100", expected_role="mairon p1",
                receipt_id="abcdef1234", brief_dir=bdir, runner=wrong_ack, settle_seconds=0,
            )
            self.assertEqual(res.status, "uncertain")
            self.assertEqual(res.receipt_id, "abcdef1234")
            self.assertIn("[steer-id:abcdef1234]", res.payload)
            self.assertTrue(os.path.exists(res.brief_path))

            # Reconcile with matching exact receipt_id promotes to delivered & cleans brief.
            fake.screens["surface:200"] = f"❯ {res.payload}\n● Handled [steer-id:abcdef1234].\n❯ \n"
            rec = cs.reconcile(
                "surface:200", res.payload, workspace="workspace:100", expected_role="mairon p1",
                before_screen=res.before_screen, enter_sent=res.enter_sent,
                brief_path=res.brief_path, receipt_id=res.receipt_id, runner=fake, settle_seconds=0,
            )
            self.assertTrue(rec.delivered)
            self.assertFalse(os.path.exists(res.brief_path))
            self.assertEqual(len(fake.sends()), 1)

if __name__ == "__main__":
    unittest.main()
