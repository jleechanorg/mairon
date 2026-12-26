#!/usr/bin/env python3
"""Lint SKILL.md line budgets and the limited skill metadata schema (stdlib only).

Usage: python3 scripts/skill_lint_check.py [--strict-metadata] [--max-lines N] [SKILL.md|skills-dir ...]
A directory checks its immediate child SKILL.md files (e.g. .claude/skills).
Omitting paths checks .claude/skills/*/SKILL.md relative to this repository.
Exit 0: passed (including warnings); 1: lint failure; 2: invalid input/path.
Frontmatter `max_lines` overrides the CLI/default line budget (300); `extract_to` names a relative
sibling reference for overflow, rather than implicitly waiving the budget.
"""
import argparse
from pathlib import Path
import re
import sys

DEFAULT_MAX_LINES = 300
PROVIDERS = {"google", "anthropic", "openai"}
FIELDS = {"max_lines", "extract_to", "model_last_eval"}
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,127}\Z")


def scalar(value):
    value = value.strip()
    # A comment outside quotes is not part of the scalar. Keep the raw
    # interior (this is a limited metadata parser, not a YAML decoder).
    if value and value[0] in "\"'":
        quote = value[0]
        index = 1
        while index < len(value):
            if quote == '"' and value[index] == "\\":
                index += 2
                continue
            if value[index] == quote:
                if quote == "'" and value[index:index + 2] == "''":
                    index += 2
                    continue
                suffix = value[index + 1:]
                if not suffix or re.match(r"\s+#", suffix):
                    return value[1:index].strip()
                break
            index += 1
        raise ValueError("invalid quoted scalar")
    return re.split(r"\s+#", value, maxsplit=1)[0].strip()


def metadata(lines):
    """Read only the supported frontmatter keys, not general YAML."""
    if not lines or lines[0].strip() != "---":
        return {}
    try:
        end = lines.index("---", 1)
    except ValueError as exc:
        raise ValueError("unterminated frontmatter") from exc
    result = {}
    current = None
    for line in lines[1:end]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line[0].isspace():
            key, sep, value = line.partition(":")
            current = key.strip() if sep and key.strip() in FIELDS else None
            if current:
                if current in result:
                    raise ValueError(f"duplicate {current}")
                result[current] = [value.strip(), []]
        elif current:
            result[current][1].append(line.strip())
    return result


def model_pin(value):
    return (isinstance(value, str) and bool(MODEL.fullmatch(value))
            and not value.lower().startswith(("sk-", "aiza", "ya29", "ghp_", "github_pat_", "bearer"))
            and re.split(r"[:/@]", value.lower())[-1] not in {"latest", "default", "auto", "null", "none", "true", "false"})


def model_versions(field):
    value, nested = field
    if value.startswith("{") and value.endswith("}") and not nested:
        entries = [entry.strip() for entry in value[1:-1].split(",") if entry.strip()]
    elif not scalar(value):
        entries = nested
    else:
        raise ValueError("model_last_eval must be a provider-to-version map")
    versions = {}
    for entry in entries:
        key, sep, version = entry.partition(":")
        key, version = scalar(key), scalar(version)
        if not sep or key not in PROVIDERS or key in versions or not model_pin(version):
            raise ValueError(f"invalid model_last_eval entry for {key!r}")
        versions[key] = version
    return versions


def lint(path, strict_metadata=False, default_max_lines=DEFAULT_MAX_LINES):
    lines = path.read_text(encoding="utf-8").splitlines()
    errors, warnings = [], []
    try:
        meta = metadata(lines)
        budget = default_max_lines
        if "max_lines" in meta:
            value, nested = meta["max_lines"]
            value = scalar(value)
            if nested or not re.fullmatch(r"[0-9]+", value) or int(value) < 1:
                raise ValueError("max_lines must be a positive integer")
            budget = int(value)
        extract_to = None
        if "extract_to" in meta:
            value, nested = meta["extract_to"]
            extract_to = scalar(value)
            target = Path(extract_to)
            if nested or not extract_to or target.is_absolute() or ".." in target.parts or target == Path("."):
                raise ValueError("extract_to must name a relative sibling reference")
        if len(lines) > budget:
            hint = f"; extract overflow to {extract_to}" if extract_to else ""
            errors.append(f"{len(lines)} lines exceeds max_lines={budget}{hint}")
        versions = model_versions(meta["model_last_eval"]) if "model_last_eval" in meta else {}
        missing = sorted(PROVIDERS - versions.keys())
        if missing:
            message = "model_last_eval missing: " + ", ".join(missing)
            (errors if strict_metadata else warnings).append(message)
    except ValueError as exc:
        errors.append(str(exc))
    return errors, warnings


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="*", type=Path)
    parser.add_argument("--strict-metadata", action="store_true")
    parser.add_argument("--max-lines", type=int, default=DEFAULT_MAX_LINES)
    args = parser.parse_args(argv)
    if args.max_lines < 1:
        parser.error("--max-lines must be a positive integer")
    root = Path(__file__).resolve().parents[1]
    paths = []
    result = 0
    for path in args.paths or [root / ".claude/skills"]:
        if path.is_dir():
            found = sorted(path.glob("*/SKILL.md"))
            if not found:
                print(f"ERROR {path}: no SKILL.md files found", file=sys.stderr)
                result = 2
            paths.extend(found)
        else:
            paths.append(path)
    for path in paths:
        try:
            errors, warnings = lint(path, args.strict_metadata, args.max_lines)
        except (OSError, UnicodeError) as exc:
            print(f"ERROR {path}: {exc}", file=sys.stderr)
            result = 2
            continue
        for warning in warnings:
            print(f"WARN {path}: {warning}", file=sys.stderr)
        for error in errors:
            print(f"FAIL {path}: {error}", file=sys.stderr)
        if errors:
            result = max(result, 1)
        else:
            print(f"PASS {path}")
    print(f"Checked {len(paths)} skill file(s)")
    return result


if __name__ == "__main__":
    sys.exit(main())
