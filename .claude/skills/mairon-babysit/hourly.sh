#!/bin/bash
# launchd serializes invocations. A private UTC directory also deduplicates
# manual starts, wakeups and scheduler reloads within the same hour.
set -eu
umask 077
export PATH="$HOME/bin:$HOME/.local/bin:$HOME/.nvm/versions/node/v22.22.0/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
skill=$(cd "$(dirname "$0")" && pwd -P)
state="$HOME/.local/state/mairon-babysit"
mkdir -p "$state"
cd "$state"
hour=$(date -u +%Y%m%dT%H)
if ! mkdir "$hour" 2>/dev/null; then
    if [ -d "$hour" ]; then
        [ -s "$hour/report.md" ] && exit 0
        echo "Pass already started for $hour UTC. Check its status before recovery." >&2
        exit 1
    fi
    exit 1
fi
export MAIRON_PREVIOUS_REPORT=""
for report in 20??????T??/report.md; do
    if [ -s "$report" ] && [[ "$report" < "$hour/report.md" ]]; then
        export MAIRON_PREVIOUS_REPORT="$state/$report"
    fi
done
cd "$hour"
date -u >started
# Read the installed procedure as a prompt, never interpolate terminal data.
if codex exec --ephemeral --skip-git-repo-check -m gpt-6-luna \
    -o "$PWD/response.md" - <"$skill/SKILL.md" >/dev/null 2>/dev/null &&
    [ -s response.md ]; then
    mv response.md report.md
    date -u >completed
else
    date -u >failed
    exit 1
fi
