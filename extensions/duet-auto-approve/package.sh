#!/usr/bin/env bash
# Build a local zip of the Duet Auto-Approve unpacked extension.
set -euo pipefail
cd "$(dirname "$0")"
VERSION="$(node -p "require('./manifest.json').version")"
OUT_DIR="${1:-dist}"
mkdir -p "$OUT_DIR"
OUT="$OUT_DIR/duet-auto-approve-${VERSION}.zip"
rm -f "$OUT"
# Regenerate shared.js from extensions/shared when building inside the repo.
if [ -f ../shared/sync.js ]; then node ../shared/sync.js; fi
node --test test/*.test.mjs
zip -qr "$OUT" manifest.json payment-hold.js approval-runtime.js credit.js shared.js nudge.js content.js task-discovery.js popup.html popup.js icons README.md
echo "Packaged $OUT"
