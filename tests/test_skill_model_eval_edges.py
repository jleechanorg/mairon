"""Offline edge-case unit tests for scripts/skill_model_eval.py."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "skill_model_eval.py"
sys.path.insert(0, str(SCRIPT.parent))
import skill_model_eval as evaluator  # noqa: E402

MODELS = {
    "google": "fixture-gemini-v1",
    "anthropic": "fixture-claude-v2",
    "openai": "fixture-gpt-v3",
}
PINS = [f"{p}={m}" for p, m in MODELS.items()]


def _write_skill_tree(root: Path, extra_frontmatter: str = "") -> None:
    for i, name in enumerate(evaluator.SKILLS):
        path = root / name / "SKILL.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        content = (
            f"---\nname: {name}\n{extra_frontmatter}"
            f"description: fixture {i}\n---\n# Fixture body {i}\n"
        )
        path.write_text(content, encoding="utf-8")


class ParseModelsEdgeTests(unittest.TestCase):
    def test_missing_separator_and_empty_model_rejected(self):
        for bad in (
            ["google-no-eq", "anthropic=a", "openai=o"],
            ["google=", "anthropic=a", "openai=o"],
            ["=fixture", "anthropic=a", "openai=o"],
        ):
            with self.subTest(pins=bad):
                with self.assertRaises(evaluator.Invalid):
                    evaluator.parse_models(bad)


class ReadSkillEdgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)

    def _write(self, name: str, data: bytes) -> Path:
        path = self.base / name
        path.write_bytes(data)
        return path

    def test_hardlinked_skill_file_rejected(self):
        path = self._write("SKILL.md", b"---\nname: x\n---\n# body\n")
        link = self.base / "hardlink.md"
        os.link(path, link)
        with self.assertRaises(evaluator.Invalid):
            evaluator.read_skill(path)

    def test_missing_and_unclosed_frontmatter_and_invalid_utf8(self):
        cases = (
            b"",
            b"# no frontmatter\n",
            b"---\nname: x\n# never closed\n",
            b"---\nname: \xff\xfe\n---\n# body\n",
        )
        for i, data in enumerate(cases):
            with self.subTest(case=i):
                path = self._write(f"bad_{i}.md", data)
                with self.assertRaises(evaluator.Invalid):
                    evaluator.read_skill(path)

    def test_quoted_and_spaced_model_last_eval_keys_rejected(self):
        for line in (
            b"'model_last_eval': {google: v1}\n",
            b'"model_last_eval": {google: v1}\n',
            b"model_last_eval : {google: v1}\n",
        ):
            with self.subTest(line=line):
                path = self._write("SKILL.md", b"---\nname: x\n" + line + b"---\n# body\n")
                with self.assertRaises(evaluator.Invalid):
                    evaluator.read_skill(path)

    def test_comment_inside_model_last_eval_block_rejected(self):
        data = (
            b"---\nname: x\nmodel_last_eval:\n"
            b"  # inline comment\n  google: v1\n---\n# body\n"
        )
        path = self._write("SKILL.md", data)
        with self.assertRaises(evaluator.Invalid):
            evaluator.read_skill(path)

    def test_invalid_max_lines_values_rejected(self):
        for bad in (b"0", b"-5", b"abc", b"\n  nested: 10"):
            with self.subTest(max_lines=bad):
                data = b"---\nname: x\nmax_lines: " + bad + b"\n---\n# body\n"
                path = self._write("SKILL.md", data)
                with self.assertRaises(evaluator.Invalid):
                    evaluator.read_skill(path)

    def test_preserves_custom_file_mode(self):
        path = self._write("SKILL.md", b"---\nname: x\n---\n# body\n")
        os.chmod(path, 0o640)
        _, _, _, _, mode, _ = evaluator.read_skill(path)
        self.assertEqual(mode, stat.S_IMODE(0o640))


class LoadSkillsEdgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)

    def test_root_symlink_and_non_directory_rejected(self):
        real = self.base / "real_skills"
        _write_skill_tree(real)
        link = self.base / "link_skills"
        link.symlink_to(real)
        with self.assertRaises(evaluator.Invalid):
            evaluator.load_skills(link)

        regular = self.base / "not_a_dir"
        regular.write_text("file", encoding="utf-8")
        with self.assertRaises(evaluator.Invalid):
            evaluator.load_skills(regular)

    def test_skill_subdirectory_symlink_rejected(self):
        root = self.base / "skills"
        _write_skill_tree(root)
        target = self.base / "moved_skill"
        (root / evaluator.SKILLS[0]).rename(target)
        (root / evaluator.SKILLS[0]).symlink_to(target)
        with self.assertRaises(evaluator.Invalid):
            evaluator.load_skills(root)


class VerifyEdgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "skills"
        _write_skill_tree(self.root)
        self.skills = evaluator.load_skills(self.root)
        self.expected = evaluator.plan(self.skills, MODELS)
        self.packet = Path(self.tmp.name) / "receipts.json"

    def _valid_packet(self, day: str = "2000-01-01") -> dict:
        return {
            "schema": self.expected["schema"],
            "cells": [
                {**cell, "evaluated_on": day, "status": "pass"}
                for cell in self.expected["cells"]
            ],
        }

    def test_receipt_at_64k_boundary_succeeds_and_over_64k_fails(self):
        payload = json.dumps(self._valid_packet()).encode("utf-8")
        self.assertLess(len(payload), 65536)
        exact = payload + b" " * (65536 - len(payload))
        self.packet.write_bytes(exact)
        evaluator.verify(self.expected, self.packet)

        self.packet.write_bytes(exact + b" ")
        with self.assertRaises(evaluator.Invalid):
            evaluator.verify(self.expected, self.packet)

    def test_top_level_and_cell_type_errors_rejected(self):
        good = self._valid_packet()
        bad_cells_type = deepcopy(good)
        bad_cells_type["cells"] = {}
        extra_top = deepcopy(good)
        extra_top["extra"] = 1
        non_dict_cell = deepcopy(good)
        non_dict_cell["cells"][0] = "not-a-dict"
        missing_field = deepcopy(good)
        del missing_field["cells"][0]["status"]
        for payload in ([], bad_cells_type, extra_top, non_dict_cell, missing_field):
            with self.subTest(payload_type=type(payload).__name__):
                self.packet.write_text(json.dumps(payload), encoding="utf-8")
                with self.assertRaises(evaluator.Invalid):
                    evaluator.verify(self.expected, self.packet)

    def test_duplicate_top_level_json_key_rejected(self):
        good = json.dumps(self._valid_packet())
        dup = good.replace('"schema":', '"schema": "other", "schema":', 1)
        self.packet.write_text(dup, encoding="utf-8")
        with self.assertRaises(evaluator.Invalid):
            evaluator.verify(self.expected, self.packet)

    def test_today_utc_accepted_and_tomorrow_utc_rejected(self):
        today = datetime.now(timezone.utc).date()
        self.packet.write_text(json.dumps(self._valid_packet(today.isoformat())), encoding="utf-8")
        evaluator.verify(self.expected, self.packet)

        tomorrow = (today + timedelta(days=1)).isoformat()
        self.packet.write_text(json.dumps(self._valid_packet(tomorrow)), encoding="utf-8")
        with self.assertRaises(evaluator.Invalid):
            evaluator.verify(self.expected, self.packet)


class ApplyAndStageEdgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "skills"
        _write_skill_tree(self.root)

    def test_stage_cleans_temp_file_on_write_error(self):
        target = self.root / evaluator.SKILLS[0] / "SKILL.md"
        with patch.object(evaluator.os, "fsync", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                evaluator.stage(target, b"content", 0o644)
        self.assertEqual(list(target.parent.glob(".skill-model-eval-*")), [])

    def test_apply_rejects_lint_failure_without_modifying_files(self):
        snapshots = evaluator.load_skills(self.root)
        before = {n: (self.root / n / "SKILL.md").read_bytes() for n in evaluator.SKILLS}
        with patch.object(evaluator, "lint", return_value=(["synthetic lint error"], [])):
            with self.assertRaises(evaluator.Invalid):
                evaluator.apply(self.root, snapshots, MODELS)
        after = {n: (self.root / n / "SKILL.md").read_bytes() for n in evaluator.SKILLS}
        self.assertEqual(after, before)
        self.assertEqual(list(self.root.glob("*/.skill-model-eval-*")), [])

    def test_apply_detects_change_between_snapshot_and_replace(self):
        snapshots = evaluator.load_skills(self.root)
        path = self.root / evaluator.SKILLS[0] / "SKILL.md"
        mutated = path.read_bytes() + b"\nconcurrent edit\n"
        path.write_bytes(mutated)
        with self.assertRaises(evaluator.Invalid):
            evaluator.apply(self.root, snapshots, MODELS)
        self.assertEqual(path.read_bytes(), mutated)
        self.assertEqual(list(self.root.glob("*/.skill-model-eval-*")), [])

    def test_apply_preserves_backup_if_concurrent_edit_happens_before_rollback(self):
        snapshots = evaluator.load_skills(self.root)
        real_replace = os.replace
        first_path = self.root / evaluator.SKILLS[0] / "SKILL.md"
        concurrent = b"---\nname: " + evaluator.SKILLS[0].encode() + b"\n---\n# external\n"
        calls = 0

        def fail_second_and_race(src, dest):
            nonlocal calls
            calls += 1
            if calls == 2:
                first_path.write_bytes(concurrent)
                raise OSError("synthetic second replace error")
            return real_replace(src, dest)

        stderr = io.StringIO()
        with patch.object(evaluator.os, "replace", side_effect=fail_second_and_race), \
                patch.object(sys, "stderr", stderr):
            with self.assertRaises(OSError):
                evaluator.apply(self.root, snapshots, MODELS)
        self.assertEqual(first_path.read_bytes(), concurrent)
        self.assertIn("rollback incomplete", stderr.getvalue())
        self.assertTrue(list(first_path.parent.glob(".skill-model-eval-*")))


class MainEdgeTests(unittest.TestCase):
    def test_mutually_exclusive_modes_fail(self):
        stderr = io.StringIO()
        with patch.object(sys, "stderr", stderr):
            with self.assertRaises(SystemExit) as ctx:
                evaluator.main(["--plan", "--verify"])
        self.assertEqual(ctx.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
