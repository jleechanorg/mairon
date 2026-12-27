"""Edge-case offline unit tests for scripts/check_loc_guardrails.py."""
from contextlib import redirect_stdout
import importlib.util, io, subprocess, tempfile, unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("check_loc_guardrails", ROOT / "scripts" / "check_loc_guardrails.py")
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

def init_repo(files, untracked=None, symlinks=None):
    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    for rel, content in files.items():
        path = root / rel; path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
    for rel, target in (symlinks or {}).items():
        path = root / rel; path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(target)
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
    for rel, content in (untracked or {}).items():
        path = root / rel; path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
    return tmp, root

class AreaOfEdgeTests(unittest.TestCase):
    def test_extensions_generated_and_shared_rules(self):
        for name in ("nudge.js", "approval-runtime.js", "payment-hold.js"):
            self.assertEqual(guard.area_of(f"extensions/ext-a/{name}"), "extensions-generated")
            self.assertEqual(guard.area_of(f"extensions/shared/{name}"), "extensions")
            self.assertEqual(guard.area_of(f"extensions/{name}"), "extensions")
        self.assertEqual(guard.area_of("extensions/ext-a/other.js"), "extensions")

    def test_mairon_subtrees_and_root_areas(self):
        cases = {
            "mairon/bus/src/main.rs": "rust-runtime",
            "mairon/runtime": "mairon-docs-config",
            "mairon/desktop/server.py": "desktop",
            "mairon/Tests/cold_start_relay.py": "apple-app",
            "mairon/UITests/AppUITests.swift": "apple-app",
            "mairon/Mairon.xcodeproj/project.pbxproj": "apple-app",
            "mairon/Assets.xcassets/Contents.json": "apple-app",
            "mairon/release/asc.py": "mairon-docs-config",
            ".claude/skills/foo/SKILL.md": "skills",
            "launchd/com.mairon.plist": "launchd-ci-root",
            ".github/workflows/ci.yml": "launchd-ci-root",
            "README.md": "launchd-ci-root",
            "mystery/file.py": None,
        }
        for path, expected in cases.items():
            self.assertEqual(guard.area_of(path), expected, path)

class MeasureAndCapEdgeTests(unittest.TestCase):
    def test_skips_symlinks_binaries_lockfiles_and_untracked(self):
        tmp, root = init_repo(
            {
                "scripts/ok.py": "a = 1\nb = 2\n",
                "scripts/img.PNG": "not\nreal\nimage\n",
                "docs/package-lock.json": "{\n}\n",
                "mairon/Cargo.lock": "a\nb\n",
                "scripts/nul_early.bin": b"hdr\x00" + b"x\n" * 5,
                "scripts/nul_late.txt": b"a" * 8000 + b"\x00\n",
            },
            untracked={"unknown/untracked.py": "x\n" * 100},
            symlinks={"unknown/link.py": "scripts/ok.py"},
        )
        with tmp:
            totals, largest, files, problems = guard.measure(root)
        self.assertEqual(problems, [])
        self.assertEqual(totals["scripts"], 3)
        self.assertEqual(files["scripts"], 2)
        self.assertEqual(largest["scripts"], (2, "scripts/ok.py"))

    def test_file_cap_boundaries_and_empty_repo(self):
        ok_agents = "x" * (23999 - 199) + "\n" * 199
        at_byte_cap = "x" * (24000 - 199) + "\n" * 199
        tmp, root = init_repo({})
        with tmp, redirect_stdout(io.StringIO()):
            self.assertEqual(guard.main(["--root", str(root)]), 0)
        tmp, root = init_repo({"AGENTS.md": ok_agents, "mairon/SOUL.md": "s\n" * 200})
        with tmp:
            self.assertEqual(guard.measure(root)[3], [])
        tmp, root = init_repo({"AGENTS.md": at_byte_cap})
        with tmp:
            problems = guard.measure(root)[3]
        self.assertTrue(any("24000 bytes >= cap 24000" in p for p in problems))
        tmp, root = init_repo({"AGENTS.md": "x\n" * 201})
        with tmp, redirect_stdout(io.StringIO()) as buf:
            rc = guard.main(["--root", str(root)])
        self.assertEqual(rc, 1)
        self.assertIn("201 lines > cap 200", buf.getvalue())

if __name__ == "__main__":
    unittest.main()
