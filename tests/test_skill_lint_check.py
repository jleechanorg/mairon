import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "skill_lint_check.py"
MODELS = "model_last_eval:\n  google: gemini-3\n  anthropic: claude-5\n  openai: gpt-5\n"


class SkillLintTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "SKILL.md"

    def check(self, meta="", body="# Skill\n", flags=(), create=True):
        if create:
            self.path.write_text("---\nname: demo\n" + meta + "---\n" + body, encoding="utf-8")
        return subprocess.run([sys.executable, str(SCRIPT), *flags, str(self.path)],
                              capture_output=True, text=True, check=False)

    def test_valid(self):
        result = self.check(MODELS, flags=("--strict-metadata",))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("WARN", result.stderr)

    def test_over_300_lines_fails(self):
        result = self.check(MODELS, body="# Skill\n" * 301)
        self.assertEqual(result.returncode, 1)
        self.assertIn("exceeds max_lines=300", result.stderr)

    def test_bad_model_last_eval_fails_even_in_warn_mode(self):
        result = self.check("model_last_eval:\n  other: v1\n")
        self.assertEqual(result.returncode, 1)
        self.assertIn("invalid model_last_eval", result.stderr)

    def test_present_metadata_requires_same_pins_as_evaluator(self):
        for pin in ("latest", "models/default", "model@auto", "sk-synthetic-pin"):
            for flags in ((), ("--strict-metadata",)):
                with self.subTest(pin=pin, flags=flags):
                    result = self.check(MODELS.replace("gemini-3", pin), flags=flags)
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertIn("invalid model_last_eval", result.stderr)
                    self.assertNotIn(pin, result.stdout + result.stderr)

    def test_warn_mode_passes_missing_metadata(self):
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("WARN", result.stderr)

    def test_strict_metadata_fails_missing_metadata(self):
        result = self.check(flags=("--strict-metadata",))
        self.assertEqual(result.returncode, 1)
        self.assertIn("model_last_eval missing", result.stderr)

    def test_extract_to_and_max_lines_pass(self):
        result = self.check(MODELS + "max_lines: 400\nextract_to: reference.md\n",
                            body="# Skill\n" * 301)
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.check(MODELS + "extract_to: reference.md\n")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_invalid_path_exit_two(self):
        result = self.check(create=False)
        self.assertEqual(result.returncode, 2)
        self.assertIn("ERROR", result.stderr)


    def skill(self, name, meta="", body="# Skill\n"):
        path = Path(self.tmp.name) / "skills" / name / "SKILL.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("---\nname: demo\n" + meta + "---\n" + body, encoding="utf-8")
        return path

    def test_directory_warn_mode_exact_ci_invocation(self):
        self.skill("first")
        self.skill("second", MODELS)
        root = Path(self.tmp.name) / "skills"
        result = subprocess.run([sys.executable, str(SCRIPT), str(root), "--max-lines", "300"],
                                capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Checked 2 skill file(s)", result.stdout)
        self.assertEqual(result.stdout.count("PASS "), 2)
        self.assertEqual(result.stderr.count("WARN "), 1)

    def test_directory_budget_and_frontmatter_precedence(self):
        self.skill("at_cap", body="# Skill\n" * 7)
        self.skill("over_cap", body="# Skill\n" * 8)
        self.skill("override", "max_lines: 20\nextract_to: reference.md\n", body="# Skill\n" * 8)
        root = Path(self.tmp.name) / "skills"
        result = subprocess.run([sys.executable, str(SCRIPT), str(root), "--max-lines", "10"],
                                capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("Checked 3 skill file(s)", result.stdout)
        self.assertEqual(result.stdout.count("PASS "), 2)
        self.assertIn("11 lines exceeds max_lines=10", result.stderr)
        self.assertEqual(result.stderr.count("FAIL "), 1)

    def test_invalid_cli_max_lines_exit_two(self):
        for value in ("0", "-1", "bad"):
            with self.subTest(value=value):
                result = self.check(flags=("--max-lines", value))
                self.assertEqual(result.returncode, 2)

    def test_empty_directory_exit_two(self):
        result = subprocess.run([sys.executable, str(SCRIPT), self.tmp.name, "--max-lines", "300"],
                                capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 2)
        self.assertIn("no SKILL.md files found", result.stderr)

    def test_mixed_directory_missing_path_exit_two(self):
        self.skill("over", body="# Skill\n" * 301)
        root = Path(self.tmp.name) / "skills"
        result = subprocess.run([sys.executable, str(SCRIPT), str(root), str(self.path)],
                                capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 2)
        self.assertIn("FAIL ", result.stderr)
        self.assertIn("ERROR ", result.stderr)

    def test_unterminated_frontmatter_fails(self):
        self.path.write_text("---\nname: demo\n# no closing fence\n", encoding="utf-8")
        result = subprocess.run([sys.executable, str(SCRIPT), str(self.path)],
                                capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn("unterminated frontmatter", result.stderr)

    def test_duplicate_frontmatter_field_fails(self):
        for meta, field in (
            ("max_lines: 10\nmax_lines: 20\n", "max_lines"),
            ("extract_to: a.md\nextract_to: b.md\n", "extract_to"),
            (MODELS + MODELS, "model_last_eval"),
        ):
            with self.subTest(field=field):
                result = self.check(meta)
                self.assertEqual(result.returncode, 1)
                self.assertIn(f"duplicate {field}", result.stderr)

    def test_invalid_frontmatter_max_lines_fails(self):
        for meta in (
            "max_lines: 0\n",
            "max_lines: -5\n",
            "max_lines: abc\n",
            "max_lines:\n  nested: 10\n",
        ):
            with self.subTest(meta=meta.strip()):
                result = self.check(meta)
                self.assertEqual(result.returncode, 1)
                self.assertIn("max_lines must be a positive integer", result.stderr)

    def test_invalid_extract_to_fails(self):
        for meta in (
            "extract_to: /abs.md\n",
            "extract_to: ../ref.md\n",
            "extract_to: .\n",
            "extract_to: \n",
            "extract_to:\n  nested: ref.md\n",
        ):
            with self.subTest(meta=meta.strip()):
                result = self.check(meta)
                self.assertEqual(result.returncode, 1)
                self.assertIn("extract_to must name a relative sibling reference", result.stderr)

    def test_overflow_includes_extract_to_hint(self):
        result = self.check(MODELS + "max_lines: 5\nextract_to: reference.md\n",
                            body="# Skill\n" * 6)
        self.assertEqual(result.returncode, 1)
        self.assertIn("; extract overflow to reference.md", result.stderr)

    def test_inline_map_and_quoted_comment_scalars_pass(self):
        meta = (
            "max_lines: 20 # trailing comment\n"
            "extract_to: \"reference.md\"\n"
            "model_last_eval: {google: 'gemini-3', anthropic: \"claude-5\", openai: gpt-5}\n"
        )
        result = self.check(meta, flags=("--strict-metadata",))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("WARN", result.stderr)

    def test_scalar_and_duplicate_provider_model_last_eval_fail(self):
        result = self.check("model_last_eval: gemini-3\n")
        self.assertEqual(result.returncode, 1)
        self.assertIn("model_last_eval must be a provider-to-version map", result.stderr)
        result = self.check("model_last_eval: {google: gemini-3, google: gemini-4}\n")
        self.assertEqual(result.returncode, 1)
        self.assertIn("invalid model_last_eval entry", result.stderr)

    def test_no_frontmatter_warns_or_fails_strict(self):
        self.path.write_text("# Plain skill\n", encoding="utf-8")
        warn_res = subprocess.run([sys.executable, str(SCRIPT), str(self.path)],
                                  capture_output=True, text=True, check=False)
        self.assertEqual(warn_res.returncode, 0, warn_res.stderr)
        self.assertIn("WARN", warn_res.stderr)
        strict_res = subprocess.run([sys.executable, str(SCRIPT), "--strict-metadata", str(self.path)],
                                    capture_output=True, text=True, check=False)
        self.assertEqual(strict_res.returncode, 1)
        self.assertIn("model_last_eval missing", strict_res.stderr)

    def test_non_utf8_file_exit_two(self):
        self.path.write_bytes(b"\xff\xfeinvalid")
        result = subprocess.run([sys.executable, str(SCRIPT), str(self.path)],
                                capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 2)
        self.assertIn("ERROR", result.stderr)


if __name__ == "__main__":
    unittest.main()
