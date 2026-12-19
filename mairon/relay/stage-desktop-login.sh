#!/bin/bash
# Seals a separate Mac desktop candidate only. No copying to Applications,
# launchctl, SMAppService registration, Messages reads or privacy changes.
set -euo pipefail
umask 077
if [[ ( $# -ne 6 && $# -ne 7 ) || $(uname -s) != Darwin ]]; then
    echo 'usage on Mac: stage-desktop-login.sh DESKTOP_APP SIGNED_RELAY_APP NEW_PRIVATE_STAGE_DIRECTORY SIGNING_CERT_SHA1 TEAM_ID RELAY_EXECUTABLE_SHA256 [--readiness-only]' >&2
    exit 2
fi
desktop=$1 helper=$2 stage=$3 identity=$4 team=$5 expected=$6
mode=${7:-login}
[[ $mode = login || $mode = --readiness-only ]] || exit 2
[[ $# = 6 || $mode = --readiness-only ]] || exit 2
[[ $desktop = /*.app && $helper = /*.app && $stage = /* && ! -e $stage && ! -L $stage && -d $desktop && ! -L $desktop && -d $helper && ! -L $helper ]] || exit 2
[[ $identity =~ ^[A-Fa-f0-9]{40}$ && $team =~ ^[A-Z0-9]{10}$ && $expected =~ ^[a-f0-9]{64}$ ]] || exit 2
base=$(/usr/bin/dirname -- "$stage")
base=$(cd -- "$base" && pwd -P)
case "$base/" in
    "$HOME/Library/Caches/"*) ;;
    *) echo 'The staging directory must be under the user Caches directory' >&2; exit 2 ;;
esac
executable="$helper/Contents/MacOS/mairon-chat-relay"
label=org.mairon.desktop.messages-relay
program='Contents/Library/Helpers/Mairon Messages Relay.app/Contents/MacOS/mairon-chat-relay'
/usr/bin/codesign --verify --deep --strict "$desktop"
/usr/bin/codesign --verify --strict "$helper"
[[ $(/usr/libexec/PlistBuddy -c 'Print CFBundleIdentifier' "$desktop/Contents/Info.plist") = org.mairon.desktop ]] || exit 2
[[ $(/usr/libexec/PlistBuddy -c 'Print CFBundleIdentifier' "$helper/Contents/Info.plist") = org.mairon.messages-relay ]] || exit 2
verify_team() {
    /usr/bin/codesign -dv --verbose=4 "$1" 2>&1 | /usr/bin/grep -Fx "TeamIdentifier=$team" >/dev/null
}
verify_team "$helper"
[[ -x $executable && ! -L $executable && $(/usr/bin/shasum -a 256 "$executable" | /usr/bin/awk 'NR==1{print $1}') = "$expected" ]] || exit 2
# This command is statically read-only and cannot start a listener. Only the
# true registration package requires it to be ready. A readiness-only copy
# sealed below has the same nested signing layout, but never gets a login job.
if [[ $mode = login ]] && ! "$executable" chat-relay-service-plan | /usr/bin/python3 -c 'import json,sys; p=json.load(sys.stdin);sys.exit(not(p.get("contract")=="mairon-macos-login-relay-v1" and p.get("ready") is True and p.get("listener")=="not_started" and p.get("missing")==[]))'; then
    echo 'Relay wire parity is not complete; no login package was created' >&2
    exit 3
fi
/usr/bin/security find-identity -v -p codesigning | /usr/bin/awk -v id="$identity" 'toupper($2)==toupper(id){found=1} END{exit !found}'
mkdir -m 700 -- "$stage"
app="$stage/Mairon.app"
/usr/bin/ditto "$desktop" "$app"
for location in Contents Contents/Library Contents/Library/Helpers Contents/Library/LaunchAgents; do
    [[ ! -L "$app/$location" ]] || exit 2
done
mkdir -p -- "$app/Contents/Library/Helpers"
job="$app/Contents/Library/LaunchAgents/$label.plist"
nested="$app/Contents/Library/Helpers/Mairon Messages Relay.app"
[[ ! -e $job && ! -L $job && ! -e $nested && ! -L $nested ]] || exit 2
/usr/bin/ditto "$helper" "$nested"
[[ $(/usr/bin/shasum -a 256 "$app/$program" | /usr/bin/awk 'NR==1{print $1}') = "$expected" ]] || exit 2
if [[ $mode = login ]]; then
    mkdir -p -- "$app/Contents/Library/LaunchAgents"
/usr/bin/python3 - "$job" "$label" "$program" <<'PY'
import plistlib
import sys
job, label, program = sys.argv[1:]
with open(job, 'xb') as file:
    plistlib.dump({
        'Label': label, 'BundleProgram': program,
        'ProgramArguments': ['mairon-chat-relay', 'chat-relay-service'],
        'LimitLoadToSessionType': 'Aqua', 'RunAtLoad': True,
        'KeepAlive': True, 'ThrottleInterval': 30, 'ProcessType': 'Background',
    }, file)
PY
/usr/bin/plutil -lint "$job"
else
    # No path for SMAppService to discover or activate in this artifact. The
    # ordinary desktop copy does not carry a registration control either.
    [[ ! -e $job && ! -L $job ]] || exit 2
    printf 'readiness_only\n' > "$stage/package-mode"
fi
verify_team "$nested"
/usr/bin/codesign --verify --strict "$nested"
/usr/bin/codesign --force --sign "$identity" --options runtime --timestamp=none --preserve-metadata=entitlements "$app"
/usr/bin/codesign --verify --deep --strict "$app"
verify_team "$app"
# macOS emits the designated requirement on different streams by version.
/usr/bin/codesign -d -r- "$nested" > "$stage/helper-requirement.txt" 2>&1
/usr/bin/grep -Eq '^(designated =>|designated requirement:)' "$stage/helper-requirement.txt"
/usr/bin/shasum -a 256 "$app/$program" > "$stage/helper.sha256"
printf '%s\n' "$app"
