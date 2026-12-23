#!/usr/bin/env python3
"""Plan/verify skill model evaluations offline; only apply complete supplied PASS receipts.

The default mode is --plan. Supply all three exact model pins, e.g.
  python scripts/skill_model_eval.py --model google=MODEL --model anthropic=MODEL --model openai=MODEL
--verify and --apply-metadata additionally require --receipts FILE. Receipt JSON:
  {"schema":"mairon-skill-model-eval/v1","cells":[
    {"skill":"mairon","provider":"openai","model":"MODEL",
     "skill_sha256":"<plan hash>","evaluated_on":"YYYY-MM-DD","status":"pass"}, ...]}
The date is supplied by the evaluator; it is never created by this tool. It
checks date validity and that it is not in the future (UTC); staleness means a
different model or skill hash, not an invented age policy. Receipts are trusted
local inputs, not independently authenticated observations of actual LLM calls.
No network/client/credentials, no raw responses, no secret data is required.
Metadata remains compatible with skill_lint_check.py (provider -> model).
"""
import argparse
from datetime import date, datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile

from skill_lint_check import DEFAULT_MAX_LINES, PROVIDERS, lint, metadata, model_versions, scalar

SCHEMA = "mairon-skill-model-eval/v1"
SKILLS = (
    "cli-quota-audit", "fleet-slot-saturation", "host-class-workload-isolation",
    "mairon", "mairon-babysit", "mairon-hourly-loop", "mairon-timeline",
    "stage5-review-slot",
)
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,127}\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
CELL_FIELDS = {"skill", "provider", "model", "skill_sha256", "evaluated_on", "status"}


class Invalid(ValueError):
    pass


def model_pin(value):
    return (isinstance(value, str) and bool(MODEL.fullmatch(value))
            and not value.lower().startswith(("sk-", "aiza", "ya29", "ghp_", "github_pat_", "bearer"))
            and re.split(r"[:/@]", value.lower())[-1] not in {"latest", "default", "auto", "null", "none", "true", "false"})


def parse_models(pins):
    models = {}
    for pin in pins:
        provider, sep, model = pin.partition("=")
        if not sep or provider not in PROVIDERS or provider in models or not model_pin(model):
            raise Invalid("invalid or duplicate provider/model pin")
        models[provider] = model
    if models.keys() != PROVIDERS:
        raise Invalid("exactly one model pin for each provider is required")
    return models


def read_skill(path):
    """Preserve every byte outside the supported model_last_eval field."""
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise Invalid("skill must be an unlinked regular file")
    raw = path.read_bytes()
    lines = raw.splitlines(keepends=True)
    if not lines or lines[0].rstrip(b"\r\n") != b"---":
        raise Invalid("missing skill frontmatter")
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].rstrip(b"\r\n") == b"---")
        meta = metadata(raw.decode("utf-8").splitlines())
    except (StopIteration, UnicodeError, ValueError):
        raise Invalid("invalid skill frontmatter") from None
    positions = [i for i in range(1, end) if lines[i].startswith(b"model_last_eval:")]
    # Do not silently add a second key if an unsupported spelling appears.
    suspicious = [i for i in range(1, end) if re.match(rb"""^['"]?model_last_eval['"]?\s*:""", lines[i])]
    if positions != suspicious or len(positions) > 1:
        raise Invalid("ambiguous model_last_eval field")
    start = positions[0] if positions else end
    stop = start + 1 if positions else start
    if positions:
        while stop < end and lines[stop].startswith((b" ", b"\t")) and lines[stop].strip():
            if lines[stop].lstrip().startswith(b"#"):
                raise Invalid("ambiguous comment inside model_last_eval")
            stop += 1
        try:
            field = metadata([ "---", *b"".join(lines[start:stop]).decode("utf-8").splitlines(), "---"])
            if model_versions(field["model_last_eval"]) != model_versions(meta["model_last_eval"]):
                raise Invalid("ambiguous model_last_eval continuation")
        except (KeyError, ValueError):
            raise Invalid("invalid model_last_eval") from None
    if "max_lines" in meta:
        value, nested = meta["max_lines"]
        value = scalar(value)
        if nested or not re.fullmatch(r"[0-9]+", value) or int(value) < 1:
            raise Invalid("invalid skill line budget")
        budget = int(value)
    else:
        budget = DEFAULT_MAX_LINES
    return raw, lines[:start], lines[stop:], b"\r\n" if lines[0].endswith(b"\r\n") else b"\n", stat.S_IMODE(info.st_mode), budget


def load_skills(root):
    if root.is_symlink() or not root.is_dir():
        raise Invalid("skills root must be a real directory")
    found = {path.parent.name for path in root.glob("*/SKILL.md")}
    if found != set(SKILLS):
        raise Invalid("expected exactly the eight scoped skill files")
    result = {}
    for skill in SKILLS:
        directory = root / skill
        if directory.is_symlink() or not directory.is_dir():
            raise Invalid("skill directory must not be a symlink")
        result[skill] = read_skill(directory / "SKILL.md")
    return result


def plan(skills, models):
    # Metadata can be applied without invalidating the original plan. All
    # other frontmatter, body bytes, and line endings remain hash-bound.
    return {"schema": SCHEMA, "cells": [
        {"skill": skill, "provider": provider, "model": models[provider],
         "skill_sha256": hashlib.sha256(b"".join(skills[skill][1] + skills[skill][2])).hexdigest()}
        for skill in SKILLS for provider in sorted(PROVIDERS)
    ]}


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise Invalid("duplicate JSON key")
        result[key] = value
    return result


def verify(expected, path):
    try:
        with path.open("rb") as stream:
            raw = stream.read(65537)
        if len(raw) > 65536:
            raise Invalid("receipt file exceeds 64 KiB")
        packet = json.loads(raw, object_pairs_hook=unique_object)
    except (OSError, UnicodeError, ValueError):
        raise Invalid("invalid receipt JSON") from None
    if type(packet) is not dict or set(packet) != {"schema", "cells"} or packet["schema"] != SCHEMA:
        raise Invalid("invalid receipt schema")
    cells = packet["cells"]
    if type(cells) is not list or len(cells) != len(expected["cells"]):
        raise Invalid("missing or extra receipt cells")
    expected_cells = {(x["skill"], x["provider"]): x for x in expected["cells"]}
    seen = set()
    today = datetime.now(timezone.utc).date()
    for cell in cells:
        if type(cell) is not dict or set(cell) != CELL_FIELDS or not all(type(v) is str for v in cell.values()):
            raise Invalid("invalid receipt cell fields")
        key = cell["skill"], cell["provider"]
        wanted = expected_cells.get(key)
        if key in seen or wanted is None:
            raise Invalid("duplicate or unexpected receipt cell")
        seen.add(key)
        if (not DIGEST.fullmatch(cell["skill_sha256"])
                or cell["skill_sha256"] != wanted["skill_sha256"] or cell["model"] != wanted["model"]):
            raise Invalid("stale or mismatched skill hash/model")
        day = cell["evaluated_on"]
        try:
            parsed = date.fromisoformat(day)
        except ValueError:
            raise Invalid("invalid evaluation date") from None
        if parsed.isoformat() != day or parsed > today:
            raise Invalid("invalid or future evaluation date")
        if cell["status"] != "pass":
            raise Invalid("non-passing evaluation cannot stamp metadata")
    if seen != expected_cells.keys():
        raise Invalid("missing receipt cell")


def stage(path, content, mode):
    fd, temporary = tempfile.mkstemp(prefix=".skill-model-eval-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), mode)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        os.unlink(temporary)
        raise
    return Path(temporary)


def apply(root, skills, models):
    """Validate all updates before atomic per-file replacements, rollback on error.

    No cross-file crash transaction: after interruption, verify/apply the same
    exact receipts again. Concurrent editors are not supported; do not overwrite
    a skill if it has changed since the validated snapshot.
    """
    updates = []
    for name, (raw, before, after, newline, mode, budget) in skills.items():
        field = ["model_last_eval:", *(f"  {p}: {models[p]}" for p in sorted(PROVIDERS))]
        stamped = b"".join(before + [line.encode() + newline for line in field] + after)
        if len(stamped.splitlines()) > budget:
            raise Invalid("metadata would exceed a skill line budget")
        checked = metadata(stamped.decode("utf-8").splitlines())
        if model_versions(checked["model_last_eval"]) != models:
            raise Invalid("metadata incompatible with skill lint")
        if stamped != raw:
            updates.append((root / name / "SKILL.md", raw, stamped, mode))

    staged, replaced = [], []
    preserve_backups = False
    try:
        for path, raw, stamped, mode in updates:
            backup = stage(path, raw, mode)
            staged.append(backup)
            prepared = stage(path, stamped, mode)
            staged.append(prepared)
            errors, _ = lint(prepared, strict_metadata=True)
            if errors:
                raise Invalid("stamped skill fails lint")
            replaced.append((path, raw, stamped, backup, prepared))
        if any(read_skill(root / name / "SKILL.md")[0] != snapshot[0]
               for name, snapshot in skills.items()):
            raise Invalid("skill changed since verification")
        completed = []
        try:
            for path, raw, stamped, backup, prepared in replaced:
                if read_skill(path)[0] != raw:
                    raise Invalid("skill changed during apply")
                os.replace(prepared, path)
                completed.append((path, stamped, backup))
        except BaseException:
            for path, stamped, backup in reversed(completed):
                try:
                    if read_skill(path)[0] != stamped:
                        preserve_backups = True
                        continue
                    os.replace(backup, path)
                except (OSError, ValueError):
                    preserve_backups = True
            if preserve_backups:
                print("ERROR: rollback incomplete; preserved staged backups beside skills", file=sys.stderr)
            raise
    finally:
        if not preserve_backups:
            for temporary in staged:
                temporary.unlink(missing_ok=True)
    return len(updates)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--plan", action="store_true")
    mode.add_argument("--verify", action="store_true")
    mode.add_argument("--apply-metadata", action="store_true")
    parser.add_argument("--skills-dir", type=Path, default=Path(__file__).resolve().parents[1] / ".claude/skills")
    parser.add_argument("--model", action="append", default=[])
    parser.add_argument("--receipts", type=Path)
    args = parser.parse_args(argv)
    try:
        models = parse_models(args.model)
        skills = load_skills(args.skills_dir)
        expected = plan(skills, models)
        if args.verify or args.apply_metadata:
            if args.receipts is None:
                raise Invalid("receipt file required")
            verify(expected, args.receipts)
            changed = apply(args.skills_dir, skills, models) if args.apply_metadata else 0
            print(json.dumps({"verified_cells": len(expected["cells"]), "files_changed": changed}, sort_keys=True))
        else:
            if args.receipts is not None:
                raise Invalid("receipts require verify or apply")
            print(json.dumps(expected, sort_keys=True, indent=2))
        return 0
    except (Invalid, OSError, ValueError, KeyError):
        # Do not echo arbitrary receipt cells, file paths, model pins or data.
        print("ERROR: invalid or unverifiable skill evaluation input; no evaluation was performed", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
