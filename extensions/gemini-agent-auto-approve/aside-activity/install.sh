#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET_SCRIPTS_DIR="$HOME/.claude/skills/gemini-agent/scripts"
STATE_DIR="$HOME/.local/state/gemini-agent"
LAUNCH_AGENTS_DIR="$HOME/Library/LaunchAgents"
PLIST_NAME="org.jleechan.gemini-activity.plist"
PLIST_SRC="$SCRIPT_DIR/$PLIST_NAME"
PLIST_DEST="$LAUNCH_AGENTS_DIR/$PLIST_NAME"
TS="$(date -u +%Y%m%dT%H%M%SZ)"

mkdir -p "$TARGET_SCRIPTS_DIR" "$STATE_DIR" "$LAUNCH_AGENTS_DIR"

for name in activity.js tab-health.mjs check.sh; do
  src="$SCRIPT_DIR/$name"
  dst="$TARGET_SCRIPTS_DIR/$name"

  if [ -L "$dst" ]; then
    current_target="$(readlink "$dst")"
    if [ "$current_target" = "$src" ]; then
      echo "OK symlink: $dst -> $src"
      continue
    fi
    ln -sfn "$src" "$dst"
    echo "Updated symlink: $dst -> $src"
  elif [ -e "$dst" ]; then
    backup="$STATE_DIR/${name}.backup-${TS}"
    if [ -e "$backup" ]; then
      backup="${backup}-$$"
    fi
    mv "$dst" "$backup"
    ln -s "$src" "$dst"
    echo "Backed up $dst -> $backup and linked $dst -> $src"
  else
    ln -s "$src" "$dst"
    echo "Linked: $dst -> $src"
  fi
done

tmp_plist="$(mktemp "${PLIST_DEST}.tmp.XXXXXX")"
trap 'rm -f "$tmp_plist"' EXIT
HOME_DIR="$HOME" python3 - "$PLIST_SRC" "$tmp_plist" <<'PY'
import os
import sys

src_path, dst_path = sys.argv[1], sys.argv[2]
with open(src_path, "r", encoding="utf-8") as fh:
    content = fh.read()
rendered = content.replace("@HOME@", os.environ["HOME_DIR"])
with open(dst_path, "w", encoding="utf-8") as fh:
    fh.write(rendered)
PY
mv "$tmp_plist" "$PLIST_DEST"
echo "Rendered launchd plist: $PLIST_DEST"
echo ""
echo "Launchd was NOT loaded or unloaded automatically. Run manually if desired:"
echo "  launchctl bootout gui/\$(id -u)/org.jleechan.gemini-activity 2>/dev/null || true"
echo "  launchctl bootstrap gui/\$(id -u) \"$PLIST_DEST\""
