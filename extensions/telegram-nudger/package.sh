#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if [ -f ../shared/sync.js ]; then
  node ../shared/sync.js
fi
node --test test/*.test.js
OUT_DIR="${1:-dist}"
mkdir -p "$OUT_DIR"
VER=$(node -p "require('./manifest.json').version")
ZIP="$OUT_DIR/telegram-nudger-${VER}.zip"
rm -f "$ZIP"
zip -rq "$ZIP" manifest.json approval-runtime.js nudge.js content.js popup.html popup.js icons/
echo "Wrote $ZIP"
