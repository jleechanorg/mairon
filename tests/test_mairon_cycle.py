import json
import os
import plistlib
import stat
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "mairon_cycle.sh"


def _write_exec(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def _setup_home(home: Path, p0_raw=None, p1_raw=None, *, on_audit=None) -> tuple[Path, Path]:
    orch = home / ".local/state/mairon-orch"
    orch.mkdir(parents=True, exist_ok=True)
    if p0_raw is not None:
        (orch / "p0.json").write_text(p0_raw if isinstance(p0_raw, str) else json.dumps(p0_raw))
    if p1_raw is not None:
        (orch / "p1.json").write_text(p1_raw if isinstance(p1_raw, str) else json.dumps(p1_raw))
    bin_dir = home / "bin"
    claude_log = home / "claude.called"
    _write_exec(
        bin_dir / "claude",
        f"#!/bin/bash\necho called > {claude_log}\necho 'CYCLE_DONE /tmp/r.md https://example.test/c'\n",
    )
    git_log = home / "git.called"
    _write_exec(bin_dir / "git", f"#!/bin/bash\necho \"$@\" >> {git_log}\nexit 0\n")
    _write_exec(bin_dir / "gh", "#!/bin/bash\necho '{\"total_count\":0,\"incomplete_results\":false}'\n")
    (home / ".local/share/mairon-main/.git").mkdir(parents=True, exist_ok=True)
    audit = home / ".claude/skills/mairon-audit/scripts/mairon_audit.py"
    audit.parent.mkdir(parents=True, exist_ok=True)
    audit.write_text(on_audit or "print('ok')\n")
    surf = home / ".claude/skills/mairon-babysit/surfaces.py"
    surf.parent.mkdir(parents=True, exist_ok=True)
    surf.write_text("print('surfaces')\n")
    return claude_log, git_log


class CycleScriptTests(unittest.TestCase):
    def test_syntax(self):
        self.assertEqual(subprocess.run(["bash", "-n", str(SCRIPT)]).returncode, 0)

    def test_rejects_bad_window(self):
        r = subprocess.run(["bash", str(SCRIPT), "7"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)

    def test_expired_time_box_with_utc_offset_skips_the_run(self):
        with tempfile.TemporaryDirectory() as home:
            until = datetime.now(timezone(timedelta(hours=14))) - timedelta(hours=1)
            claude_log, git_log = _setup_home(
                Path(home),
                p0_raw={"autonomy_timebox": {"approved_until": until.isoformat(), "state": "ACTIVE"}},
            )
            r = subprocess.run(["bash", str(SCRIPT), "4"], env={**os.environ, "HOME": home}, timeout=30)
            self.assertEqual(r.returncode, 0)
            self.assertEqual(len(list(Path(home).glob(".local/state/mairon-cycle/4h/*/skipped"))), 1)
            self.assertFalse(claude_log.exists(), "expired timebox must not invoke analyst")
            self.assertFalse(git_log.exists(), "expired timebox must not mutate mairon-main checkout")

    def test_replay_20261226T1010_expired_p0_snapshot_skips_before_checkout_and_analyst(self):
        """bd-th8y: replay 02:10:04 PT launch against 23:58:29 PT expiry (renewal was 02:21:36 PT)."""
        with tempfile.TemporaryDirectory() as home:
            p0_snapshot = {
                "role": "p0-coord",
                "autonomy_timebox": {
                    "source_msg": "1a0d0ee7",
                    "quote": "renew all 12h timebox",
                    "renewed_at": "2026-12-25T19:58:29Z",
                    "approved_until": "2026-12-26T07:58:29Z",
                    "state": "PAUSED_AT_EXPIRY",
                },
            }
            claude_log, git_log = _setup_home(Path(home), p0_raw=p0_snapshot)
            env = {**os.environ, "HOME": home, "MAIRON_CYCLE_NOW": "2026-12-26T10:10:04Z"}
            r = subprocess.run(["bash", str(SCRIPT), "4"], env=env, timeout=30)
            self.assertEqual(r.returncode, 0)
            skipped = list(Path(home).glob(".local/state/mairon-cycle/4h/*/skipped"))
            self.assertEqual(len(skipped), 1)
            self.assertFalse(claude_log.exists())
            self.assertFalse(git_log.exists())

    def test_missing_malformed_and_conflicting_inputs_fail_closed(self):
        future = "2026-12-26T18:21:36Z"
        past = "2026-12-26T07:58:29Z"
        cases = [
            ("missing_p0", None, None),
            ("malformed_json", "{not-json", None),
            ("missing_timebox", {"role": "p0-coord"}, None),
            ("naive_timestamp", {"autonomy_timebox": {"approved_until": "2026-12-26T18:21:36"}}, None),
            ("paused_state_conflict", {"autonomy_timebox": {"approved_until": future, "state": "PAUSED_AT_EXPIRY"}}, None),
            ("p1_expired_conflict", {"autonomy_timebox": {"approved_until": future, "state": "ACTIVE"}}, {"approved_until": past}),
        ]
        for name, p0_raw, p1_raw in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as home:
                claude_log, git_log = _setup_home(Path(home), p0_raw=p0_raw, p1_raw=p1_raw)
                env = {**os.environ, "HOME": home, "MAIRON_CYCLE_NOW": "2026-12-26T10:25:00Z"}
                r = subprocess.run(["bash", str(SCRIPT), "4"], env=env, timeout=30)
                self.assertEqual(r.returncode, 0, name)
                self.assertEqual(len(list(Path(home).glob(".local/state/mairon-cycle/4h/*/skipped"))), 1, name)
                self.assertFalse(claude_log.exists(), f"{name}: must not launch analyst")
                self.assertFalse(git_log.exists(), f"{name}: must not mutate checkout")

    def test_valid_renewal_runs_normally_and_rechecks_before_steering(self):
        with tempfile.TemporaryDirectory() as home:
            p0_valid = {
                "role": "p0-coord",
                "autonomy_timebox": {
                    "source_msg": "live-renewal",
                    "quote": "renew 8h",
                    "renewed_at": "2026-12-26T10:21:36Z",
                    "approved_until": "2026-12-26T18:21:36Z",
                    "state": "ACTIVE",
                },
            }
            claude_log, _ = _setup_home(Path(home), p0_raw=p0_valid)
            env = {**os.environ, "HOME": home, "MAIRON_CYCLE_NOW": "2026-12-26T10:25:00Z"}
            r = subprocess.run(["bash", str(SCRIPT), "4"], env=env, timeout=30)
            self.assertEqual(r.returncode, 0)
            self.assertEqual(len(list(Path(home).glob(".local/state/mairon-cycle/4h/*/skipped"))), 0)
            self.assertEqual(len(list(Path(home).glob(".local/state/mairon-cycle/4h/*/completed"))), 1)
            self.assertTrue(claude_log.exists(), "valid renewal must invoke analyst")

        # Gate 2: valid at launch, revoked/expired during audit collection -> skips before steering/analyst.
        with tempfile.TemporaryDirectory() as home:
            p0_valid = {
                "autonomy_timebox": {
                    "approved_until": "2026-12-26T18:21:36Z",
                    "state": "ACTIVE",
                }
            }
            expire_during_audit = (
                "import json, os\n"
                "p = os.path.expanduser('~/.local/state/mairon-orch/p0.json')\n"
                "json.dump({'autonomy_timebox': {'approved_until': '2026-12-26T07:58:29Z', 'state': 'PAUSED_AT_EXPIRY'}}, open(p, 'w'))\n"
            )
            claude_log, _ = _setup_home(Path(home), p0_raw=p0_valid, on_audit=expire_during_audit)
            env = {**os.environ, "HOME": home, "MAIRON_CYCLE_NOW": "2026-12-26T10:25:00Z"}
            r = subprocess.run(["bash", str(SCRIPT), "4"], env=env, timeout=30)
            self.assertEqual(r.returncode, 0)
            self.assertEqual(len(list(Path(home).glob(".local/state/mairon-cycle/4h/*/skipped"))), 1)
            self.assertFalse(claude_log.exists(), "pre-steering gate must block analyst if expired mid-run")

    def test_disk_fallback_uses_platform_volume_and_marks_unavailable_unverified(self):
        data_mount = "/System/Volumes/Data"
        for platform, outcome, target, expected_pct in (
            ("Darwin", "ok", data_mount, "95%"),
            ("Darwin", "missing", data_mount, None),
            ("Darwin", "wrong_mount", data_mount, None),
            ("Linux", "ok", "/", "29%"),
        ):
            with self.subTest(platform=platform, outcome=outcome), tempfile.TemporaryDirectory() as home:
                home = Path(home)
                p0 = {"autonomy_timebox": {"approved_until": "2026-12-26T18:21:36Z", "state": "ACTIVE"}}
                _setup_home(home, p0_raw=p0)
                # A copied script has no adjacent forecast collector; the fixture repo has none either.
                script = home / "cycle.sh"
                script.write_text(SCRIPT.read_text())
                _write_exec(home / "bin/uname", f"#!/bin/bash\necho {platform}\n")
                _write_exec(home / "bin/df", f"""#!/bin/bash
printf '%s\\n' "$*" > "$HOME/df.args"
if [ "${{*: -1}}" = "{data_mount}" ]; then
  if [ "{outcome}" = "missing" ]; then exit 1; fi
  if [ "{outcome}" != "wrong_mount" ]; then
    echo 'Filesystem 1024-blocks Used Available Capacity Mounted on'
    echo '/dev/data 1000 950 50 95% {data_mount}'
    exit 0
  fi
fi
echo 'Filesystem 1024-blocks Used Available Capacity Mounted on'
echo '/dev/root 1000 290 710 29% /'
""")
                env = {**os.environ, "HOME": str(home), "MAIRON_CYCLE_NOW": "2026-12-26T10:25:00Z"}
                r = subprocess.run(["bash", str(script), "4"], env=env, timeout=30)
                self.assertEqual(r.returncode, 0)
                run = next(p for p in home.glob(".local/state/mairon-cycle/4h/*") if p.is_dir())
                self.assertEqual((home / "df.args").read_text().strip().split()[-1], target)
                disk = (run / "disk.txt").read_text()
                stages = json.loads((run / "stages.json").read_text())
                if expected_pct is None:
                    self.assertIn("UNVERIFIED", disk)
                    self.assertNotIn("29%", disk)
                    self.assertEqual(stages["stages"]["collection"]["status"], "partial")
                else:
                    self.assertIn(expected_pct, disk)
                    self.assertEqual(stages["stages"]["collection"]["status"], "ok")

    def test_plists_valid(self):
        for h in (4, 12):
            with open(SCRIPT.parent.parent / "launchd" / f"org.mairon.cycle-{h}h.plist", "rb") as f:
                self.assertEqual(plistlib.load(f)["ProgramArguments"][-1], str(h))

    def test_quota_failure_records_stages_without_replay_or_provider_switch(self):
        quota_msg = "You've hit your weekly limit · resets Dec 28 at 7pm (America/Los_Angeles)"
        with tempfile.TemporaryDirectory() as home:
            p0 = {"autonomy_timebox": {"approved_until": "2026-12-26T18:21:36Z", "state": "ACTIVE"}}
            _, _ = _setup_home(Path(home), p0_raw=p0)
            calls = Path(home) / "claude.calls"
            _write_exec(Path(home) / "bin/claude", f"#!/bin/bash\necho invoked >> {calls}\necho \"{quota_msg}\"\nexit 1\n")
            surf_args = Path(home) / "surf.args"
            (Path(home) / ".claude/skills/mairon-babysit/surfaces.py").write_text(f"import sys; open({str(surf_args)!r}, 'w').write(' '.join(sys.argv[1:]))\nprint('surfaces')\n")
            env = {**os.environ, "HOME": home, "MAIRON_CYCLE_NOW": "2026-12-26T10:25:00Z"}
            r = subprocess.run(["bash", str(SCRIPT), "4"], env=env, capture_output=True, text=True, timeout=30)
            self.assertNotEqual(r.returncode, 0)
            run_dir = next(p for p in Path(home).glob(".local/state/mairon-cycle/4h/*") if p.is_dir())
            stages = json.loads((run_dir / "stages.json").read_text())
            self.assertEqual(stages, json.loads((run_dir.parent / "latest_stages.json").read_text()))
            self.assertEqual((stages["stages"]["collection"]["status"], stages["stages"]["analysis"]["status"], stages["stages"]["analysis"]["reset_at"]), ("ok", "quota_exhausted", "2026-12-29T03:00:00Z"))
            self.assertEqual((stages["stages"]["publication"]["status"], stages["stages"]["delivery"]["status"]), ("skipped", "skipped"))
            self.assertEqual((stages["steering_replayed"], stages["provider_switched"], len(calls.read_text().splitlines())), (False, False, 1))
            self.assertIn("--all", surf_args.read_text(), "cycle must capture all surfaces")
            self.assertTrue((run_dir / "inputs-extra.json").is_file() or (run_dir / "disk.txt").is_file())

    def test_backfill_mode_omits_steering_and_distinguishes_publication_delivery(self):
        with tempfile.TemporaryDirectory() as home:
            p0 = {"autonomy_timebox": {"approved_until": "2026-12-26T18:21:36Z", "state": "ACTIVE"}}
            _setup_home(Path(home), p0_raw=p0)
            prompt_log = Path(home) / "prompt.txt"
            report = Path(home) / "report.md"
            report.write_text("# report\n")
            _write_exec(Path(home) / "bin/claude", f"#!/bin/bash\nprintf '%s' \"$*\" > {prompt_log}\necho 'Note: previous weekly limit cleared'\necho 'CYCLE_DONE {report} https://example.test/c'\n")
            env = {**os.environ, "HOME": home, "MAIRON_CYCLE_NOW": "2026-12-26T10:25:00Z", "MAIRON_CYCLE_MODE": "backfill"}
            r = subprocess.run(["bash", str(SCRIPT), "4"], env=env, timeout=30)
            self.assertEqual(r.returncode, 0)
            self.assertNotIn("POLL AND STEER", prompt_log.read_text())
            stages = json.loads(next(Path(home).glob(".local/state/mairon-cycle/4h/*/stages.json")).read_text())
            self.assertEqual((stages["stages"]["analysis"]["status"], stages["stages"]["publication"]["status"], stages["stages"]["delivery"]["status"]), ("ok", "ok", "unverified"))


if __name__ == "__main__":
    unittest.main()
