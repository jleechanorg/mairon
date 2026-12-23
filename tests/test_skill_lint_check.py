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


if __name__ == "__main__":
    unittest.main()
