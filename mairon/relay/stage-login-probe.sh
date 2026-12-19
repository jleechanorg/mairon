#!/bin/bash
# Build a one-shot Aqua-domain probe definition. This script does not load it.
set -euo pipefail
umask 077

if [[ ( $# -ne 5 && $# -ne 6 ) || $(uname -s) != Darwin ]]; then
    echo 'usage on Mac: stage-login-probe.sh SIGNED_APP EXISTING_STATE NEW_PRIVATE_DIRECTORY TEAM_ID EXECUTABLE_SHA256 [messages|automation|login]' >&2
    exit 2
fi
app=$1 state=$2 output=$3 team=$4 hash=$5 mode=${6:-messages}
case "$mode" in
    messages) suffix=readiness-verification; command=chat-relay-readiness ;;
    automation) suffix=automation-verification; command=chat-relay-automation-readiness ;;
    login) suffix=login-verification; command=chat-relay-login-readiness ;;
    *) exit 2 ;;
esac
[[ $app = /* && $state = /* && $output = /* && -d $state && ! -L $state && $team =~ ^[A-Z0-9]{10}$ && $hash =~ ^[a-f0-9]{64}$ ]] || exit 2
binary="$app/Contents/MacOS/mairon-chat-relay"
/usr/bin/codesign --verify --strict "$app"
details=$(/usr/bin/codesign -dv --verbose=4 "$app" 2>&1)
printf '%s\n' "$details" | /usr/bin/grep -Fx 'Identifier=org.mairon.messages-relay' >/dev/null
printf '%s\n' "$details" | /usr/bin/grep -Fx "TeamIdentifier=$team" >/dev/null
[[ -x $binary && $(/usr/bin/shasum -a 256 "$binary" | /usr/bin/awk 'NR==1 {print $1}') = "$hash" ]] || exit 2
mkdir -m 700 -- "$output"
label="org.mairon.messages-relay.$suffix"
plist="$output/$label.plist"
/usr/bin/plutil -create xml1 "$plist"
/usr/bin/plutil -insert Label -string "$label" "$plist"
/usr/bin/plutil -insert ProgramArguments -array "$plist"
/usr/bin/plutil -insert ProgramArguments.0 -string "$binary" "$plist"
/usr/bin/plutil -insert ProgramArguments.1 -string "$command" "$plist"
if [[ $mode = messages ]]; then
    /usr/bin/plutil -insert ProgramArguments.2 -string "$state" "$plist"
fi
/usr/bin/plutil -insert LimitLoadToSessionType -string Aqua "$plist"
/usr/bin/plutil -insert RunAtLoad -bool YES "$plist"
/usr/bin/plutil -insert KeepAlive -bool NO "$plist"
/usr/bin/plutil -insert StandardOutPath -string "$output/readiness.json" "$plist"
/usr/bin/plutil -insert StandardErrorPath -string "$output/readiness.stderr" "$plist"
/usr/bin/plutil -lint "$plist"
