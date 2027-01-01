#!/usr/bin/env python3
"""Look up the single owning cmux surface for an area (mairon/surface-owners.json).

Usage: mairon_owner.py <area-substring>   prints matching area -> surface
       mairon_owner.py --check            exit 1 if an entry is missing surface, workspace or scope
"""
import json
import sys
from pathlib import Path

MAP = Path(__file__).resolve().parent.parent / "mairon" / "surface-owners.json"


def load(path=MAP):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("areas"), dict):
        raise ValueError("owner map must contain an 'areas' object")
    return data["areas"]


def lookup(query, areas=None):
    if not isinstance(query, str):
        return {}
    q = query.strip().lower()
    if not q:
        return {}
    areas = areas if areas is not None else load()
    hits = {}
    for k, v in areas.items():
        if not isinstance(k, str) or not isinstance(v, dict):
            continue
        scope = v.get("scope")
        if q in k.lower() or (isinstance(scope, str) and q in scope.lower()):
            hits[k] = v
    return hits


def check(areas=None):
    areas = areas if areas is not None else load()
    errors = []
    for name, v in areas.items():
        if not isinstance(v, dict):
            errors.append(f"{name}: invalid entry")
            continue
        for key in ("surface", "workspace", "scope"):
            val = v.get(key)
            if not isinstance(val, str) or not val.strip():
                errors.append(f"{name}: missing {key}")
    return errors


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 2
    if argv[1] == "--check":
        errors = check()
        print("\n".join(errors) or "ok")
        return 1 if errors else 0
    hits = lookup(argv[1])
    for k, v in hits.items():
        print(f"{k}: {v.get('surface', '<missing>')} [{v.get('workspace', '<missing>')}] - {v.get('scope', '<missing>')}")
    return 0 if hits else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
