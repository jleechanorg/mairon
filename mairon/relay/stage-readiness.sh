#!/bin/bash
# Stage an exact native relay probe using an existing signing identity only.
# Nothing is installed or registered, no service starts, and no consent changes.
set -euo pipefail
umask 077

if [[ $# -ne 4 || $(uname -s) != Darwin ]]; then
    echo 'usage on Mac: stage-readiness.sh SIGNING_CERT_SHA1 TEAM_ID NEW_OUTPUT_DIRECTORY EXPECTED_GIT_SHA' >&2
    exit 2
fi
identity=$1 team=$2 output=$3 expected=$4
[[ $identity =~ ^[A-Fa-f0-9]{40}$ && $team =~ ^[A-Z0-9]{10}$ && $expected =~ ^[a-f0-9]{40}$ && $output = /* ]] || exit 2
script_dir=$(cd -- "$(dirname -- "$0")" && pwd -P)
repository=$(git -C "$script_dir" rev-parse --show-toplevel)
[[ $(git -C "$repository" rev-parse HEAD) = "$expected" && -z $(git -C "$repository" status --porcelain) ]] || exit 2
/usr/bin/security find-identity -v -p codesigning | /usr/bin/awk -v id="$identity" 'toupper($2)==toupper(id){found=1} END{exit !found}'
mkdir -m 700 -- "$output"
app="$output/Mairon Messages Relay.app"
mkdir -p -- "$app/Contents/MacOS"
# Require the same pinned compiler used by standalone checks; never change the user's default.
export CARGO_TARGET_DIR="$output/build"
cargo +1.89.0 build --locked --release --manifest-path "$repository/mairon/runtime/Cargo.toml" >"$output/build.log" 2>&1
install -m 0700 "$CARGO_TARGET_DIR/release/mairon" "$app/Contents/MacOS/mairon-chat-relay"
install -m 0600 "$script_dir/ReadinessInfo.plist" "$app/Contents/Info.plist"
/usr/bin/codesign --sign "$identity" --options runtime --timestamp=none --entitlements "$script_dir/ReadinessEntitlements.plist" "$app"
/usr/bin/codesign --verify --strict "$app"
/usr/bin/codesign -dv --verbose=4 "$app" 2>"$output/codesign.txt"
grep -Fx "TeamIdentifier=$team" "$output/codesign.txt" >/dev/null
grep -Fx 'Identifier=org.mairon.messages-relay' "$output/codesign.txt" >/dev/null
/usr/bin/codesign -d -r- "$app" 2>"$output/designated-requirement.txt"
/usr/bin/shasum -a 256 "$app/Contents/MacOS/mairon-chat-relay" >"$output/executable.sha256"
printf '%s\n' "$expected" >"$output/source-commit"
printf '%s\n' "$app"
