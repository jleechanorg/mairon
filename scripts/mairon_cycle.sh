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
mode="${MAIRON_CYCLE_MODE:-normal}"
slot=$(date -u +%Y%m%dT%H%M)
run="$state/$slot"
mkdir "$run" 2>/dev/null || exit 0
cd "$run"
date -u > started
trap 'if [ ! -s completed ]; then date -u > failed; fi' EXIT

# Record four distinct cycle stages (bd-gy2l): collection, analysis, publication, delivery.
update_stages() {
  python3 - "$run" "$state" "$N" "$mode" "$@" <<'PY'
import datetime as d, json, os, re, sys
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

run, state, n, mode = sys.argv[1:5]
args = sys.argv[5:]
path = os.path.join(run, 'stages.json')
data = json.load(open(path)) if os.path.exists(path) else {
    'window': f'{n}h',
    'run': os.path.basename(run),
    'mode': mode,
    'provider': 'claude',
    'steering_replayed': False,
    'provider_switched': False,
    'stages': {
        'collection': {'status': 'pending'},
        'analysis': {'status': 'pending'},
        'publication': {'status': 'pending'},
        'delivery': {'status': 'pending'},
    },
}
data['updated_at'] = (os.environ.get('MAIRON_CYCLE_NOW', '').strip()
                      or d.datetime.now(d.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'))
if args and args[0] == 'finalize_analysis':
    out_text = open(os.path.join(run, 'cycle.out'), errors='replace').read() if os.path.exists(os.path.join(run, 'cycle.out')) else ''
    err_text = open(os.path.join(run, 'cycle.err'), errors='replace').read() if os.path.exists(os.path.join(run, 'cycle.err')) else ''
    combined = out_text + '\n' + err_text
    qmatch = re.search(r'(?:hit your (?:weekly|daily|usage|rate) limit|weekly limit|quota exceeded|rate limit reached)', combined, re.I)
    if qmatch:
        line = next((ln.strip() for ln in combined.splitlines() if re.search(qmatch.re.pattern, ln, re.I)), qmatch.group(0))
        rm = re.search(r'resets\s+([A-Z][a-z]{2,8}\s+\d{1,2}(?:,?\s+\d{4})?\s+at\s+\d{1,2}(?::\d{2})?\s*(?:am|pm)?\s*\([^)]+\))', combined, re.I)
        reset_raw = rm.group(1).strip() if rm else None
        reset_at = None
        if reset_raw:
            pm = re.match(r'^([A-Z][a-z]{2,8})\s+(\d{1,2})(?:,?\s+(\d{4}))?\s+at\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\s*\(([^)]+)\)$', reset_raw, re.I)
            if pm:
                mon_s, day_s, year_s, hr_s, min_s, ap, tz_name = pm.groups()
                try:
                    tz = ZoneInfo(tz_name.strip())
                    ref = d.datetime.fromisoformat(data['updated_at'].replace('Z', '+00:00'))
                    hr = int(hr_s)
                    if ap:
                        if ap.lower() == 'pm' and hr < 12: hr += 12
                        elif ap.lower() == 'am' and hr == 12: hr = 0
                    yr = int(year_s) if year_s else ref.astimezone(tz).year
                    ldt = d.datetime(yr, d.datetime.strptime(mon_s[:3].title(), '%b').month, int(day_s), hr, int(min_s or '0'), tzinfo=tz)
                    if not year_s:
                        dd = (ldt.astimezone(d.timezone.utc) - ref.astimezone(d.timezone.utc)).days
                        if dd < -180: ldt = ldt.replace(year=yr + 1)
                        elif dd > 180: ldt = ldt.replace(year=yr - 1)
                    reset_at = ldt.astimezone(d.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
                except (ZoneInfoNotFoundError, ValueError):
                    pass
        data['stages']['analysis'] = {'status': 'quota_exhausted', 'provider': 'claude', 'error': line[:240], 'reset_raw': reset_raw, 'reset_at': reset_at}
        data['stages']['publication'] = {'status': 'skipped', 'reason': 'analysis_quota_exhausted'}
        data['stages']['delivery'] = {'status': 'skipped', 'reason': 'publication_skipped'}
    else:
        dm = re.search(r'CYCLE_DONE\s+(\S+)\s+(\S+)', out_text)
        if dm:
            rpath, curl = dm.groups()
            data['stages']['analysis'] = {'status': 'ok', 'provider': 'claude'}
            pub_ok = os.path.isfile(rpath) and os.path.getsize(rpath) > 0 and bool(curl)
            data['stages']['publication'] = {'status': 'ok' if pub_ok else 'unverified', 'report_path': rpath, 'commit_url': curl}
            data['stages']['delivery'] = {'status': 'unverified', 'reason': 'commit_url_not_read_back' if not pub_ok else 'no_delivery_receipt'}
        else:
            data['stages']['analysis'] = {'status': 'failed', 'provider': 'claude', 'error': (out_text.strip()[:200] or 'no CYCLE_DONE')}
            data['stages']['publication'] = {'status': 'skipped', 'reason': 'analysis_failed'}
            data['stages']['delivery'] = {'status': 'skipped', 'reason': 'publication_skipped'}
elif len(args) >= 2:
    stage, status = args[0], args[1]
    extra = json.loads(args[2]) if len(args) > 2 else {}
    data['stages'][stage] = {'status': status, **extra}
for target in (path, os.path.join(state, 'latest_stages.json')):
    tmp = target + '.tmp'
    with open(tmp, 'w') as fh:
        json.dump(data, fh, indent=2, sort_keys=True)
        fh.write('\n')
    os.replace(tmp, target)
PY
}

# Autonomy time-box (bd-th8y): fail-closed against human-sourced p0.json autonomy_timebox.approved_until
# before checkout changes / analyst start AND again right before steering.
check_autonomy_timebox() {
  local phase="$1" reason=""
  reason=$(python3 - <<'PY'
import datetime as d, json, os

def parse_tz_iso(val):
    if not isinstance(val, str) or not val.strip():
        return None
    try:
        dt = d.datetime.fromisoformat(val.strip().replace('Z', '+00:00'))
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else None

now_raw = os.environ.get('MAIRON_CYCLE_NOW', '').strip()
now = parse_tz_iso(now_raw) if now_raw else d.datetime.now(d.timezone.utc)
if now is None:
    print(f'malformed MAIRON_CYCLE_NOW ({now_raw})'); raise SystemExit(0)

orch = os.path.expanduser('~/.local/state/mairon-orch')
p0_path = os.path.join(orch, 'p0.json')
try:
    p0 = json.load(open(p0_path))
except FileNotFoundError:
    print('missing p0.json'); raise SystemExit(0)
except Exception:
    print('malformed p0.json'); raise SystemExit(0)

if not isinstance(p0, dict) or not isinstance(p0.get('autonomy_timebox'), dict):
    print('missing p0.autonomy_timebox'); raise SystemExit(0)
tb = p0['autonomy_timebox']
state_val = str(tb.get('state') or '').strip().upper()
if any(state_val.startswith(p) for p in ('PAUSED', 'EXPIRED', 'STOPPED', 'HALTED', 'REVOKED')):
    print(f'conflicting state ({tb.get("state")})'); raise SystemExit(0)
until = parse_tz_iso(tb.get('approved_until'))
if until is None:
    print('malformed p0.autonomy_timebox.approved_until'); raise SystemExit(0)
if now >= until:
    print(f'expired ({tb.get("approved_until")})'); raise SystemExit(0)

p1_path = os.path.join(orch, 'p1.json')
if os.path.exists(p1_path):
    try:
        p1 = json.load(open(p1_path))
    except Exception:
        print('malformed p1.json'); raise SystemExit(0)
    if isinstance(p1, dict) and 'approved_until' in p1 and p1['approved_until'] is not None:
        p1_until = parse_tz_iso(p1['approved_until'])
        if p1_until is None:
            print('malformed p1.approved_until'); raise SystemExit(0)
        if now >= p1_until:
            print(f'conflicting expired p1.approved_until ({p1["approved_until"]})'); raise SystemExit(0)
PY
  ) || reason="autonomy check errored"
  if [ -n "$reason" ]; then
    echo "autonomy window blocked at ${phase} (${reason}); skipped" > skipped
    update_stages collection skipped '{"reason":"autonomy_timebox_blocked"}'
    update_stages analysis skipped '{"reason":"autonomy_timebox_blocked"}'
    update_stages publication skipped '{"reason":"autonomy_timebox_blocked"}'
    update_stages delivery skipped '{"reason":"autonomy_timebox_blocked"}'
    date -u > completed
    exit 0
  fi
}

check_autonomy_timebox "pre-checkout"
[ -d "$M/.git" ] && { git -C "$M" fetch -q origin main && git -C "$M" reset -q --hard origin/main || true; }   # keep the main-tracking checkout current

audit=~/.claude/skills/mairon-audit/scripts/mairon_audit.py
now=$(date +%s)
: > audit.md
i=0
col_status="ok"
while [ $i -lt $((N/4)) ]; do   # audit CLI supports 4h windows; 12h = three consecutive 4h windows
  end=$((now - i*14400))
  python3 "$audit" --hours 4 --end "$end" >> audit.md 2>>audit.err || { echo "audit window $i UNVERIFIED" >> audit.md; col_status="partial"; }
  i=$((i+1))
done
python3 -B ~/.claude/skills/mairon-babysit/surfaces.py --all > surfaces 2> surfaces.err || { echo "surfaces UNVERIFIED" > surfaces; col_status="partial"; }
cp ~/.local/state/mairon-orch/p0.json p0.snapshot.json 2>/dev/null || true
prev=$(ls -t "$HOME"/roadmap/mairon-cycle-"${N}"h-*.md 2>/dev/null | head -1 || true)
out="$HOME/roadmap/mairon-cycle-${N}h-$(date +%Y-%m-%d-%H%M).md"

repo="${MAIRON_REPO:-$M}"   # same main-tracking checkout the watchdog runs from
script_dir="$(cd "$(dirname "$0")" && pwd)"
if [ -f "$script_dir/mairon_forecast.py" ]; then
  python3 "$script_dir/mairon_forecast.py" collect --p0 p0.snapshot.json --out inputs-extra.json 2>>inputs-extra.err || col_status="partial"
elif [ -f "$repo/scripts/mairon_forecast.py" ]; then
  python3 "$repo/scripts/mairon_forecast.py" collect --p0 p0.snapshot.json --out inputs-extra.json 2>>inputs-extra.err || col_status="partial"
else
  df -k / > disk.txt 2>/dev/null || col_status="partial"
fi
update_stages collection "$col_status"

steer=""
if [ "$N" = "4" ] && [ "$mode" != "backfill" ]; then
  steer="4. POLL AND STEER local cmux agent surfaces now using the cmux-bulk-steer skill: two samples 20-30s apart, reconcile ownership with $repo/mairon/surface-owners.json (python3 $repo/scripts/mairon_owner.py), steer only the authorized owner of UNFINISHED work, ask idle surfaces \"DONE-NO-WORK or exact next action\". Apply $repo/mairon/SURFACE-DECISIONS.md: answer reversible/low-risk questions yourself with the recommended default and tell the surface; escalate to Jeffrey ONLY literal-approval items. Report per surface (workspace | surface | cli | model | state | reasoning-needed vs mechanical | action). Use sonnet for mechanical lanes; flag opus surfaces doing mechanical work (use $repo/scripts/cmux_set_model.py)."
fi

prompt="You are the Mairon ${N}-hour cycle analyst (coordinator tooling). Today is $(date '+%Y-%m-%d %H:%M %Z'). Mode: ${mode}. Inputs are in $run: audit.md (last ${N}h non-doc GitHub activity), surfaces (full cmux snapshot), p0.snapshot.json, inputs-extra.json (disk headroom, uncapped ready/draft PR backlog, renewal assumptions). Previous cycle report: ${prev:-none}.
Do, in order:
1. AUDIT the last ${N}h from audit.md and live gh readback (opened/merged PRs, main commits, CI, stuck gates). Re-pin live state before citing; never copy stale counts.
2. SCORE the previous cycle's FORECAST_JSON (if any) against actuals: per prediction hit/miss/delta and root cause of each miss. Compare named decisions and aggregate predictions separately against the prior-window baseline; never sum overlapping windows.
3. FORECAST the next ${N}h with the /mairon-timeline skill (plain-English milestones, Stage 5 vs earlier-stage vs operator-held buckets, pre-mortem, lo/hi minutes, critical path). Finish with a machine-readable FORECAST_JSON block: expected merges, opens, main commits, per-PR target stage with probability, and the dated deadlines.
${steer}
Save the report to ${out} (never overwrite an existing file). Then run /harness --next once with this report as its findings (it publishes the roadmap closure to origin/main per its Step 7; use expected-head rules). Holds: no Prod deploy, Payments Prod sales OFF, no merges without required approval, Claude Duet and agy Claude/GPT quota untouched, no raw secrets. End with: CYCLE_DONE <report path> <roadmap commit URL>."
check_autonomy_timebox "pre-steering"
# Never silently switch provider and never replay steering on failure/quota exhaustion.
claude_rc=0
claude -p --model sonnet --dangerously-skip-permissions "$prompt" > cycle.out 2> cycle.err || claude_rc=$?
update_stages finalize_analysis
if grep -qiE 'hit your (weekly|daily|usage|rate) limit|weekly limit|quota exceeded|rate limit reached' cycle.out cycle.err 2>/dev/null; then
  echo "analyst quota exhausted; no steering replay, no provider switch" >&2
  exit 1
fi
[ "$claude_rc" -eq 0 ] && grep -q CYCLE_DONE cycle.out && date -u > completed || { echo "no CYCLE_DONE" >&2; exit 1; }

# Install: cp scripts/mairon_cycle.sh ~/.local/bin/ ; for h in 4 12; do sed s#@HOME@#$HOME#g launchd/org.mairon.cycle-${h}h.plist > ~/Library/LaunchAgents/org.mairon.cycle-${h}h.plist; done ; launchctl bootstrap gui/$(id -u) <plist>
