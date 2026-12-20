#!/usr/bin/env bash
# Build a clean, reproducible unpacked-or-zip package of this extension.
# Usage: ./package.sh [output_dir]   (default: <repo>/dist, or /tmp/gemini-agent-auto-approve-dist if not writable)
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OUT="${1:-}"
if [ -z "$OUT" ]; then
  REPO="$(cd "$HERE/../.." && pwd)"
  if mkdir -p "$REPO/dist" 2>/dev/null && [ -w "$REPO/dist" ]; then OUT="$REPO/dist"; else OUT="/tmp/gemini-agent-auto-approve-dist"; fi
fi
mkdir -p "$OUT"
VERSION="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["version"])' "$HERE/manifest.json")"
NAME="gemini-agent-auto-approve-${VERSION}"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
mkdir -p "$STAGE/$NAME"
# Ship only runtime files: manifest, content script, icons, README.
cp "$HERE/manifest.json" "$HERE/payment-hold.js" "$HERE/approval-runtime.js" "$HERE/content.js" "$HERE/nudge.js" "$HERE/popup.html" "$HERE/popup.js" "$STAGE/$NAME/"
[ -f "$HERE/README.md" ] && cp "$HERE/README.md" "$STAGE/$NAME/"
cp -R "$HERE/icons" "$STAGE/$NAME/icons"
find "$STAGE" -name '.DS_Store' -o -name '*.swp' -o -name '.git*' | xargs rm -rf 2>/dev/null || true
ZIP="$OUT/${NAME}.zip"
rm -f "$ZIP"
# Deterministic zip: sorted entries, fixed timestamps, no extra attributes.
python3 - "$STAGE" "$NAME" "$ZIP" <<'PY'
import os, sys, zipfile
stage, name, out = sys.argv[1:4]
root = os.path.join(stage, name)
entries = []
for d, dirs, files in os.walk(root):
    dirs.sort()
    for f in sorted(files):
        full = os.path.join(d, f)
        entries.append((os.path.relpath(full, stage), full))
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
    for arc, full in sorted(entries):
        info = zipfile.ZipInfo(arc, date_time=(2026, 1, 1, 0, 0, 0))
        info.compress_type = zipfile.ZIP_DEFLATED
        info.external_attr = 0o644 << 16
        with open(full, "rb") as fh:
            z.writestr(info, fh.read())
PY
echo "Built $ZIP"
python3 -c 'import sys,zipfile; [print("  " + n) for n in zipfile.ZipFile(sys.argv[1]).namelist()]' "$ZIP"
