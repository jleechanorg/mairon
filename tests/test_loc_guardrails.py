"""Tests for scripts/check_loc_guardrails.py (per-area max-LOC guardrails)."""
import importlib.util
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_loc_guardrails.py"
spec = importlib.util.spec_from_file_location("check_loc_guardrails", SCRIPT)
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


def make_repo(files):
    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
    return tmp, root


class LocGuardrailTests(unittest.TestCase):
    def test_current_repo_is_within_every_budget(self):
        self.assertEqual(guard.main(["--root", str(ROOT)]), 0)

    def test_agents_md_table_matches_budgets(self):
        text = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        rows = dict()
        for m in re.finditer(r"^\| \x60([a-z-]+)\x60 \| [^|]+ \| ([0-9,]+) \| ([0-9,]+) \|$", text, re.M):
            rows[m.group(1)] = (int(m.group(2).replace(",", "")), int(m.group(3).replace(",", "")))
        self.assertEqual(rows, guard.BUDGETS)

    def test_area_over_budget_fails(self):
        limit = guard.BUDGETS["scripts"][0]
        tmp, root = make_repo({"scripts/big.py": "x = 1\n" * (limit + 1)})
        with tmp:
            self.assertEqual(guard.main(["--root", str(root)]), 1)

    def test_single_file_over_budget_fails(self):
        limit = guard.BUDGETS["docs"][1]
        tmp, root = make_repo({"docs/big.md": "line\n" * (limit + 1)})
        with tmp:
            self.assertEqual(guard.main(["--root", str(root)]), 1)

    def test_soul_over_200_lines_fails(self):
        tmp, root = make_repo({"mairon/SOUL.md": "rule\n" * 201})
        with tmp:
            self.assertEqual(guard.main(["--root", str(root)]), 1)

    def test_file_outside_every_area_fails(self):
        tmp, root = make_repo({"newarea/thing.py": "x = 1\n"})
        with tmp:
            self.assertEqual(guard.main(["--root", str(root)]), 1)

    def test_generated_copies_are_counted_separately(self):
        self.assertEqual(guard.area_of("extensions/dot-auto-approve/nudge.js"), "extensions-generated")
        self.assertEqual(guard.area_of("extensions/shared/nudge-mode.js"), "extensions")
        self.assertEqual(guard.area_of("mairon/runtime/src/lib.rs"), "rust-runtime")
        self.assertEqual(guard.area_of("mairon/desktop/src/Chat.tsx"), "desktop")
        self.assertEqual(guard.area_of("mairon/Sources/Mairon/LaneThreads.swift"), "apple-app")

    def test_bare_mairon_path_does_not_raise_index_error(self):
        self.assertEqual(guard.area_of("mairon"), "mairon-docs-config")
        self.assertEqual(guard.area_of("mairon/desktop"), "desktop")


if __name__ == "__main__":
    unittest.main()
