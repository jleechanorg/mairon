"""Edge-case tests for scripts/check_loc_guardrails.py (offline, stdlib only)."""
import contextlib
import importlib.util
import io
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_loc_guardrails.py"
spec = importlib.util.spec_from_file_location("check_loc_guardrails_edges", SCRIPT)
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


def init_git_repo(files, symlinks=None):
    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")
    for link_rel, target in (symlinks or {}).items():
        link_path = root / link_rel
        link_path.parent.mkdir(parents=True, exist_ok=True)
        link_path.symlink_to(target)
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
    return tmp, root


class AreaOfEdgeTests(unittest.TestCase):
    def test_extensions_shared_generated_name_stays_in_extensions(self):
        for name in guard.GENERATED_COPIES:
            self.assertEqual(guard.area_of(f"extensions/shared/{name}"), "extensions")

    def test_extensions_top_level_generated_name_stays_in_extensions(self):
        self.assertEqual(guard.area_of("extensions/nudge.js"), "extensions")

    def test_extensions_non_shared_generated_copies_go_to_generated_area(self):
        self.assertEqual(
            guard.area_of("extensions/dot-auto-approve/approval-runtime.js"),
            "extensions-generated",
        )
        self.assertEqual(
            guard.area_of("extensions/muse-auto-approve/payment-hold.js"),
            "extensions-generated",
        )
        self.assertEqual(
            guard.area_of("extensions/dot-auto-approve/popup.js"),
            "extensions",
        )

    def test_top_level_and_special_areas(self):
        self.assertEqual(guard.area_of("scripts/a.py"), "scripts")
        self.assertEqual(guard.area_of("tests/test_a.py"), "tests")
        self.assertEqual(guard.area_of("docs/index.md"), "docs")
        self.assertEqual(guard.area_of(".claude/skills/foo/SKILL.md"), "skills")
        self.assertEqual(guard.area_of("mairon/bus/src/main.rs"), "rust-runtime")
        self.assertEqual(guard.area_of("mairon/runtime"), "mairon-docs-config")
        self.assertEqual(guard.area_of("mairon/Sources"), "mairon-docs-config")
        self.assertEqual(guard.area_of("mairon/Tests/Foo.swift"), "apple-app")
        self.assertEqual(guard.area_of("mairon/UITests/Bar.swift"), "apple-app")
        self.assertEqual(guard.area_of("mairon/Mairon.xcodeproj/project.pbxproj"), "apple-app")
        self.assertEqual(guard.area_of("mairon/Assets.xcassets/Contents.json"), "apple-app")
        self.assertEqual(guard.area_of("mairon/SOUL.md"), "mairon-docs-config")
        self.assertEqual(guard.area_of("launchd/com.mairon.plist"), "launchd-ci-root")
        self.assertEqual(guard.area_of(".github/workflows/ci.yml"), "launchd-ci-root")
        self.assertEqual(guard.area_of("AGENTS.md"), "launchd-ci-root")
        self.assertIsNone(guard.area_of("unmapped/file.txt"))


class MeasureAndMainEdgeTests(unittest.TestCase):
    def test_skips_symlinks_missing_files_binaries_lockfiles_and_nul_header(self):
        tmp, root = init_git_repo(
            {
                "scripts/ok.py": "a = 1\nb = 2\n",
                "scripts/image.PNG": b"line1\nline2\nline3\n",
                "mairon/desktop/package-lock.json": "{\n}\n" * 50,
                "mairon/runtime/Cargo.lock": "pkg\n" * 50,
                "scripts/nul_early.bin": b"abc\x00def\nghi\n",
                "scripts/removed.py": "gone\n",
            },
            symlinks={"scripts/link.py": "ok.py"},
        )
        with tmp:
            (root / "scripts/removed.py").unlink()
            totals, largest, files, problems = guard.measure(root)
            self.assertEqual(problems, [])
            self.assertEqual(totals["scripts"], 2)
            self.assertEqual(files["scripts"], 1)
            self.assertEqual(largest["scripts"], (2, "scripts/ok.py"))
            self.assertEqual(totals["desktop"], 0)
            self.assertEqual(files["desktop"], 0)
            self.assertEqual(largest["desktop"], (0, ""))
            self.assertEqual(totals["rust-runtime"], 0)

    def test_nul_byte_after_8000_bytes_is_still_counted(self):
        payload = (b"x\n" * 4001) + b"\x00\n"
        tmp, root = init_git_repo({"scripts/late_nul.txt": payload})
        with tmp:
            totals, _, files, problems = guard.measure(root)
            self.assertEqual(problems, [])
            self.assertEqual(files["scripts"], 1)
            self.assertEqual(totals["scripts"], 4002)

    def test_agents_md_exact_line_and_byte_caps(self):
        ok_text = ("a" * 10 + "\n") * 200
        tmp, root = init_git_repo({"AGENTS.md": ok_text})
        with tmp:
            _, _, _, problems = guard.measure(root)
            self.assertEqual(problems, [])

        at_byte_cap = ("a" * 23999) + "\n"
        self.assertEqual(len(at_byte_cap.encode("utf-8")), 24000)
        tmp2, root2 = init_git_repo({"AGENTS.md": at_byte_cap})
        with tmp2:
            _, _, _, problems = guard.measure(root2)
            self.assertTrue(any("24000 bytes >= cap 24000" in p for p in problems))

    def test_agents_md_over_200_lines_fails_and_soul_at_200_lines_passes(self):
        tmp, root = init_git_repo(
            {
                "AGENTS.md": "r\n" * 201,
                "mairon/SOUL.md": "s\n" * 200,
            }
        )
        with tmp:
            _, _, _, problems = guard.measure(root)
            self.assertEqual(len(problems), 1)
            self.assertIn("AGENTS.md: 201 lines > cap 200", problems[0])

    def test_tracked_files_with_spaces_and_largest_tracking(self):
        tmp, root = init_git_repo(
            {
                "docs/short note.md": "one\ntwo\n",
                "docs/longer note.md": "1\n2\n3\n4\n5\n",
            }
        )
        with tmp:
            totals, largest, files, problems = guard.measure(root)
            self.assertEqual(problems, [])
            self.assertEqual(totals["docs"], 7)
            self.assertEqual(files["docs"], 2)
            self.assertEqual(largest["docs"], (5, "docs/longer note.md"))

    def test_main_prints_ok_and_over_output(self):
        tmp_ok, root_ok = init_git_repo({"scripts/small.py": "x = 1\n"})
        with tmp_ok:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = guard.main(["--root", str(root_ok)])
            self.assertEqual(rc, 0)
            self.assertIn("LOC guardrail OK", buf.getvalue())
            self.assertNotIn("OVER", buf.getvalue())

        limit = guard.BUDGETS["launchd-ci-root"][1]
        tmp_fail, root_fail = init_git_repo({"README.md": "l\n" * (limit + 1)})
        with tmp_fail:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = guard.main(["--root", str(root_fail)])
            self.assertEqual(rc, 1)
            out = buf.getvalue()
            self.assertIn("OVER", out)
            self.assertIn("LOC guardrail FAILED:", out)


if __name__ == "__main__":
    unittest.main()
