---
name: mairon-loop
description: Run a repeating Mairon coordinator loop for any duration N (for example 4h or 30m). Each tick audits the last N against the prior forecast, then forecasts the next N with /mairon-timeline. Uses the Cursor CLI loop when available, otherwise a launchd template. Reports to the calling conversation.
---

# /mairon-loop

General N-duration coordinator loop. `/mairon-hourly-loop` remains the hourly special case (quota workspace, babysit, scoped harness). Use this skill when the operator asks for a repeating audit-and-forecast pass at any other interval, or at 1h without the full hourly coordinator bundle.

## Parse duration

Accept `/mairon-loop [duration]`. Examples: `4h`, `30m`, `90m`, `2 hours`. A bare integer means hours. Default when omitted: `1h`.

```bash
python3 ~/.claude/skills/mairon-loop/scripts/window.py parse 4h
python3 ~/.claude/skills/mairon-loop/scripts/window.py parse 30m
```

The helper prints `seconds`, `slug` (`4h`, `30m`), and `audit_args` (`--hours 4` or `--minutes 30`). Reject non-positive or unrecognized durations.

## Choose the wake mechanism

1. **Cursor local CLI / IDE:** follow `~/.cursor/skills-cursor/loop/SKILL.md` **Monitored shell output (local)**. Check existing terminals for a live `AGENT_LOOP_TICK_mairon-loop` loop first; do not start a duplicate.
2. **Cursor Cloud Agent:** follow the same loop skill's **Subscription timer (cloud)** path. Do not arm a local `sleep` loop.
3. **No CLI loop built-in:** use the launchd template in this directory. Do **not** bootstrap a live job unless the operator asked to install it.

Report every tick to **this conversation**, or to the conversation that invoked `/mairon-loop`. Keep a short tick summary: duration, audit window, forecast-vs-actual, next-N forecast, and any blocker.

## Arm a local Cursor loop

Convert the parsed duration to seconds (`4h` → `14400`, `30m` → `1800`). Start one background shell with `notify_on_output` matching `^AGENT_LOOP_TICK_mairon-loop`:

```bash
while true; do
  sleep <seconds>
  echo 'AGENT_LOOP_TICK_mairon-loop {"prompt":"/mairon-loop tick <duration>"}'
done
```

Smoke-check startup, then **run the tick once immediately**. The first sentinel arrives only after the initial sleep. Track the PID so a later stop request can kill the loop. On each wake, read the latest sentinel payload and run the tick below.

Title the shell `Loop every <duration>: mairon-loop`.

## Each tick

State directory: `~/.local/state/mairon-audit/`. Forecasts: `~/.local/state/mairon-audit/forecasts/<slug>/`.

1. **Audit the last N vs forecast (`/mairon-audit`)**
   - Run `python3 ~/.claude/skills/mairon-audit/scripts/mairon_audit.py` with the parsed `audit_args`.
   - Read `~/.local/state/mairon-audit/latest-<slug>.md` and matching JSON. Check `errors` before citing totals.
   - The audit scores the most recent **prior** forecast JSON for this duration from `~/.local/state/mairon-audit/forecasts/` or `~/.local/state/mairon-cycle/`. If none exists, the markdown says so; report that plainly.

2. **Forecast the next N (`/mairon-timeline`)**
   - Always produce a forecast, including on the first tick.
   - Follow [mairon-timeline](../mairon-timeline/SKILL.md) for a horizon of N (not only 60 minutes): plain-English milestones, Stage 5 vs earlier-stage vs operator-held, pre-mortem, compact Gantt covering the next N.
   - Re-pin live SHAs, CI, and owners before drawing.

3. **Write the machine-readable forecast**
   - Save `~/.local/state/mairon-audit/forecasts/<slug>/<UTC-stamp>.json` with at least:
     ```json
     {"duration":"<slug>","issued_at":"<ISO-UTC>","horizon_end":"<ISO-UTC>",
      "expected_merges":{"point":0,"lo":0,"hi":0},
      "expected_opens":{"point":0,"lo":0,"hi":0},
      "expected_main_commits":{"point":0,"lo":0,"hi":0},
      "prs":[{"pr":"repo#number","target":"merged","p":0.0}]}
     ```
   - Also copy the same JSON to `~/.local/state/mairon-audit/forecasts/latest-<slug>.json`.
   - The next tick's audit reads this file and writes the score into the audit markdown.

4. **Report** to the calling conversation: last-N actuals, forecast score (or "no prior forecast"), next-N forecast, and the path of the saved forecast JSON.

Holds: no merges, messages, deploys, or new writers from the loop itself. Volume is not impact. Do not print secrets.

## Stop

If the operator asks to stop: kill the tracked loop PID, await the shell so its completion notification is consumed, and do not arm another wake. If a launchd job was installed at operator request, `launchctl bootout gui/$(id -u)/org.mairon.loop.<slug>` and confirm it is gone.

## launchd fallback (do not install unless asked)

Owning repo: `jleechanorg/mairon`. Templates use `@HOME@` (and `@SECONDS@` / `@SLUG@` / `@DURATION@`):

- Wrapper: [loop-wrapper.sh](loop-wrapper.sh)
- Plist: [org.mairon.loop.plist](org.mairon.loop.plist)

Installer (operator-gated; skip unless asked):

```bash
SLUG=4h SECONDS=14400 DURATION=4h
mkdir -p "$HOME/Library/Logs" "$HOME/.local/state/mairon-loop"
sed -e "s#@HOME@#$HOME#g" -e "s#@SECONDS@#$SECONDS#g" -e "s#@SLUG@#$SLUG#g" -e "s#@DURATION@#$DURATION#g" \
  .claude/skills/mairon-loop/org.mairon.loop.plist \
  > "$HOME/Library/LaunchAgents/org.mairon.loop.$SLUG.plist"
/bin/launchctl bootout "gui/$(/usr/bin/id -u)/org.mairon.loop.$SLUG" 2>/dev/null || true
/bin/launchctl bootstrap "gui/$(/usr/bin/id -u)" "$HOME/Library/LaunchAgents/org.mairon.loop.$SLUG.plist"
```

The wrapper sources `~/.bash_profile`, runs the N-duration audit, and appends a tick line under `~/.local/state/mairon-loop/`. Timeline forecasting still needs the calling conversation (or a later agent wake) because `/mairon-timeline` is model-owned. Prefer the Cursor loop when this conversation should receive every tick.

Follow `~/.claude/skills/launchd/SKILL.md` and `~/.claude/skills/launchd-plist-template/SKILL.md`: no secrets in the plist, `@HOME@` in the repo template, `bootout` before `bootstrap`, never `launchctl load`.
