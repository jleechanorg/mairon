"""Offline CLI and metadata transaction controls; all receipts are synthetic."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "skill_model_eval.py"
sys.path.insert(0, str(SCRIPT.parent))
import skill_model_eval as evaluator
from skill_lint_check import lint

MODELS = {"google": "fixture-gemini-v1", "anthropic": "fixture-claude-v2", "openai": "fixture-gpt-v3"}
PINS = tuple(flag for p, model in MODELS.items() for flag in ("--model", f"{p}={model}"))


class SkillModelEvalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "skills"
        self.packet = Path(self.tmp.name) / "receipts.json"
        for i, name in enumerate(evaluator.SKILLS):
            path = self.root / name / "SKILL.md"
            path.parent.mkdir(parents=True)
            # Exercise old block and inline metadata, comments and CRLF.
            meta = ("model_last_eval: {openai: old-v1}\n" if i == 0 else
                    "model_last_eval:\n  google: old-v2\n" if i == 1 else "")
            content = f"---\nname: {name}\n{meta}description: fixture {i}\n# preserved comment\n---\n# Fixture body {i}\n"
            path.write_bytes(content.replace("\n", "\r\n").encode() if i == 0 else content.encode())

    def cli(self, *args, pins=PINS):
        return subprocess.run([sys.executable, str(SCRIPT), "--skills-dir", str(self.root), *pins, *args],
                              capture_output=True, text=True, check=False)

    def bytes(self):
        return {name: (self.root / name / "SKILL.md").read_bytes() for name in evaluator.SKILLS}

    def make_plan(self):
        result = self.cli()
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def receipts(self, plan=None):
        plan = plan or self.make_plan()
        return {"schema": plan["schema"], "cells": [
            {**cell, "evaluated_on": "2000-01-01", "status": "pass"} for cell in plan["cells"]
        ]}

    def save(self, packet):
        self.packet.write_text(json.dumps(packet), encoding="utf-8")

    def apply(self):
        return self.cli("--apply-metadata", "--receipts", str(self.packet))

    def verify(self):
        return self.cli("--verify", "--receipts", str(self.packet))

    def test_default_plan_exact_30_unique_pinned_cells_and_no_writes(self):
        original = self.bytes()
        plan = self.make_plan()
        self.assertEqual(plan, json.loads(self.cli("--plan").stdout))
        self.assertEqual(len(plan["cells"]), 30)
        self.assertEqual({(c["skill"], c["provider"]) for c in plan["cells"]},
                         {(s, p) for s in evaluator.SKILLS for p in MODELS})
        for cell in plan["cells"]:
            self.assertEqual(cell["model"], MODELS[cell["provider"]])
            self.assertRegex(cell["skill_sha256"], r"^[0-9a-f]{64}$")
            self.assertNotIn("evaluated_on", cell)
            self.assertNotIn("status", cell)
        self.assertEqual(self.bytes(), original)

    def test_missing_duplicate_unknown_alias_and_credential_model_pins_fail(self):
        original = self.bytes()
        for pins in ((), PINS[:-2], PINS + ("--model", "google=other"), PINS + ("--model", "other=model"),
                     PINS[:-2] + ("--model", "openai=latest"),
                     PINS[:-2] + ("--model", "openai=sk-synthetic-credential")):
            with self.subTest(pins=pins):
                result = self.cli(pins=pins)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("sk-synthetic-credential", result.stdout + result.stderr)
                self.assertEqual(self.bytes(), original)

    def test_verify_and_apply_complete_receipts_preserve_every_other_byte_and_idempotence(self):
        original = self.bytes()
        before = evaluator.load_skills(self.root)
        plan = self.make_plan()
        self.save(self.receipts(plan))
        verified = self.verify()
        self.assertEqual(verified.returncode, 0, verified.stderr)
        self.assertEqual(json.loads(verified.stdout), {"verified_cells": 30, "files_changed": 0})
        self.assertEqual(self.bytes(), original)
        applied = self.apply()
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertEqual(json.loads(applied.stdout), {"verified_cells": 30, "files_changed": 10})
        stamped = self.bytes()
        after = evaluator.load_skills(self.root)
        for name in evaluator.SKILLS:
            self.assertNotEqual(original[name], stamped[name])
            self.assertEqual(b"".join(before[name][1] + before[name][2]), b"".join(after[name][1] + after[name][2]))
            self.assertEqual(lint(self.root / name / "SKILL.md", strict_metadata=True), ([], []))
            self.assertNotIn(b"2000-01-01", stamped[name])
        self.assertIn(b"model_last_eval:\r\n  anthropic: fixture-claude-v2\r\n", stamped[evaluator.SKILLS[0]])
        self.assertEqual(self.make_plan(), plan)
        second = self.apply()
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(json.loads(second.stdout)["files_changed"], 0)
        self.assertEqual(self.bytes(), stamped)

    def test_any_bad_cell_prevents_every_stamp(self):
        original = self.bytes()
        good = self.receipts()
        variants = []
        missing = deepcopy(good); missing["cells"].pop(); variants.append(missing)
        duplicate = deepcopy(good); duplicate["cells"][-1] = duplicate["cells"][0]; variants.append(duplicate)
        extra = deepcopy(good); extra["cells"].append(extra["cells"][0]); variants.append(extra)
        wrong_schema = deepcopy(good); wrong_schema["schema"] = "untrusted"; variants.append(wrong_schema)
        for key, value in (
            ("skill", "../unrelated"), ("provider", "unknown"), ("model", "old-model"),
            ("skill_sha256", "0" * 64), ("skill_sha256", "invalid"),
            ("evaluated_on", "not-a-date"), ("evaluated_on", "2000-02-30"),
            ("evaluated_on", "20000101"), ("evaluated_on", "2999-01-01"),
            ("status", "fail"), ("status", "pending"), ("status", True),
            ("raw_response", "secret-test-payload"),
        ):
            packet = deepcopy(good); packet["cells"][-1][key] = value
            variants.append(packet)
        for i, packet in enumerate(variants):
            with self.subTest(case=i):
                self.save(packet)
                for result in (self.verify(), self.apply()):
                    self.assertNotEqual(result.returncode, 0)
                    self.assertNotIn("secret-test-payload", result.stdout + result.stderr)
                self.assertEqual(self.bytes(), original)

    def test_duplicate_json_keys_rejected_before_apply(self):
        good = self.receipts()
        raw = json.dumps(good).replace('"status": "pass"', '"status": "fail", "status": "pass"', 1)
        self.packet.write_text(raw)
        before = self.bytes()
        self.assertNotEqual(self.apply().returncode, 0)
        self.assertEqual(self.bytes(), before)

    def test_stale_body_and_other_frontmatter_hash_fail(self):
        self.save(self.receipts())
        path = self.root / evaluator.SKILLS[-1] / "SKILL.md"
        raw = path.read_bytes()
        for changed in (raw + b"\nChanged body\n", raw.replace(b"description: fixture", b"description: changed fixture")):
            path.write_bytes(changed)
            before = self.bytes()
            self.assertNotEqual(self.apply().returncode, 0)
            self.assertEqual(self.bytes(), before)
        path.write_bytes(raw)
        self.assertEqual(self.verify().returncode, 0)

    def test_missing_receipts_and_receipts_without_verify_or_apply_fail(self):
        before = self.bytes()
        self.save(self.receipts())
        for result in (self.cli("--verify"), self.cli("--apply-metadata"),
                       self.cli("--plan", "--receipts", str(self.packet)),
                       self.cli("--verify", "--receipts", str(self.packet) + ".missing")):
            self.assertNotEqual(result.returncode, 0)
        self.assertEqual(before, self.bytes())

    def test_malformed_existing_metadata_is_not_rewritten(self):
        path = self.root / evaluator.SKILLS[2] / "SKILL.md"
        raw = path.read_bytes()
        for block in (b"model_last_eval: invalid\n", b"model_last_eval:\n  unknown: x\n",
                      b"model_last_eval:\n  google: valid\nmodel_last_eval: {openai: later}\n",
                      b"model_last_eval:\n  google: valid\n\n  anthropic: unexpected\n"):
            path.write_bytes(raw.replace(b"---\nname:", b"---\n" + block + b"name:", 1))
            before = self.bytes()
            self.assertNotEqual(self.cli().returncode, 0)
            self.assertEqual(before, self.bytes())

    def test_line_budget_prevalidation_prevents_partial_metadata_writes(self):
        path = self.root / evaluator.SKILLS[-1] / "SKILL.md"
        raw = path.read_bytes()
        path.write_bytes(raw.replace(b"---\nname:", f"---\nmax_lines: {len(raw.splitlines())+1}\nname:".encode(), 1))
        before = self.bytes()
        self.save(self.receipts())
        self.assertEqual(self.verify().returncode, 0)
        self.assertNotEqual(self.apply().returncode, 0)
        self.assertEqual(self.bytes(), before)

    def test_missing_extra_or_symlink_skills_fail_closed(self):
        path = self.root / evaluator.SKILLS[-1] / "SKILL.md"
        raw = path.read_bytes()
        path.unlink()
        self.assertNotEqual(self.cli().returncode, 0)
        external = Path(self.tmp.name) / "other.md"
        external.write_bytes(raw)
        path.symlink_to(external)
        self.assertNotEqual(self.cli().returncode, 0)
        self.assertEqual(external.read_bytes(), raw)
        path.unlink()
        path.write_bytes(raw)
        unexpected = self.root / "extra"
        unexpected.mkdir()
        (unexpected / "SKILL.md").write_bytes(raw)
        self.assertNotEqual(self.cli().returncode, 0)

    def test_apply_rolls_back_completed_file_on_replacement_failure(self):
        before = self.bytes()
        snapshots = evaluator.load_skills(self.root)
        real_replace = os.replace
        calls = 0

        def fail_second(src, dest):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("synthetic replace failure")
            return real_replace(src, dest)

        with patch.object(evaluator.os, "replace", side_effect=fail_second):
            with self.assertRaises(OSError):
                evaluator.apply(self.root, snapshots, MODELS)
        self.assertEqual(calls, 3)
        self.assertEqual(self.bytes(), before)
        self.assertEqual(list(self.root.glob("*/.skill-model-eval-*")), [])


class RealCheckoutSkillPlanTests(unittest.TestCase):
    def test_real_checkout_plan_exact_grid_and_read_only_bytes(self):
        # This is the installed CLI's default skills root, not the synthetic
        # fixture tree in setUp. Pins are fictional labels, not provider calls.
        repo = SCRIPT.parents[1]
        skills_root = repo / ".claude" / "skills"
        names = (
            "cli-quota-audit", "fleet-slot-saturation", "host-class-workload-isolation",
            "mairon", "mairon-babysit", "mairon-hourly-loop", "mairon-loop", "mairon-steer",
            "mairon-timeline", "stage5-review-slot",
        )
        paths = {p.parent.name: p for p in skills_root.glob("*/SKILL.md")}
        self.assertEqual(set(paths), set(names))
        before = {name: paths[name].read_bytes() for name in names}

        def expected_hash(raw):
            # Hash actual checkout bytes, excluding only the supported
            # model_last_eval metadata field (including its indented lines).
            # Today the ten files have no such field; legitimate future
            # stamps must not change the canonical digest.
            lines = raw.splitlines(keepends=True)
            self.assertEqual(lines[0].rstrip(b"\r\n"), b"---")
            end = next(i for i in range(1, len(lines)) if lines[i].rstrip(b"\r\n") == b"---")
            field = [i for i in range(1, end) if lines[i].startswith(b"model_last_eval:")]
            self.assertLessEqual(len(field), 1)
            if field:
                start = field[0]
                stop = start + 1
                while stop < end and lines[stop].startswith((b" ", b"\t")) and lines[stop].strip():
                    stop += 1
                raw = b"".join(lines[:start] + lines[stop:])
            return hashlib.sha256(raw).hexdigest()

        command = [sys.executable, "-B", "scripts/skill_model_eval.py", "--plan", *PINS]
        outputs = []
        for _ in range(2):
            result = subprocess.run(command, cwd=repo, capture_output=True, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stderr, b"")
            self.assertEqual({p.parent.name for p in skills_root.glob("*/SKILL.md")}, set(names))
            self.assertEqual({name: paths[name].read_bytes() for name in names}, before)
            outputs.append(result.stdout)
        self.assertEqual(outputs[0], outputs[1])
        self.assertEqual(json.loads(outputs[0]), {
            "schema": "mairon-skill-model-eval/v1",
            "cells": [
                {"skill": name, "provider": provider, "model": MODELS[provider],
                 "skill_sha256": expected_hash(before[name])}
                for name in names for provider in ("anthropic", "google", "openai")
            ],
        })


if __name__ == "__main__":
    unittest.main()
