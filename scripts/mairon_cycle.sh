#!/bin/bash
# Periodic Mairon cycle: audit the last N hours, score the previous forecast, forecast the next N hours
# (/mairon-timeline), save findings to ~/roadmap, run /harness --next, and (4h only) poll/steer cmux surfaces.
# Usage: mairon_cycle.sh 4|12     (launchd: org.mairon.cycle-4h / org.mairon.cycle-12h)
set -eu
umask 077
N="${1:?usage: mairon_cycle.sh 4|12}"
case "$N" in 4|12) ;; *) echo "N must be 4 or 12" >&2; exit 2;; esac
export PATH="$HOME/bin:$HOME/.local/bin:$HOME/.nvm/versions/node/v22.22.0/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
state="$HOME/.local/state/mairon-cycle/${N}h"
mkdir -p "$state"
M="$HOME/.local/share/mairon-main"
[ -d "$M/.git" ] && { git -C "$M" fetch -q origin main && git -C "$M" reset -q --hard origin/main || true; }   # keep the main-tracking checkout current
slot=$(date -u +%Y%m%dT%H%M)
run="$state/$slot"
mkdir "$run" 2>/dev/null || exit 0
cd "$run"
date -u > started
trap 'if [ ! -s completed ]; then date -u > failed; fi' EXIT

# Autonomy time-box: do nothing past the live human renewal deadline (p1.json approved_until).
until_iso=$(python3 - <<'PY'
import datetime as d, json, os
try:
    until = json.load(open(os.path.expanduser('~/.local/state/mairon-orch/p1.json'))).get('approved_until')
    if until and d.datetime.now(d.timezone.utc) > d.datetime.fromisoformat(until.replace('Z', '+00:00')):
        print(until)
except FileNotFoundError:
    pass
PY
) || echo "autonomy window UNVERIFIED: p1.json unreadable" >&2
if [ -n "$until_iso" ]; then
  echo "autonomy window expired ($until_iso); skipped" > skipped; date -u > completed; exit 0
fi

audit=~/.claude/skills/mairon-audit/scripts/mairon_audit.py
now=$(date +%s)
: > audit.md
i=0
while [ $i -lt $((N/4)) ]; do   # audit CLI supports 4h windows; 12h = three consecutive 4h windows
  end=$((now - i*14400))
  python3 "$audit" --hours 4 --end "$end" >> audit.md 2>>audit.err || echo "audit window $i UNVERIFIED" >> audit.md
  i=$((i+1))
done
python3 -B ~/.claude/skills/mairon-babysit/surfaces.py > surfaces 2> surfaces.err || echo "surfaces UNVERIFIED" > surfaces
cp ~/.local/state/mairon-orch/p0.json p0.snapshot.json 2>/dev/null || true
prev=$(ls -t "$HOME"/roadmap/mairon-cycle-"${N}"h-*.md 2>/dev/null | head -1 || true)
out="$HOME/roadmap/mairon-cycle-${N}h-$(date +%Y-%m-%d-%H%M).md"

repo="${MAIRON_REPO:-$M}"   # same main-tracking checkout the watchdog runs from
steer=""
if [ "$N" = "4" ]; then
  steer="4. POLL AND STEER local cmux agent surfaces now using the cmux-bulk-steer skill: two samples 20-30s apart, reconcile ownership with $repo/mairon/surface-owners.json (python3 $repo/scripts/mairon_owner.py), steer only the authorized owner of UNFINISHED work, ask idle surfaces \"DONE-NO-WORK or exact next action\". Apply $repo/mairon/SURFACE-DECISIONS.md: answer reversible/low-risk questions yourself with the recommended default and tell the surface; escalate to Jeffrey ONLY literal-approval items. Report per surface (workspace | surface | cli | model | state | reasoning-needed vs mechanical | action). Use sonnet for mechanical lanes; flag opus surfaces doing mechanical work (use $repo/scripts/cmux_set_model.py)."
fi

prompt="You are the Mairon ${N}-hour cycle analyst (coordinator tooling). Today is $(date '+%Y-%m-%d %H:%M %Z'). Inputs are in $run: audit.md (last ${N}h non-doc GitHub activity), surfaces (cmux snapshot), p0.snapshot.json. Previous cycle report: ${prev:-none}.
Do, in order:
1. AUDIT the last ${N}h from audit.md and live gh readback (opened/merged PRs, main commits, CI, stuck gates). Re-pin live state before citing; never copy stale counts.
2. SCORE the previous cycle's FORECAST_JSON (if any) against actuals: per prediction hit/miss/delta and root cause of each miss.
3. FORECAST the next ${N}h with the /mairon-timeline skill (plain-English milestones, Stage 5 vs earlier-stage vs operator-held buckets, pre-mortem, lo/hi minutes, critical path). Finish with a machine-readable FORECAST_JSON block: expected merges, opens, main commits, per-PR target stage with probability, and the dated deadlines.
${steer}
Save the report to ${out} (never overwrite an existing file). Then run /harness --next once with this report as its findings (it publishes the roadmap closure to origin/main per its Step 7; use expected-head rules). Holds: no Prod deploy, Payments Prod sales OFF, no merges without required approval, Claude Duet and agy Claude/GPT quota untouched, no raw secrets. End with: CYCLE_DONE <report path> <roadmap commit URL>."
claude -p --model sonnet --dangerously-skip-permissions "$prompt" > cycle.out 2> cycle.err
grep -q CYCLE_DONE cycle.out && date -u > completed || { echo "no CYCLE_DONE" >&2; exit 1; }

# Install: cp scripts/mairon_cycle.sh ~/.local/bin/ ; for h in 4 12; do sed s#@HOME@#$HOME#g launchd/org.mairon.cycle-${h}h.plist > ~/Library/LaunchAgents/org.mairon.cycle-${h}h.plist; done ; launchctl bootstrap gui/$(id -u) <plist>
