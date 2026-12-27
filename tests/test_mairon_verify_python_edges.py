"""Edge-case offline unit tests for scripts/mairon_verify_python.py."""

import contextlib
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts import mairon_verify_python as mvp

REAL_CHECK_OUTPUT = subprocess.check_output


class HelperEdgeTests(unittest.TestCase):
    def test_sha_known_digests(self):
        self.assertEqual(
            mvp.sha(b""),
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        )
        self.assertEqual(
            mvp.sha(b"mairon"),
            "96e639e5c596ca263e9a5dc4ba7b7522376613eebd686751c13116c12dd952cb",
        )

    def test_occurrences_handles_empty_missing_and_overlapping(self):
        self.assertEqual(mvp.occurrences(b"abc", b""), 0)
        self.assertEqual(mvp.occurrences(b"", b"a"), 0)
        self.assertEqual(mvp.occurrences(b"abc", b"z"), 0)
        self.assertEqual(mvp.occurrences(b"abcabc", b"abc"), 2)
        self.assertEqual(mvp.occurrences(b"aaaa", b"aa"), 3)


class RunTestsEdgeTests(unittest.TestCase):
    def test_nonzero_exit_raises_runtime_error_with_stderr(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            test = root / "test_bad.py"
            test.write_text("import unittest\nraise RuntimeError('boom-stderr')\n")
            with self.assertRaisesRegex(RuntimeError, r"(?s)test runner error.*boom-stderr"):
                mvp.run_tests(root, test, "test_x", root / "private")

    def test_malformed_runner_json_raises_runtime_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            private_root = root / "private"
            fake_completed = SimpleNamespace(returncode=0, stderr=b"")

            with patch("subprocess.run", return_value=fake_completed):
                with self.assertRaisesRegex(RuntimeError, "unavailable"):
                    mvp.run_tests(root, root / "t.py", "", private_root)

            for bad_payload, expected_msg in (
                ("{not-json", "unavailable"),
                (json.dumps({"ids": []}), "malformed"),
                (
                    json.dumps(
                        {
                            "ids": "not-a-list",
                            "subtests": [],
                            "failures": [],
                            "errors": [],
                            "skipped": [],
                            "expected_failures": [],
                        }
                    ),
                    "malformed",
                ),
                (
                    json.dumps(
                        {
                            "ids": [123],
                            "subtests": [],
                            "failures": [],
                            "errors": [],
                            "skipped": [],
                            "expected_failures": [],
                        }
                    ),
                    "malformed",
                ),
            ):
                with self.subTest(payload=bad_payload):
                    pdir = root / f"p-{abs(hash(bad_payload))}"
                    pdir.mkdir()
                    (pdir / "runner-result.json").write_text(bad_payload)
                    with patch("subprocess.run", return_value=fake_completed):
                        with self.assertRaisesRegex(RuntimeError, expected_msg):
                            mvp.run_tests(root, root / "t.py", "", pdir)


class ArchiveTreeEdgeTests(unittest.TestCase):
    def test_rejects_submodule_entry(self):
        fake_ls = b"160000 commit " + (b"a" * 40) + b"\tsubmod\x00"
        with tempfile.TemporaryFile() as archive:
            with patch("subprocess.check_output", return_value=fake_ls):
                with self.assertRaisesRegex(ValueError, "without submodules"):
                    mvp.archive_tree("a" * 40, archive)

    def test_preserves_symlink_entries_in_tar(self):
        import tarfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
            git = lambda *a: REAL_CHECK_OUTPUT(["git", *a], cwd=root, env=env)
            git("init", "-q")
            (root / "target.txt").write_text("hello")
            os.symlink("target.txt", root / "link.txt")
            git("add", "target.txt", "link.txt")
            git(
                "-c",
                "user.name=t",
                "-c",
                "user.email=t@example.invalid",
                "commit",
                "-qm",
                "init",
                "--no-gpg-sign",
            )
            rev = git("rev-parse", "HEAD").decode().strip()
            with tempfile.TemporaryFile() as archive, contextlib.chdir(root):
                mvp.archive_tree(rev, archive)
                archive.seek(0)
                with tarfile.open(fileobj=archive) as tf:
                    members = {m.name: m for m in tf.getmembers()}
                    self.assertIn("link.txt", members)
                    self.assertTrue(members["link.txt"].issym())
                    self.assertEqual(members["link.txt"].linkname, "target.txt")
                    self.assertIn("target.txt", members)


class VerifyValidationEdgeTests(unittest.TestCase):
    def make_repo(self, source="value = 0\n", candidate="value = 1\n"):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        target = root / "subject.py"
        target.write_text(source)
        tests = root / "tests" / "test_subject.py"
        tests.parent.mkdir()
        tests.write_text(
            "import unittest, subject\n"
            "class T(unittest.TestCase):\n"
            "    def test_value(self):\n"
            "        self.assertEqual(subject.value, 1)\n"
        )
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}

        def git(*args):
            return REAL_CHECK_OUTPUT(["git", *args], cwd=root, env=env)

        git("init", "-q")
        git("add", "subject.py", "tests/test_subject.py")
        git(
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.invalid",
            "commit",
            "-qm",
            "baseline",
            "--no-gpg-sign",
        )
        cand_file = root / "candidate.py"
        cand_file.write_bytes(
            candidate if isinstance(candidate, bytes) else candidate.encode("utf-8")
        )
        args = SimpleNamespace(
            mairon="queue-cli",
            state="state",
            id="job-1",
            target="subject.py",
            test_file="tests/test_subject.py",
            case="test_value",
            regression=tests,
            candidate=cand_file,
            approved_sha256=mvp.sha(cand_file.read_bytes()),
            revision=git("rev-parse", "HEAD").decode().strip(),
        )
        return root, target, tests, cand_file, args

    @staticmethod
    def mock_queue(args, job, calls):
        def respond(command, **kwargs):
            if command[0] != args.mairon:
                return REAL_CHECK_OUTPUT(command, **kwargs)
            request = json.loads(kwargs["input"])
            calls.append(request)
            if request["op"] == "list":
                return json.dumps({"jobs": [job]})
            return json.dumps({"job": {"verification": request["verification"]}})

        return respond

    @staticmethod
    def base_job(source="value = 0\n", candidate="value = 1\n"):
        return {
            "id": "job-1",
            "kind": "agent",
            "status": "complete",
            "proposal": True,
            "grant": {"remaining": 0, "local_patch": {"source": source}},
            "evidence": [
                {
                    "sha256": "b" * 64,
                    "value": {"output": mvp.OUTPUT_PREFIX + candidate},
                }
            ],
        }

    def test_rejects_already_verified_job(self):
        root, _, _, _, args = self.make_repo()
        job = self.base_job()
        job["verification"] = {"outcome": "verified"}
        calls = []
        with (
            contextlib.chdir(root),
            patch("subprocess.check_output", side_effect=self.mock_queue(args, job, calls)),
            self.assertRaisesRegex(ValueError, "immutable verification receipt"),
        ):
            mvp.verify(args)
        self.assertEqual([c["op"] for c in calls], ["list"])

    def test_rejects_ineligible_job_states(self):
        root, _, _, _, args = self.make_repo()
        cases = [
            ("wrong-kind", {"kind": "other"}),
            ("wrong-status", {"status": "running"}),
            ("proposal-false", {"proposal": False}),
            ("grant-remaining", {"grant": {"remaining": 1, "local_patch": {"source": "value = 0\n"}}}),
            ("missing-source", {"grant": {"remaining": 0, "local_patch": {}}}),
        ]
        for label, overrides in cases:
            with self.subTest(label=label):
                job = self.base_job()
                job.update(overrides)
                calls = []
                with (
                    contextlib.chdir(root),
                    patch(
                        "subprocess.check_output",
                        side_effect=self.mock_queue(args, job, calls),
                    ),
                    self.assertRaisesRegex(ValueError, "completed local proposal"),
                ):
                    mvp.verify(args)

    def test_rejects_missing_evidence(self):
        root, _, _, _, args = self.make_repo()
        job = self.base_job()
        job["evidence"] = []
        with (
            contextlib.chdir(root),
            patch("subprocess.check_output", side_effect=self.mock_queue(args, job, [])),
            self.assertRaisesRegex(ValueError, "no worker report"),
        ):
            mvp.verify(args)

    def test_rejects_invalid_case_sha_whitespace_and_non_utf8(self):
        root, _, _, cand_file, args = self.make_repo()
        job = self.base_job()

        bad_case = SimpleNamespace(**vars(args))
        bad_case.case = "test_value;rm"
        with (
            contextlib.chdir(root),
            patch("subprocess.check_output", side_effect=self.mock_queue(bad_case, job, [])),
            self.assertRaisesRegex(ValueError, "worker output"),
        ):
            mvp.verify(bad_case)

        bad_sha = SimpleNamespace(**vars(args))
        bad_sha.approved_sha256 = "0" * 64
        with (
            contextlib.chdir(root),
            patch("subprocess.check_output", side_effect=self.mock_queue(bad_sha, job, [])),
            self.assertRaisesRegex(ValueError, "worker output"),
        ):
            mvp.verify(bad_sha)

        root_ws, _, _, _, args_ws = self.make_repo(candidate="   \n")
        job_ws = self.base_job(candidate="   \n")
        with (
            contextlib.chdir(root_ws),
            patch("subprocess.check_output", side_effect=self.mock_queue(args_ws, job_ws, [])),
            self.assertRaisesRegex(ValueError, "worker output"),
        ):
            mvp.verify(args_ws)

        raw = b"\xff\xfe"
        cand_file.write_bytes(raw)
        job_bin = self.base_job(candidate="")
        job_bin["evidence"][0]["value"]["output"] = mvp.OUTPUT_PREFIX
        args_bin = SimpleNamespace(**vars(args))
        args_bin.approved_sha256 = mvp.sha(raw)
        with (
            contextlib.chdir(root),
            patch("subprocess.check_output", side_effect=self.mock_queue(args_bin, job_bin, [])),
            self.assertRaisesRegex(ValueError, "worker output"),
        ):
            mvp.verify(args_bin)

    def test_rejects_short_revision_sha(self):
        root, _, _, _, args = self.make_repo()
        args.revision = args.revision[:7]
        job = self.base_job()
        with (
            contextlib.chdir(root),
            patch("subprocess.check_output", side_effect=self.mock_queue(args, job, [])),
            self.assertRaisesRegex(ValueError, "full Git commit ID"),
        ):
            mvp.verify(args)

    def test_rejects_same_target_and_test_file(self):
        root, _, _, _, args = self.make_repo()
        args.test_file = "subject.py"
        job = self.base_job()
        with (
            contextlib.chdir(root),
            patch("subprocess.check_output", side_effect=self.mock_queue(args, job, [])),
            self.assertRaisesRegex(ValueError, "different files"),
        ):
            mvp.verify(args)

    def test_rejects_non_module_test_filename(self):
        root, _, _, _, args = self.make_repo()
        args.test_file = "tests/bad-name.py"
        job = self.base_job()
        with (
            contextlib.chdir(root),
            patch("subprocess.check_output", side_effect=self.mock_queue(args, job, [])),
            self.assertRaisesRegex(ValueError, "Python unittest module"),
        ):
            mvp.verify(args)

    def test_syntax_error_candidate_is_rejected_with_summary(self):
        root, _, _, _, args = self.make_repo(candidate="def broken(:\n")
        job = self.base_job(candidate="def broken(:\n")
        calls = []
        with (
            contextlib.chdir(root),
            patch("subprocess.check_output", side_effect=self.mock_queue(args, job, calls)),
        ):
            rc = mvp.verify(args)
        self.assertEqual(rc, 1)
        self.assertEqual(calls[-1]["verification"]["outcome"], "rejected")
        self.assertEqual(calls[-1]["verification"]["summary"], "Candidate did not compile")

    def test_candidate_passing_regression_but_failing_suite_is_rejected(self):
        root, _, tests, _, args = self.make_repo(candidate="value = 1\n")
        tests.write_text(
            "import unittest, subject\n"
            "class T(unittest.TestCase):\n"
            "    def test_value(self):\n"
            "        self.assertEqual(subject.value, 1)\n"
            "    def test_other(self):\n"
            "        self.assertEqual(subject.value, 0)\n"
        )
        job = self.base_job(candidate="value = 1\n")
        calls = []
        with (
            contextlib.chdir(root),
            patch("subprocess.check_output", side_effect=self.mock_queue(args, job, calls)),
        ):
            rc = mvp.verify(args)
        self.assertEqual(rc, 1)
        self.assertEqual(calls[-1]["verification"]["outcome"], "rejected")
        self.assertEqual(
            calls[-1]["verification"]["summary"], "candidate failed the test file"
        )


if __name__ == "__main__":
    unittest.main()
