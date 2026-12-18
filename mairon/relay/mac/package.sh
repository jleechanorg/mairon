#!/bin/bash
# Build against repo sources and seal both bundles. Never install/register/run the agent.
set -euo pipefail
umask 077
[[ $# == 4 ]] || { echo 'Usage: package.sh UNSIGNED_APP NEW_OUTPUT_APP SIGNING_IDENTITY TEAM_ID' >&2; exit 2; }
input=$1
output=$2
identity=$3
team=$4
[[ $(uname -s) == Darwin && "$input" != "$output" && -d "$input" && ! -e "$output" && ! -L "$output" ]] || exit 2
[[ "$output" == /*.app && "$team" =~ ^[A-Z0-9]{10}$ && "$identity" != - && -n "$identity" ]] || exit 2
root=$(cd "$(dirname "$0")/../../.." && pwd -P)
app_id=local.mairon.prototype
agent_id=$app_id.instinct-relay
helper_name='Mairon Messages Relay'
[[ $(/usr/libexec/PlistBuddy -c 'Print CFBundleIdentifier' "$input/Contents/Info.plist") == "$app_id" ]] || exit 2
python=${MAIRON_RELAY_BUILD_PYTHON:-python3}
[[ $("$python" -m PyInstaller --version) == 6.16.0 ]] || { echo 'Use PyInstaller 6.16.0 in the isolated build environment' >&2; exit 2; }
# Build staging only. The onedir helper runs in place from its signed bundle.
work=$(mktemp -d "${TMPDIR:-/tmp}/mairon-relay-build.XXXXXX")
trap 'rm -rf -- "$work"' EXIT
"$python" -m PyInstaller --noconfirm --clean --onedir --windowed \
  --name "$helper_name" --osx-bundle-identifier "$agent_id" \
  --codesign-identity "$identity" --contents-directory Frameworks \
  --distpath "$work/dist" --workpath "$work/build" --specpath "$work" \
  --paths "$root/scripts" "$root/scripts/mairon_relay_agent.py"
helper="$work/dist/$helper_name.app"
# The frozen process is the Messages database reader, with its own bundle ID.
/usr/libexec/PlistBuddy -c 'Add :LSBackgroundOnly bool true' "$helper/Contents/Info.plist"
/usr/bin/codesign --force --sign "$identity" --options runtime "$helper"
/usr/bin/codesign --verify --deep --strict "$helper"
/usr/bin/codesign -d -r- "$helper"
app="$work/Mairon.app"
/usr/bin/ditto "$input" "$app"
mkdir -p "$app/Contents/Library/LaunchAgents" "$app/Contents/Library/Helpers"
cp "$root/mairon/relay/mac/$agent_id.plist" "$app/Contents/Library/LaunchAgents/"
/usr/bin/ditto "$helper" "$app/Contents/Library/Helpers/$helper_name.app"
/usr/bin/codesign --force --sign "$identity" --options runtime --preserve-metadata=entitlements "$app"
/usr/bin/codesign --verify --deep --strict "$app"
for bundle in "$app" "$app/Contents/Library/Helpers/$helper_name.app"; do
  [[ $(/usr/bin/codesign -dv "$bundle" 2>&1 | sed -n 's/^TeamIdentifier=//p') == "$team" ]]
done
/usr/bin/ditto "$app" "$output"
/usr/bin/codesign --verify --deep --strict "$output"
